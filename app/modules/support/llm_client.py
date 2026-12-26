# ADDED: Cache only validated, generic tool selections. Never transmit order data.
import asyncio
import json
import re
from collections import defaultdict
from datetime import UTC, date, datetime
from typing import Any

import httpx
from prometheus_client import Counter, Histogram

from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.modules.support import repository

tokens = Counter("support_provider_tokens", "Total token usage reported by the provider")
duration = Histogram("support_provider_seconds", "Provider HTTP duration")
outcomes = Counter("support_provider_choices", "Tool selection outcomes", ["outcome"])

MODEL = "@cf/openai/gpt-oss-20b"
GROQ_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b")
TOOLS = {
    "get_order": "Read the order status.",
    "get_timeline": "Read recent stages.",
    "get_rider_eta": "Read current arrival time and rider location.",
    "get_delay_analysis": "Check delay evidence.",
}


def validate(result: dict[str, Any]) -> list[str]:
    message = result["choices"][0]["message"]
    if message.get("content"):
        raise ValueError("Unexpected model prose")
    names = []
    for call in message["tool_calls"]:
        function = call["function"]
        name = function["name"]
        if name not in TOOLS or json.loads(function["arguments"]) != {}:
            raise ValueError("Invalid tool request")
        names.append(name)
    if not names:
        raise ValueError("No tools requested")
    return names


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cache: dict[tuple[str, str], list[str]] = {}
        self.slots = asyncio.Semaphore(2)
        self.pending: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)
        self.exhausted: date | None = None
        self.blocked_until = 0.0

    async def select(self, db: Database, intent: str, locale: str) -> list[str]:
        settings = self.settings
        account = settings.cloudflare_account_id
        key = settings.llm_api_key
        if not key:
            return []
        # Keep provider URLs fixed so configuration cannot redirect the API key.
        if settings.llm_provider == "groq" and settings.llm_model in (None, *GROQ_MODELS):
            url = "https://api.groq.com/openai/v1/chat/completions"
            model = settings.llm_model or GROQ_MODELS[0]
            limit_field = "max_completion_tokens"
        elif (
            settings.llm_provider == "cloudflare"
            and account
            and re.fullmatch("[a-fA-F0-9]{32}", account)
            and settings.llm_model in (None, MODEL)
        ):
            url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
            model = MODEL
            limit_field = "max_tokens"
        else:
            return []
        selection = (intent, locale)
        loop = asyncio.get_running_loop()
        if selection in self.cache:
            outcomes.labels("cache").inc()
            return self.cache[selection]
        if self.blocked_until > loop.time() or self.exhausted == datetime.now(UTC).date():
            return []
        prompt = "Select order tools only. No prose. Intent: " + intent + ". Language: " + locale
        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": desc,
                        "parameters": {
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    },
                }
                for name, desc in TOOLS.items()
            ],
            "tool_choice": "required",
            limit_field: 384,
            "reasoning_effort": "low",
        }
        # FIXED: Only the first request for an intent and language spends quota.
        try:
            async with (
                asyncio.timeout(settings.support_llm_timeout_seconds),
                self.pending[selection],
                self.slots,
            ):
                if selection in self.cache:
                    outcomes.labels("cache").inc()
                    return self.cache[selection]
                today = datetime.now(UTC).date()
                if self.blocked_until > loop.time() or self.exhausted == today:
                    return []
                if not await db.transaction(lambda s: repository.reserve(s, today)):
                    self.exhausted = today
                    outcomes.labels("budget").inc()
                    return []
                async with httpx.AsyncClient(
                    timeout=settings.support_llm_timeout_seconds
                ) as client:
                    with duration.time():
                        response = await client.post(
                            url,
                            headers={"Authorization": "Bearer " + key.get_secret_value()},
                            json=body,
                        )
                    response.raise_for_status()
                    result = response.json()
                    usage = result.get("usage") or {}
                    total = usage.get("total_tokens")
                    if type(total) is int and total >= 0:
                        tokens.inc(total)
                    names = validate(result)
                    self.cache[selection] = names
                    outcomes.labels("live").inc()
                    return names
        except Exception as exc:
            wait = 60
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                retry = exc.response.headers.get("Retry-After", "")
                if re.fullmatch("[0-9]{1,8}", retry):
                    wait = max(wait, int(retry))
            logger.warning("support_fallback", error=type(exc).__name__)
            self.blocked_until = max(self.blocked_until, loop.time() + wait)
            outcomes.labels("error").inc()
            return []
