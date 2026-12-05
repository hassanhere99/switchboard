from typing import Any, Literal

from langchain_core.messages import SystemMessage
from pydantic import BaseModel

from switchboard.agents import prompts
from switchboard.agents.llm import get_chat_model
from switchboard.agents.state import GraphState
from switchboard.config import get_settings
from switchboard.events import emit_event


class Route(BaseModel):
    route: Literal["billing", "account", "knowledge", "respond"]
    reason: str


async def supervisor(state: GraphState) -> dict[str, Any]:
    """Choose the next specialist, or respond. Control returns here after every specialist."""
    if state["hops"] >= get_settings().max_hops:
        decision = Route(route="respond", reason="Hop limit reached.")
    else:
        model = get_chat_model("supervisor").with_structured_output(Route)
        result = await model.ainvoke([SystemMessage(prompts.SUPERVISOR), *state["messages"]])
        decision = Route.model_validate(result)
    await emit_event(
        state["run_id"], "agent.routed", {"route": decision.route, "reason": decision.reason}
    )
    return {"route": decision.route, "hops": state["hops"] + 1}
