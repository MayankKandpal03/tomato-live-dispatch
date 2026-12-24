# ADDED: Cache only validated, generic tool selections. Never transmit order data.
import asyncio
import json
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.modules.support import repository

MODEL = "@cf/openai/gpt-oss-20b"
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
        self.blocked_until = 0.0

    async def select(self, db: Database, intent: str, locale: str) -> list[str]:
        settings = self.settings
        account = settings.cloudflare_account_id
        key = settings.llm_api_key
        if (
            settings.llm_provider != "cloudflare"
            or not account
            or not re.fullmatch("[a-fA-F0-9]{32}", account)
            or not key
            or settings.llm_model not in (None, MODEL)
        ):
            return []
        if (intent, locale) in self.cache:
            return self.cache[intent, locale]
        if self.blocked_until > asyncio.get_running_loop().time():
            return []
        url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
        prompt = "Select order tools only. No prose. Intent: " + intent + ". Language: " + locale
        body = {
            "model": MODEL,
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
            "max_tokens": 384,
            "reasoning_effort": "low",
        }
        try:
            async with asyncio.timeout(settings.support_llm_timeout_seconds), self.slots:
                if (intent, locale) in self.cache:
                    return self.cache[intent, locale]
                if not await db.transaction(
                    lambda s: repository.reserve(s, datetime.now(UTC).date())
                ):
                    return []
                async with httpx.AsyncClient(
                    timeout=settings.support_llm_timeout_seconds
                ) as client:
                    response = await client.post(
                        url,
                        headers={"Authorization": "Bearer " + key.get_secret_value()},
                        json=body,
                    )
                    response.raise_for_status()
                    names = validate(response.json())
                    self.cache[intent, locale] = names
                    return names
        except Exception as exc:
            logger.warning("support_fallback", error=type(exc).__name__)
            self.blocked_until = asyncio.get_running_loop().time() + 60
            return []
