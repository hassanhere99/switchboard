from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import tool
from pydantic import BaseModel

from switchboard.agents.fake import FakeChatModel, keyword_responder, scripted, tool_call


class Route(BaseModel):
    route: str
    reason: str


@tool
def search_kb(query: str) -> str:
    """Search."""
    return query


async def test_keyword_responder_picks_tool_then_summarises() -> None:
    model = FakeChatModel().bind_tools([search_kb])
    first = await model.ainvoke([HumanMessage("how do I reset my password?")])
    assert first.tool_calls[0]["name"] == "search_kb"
    assert first.tool_calls[0]["args"] == {"query": "how do I reset my password?"}


async def test_without_tools_the_model_just_answers() -> None:
    reply = await FakeChatModel().ainvoke([HumanMessage("hello")])
    assert isinstance(reply, AIMessage) and reply.text and not reply.tool_calls


async def test_usage_metadata_and_model_name_are_reported() -> None:
    reply = await FakeChatModel().ainvoke([HumanMessage("hello there")])
    assert reply.usage_metadata is not None
    assert reply.usage_metadata["input_tokens"] > 0
    assert reply.usage_metadata["total_tokens"] == (
        reply.usage_metadata["input_tokens"] + reply.usage_metadata["output_tokens"]
    )
    assert reply.response_metadata["model_name"] == "fake-chat"


async def test_structured_output_parses_a_scripted_tool_call() -> None:
    responder = scripted(tool_call("Route", route="billing", reason="refund request"))
    model = FakeChatModel(responder=responder).with_structured_output(Route)
    assert await model.ainvoke([HumanMessage("refund please")]) == Route(
        route="billing", reason="refund request"
    )


async def test_scripted_responder_sees_the_bound_tool_names() -> None:
    seen: list[list[str]] = []

    def responder(messages: list[BaseMessage], tools: list[str]) -> AIMessage:
        seen.append(tools)
        return keyword_responder(messages, tools)

    await FakeChatModel(responder=responder).bind_tools([search_kb]).ainvoke([HumanMessage("hi")])
    assert seen == [["search_kb"]]
