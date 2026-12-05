import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from sqlalchemy import select

from switchboard.agents.llm import get_chat_model
from switchboard.agents.prompts import customer_section
from switchboard.agents.state import GraphState
from switchboard.db import get_sessionmaker
from switchboard.events import emit_event
from switchboard.models import RunEvent

MAX_TOOL_ITERATIONS = 6


def _tool_iterations(state: GraphState) -> int:
    """Tool results since the customer's latest message."""
    count = 0
    for message in reversed(state["messages"]):
        if isinstance(message, HumanMessage):
            break
        count += isinstance(message, ToolMessage)
    return count


async def _announced(run_id: uuid.UUID, tool_call_id: str) -> bool:
    """A tool node that paused for approval runs again after the resume; announce each call once."""
    async with get_sessionmaker()() as session:
        return (
            await session.scalar(
                select(RunEvent.id)
                .where(
                    RunEvent.run_id == run_id,
                    RunEvent.type == "tool.called",
                    RunEvent.payload["tool_call_id"].astext == tool_call_id,
                )
                .limit(1)
            )
        ) is not None


async def _emit_tool_events(
    request: ToolCallRequest,
    execute: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
) -> ToolMessage | Command[Any]:
    call = request.tool_call
    run_id = request.state["run_id"]
    if not await _announced(run_id, str(call["id"])):
        await emit_event(
            run_id,
            "tool.called",
            {"tool": call["name"], "args": call["args"], "tool_call_id": call["id"]},
        )
    result = await execute(request)
    if isinstance(result, ToolMessage):
        await emit_event(
            run_id,
            "tool.result",
            {
                "tool": call["name"],
                "tool_call_id": call["id"],
                "ok": result.status != "error",
                "summary": result.text[:200],
            },
        )
    return result


def make_specialist(name: str, system_prompt: str, tools: Sequence[BaseTool]) -> Any:
    """ReAct loop (model <-> tools) as a compiled subgraph sharing the parent graph's state."""
    tool_node = ToolNode(tools, awrap_tool_call=_emit_tool_events)

    async def call_model(state: GraphState) -> dict[str, Any]:
        model = get_chat_model("specialist").bind_tools(tools)
        system = SystemMessage(
            f"{system_prompt}\n\n{customer_section(state['profile'], state['memories'])}"
        )
        return {"messages": [await model.ainvoke([system, *state["messages"]])]}

    def after_model(state: GraphState) -> str:
        last = state["messages"][-1]
        wants_tools = isinstance(last, AIMessage) and bool(last.tool_calls)
        return "tools" if wants_tools and _tool_iterations(state) < MAX_TOOL_ITERATIONS else END

    graph = StateGraph(GraphState)
    graph.add_node("model", call_model)
    graph.add_node("tools", tool_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", after_model, ["tools", END])
    graph.add_edge("tools", "model")
    return graph.compile(name=name)
