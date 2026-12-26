# ADDED: Explicit opt-in only. Exercise the real adapter with synthetic order facts.
import pytest
from conftest import bearer

from app.core.config import Settings

pytestmark = pytest.mark.live


@pytest.fixture
def provider():
    # Read deployment options before the ordinary client fixture isolates its environment.
    config = Settings()
    if not config.llm_api_key or not (
        config.llm_provider == "groq"
        or (config.llm_provider == "cloudflare" and config.cloudflare_account_id)
    ):
        pytest.skip("Configure Groq or Cloudflare credentials privately")

    def configure(state):
        state.settings.llm_provider = config.llm_provider
        state.settings.cloudflare_account_id = config.cloudflare_account_id
        state.settings.llm_api_key = config.llm_api_key
        state.settings.llm_model = config.llm_model
        state.settings.support_llm_timeout_seconds = config.support_llm_timeout_seconds

    return configure


async def test_live_tool_selection(provider, client, state, cohort, ready_order, clock):
    provider(state)
    order = await ready_order()
    clock.advance(3600)
    for question, intent in (
        ("Where is my order?", "track order"),
        ("Why is it late?", "explain delay"),
    ):
        response = await client.post(
            "/api/support/ask",
            headers=bearer(cohort["customers"][0]),
            json={"question": question, "order_id": order["id"]},
        )
        assert response.status_code == 200
        answer = response.json()
        assert not answer["fallback"], "No valid provider tool selection"
        selected = state.llm.cache[intent, "en"]
        assert selected and set(selected) <= set(answer["tools_used"])
        assert answer["status"] == "READY" and answer["grounded"]
        if intent == "explain delay":
            assert answer["delay_reason"] == "NO_RIDER_AVAILABLE"
