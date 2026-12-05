from decimal import Decimal
from typing import Any

import structlog
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.messages.ai import UsageMetadata

from switchboard.agents.fake import FakeChatModel
from switchboard.config import MODEL_PRICES_USD_PER_MTOK, get_settings

log = structlog.get_logger()


def _init(model: str) -> BaseChatModel:
    settings = get_settings()
    provider = model.split(":", 1)[0]
    api_key = {"openai": settings.openai_api_key, "anthropic": settings.anthropic_api_key}.get(
        provider
    )
    kwargs: dict[str, Any] = {
        "timeout": settings.llm_timeout_s,
        "max_retries": settings.llm_max_retries,
    }
    if api_key:
        kwargs["api_key"] = api_key
    chat_model: BaseChatModel = init_chat_model(model, **kwargs)
    return chat_model


def get_chat_model(role: str) -> BaseChatModel:
    """Chat model for a role: `supervisor`, `specialist` or `memory`."""
    settings = get_settings()
    if settings.llm_provider == "fake":
        return FakeChatModel()
    model = _init(
        {
            "supervisor": settings.supervisor_model,
            "specialist": settings.specialist_model,
            "memory": settings.memory_model,
        }[role]
    )
    if settings.llm_fallback_model:
        # RunnableWithFallbacks forwards bind_tools / with_structured_output to every model.
        return model.with_fallbacks([_init(settings.llm_fallback_model)])  # type: ignore[return-value]
    return model


def run_usage(usage_by_model: dict[str, UsageMetadata]) -> tuple[int, int, Decimal]:
    """Total input tokens, output tokens and cost in USD across the models used in a run."""
    input_tokens = output_tokens = 0
    cost = Decimal(0)
    for model, usage in usage_by_model.items():
        input_tokens += usage["input_tokens"]
        output_tokens += usage["output_tokens"]
        prices = next(
            (p for prefix, p in MODEL_PRICES_USD_PER_MTOK.items() if model.startswith(prefix)), None
        )
        if prices is None:
            log.warning("no price for model", model=model)
            continue
        cost += (
            Decimal(usage["input_tokens"]) * Decimal(str(prices[0]))
            + Decimal(usage["output_tokens"]) * Decimal(str(prices[1]))
        ) / 1_000_000
    return input_tokens, output_tokens, cost
