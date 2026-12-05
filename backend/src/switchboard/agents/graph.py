from typing import Any

from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import select

from switchboard.agents import prompts
from switchboard.agents.specialists import make_specialist
from switchboard.agents.state import GraphState
from switchboard.db import get_sessionmaker
from switchboard.events import emit_event
from switchboard.models import Customer, Message
from switchboard.tools.account import escalate_to_human, get_customer_profile
from switchboard.tools.kb import search_kb

Graph = CompiledStateGraph[GraphState, None, GraphState, GraphState]

NO_ANSWER = "I could not complete this request. A human agent will follow up."


async def load_context(state: GraphState) -> dict[str, Any]:
    async with get_sessionmaker()() as session:
        customer = await session.get_one(Customer, state["customer_id"])
    return {"profile": f"{customer.name}, {customer.plan} plan"}


async def respond(state: GraphState) -> dict[str, Any]:
    """Store the final message as the agent's reply. Repeating it on a retried run is a no-op."""
    reply = next(
        (m.text for m in reversed(state["messages"]) if isinstance(m, AIMessage) and m.text),
        NO_ANSWER,
    )
    async with get_sessionmaker()() as session:
        existing = await session.scalar(
            select(Message.id).where(Message.run_id == state["run_id"], Message.role == "agent")
        )
        if existing is not None:
            return {}
        message = Message(
            ticket_id=state["ticket_id"], role="agent", content=reply, run_id=state["run_id"]
        )
        session.add(message)
        await session.commit()
    await emit_event(
        state["run_id"], "message.created", {"message_id": str(message.id), "role": "agent"}
    )
    return {}


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    knowledge = make_specialist(
        "knowledge", prompts.KNOWLEDGE, [search_kb, get_customer_profile, escalate_to_human]
    )
    graph = StateGraph(GraphState)
    graph.add_node("load_context", load_context)
    graph.add_node("knowledge", knowledge)
    graph.add_node("respond", respond)
    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "knowledge")
    graph.add_edge("knowledge", "respond")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer)
