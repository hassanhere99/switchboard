import uuid
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class GraphState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]
    ticket_id: uuid.UUID
    customer_id: uuid.UUID
    run_id: uuid.UUID
    profile: str
    memories: list[str]
    route: str | None
    hops: int
