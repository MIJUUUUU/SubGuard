"""Run one event through the agent until its required steps are done.

The model often stopped before finishing: it said it would show an approval card without calling
the tool, or never recorded its decision. After each stop the runner checks the required steps and,
if one is missing, reminds the model (at most MAX_REMINDERS times). If the decision is still not
recorded, the runner records it from the model's final DECISION line, so the cooldown check never
depends on the model remembering to log.
"""
import json
import re
from collections.abc import Callable

from langgraph.types import Command

from .. import memory
from ..tools import append_decision, check_triggers, data_dir
from .builder import build_agent

MAX_REMINDERS = 2
APPROVAL_TOOLS = ("send_email", "submit_cancellation")
DECISIONS = ("SILENT", "ASK", "HOLD", "GUARD", "RECOVER", "ACT")
OUTPUT_CONTRACT = ("\n\n판단을 마친 뒤 응답의 마지막 줄을 정확히 이 형식으로 쓰세요: "
                   "`DECISION: <SILENT|ASK|HOLD|GUARD|RECOVER|ACT> <사유코드>`")
DECISION_LINE = re.compile(r"DECISION[*`]*:[\s*`]*(" + "|".join(DECISIONS) + r")\b([^\n]*)")
REASON_TOKEN = re.compile(r"[A-Z][A-Z0-9_]+")
TRIGGER_ID = re.compile(r"^T\d+_?")  # models often prefix the trigger id: T7_BACKUP_GAP, "T2 TRIAL_ENDING"


def parse_decision(text: str) -> tuple[str | None, str | None]:
    matches = DECISION_LINE.findall(text or "")
    if not matches:
        return None, None
    decision, rest = matches[-1]
    reasons = [TRIGGER_ID.sub("", token) for token in REASON_TOKEN.findall(rest)]
    return decision, next((r for r in reasons if r), None)


def message_text(content) -> str:
    """Plain text of a message; providers may return a list of content blocks."""
    if isinstance(content, list):
        return "\n".join(block.get("text", "") if isinstance(block, dict) else str(block) for block in content)
    return str(content)


def agent_input(event: dict, assessment: dict) -> str:
    """The user turn: the event plus its precomputed check_triggers result.

    The model skipped the trigger step too often when asked to call it, so it is computed first.
    The model still verifies evidence, chooses the decision and calls the tools.
    """
    return (json.dumps(event, ensure_ascii=False)
            + "\n\n[check_triggers 결과: 이 이벤트에 대해 미리 계산됨]\n" + json.dumps(assessment, ensure_ascii=False)
            + OUTPUT_CONTRACT)


def needs_approval(assessment: dict) -> str | None:
    """The approval tool the top trigger calls for, if any."""
    top = assessment["triggers"][0] if assessment["triggers"] else None
    if top is None:
        return None
    if top["id"] in ("T2", "T5"):
        return "submit_cancellation"
    if top["id"] == "T4" and top["facts"].get("refund_eligible"):
        return "send_email"
    return None


def _section5_rows() -> int:
    return len(memory.table_rows((data_dir() / "AGENTS.md").read_text(encoding="utf-8"), 5))


def missing_steps(assessment: dict, calls: list[dict], outcome: str | None, rows_before: int) -> list[str]:
    names = [c["name"] for c in calls]
    missing = []
    tool = needs_approval(assessment)
    if tool and not any(name in APPROVAL_TOOLS for name in names):
        top = assessment["triggers"][0]
        missing.append(f"{top['id']} {top['name']}는 승인 카드가 필요한데 `{tool}`를 아직 호출하지 않았습니다. "
                       f"초안을 쓴 뒤 `{tool}`를 호출하세요. 말로만 '띄우겠다'고 하지 마세요.")
    if outcome == "rejected" and _section5_rows() <= rows_before:
        missing.append("승인 카드가 거절됐는데 AGENTS.md §5에 거절 이력을 아직 넣지 않았습니다. `edit_file`로 §5 표 끝에 한 줄 추가하세요.")
    if "record_decision" not in names:
        missing.append("`record_decision`으로 이번 판단을 아직 기록하지 않았습니다. 기록한 뒤 끝내세요.")
    return missing


def run_event(event: dict, answer: Callable[[dict], dict | None], model=None, thread_id: str = "event",
              recursion_limit: int = 80) -> dict:
    """Run one event. answer(card) returns the user's HITL decision, or None to leave the card pending."""
    assessment = json.loads(check_triggers.invoke({"event": event}))
    agent = build_agent(model=model)
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit}
    rows_before = _section5_rows()
    cards, outcome, reminders = [], None, []
    result = agent.invoke({"messages": [{"role": "user", "content": agent_input(event, assessment)}]}, config=config)
    while True:
        while result.get("__interrupt__"):
            card = result["__interrupt__"][0].value
            cards.append(card)
            decision = answer(card)
            if decision is None:
                outcome = "pending"
                break
            outcome = {"approve": "approved", "reject": "rejected", "edit": "edited"}.get(decision["type"], decision["type"])
            result = agent.invoke(Command(resume={"decisions": [decision]}), config=config)
        if outcome == "pending":
            break
        calls = [c for m in result["messages"] for c in (getattr(m, "tool_calls", None) or [])]
        missing = missing_steps(assessment, calls, outcome, rows_before)
        if not missing or len(reminders) >= MAX_REMINDERS:
            break
        reminder = "[완료 확인] 아직 끝나지 않은 단계가 있습니다.\n- " + "\n- ".join(missing) + OUTPUT_CONTRACT
        reminders.append(reminder)
        result = agent.invoke({"messages": [{"role": "user", "content": reminder}]}, config=config)
    calls = [c for m in result["messages"] for c in (getattr(m, "tool_calls", None) or [])]
    final = "" if outcome == "pending" else message_text(result["messages"][-1].content)
    stated, reason = parse_decision(final)
    fallback = None
    if outcome != "pending" and not any(c["name"] == "record_decision" for c in calls) and stated:
        # The log feeds the cooldown check, so it must exist even when the model forgot it.
        fallback = append_decision({"source": "runner", "event_id": event.get("event_id"), "service_id": event.get("service_id"),
                                    "decision": "ACT" if cards else stated, "reason": reason,
                                    **({"outcome": outcome} if outcome else {})})
    return {"assessment": assessment, "result": result, "calls": calls, "cards": cards, "outcome": outcome,
            "final": final, "stated_decision": stated, "reason": reason, "reminders": reminders,
            "fallback_record": fallback, "section5_rows_before": rows_before}
