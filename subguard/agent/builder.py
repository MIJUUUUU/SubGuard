"""Deep Agents assembly for interactive, model-backed operation."""
import json
import os
from pathlib import Path

from deepagents import create_deep_agent
from langgraph.checkpoint.memory import MemorySaver

from .prompts import SYSTEM_PROMPT, CHARGE_IDENTIFIER_PROMPT, USAGE_AUDITOR_PROMPT, POLICY_ANALYST_PROMPT
from ..tools import (check_triggers, search_receipts, get_usage_stats, check_data_flow, fetch_policy_terms,
                    notify_user, send_email, submit_cancellation, data_dir)
from ..config import load_env
from .backend import GuardedBackend

SUBAGENTS = [
    {"name": "charge-identifier", "description": "Identify a card charge from receipts, read only.", "system_prompt": CHARGE_IDENTIFIER_PROMPT, "tools": [search_receipts]},
    {"name": "usage-auditor", "description": "Audit subscription usage, read only.", "system_prompt": USAGE_AUDITOR_PROMPT, "tools": [get_usage_stats]},
    {"name": "policy-analyst", "description": "Extract cancellation, refund or recovery policy terms, read only.", "system_prompt": POLICY_ANALYST_PROMPT, "tools": [fetch_policy_terms]},
]

INTERRUPT_ON = {
    "send_email": {"allowed_decisions": ["approve", "edit", "reject"]},
    "submit_cancellation": {"allowed_decisions": ["approve", "edit", "reject"]},
}


def agent_input(event: dict) -> str:
    """The user turn for one event: the event plus its precomputed check_triggers result.

    The model skipped the trigger step too often when asked to call it, so it is computed before the
    model starts. The model still verifies evidence, chooses the decision and calls the tools.
    """
    assessment = check_triggers.invoke({"event": event})
    return (json.dumps(event, ensure_ascii=False)
            + "\n\n[check_triggers 결과: 이 이벤트에 대해 미리 계산됨]\n" + assessment)


def build_agent(model=None, checkpointer=None):
    """Build the actual Deep Agent. A provider key is needed only for model-backed runs."""
    load_env()
    return create_deep_agent(
        model=model or os.environ.get("SUBGUARD_MODEL", "openai:gpt-4.1-mini"),
        system_prompt=SYSTEM_PROMPT,
        tools=[check_triggers, search_receipts, get_usage_stats, check_data_flow, fetch_policy_terms,
               notify_user, send_email, submit_cancellation],
        subagents=SUBAGENTS,
        memory=["/AGENTS.md"],
        backend=GuardedBackend(root_dir=str(data_dir()), virtual_mode=True),
        interrupt_on=INTERRUPT_ON,
        checkpointer=checkpointer or MemorySaver(),
        name="SubGuard",
    )
