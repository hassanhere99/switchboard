import re
import uuid
from collections.abc import Callable, Sequence
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages.ai import UsageMetadata
from langchain_core.output_parsers.openai_tools import PydanticToolsParser
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel

from switchboard.agents.prompts import TRANSIENT

FAKE_MODEL_NAME = "fake-chat"

# (conversation so far, names of the tools bound to the model) -> next AI message
Responder = Callable[[list[BaseMessage], list[str]], AIMessage]


def tool_call(name: str, **args: Any) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": str(uuid.uuid4())}])


def scripted(*replies: AIMessage) -> Responder:
    """Responder that returns the given messages in order, whatever the conversation says."""
    remaining = iter(replies)
    return lambda messages, tools: next(remaining)


BILLING_WORDS = ("refund", "charge", "invoice", "order", "payment", "billed", "billing")
ACCOUNT_WORDS = ("email", "my account")
UUID_PATTERN = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
EMAIL_PATTERN = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
DOLLARS_PATTERN = re.compile(r"\$(\d+(?:\.\d{1,2})?)")
ORDER_LINE_PATTERN = re.compile(r"(\d+\.\d\d) \w+, status \w+, refunded (\d+\.\d\d)")
DELETE_PHRASES = ("delete my account", "close my account")


def _is_instruction(message: BaseMessage) -> bool:
    return isinstance(message, HumanMessage) and bool(message.additional_kwargs.get(TRANSIENT))


def _question(messages: list[BaseMessage]) -> str:
    return next(
        m.text for m in reversed(messages) if isinstance(m, HumanMessage) and not _is_instruction(m)
    )


def _answers_since_question(messages: list[BaseMessage]) -> list[AIMessage]:
    answers: list[AIMessage] = []
    for message in reversed(messages):
        if isinstance(message, HumanMessage) and not _is_instruction(message):
            break
        if isinstance(message, AIMessage) and message.text:
            answers.append(message)
    return answers[::-1]


def _route(messages: list[BaseMessage]) -> AIMessage:
    """Supervisor rule: one specialist per question, then respond."""
    if _answers_since_question(messages):
        return tool_call("Route", route="respond", reason="A specialist has answered.")
    question = _question(messages).lower()
    if any(word in question for word in ("human", "manager", "real person", "policy")):
        route, reason = "knowledge", "Policy question or request for a person."
    elif any(word in question for word in BILLING_WORDS):
        route, reason = "billing", "Question about orders or payments."
    elif any(word in question for word in ACCOUNT_WORDS):
        route, reason = "account", "Request to change account details."
    else:
        route, reason = "knowledge", "General question."
    return tool_call("Route", route=route, reason=reason)


MEMORY_PHRASES = re.compile(r"\b(?:i prefer|i always|my team)\b", re.IGNORECASE)
SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
NOTES_HEADING = "Notes from earlier tickets"
MEMORY_NOTE = re.compile(r"^- (.+)$", re.MULTILINE)
RECALL_WORDS = ("before", "earlier", "last time", "remember", "previous")


def _memories(messages: list[BaseMessage]) -> AIMessage:
    """Memory rule: the customer's sentences that state a preference or mention their team."""
    transcript = messages[-1].text
    facts = [
        sentence
        for line in transcript.splitlines()
        if line.startswith("Customer: ")
        for sentence in SENTENCE_SPLIT.split(line.removeprefix("Customer: "))
        if MEMORY_PHRASES.search(sentence)
    ]
    return tool_call("Memories", facts=facts[:3])


def _noted_memories(messages: list[BaseMessage]) -> list[str]:
    """The notes from earlier tickets that the reply prompt carries, as a model would read them."""
    system = messages[0]
    if not isinstance(system, SystemMessage) or NOTES_HEADING not in system.text:
        return []
    return MEMORY_NOTE.findall(system.text.split(NOTES_HEADING, 1)[1])


def _respond(messages: list[BaseMessage]) -> AIMessage:
    """Customer reply: the specialist's answer, or a holding message when there is none.

    A customer who refers back to earlier tickets also gets what the notes from them say.
    """
    answers = _answers_since_question(messages)
    reply = answers[-1].text if answers else "Thanks for getting in touch. I will look into this."
    recalls = any(word in _question(messages).lower() for word in RECALL_WORDS)
    if recalls and (notes := _noted_memories(messages)):
        reply += "\n\nFrom your earlier tickets: " + " ".join(notes)
    return AIMessage(reply)


def _after_tool(result: ToolMessage) -> AIMessage:
    if result.name == "escalate_to_human":
        return AIMessage("I have passed your ticket to a human agent who will follow up soon.")
    if result.name == "search_kb":
        return AIMessage(f"Here is what our documentation says:\n\n{result.text[:600]}")
    if result.name == "list_orders":
        return AIMessage(f"Here is what I found:\n\n{result.text}")
    return AIMessage(result.text)


def _refund_call(question: str, orders: str) -> AIMessage | None:
    """Refund the order named in the question: the `$` amount asked for, else what is left."""
    order_id = UUID_PATTERN.search(question)
    line = ORDER_LINE_PATTERN.search(orders)
    if order_id is None or line is None:
        return None
    dollars = DOLLARS_PATTERN.search(question)
    cents = (
        round(float(dollars.group(1)) * 100)
        if dollars
        else round((float(line.group(1)) - float(line.group(2))) * 100)
    )
    return tool_call("issue_refund", order_id=order_id.group(), amount_cents=cents, reason=question)


def keyword_responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
    """Deterministic stand-in for the supervisor, the specialists and the final reply.

    Which one it plays follows from the tools bound to the model: the `Route` schema for the
    supervisor, none for the final reply, otherwise a specialist picking a tool from keywords.
    """
    if "Route" in tools:
        return _route(messages)
    if "Memories" in tools:
        return _memories(messages)
    if not tools:
        return _respond(messages)
    last = messages[-1]
    question = _question(messages)
    if isinstance(last, ToolMessage):
        if last.name == "list_orders" and "issue_refund" in tools and "refund" in question.lower():
            refund = _refund_call(question, last.text)
            if refund is not None:
                return refund
        return _after_tool(last)
    if any(word in question.lower() for word in ("human", "manager", "real person")):
        return tool_call("escalate_to_human", reason=question)
    if "list_orders" in tools:
        order_id = UUID_PATTERN.search(question)
        return tool_call("list_orders", **({"order_id": order_id.group()} if order_id else {}))
    if "delete_account" in tools and any(p in question.lower() for p in DELETE_PHRASES):
        return tool_call("delete_account", reason=question)
    if "update_email" in tools:
        email = EMAIL_PATTERN.search(question)
        if email:
            return tool_call("update_email", new_email=email.group())
        return AIMessage("Which email address would you like on your account?")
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
