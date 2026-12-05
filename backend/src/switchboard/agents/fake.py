import uuid
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.output_parsers.openai_tools import PydanticToolsParser
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel

FAKE_MODEL_NAME = "fake-chat"

# (conversation so far, names of the tools bound to the model) -> next AI message
Responder = Callable[[list[BaseMessage], list[str]], AIMessage]


def tool_call(name: str, **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(uuid.uuid4())}])


def scripted(*replies: AIMessage) -> Responder:
    """Responder that returns the given messages in order, whatever the conversation says."""
    remaining = iter(replies)
    return lambda messages, tools: next(remaining)


def keyword_responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
    """Deterministic stand-in for a support agent: pick a tool from keywords, then summarise it."""
    last = messages[-1]
    if isinstance(last, ToolMessage):
        if last.name == "escalate_to_human":
            return AIMessage("I have passed your ticket to a human agent who will follow up soon.")
        return AIMessage(f"Here is what our documentation says:\n\n{last.text[:600]}")
    question = next(m.text for m in reversed(messages) if isinstance(m, HumanMessage))
    wants_human = any(word in question.lower() for word in ("human", "manager", "real person"))
    if wants_human and "escalate_to_human" in tools:
        return tool_call("escalate_to_human", reason=question)
    if "search_kb" in tools:
        return tool_call("search_kb", query=question)
    return AIMessage("Thanks for getting in touch. I will look into this.")


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


class FakeChatModel(BaseChatModel):
    """Chat model that needs no network. `responder` decides every reply."""

    responder: Responder = keyword_responder

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(
        self, tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool], **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def with_structured_output(  # type: ignore[override]
        self, schema: type[BaseModel], **kwargs: Any
    ) -> Runnable[LanguageModelInput, BaseModel]:
        """Same mechanism as real tool-calling models: the schema is a tool the reply must call."""
        return self.bind_tools([schema], tool_choice=schema.__name__) | PydanticToolsParser(
            tools=[schema], first_tool_only=True
        )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        tool_names = [t["function"]["name"] for t in kwargs.get("tools", [])]
        reply = self.responder(messages, tool_names)
        input_tokens = sum(_tokens(m.text) for m in messages)
        output_tokens = _tokens(reply.text + str(reply.tool_calls))
        reply.usage_metadata = reply.usage_metadata or UsageMetadata(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
        )
        reply.response_metadata["model_name"] = FAKE_MODEL_NAME
        return ChatResult(generations=[ChatGeneration(message=reply)])
