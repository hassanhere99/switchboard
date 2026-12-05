from decimal import Decimal

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages.ai import UsageMetadata
from langchain_openai import ChatOpenAI

from switchboard.agents.fake import FakeChatModel
from switchboard.agents.llm import get_chat_model, run_usage
from switchboard.config import get_settings


def test_fake_provider_returns_fake_model() -> None:
    assert isinstance(get_chat_model("specialist"), FakeChatModel)


def test_real_provider_builds_the_configured_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "real")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    get_settings.cache_clear()
    try:
        model = get_chat_model("specialist")
        assert isinstance(model, ChatAnthropic)
        assert model.model == "claude-sonnet-5-5"
        assert model.max_retries == get_settings().llm_max_retries
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.parametrize(
    ("model", "timeout_attr", "key_env"),
    [
        ("anthropic:claude-sonnet-5-5", "default_request_timeout", "ANTHROPIC_API_KEY"),
        ("openai:gpt-5", "request_timeout", "OPENAI_API_KEY"),
    ],
)
def test_timeout_and_retries_reach_both_providers(
    monkeypatch: pytest.MonkeyPatch, model: str, timeout_attr: str, key_env: str
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "real")
    monkeypatch.setenv("SPECIALIST_MODEL", model)
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "")
    monkeypatch.setenv("LLM_TIMEOUT_S", "7")
    monkeypatch.setenv("LLM_MAX_RETRIES", "5")
    monkeypatch.setenv(key_env, "test-key")
    get_settings.cache_clear()
    try:
        chat_model = get_chat_model("specialist")
        assert isinstance(chat_model, ChatAnthropic | ChatOpenAI)
        assert getattr(chat_model, timeout_attr) == 7
        assert chat_model.max_retries == 5
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


def test_run_usage_prices_by_model_prefix() -> None:
    usage = {
        "claude-sonnet-5-5-20260101": UsageMetadata(
            input_tokens=1_000_000, output_tokens=100_000, total_tokens=1_100_000
        ),
        "unpriced-model": UsageMetadata(input_tokens=5, output_tokens=5, total_tokens=10),
    }
    assert run_usage(usage) == (1_000_005, 100_005, Decimal("4.5"))
