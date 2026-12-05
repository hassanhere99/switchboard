from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import select

from switchboard.agents import prompts
from switchboard.agents.llm import get_chat_model
from switchboard.agents.prompts import ends_with_human
from switchboard.agents.specialists import make_specialist
from switchboard.agents.state import GraphState
from switchboard.agents.supervisor import supervisor
from switchboard.db import get_sessionmaker
from switchboard.events import emit_event
from switchboard.memory.extract import extract_memories
from switchboard.memory.retrieve import relevant_memories
from switchboard.models import Customer, Message
from switchboard.tools.account import (
    delete_account,
    escalate_to_human,
    get_customer_profile,
    update_email,
)
from switchboard.tools.billing import issue_refund, list_orders
from switchboard.tools.kb import search_kb

Graph = CompiledStateGraph[GraphState, None, GraphState, GraphState]

NO_ANSWER = "I could not complete this request. A human agent will follow up."


async def load_context(state: GraphState) -> dict[str, Any]:
    async with get_sessionmaker()() as session:
        customer = await session.get_one(Customer, state["customer_id"])
    question = next(
        (m.text for m in reversed(state["messages"]) if isinstance(m, HumanMessage)), ""
    )
    return {
        "profile": f"{customer.name}, {customer.plan} plan",
        "memories": await relevant_memories(customer.id, question),
    }


async def respond(state: GraphState) -> dict[str, Any]:
    """Write the customer-facing reply from the conversation and store it.

    Repeating the node on a retried run does not store a second message.
    """
    system = SystemMessage(
        f"{prompts.RESPOND}\n\n{prompts.customer_section(state['profile'], state['memories'])}"
    )
    messages = ends_with_human([system, *state["messages"]], prompts.RESPOND_NOW)
    reply = await get_chat_model("specialist").ainvoke(messages)
    async with get_sessionmaker()() as session:
        existing = await session.scalar(
            select(Message.id).where(Message.run_id == state["run_id"], Message.role == "agent")
        )
        if existing is not None:
            return {"messages": [reply]}
        message = Message(
            ticket_id=state["ticket_id"],
            role="agent",
            content=reply.text or NO_ANSWER,
            run_id=state["run_id"],
        )
        session.add(message)
        await session.commit()
    await emit_event(
        state["run_id"], "message.created", {"message_id": str(message.id), "role": "agent"}
    )
    return {"messages": [reply]}


def next_node(state: GraphState) -> str:
    return state["route"] or "respond"


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    specialists = {
        "billing": make_specialist(
            "billing",
            prompts.BILLING,
            [list_orders, issue_refund, get_customer_profile, escalate_to_human],
        ),
        "account": make_specialist(
            "account",
            prompts.ACCOUNT,
            [update_email, delete_account, get_customer_profile, escalate_to_human],
        ),
        "knowledge": make_specialist(
            "knowledge", prompts.KNOWLEDGE, [search_kb, get_customer_profile, escalate_to_human]
        ),
    }
    graph = StateGraph(GraphState)
    graph.add_node("load_context", load_context)
    graph.add_node("supervisor", supervisor)
    graph.add_node("respond", respond)
    graph.add_node("extract_memories", extract_memories)
    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "supervisor")
    graph.add_conditional_edges("supervisor", next_node, [*specialists, "respond"])
    for name, specialist in specialists.items():
        graph.add_node(name, specialist)
        graph.add_edge(name, "supervisor")
    graph.add_edge("respond", "extract_memories")
    graph.add_edge("extract_memories", END)
    return graph.compile(checkpointer=checkpointer)
