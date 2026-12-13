"""Offline scripted model used only to exercise real Deep Agents HITL middleware."""
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.types import Command

from .agent import build_agent
from .tools import data_dir


class ApprovalModel(BaseChatModel):
    action_name: str
    action_args: dict[str, Any]

    @property
    def _llm_type(self) -> str:
        return "subguard-scripted-approval"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        if any(getattr(message, "type", "") == "tool" for message in messages):
            answer = AIMessage(content="승인 결정을 기록했습니다.")
        else:
            answer = AIMessage(content="", tool_calls=[{"name": self.action_name, "args": self.action_args, "id": "subguard-action-1"}])
        return ChatResult(generations=[ChatGeneration(message=answer)])


def run_approval(action_name: str, action_args: dict, decision: str, reason: str = "", edited_action: dict | None = None) -> dict:
    """Pause on a real interrupt, then resume via Command. Return before/after evidence."""
    model = ApprovalModel(action_name=action_name, action_args=action_args)
    agent = build_agent(model=model)
    config = {"configurable": {"thread_id": f"offline-{action_name}-{action_args.get('service_id', action_args.get('subject', 'email'))}"}}
    outbox = data_dir() / "outbox"
    before = sorted(p.name for p in outbox.glob("*.json")) if outbox.exists() else []
    first = agent.invoke({"messages": [{"role": "user", "content": "승인 대상 도구를 요청하세요."}]}, config=config)
    interrupts = first.get("__interrupt__", [])
    if not interrupts:
        raise RuntimeError("Deep Agents did not interrupt execution")
    paused = sorted(p.name for p in outbox.glob("*.json")) if outbox.exists() else []
    if paused != before:
        raise RuntimeError("An external action ran before approval")
    card = interrupts[0].value
    entry = {"type": decision}
    if decision == "reject":
        entry["message"] = reason
    if decision == "edit":
        entry["edited_action"] = edited_action
    resumed = agent.invoke(Command(resume={"decisions": [entry]}), config=config)
    if resumed.get("__interrupt__"):
        raise RuntimeError("Unexpected second approval interrupt")
    return {"interrupt": card, "outbox_before": before, "outbox_at_interrupt": paused,
            "resume": entry, "final_message": str(resumed["messages"][-1].content)}
