"""Repeatable scenario CLI with JSON traces and real approval interruptions.

The offline replay is a rule engine, not a script: it decides from the event, the ledger and the
values in data/AGENTS.md (§3 parameters, §4 kept/essential services, §5 rejections). Changing one
line of AGENTS.md changes the decision. Only the user's answers to approval cards are scripted.
"""
import argparse
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import memory
from .approval import run_approval
from .config import load_env
from .fixtures import ROOT, seed
from .tools import (search_receipts, get_usage_stats, check_data_flow,
                    fetch_policy_terms, notify_user)

SCENARIOS = ["s1-netflix", "s2-apple", "s2-confirm", "s2b-guard", "s2c-recover", "s3-trial", "s4-reject", "s4b-next", "s5-duplicate"]
DUPLICATE_WINDOW_DAYS = 7  # system prompt T4: same merchant and amount twice within 7 days
CANCEL_WORDS = ("차단", "해지", "끊어", "취소")
WEEKDAYS = "월화수목금토일"

# The user's answers to approval cards in the offline replay. A scenario without an entry leaves
# its card pending, which is what a real run looks like until the user answers.
SCRIPTED_DECISIONS = {
    "s3-trial": {"type": "approve"},
    "s4-reject": {"type": "reject", "message": "배송 때문에 계속 쓸 거야"},
    "s5-duplicate": {"type": "approve"},
}


@dataclass
class Context:
    name: str
    root: Path
    event: dict
    today: date
    memory_text: str
    prefs: dict
    subs: list[dict]
    trace: dict
    save_ledger: bool = True
    silence: list[tuple[str, str]] = field(default_factory=list)

    @property
    def by_id(self) -> dict:
        return {s["id"]: s for s in self.subs}


# ---------- formatting and small helpers ----------

def kdate(value) -> str:
    day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return f"{day.month}/{day.day}({WEEKDAYS[day.weekday()]})"


def won(amount: int) -> str:
    return f"{amount:,}원"


def add_month(day: date) -> date:
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    for candidate in range(day.day, 27, -1):
        try:
            return date(year, month, candidate)
        except ValueError:
            continue
    return date(year, month, min(day.day, 28))


def preferences(root: Path) -> dict:
    return memory.preferences((root / "AGENTS.md").read_text(encoding="utf-8"))


def load_subs(root: Path) -> list[dict]:
    return json.loads((root / "subscriptions.json").read_text(encoding="utf-8"))


def save_subs(root: Path, subs: list[dict]) -> None:
    (root / "subscriptions.json").write_text(json.dumps(subs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def monthly_total(subs: list[dict]) -> int:
    """G1: monthly spend of subscriptions that will be charged (active, trial or awaiting confirmation)."""
    return sum(s["amount_krw"] for s in subs if s["status"] in ("active", "trial", "pending_confirmation"))


def call(trace: dict, tool, **kwargs) -> dict:
    result = json.loads(tool.invoke(kwargs))
    trace["tool_calls"].append({"name": tool.name, "args": kwargs, "result": result})
    return result


def notify(ctx: Context, message: str) -> None:
    call(ctx.trace, notify_user, message=message)


def conclude(ctx: Context, service_id: str | None, decision: str, reason: str, evidence: list[str], action: str | None = None, **extra) -> None:
    assert decision in ("SILENT", "ASK", "HOLD", "GUARD", "RECOVER", "ACT"), decision
    ctx.trace.update(service_id=service_id, decision=decision, reason=reason, evidence=evidence, action=action, **extra)


def is_essential(ctx: Context, sub: dict) -> bool:
    """§4 '필수' decides protection. The ledger flag stays as a second, tool-level guard."""
    return memory.protected_services(ctx.memory_text).get(sub["name"], {}).get("essential", False)


def is_kept(ctx: Context, sub: dict) -> bool:
    return sub["name"] in memory.protected_services(ctx.memory_text) or bool(sub.get("keep"))


def is_declined(ctx: Context, sub: dict) -> bool:
    return sub["name"] in memory.declined_services(ctx.memory_text)


def recently_handled(ctx: Context, service_id: str, reason: str) -> str | None:
    """Grep /decisions/ for the same service and issue within renotify_cooldown_days."""
    folder = ctx.root / "decisions"
    cooldown = ctx.prefs["renotify_cooldown_days"]
    for path in sorted(folder.glob("*.md")) if folder.exists() else []:
        try:
            age = (ctx.today - date.fromisoformat(path.stem)).days
        except ValueError:
            continue
        if not 0 <= age < cooldown:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line) if line.startswith("{") else {}
            if entry.get("service_id") == service_id and entry.get("reason") == reason and entry.get("decision") != "SILENT":
                return str(path.relative_to(ctx.root))
    return None


def remember(ctx: Context, section: int, row: str) -> None:
    path = ctx.root / "AGENTS.md"
    ctx.memory_text = memory.append_row(ctx.memory_text, section, row)
    path.write_text(ctx.memory_text, encoding="utf-8")
    ctx.trace.setdefault("memory_update", [])
    if f"AGENTS.md §{section}" not in ctx.trace["memory_update"]:
        ctx.trace["memory_update"].append(f"AGENTS.md §{section}")


def write_draft(ctx: Context, sub: dict, topic: str, text: str) -> str:
    path = ctx.root / "drafts" / f"{ctx.today.isoformat()}-{sub['id']}-{topic}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path.relative_to(ctx.root))


def request_approval(ctx: Context, tool_name: str, args: dict) -> dict:
    """Show a real approval card; resume with the scripted answer, or leave it pending."""
    approval = run_approval(tool_name, args, SCRIPTED_DECISIONS.get(ctx.name))
    ctx.trace["tool_calls"].append({"name": tool_name, "args": args, "interrupt": approval["interrupt"], "resume": approval["resume"]})
    ctx.trace.update(approval=approval, outcome=approval["outcome"],
                     outbox_before=approval["outbox_before"], outbox_after=approval["outbox_after"])
    return approval


# ---------- charge events ----------

def on_charge(ctx: Context) -> None:
    event = ctx.event
    amount, merchant = event["amount_krw"], event["merchant_raw"]
    posted = date.fromisoformat(event["posted_at"])
    matches = [s for s in ctx.subs if merchant in s["merchant_patterns"] and s["status"] != "canceled"]
    known = next((s for s in matches if s["amount_krw"] == amount), None)
    if known:
        if duplicate_charge(ctx, known, merchant, amount, posted):
            return
        usage = call(ctx.trace, get_usage_stats, service_id=known["id"], days=ctx.prefs["silence_usage_lookback_days"])
        known.update(last_seen_charge=event["posted_at"], next_charge_at=add_month(posted).isoformat(),
                     usage_14d=usage["count"], last_used_at=usage["last_used_at"])
        used = usage["count"] >= ctx.prefs["silence_min_usage_count"]
        conclude(ctx, known["id"], "SILENT", "SILENT_KNOWN_ACTIVE" if used else "SILENT_KNOWN_CHARGE",
                 [usage["source"], "subscriptions.json"], "ledger updated")
        return
    identify(ctx, matches, merchant, amount, posted)


def duplicate_charge(ctx: Context, sub: dict, merchant: str, amount: int, posted: date) -> bool:
    """T4. Returns True when the charge was handled as a duplicate."""
    rows = [json.loads(x) for x in (ctx.root / "usage_logs" / "2026-12.jsonl").read_text().splitlines() if x.strip()]
    earlier = [r["at"][:10] for r in rows if r["action"] == "charge" and r.get("merchant") == merchant and r.get("amount_krw") == amount
               and 0 <= (posted - date.fromisoformat(r["at"][:10])).days <= DUPLICATE_WINDOW_DAYS]
    last_seen = sub.get("last_seen_charge")
    if last_seen and 0 < (posted - date.fromisoformat(last_seen)).days <= DUPLICATE_WINDOW_DAYS:
        earlier.append(last_seen)
    if not earlier:
        return False
    first = min(earlier)
    evidence = ["usage_logs/2026-12.jsonl", "subscriptions.json"]
    ctx.trace["duplicate_of"] = first
    if seen := recently_handled(ctx, sub["id"], "DUPLICATE_CHARGE"):
        conclude(ctx, sub["id"], "SILENT", "SILENT_COOLDOWN", evidence + [seen])
        return True
    minimum = ctx.prefs["refund_inquiry_min_krw"]
    if amount < minimum:
        notify(ctx, f"{sub['name']} {won(amount)}이 {kdate(first)}에 이어 {kdate(posted)}에 다시 결제됐습니다.\n"
                    f"환불 문의 기준({won(minimum)}) 미만이라 문의는 보류합니다. 근거: usage_logs/2026-12.jsonl")
        conclude(ctx, sub["id"], "HOLD", "REFUND_BELOW_MIN", evidence, "duplicate noted; refund inquiry held (amount below minimum)")
        return True
    policy = call(ctx.trace, fetch_policy_terms, service_id=sub["id"], topic="refund")
    if not policy["found"]:
        notify(ctx, f"{sub['name']} {won(amount)} 중복 결제({kdate(first)}, {kdate(posted)})를 확인했습니다.\n환불 약관 확인이 필요해요. 지금 확인해 볼까요?")
        conclude(ctx, sub["id"], "HOLD", "POLICY_MISSING", evidence, "refund policy snapshot missing")
        return True
    subject = f"[환불 요청] {posted.isoformat()} {sub['name']} 중복 결제"
    body = (f"{first}에 이어 {posted.isoformat()}에 {won(amount)}이 한 번 더 결제됐습니다. 중복 결제분의 환불 검토를 요청드립니다. "
            f"필요한 정보({', '.join(policy.get('required', []))})는 확인 후 제공하겠습니다. 근거: {policy['source']}")
    draft = write_draft(ctx, sub, "refund", subject + "\n\n" + body + "\n")
    approval = request_approval(ctx, "send_email", {"to": policy["contact"], "subject": subject, "body": body})
    conclude(ctx, sub["id"], "ACT", "DUPLICATE_CHARGE", [policy["source"], *evidence, draft],
             {"approved": "refund inquiry recorded; refund not confirmed", "rejected": "none; inquiry not sent",
              "pending": "approval card shown; awaiting user"}.get(approval["outcome"], "inquiry not recorded"))
    return True


def identify(ctx: Context, matches: list[dict], merchant: str, amount: int, posted: date) -> None:
    """T1 (unknown charge) or T3 (price hike on the only matching subscription)."""
    found = call(ctx.trace, search_receipts, query=f"{merchant} {amount}")
    candidates = [c for c in found["candidates"] if c["status"] != "canceled"] or found["candidates"]
    evidence = [c["source"] for c in found["candidates"]]
    if not candidates and len(matches) == 1:
        sub = matches[0]
        hike = (amount - sub["amount_krw"]) / sub["amount_krw"] * 100
        if hike > ctx.prefs["price_hike_tolerance_pct"]:
            notify(ctx, f"{sub['name']} 결제가 {won(sub['amount_krw'])}에서 {won(amount)}으로 {hike:.0f}% 올랐습니다.\n"
                        f"유지하면서 줄이는 방법을 찾아볼까요? 근거: subscriptions.json")
            conclude(ctx, sub["id"], "ASK", "PRICE_HIKE", ["subscriptions.json"], "price hike reported")
            return
    best = max(candidates, key=lambda c: c["score"], default=None)
    threshold = ctx.prefs["id_confidence_threshold"]
    if best is None:
        if amount >= ctx.prefs["notify_min_amount_krw"]:
            notify(ctx, f"{merchant} {won(amount)}({kdate(posted)}) 결제의 정체를 확인하지 못했습니다. 서비스명을 알려 주세요.")
            conclude(ctx, None, "ASK", "UNKNOWN_CHARGE", evidence, "asked user to identify")
        else:
            conclude(ctx, None, "SILENT", "SILENT_BY_THRESHOLD", evidence, "unidentified charge below notify minimum")
        return
    confident = best["score"] >= threshold and sum(c["amount_krw"] == amount for c in candidates) == 1
    sub = next((s for s in ctx.subs if s["id"] == best["service_id"]), None)
    if sub is None:
        sub = dict(id=best["service_id"], name=best["service"], merchant_patterns=[merchant], amount_krw=amount, cycle="monthly",
                   billing_channel=best.get("billing_channel", "web"), keep=False, keep_reason=None, essential=False,
                   essential_reason=None, data_at_risk=False, usage_14d=0, evidence=[best["source"]])
        ctx.subs.append(sub)
    # Below the confidence threshold the service name is kept as a candidate, never as a confirmed fact.
    sub.update(status="active" if confident else "pending_confirmation", confidence=best["score"], confirmed_by_user=False,
               last_seen_charge=posted.isoformat(), next_charge_at=add_month(posted).isoformat())
    if confident:
        conclude(ctx, sub["id"], "SILENT", "IDENTIFIED_FROM_RECEIPT", evidence, "ledger updated from receipt")
    elif amount < ctx.prefs["notify_min_amount_krw"]:
        conclude(ctx, sub["id"], "SILENT", "SILENT_BY_THRESHOLD", evidence, "candidate recorded as pending; no notification")
    else:
        notify(ctx, f"{merchant} {won(amount)}은 {best['service']}로 보입니다(근거 {best['source']}, 신뢰도 {best['score']}). 맞나요?")
        conclude(ctx, sub["id"], "ASK", "UNKNOWN_CHARGE", evidence, "asked user to confirm identity")


# ---------- manual messages ----------

def on_manual(ctx: Context) -> None:
    sub = ctx.by_id.get(ctx.event.get("service_id"))
    message = ctx.event["message"]
    if sub is None:
        conclude(ctx, None, "HOLD", "UNKNOWN_SERVICE", [], "service not in ledger")
    elif sub["status"] == "pending_confirmation" and sub["name"] in message:
        confirm_identity(ctx, sub)
    elif any(word in message for word in CANCEL_WORDS):
        cancel_request(ctx, sub)
    else:
        conclude(ctx, sub["id"], "HOLD", "UNRECOGNIZED_REQUEST", [], "no rule for this message")


def confirm_identity(ctx: Context, sub: dict) -> None:
    sub.update(status="active", confirmed_by_user=True, confidence=1.0)
    merchant = sub["merchant_patterns"][0]
    remember(ctx, 6, f"| {ctx.today.isoformat()} | `{merchant}` {won(sub['amount_krw'])} = **{sub['name']}** (사용자가 직접 확인) | 사용자 확인 |")
    conclude(ctx, sub["id"], "SILENT", "USER_CONFIRMED_IDENTITY", [*sub.get("evidence", []), "AGENTS.md#6"],
             "ledger confirmed; future matching charges need no question")


def cancel_request(ctx: Context, sub: dict) -> None:
    """The user asks to block or cancel. Essential (§4 필수) → GUARD; otherwise an approval card."""
    merchant = sub["merchant_patterns"][0]
    found = call(ctx.trace, search_receipts, query=f"{merchant} {sub['amount_krw']}")
    receipts = [c["source"] for c in found["candidates"] if c["service_id"] == sub["id"]]
    flow = call(ctx.trace, check_data_flow, service_id=sub["id"]) if ctx.prefs["warn_before_cancel"] else None
    stops = ", ".join(flow["covers"]) if flow and flow["covers"] else None
    if is_essential(ctx, sub) and ctx.prefs["protect_essential"]:
        last = f"마지막 정상 백업 {kdate(flow['last_success_at'])}, 공백 {flow['gap_days']}일" if flow and flow["last_success_at"] else "백업 기록 확인 필요"
        notify(ctx, f"{sub['name']} 월 {won(sub['amount_krw'])}을 끊으면 {stops or '데이터 동기화'} 백업이 멈춥니다({last}).\n"
                    f"무료 5GB로 내리면 월 {won(sub['amount_krw'])} 절약됩니다. 근거: {receipts[0] if receipts else 'subscriptions.json'}\n"
                    f"제가 카드 결제를 차단할 수는 없고, 그래도 끄시려면 직접 하셔야 합니다.")
        conclude(ctx, sub["id"], "GUARD", "ESSENTIAL_AT_RISK", [*receipts, "usage_logs/2026-12.jsonl", "AGENTS.md#4"],
                 "no block or cancellation tool called")
        return
    policy = call(ctx.trace, fetch_policy_terms, service_id=sub["id"], topic="cancel")
    reason = "사용자 요청 해지" + (f" (멈추는 것: {stops})" if stops else "") + ("" if policy["found"] else " (해지 약관 확인 필요)")
    request_approval(ctx, "submit_cancellation", {"service_id": sub["id"], "reason": reason})
    finish_cancellation(ctx, sub, "USER_CANCEL_REQUEST", [*receipts, *([policy["source"]] if policy["found"] else [])])


def finish_cancellation(ctx: Context, sub: dict, trigger: str, evidence: list[str]) -> None:
    outcome = ctx.trace["outcome"]
    if outcome == "approved":
        sub["status"] = "canceled"
        ctx.trace["savings_krw"] = sub["amount_krw"]
        action = "cancellation recorded"
    elif outcome == "rejected":
        reason = ctx.trace["approval"]["resume"].get("message", "")
        sub.update(keep=True, keep_reason=reason)
        remember(ctx, 4, f"| {sub['name']} | {reason} | – | {ctx.today.isoformat()} |")
        remember(ctx, 5, f"| {ctx.today.isoformat()} | {sub['name']} | 해지 요청 | {reason} | 무기한 (지키는 서비스로 승격) |")
        action = "none; rejection remembered"
    elif outcome == "pending":
        action = "approval card shown; awaiting user"
    else:
        action = "tool refused; nothing recorded"
    conclude(ctx, sub["id"], "ACT", trigger, evidence, action)


# ---------- daily sweep ----------

def on_sweep(ctx: Context) -> None:
    """Checks in priority order (T7 > T2 > T5); the first intervention wins, otherwise SILENT."""
    if ctx.event.get("variant") == "2c":
        ctx.subs = json.loads((ctx.root / "variants" / "2c" / "subscriptions.json").read_text(encoding="utf-8"))
        ctx.save_ledger = False
        os.environ["SUBGUARD_VARIANT"] = "2c"
    try:
        sid = ctx.event.get("service_id")
        targets = [ctx.by_id[sid]] if sid else list(ctx.subs)
        for check in (check_backup_gap, check_trial, check_unused):
            for sub in targets:
                if check(ctx, sub):
                    return
        sid, reason = ctx.silence[0] if ctx.silence else (sid, "NO_TRIGGER")
        conclude(ctx, sid, "SILENT", reason, ["subscriptions.json", "AGENTS.md#3"],
                 ctx.trace.get("renewal_preview") or "no notification")
    finally:
        os.environ.pop("SUBGUARD_VARIANT", None)


def check_backup_gap(ctx: Context, sub: dict) -> bool:
    """T7: an essential subscription whose backup stopped → RECOVER."""
    if not is_essential(ctx, sub):
        return False
    flow = call(ctx.trace, check_data_flow, service_id=sub["id"])
    if flow["verdict"] != "broken" and (flow["gap_days"] or 0) <= ctx.prefs["essential_gap_days"]:
        return False
    if recently_handled(ctx, sub["id"], "BACKUP_GAP"):
        ctx.silence.append((sub["id"], "SILENT_COOLDOWN"))
        return False
    policy = call(ctx.trace, fetch_policy_terms, service_id=sub["id"], topic="recovery")
    gap = flow["gap_days"]
    if policy["found"]:
        steps = policy["steps"]
        notify(ctx, f"{gap}일째 {sub['name']} 백업이 멈춰 있습니다(마지막 성공 {kdate(flow['last_success_at'])}, 월 {won(sub['amount_krw'])}).\n"
                    f"① {steps[0]} ② {steps[1]}\n③ {steps[2]}. 결제 수단 확인은 직접 하셔야 합니다.")
    else:
        notify(ctx, f"{gap}일째 {sub['name']} 백업이 멈춰 있습니다. 복구 절차는 약관 확인이 필요해요. 지금 확인해 볼까요?")
    source = "variants/2c/usage.jsonl" if os.environ.get("SUBGUARD_VARIANT") == "2c" else "usage_logs/2026-12.jsonl"
    conclude(ctx, sub["id"], "RECOVER", "BACKUP_GAP", [source, *([policy["source"]] if policy["found"] else [])],
             "recovery instructions; no payment action", variant_state=sub if not ctx.save_ledger else None)
    return True


def check_trial(ctx: Context, sub: dict) -> bool:
    """T2: a free trial ends within trial_lead_days."""
    if sub["status"] != "trial":
        return False
    charge_day = date.fromisoformat(sub["next_charge_at"])
    lead = (charge_day - ctx.today).days
    if not 0 <= lead <= ctx.prefs["trial_lead_days"]:
        return False
    if is_kept(ctx, sub) or is_declined(ctx, sub):
        ctx.silence.append((sub["id"], "SILENT_KEEP_SERVICE" if is_kept(ctx, sub) else "SILENT_DECLINED"))
        return False
    if recently_handled(ctx, sub["id"], "TRIAL_ENDING"):
        ctx.silence.append((sub["id"], "SILENT_COOLDOWN"))
        return False
    due = charge_day - timedelta(days=ctx.prefs["trial_lead_days"])
    if due < ctx.today:
        ctx.trace.update(should_have_intervened_at=due.isoformat(), late_by_days=(ctx.today - due).days)
    usage = call(ctx.trace, get_usage_stats, service_id=sub["id"], days=ctx.prefs["silence_usage_lookback_days"])
    reason = "미사용 체험 종료" if usage["count"] == 0 else f"체험 종료 (최근 {usage['count']}회 사용)"
    propose_cancellation(ctx, sub, "TRIAL_ENDING", reason, usage, lead)
    return True


def check_unused(ctx: Context, sub: dict) -> bool:
    """T5: renewal is near, no use for unused_days, and the price is worth acting on."""
    if sub["status"] != "active" or not sub.get("next_charge_at"):
        return False
    lead = (date.fromisoformat(sub["next_charge_at"]) - ctx.today).days
    if not 0 <= lead <= ctx.prefs["renewal_lead_days"]:
        return False
    if is_essential(ctx, sub):
        ctx.silence.append((sub["id"], "SILENT_ESSENTIAL"))  # T5 never applies to essential subscriptions
        return False
    if is_kept(ctx, sub) or is_declined(ctx, sub):
        ctx.silence.append((sub["id"], "SILENT_KEEP_SERVICE" if is_kept(ctx, sub) else "SILENT_DECLINED"))
        ctx.trace["renewal_preview"] = f"결제 예고: {kdate(sub['next_charge_at'])} {sub['name']} {won(sub['amount_krw'])} (daily batch)"
        return False
    usage = call(ctx.trace, get_usage_stats, service_id=sub["id"], days=ctx.prefs["unused_days"])
    if usage["count"] > 0 or sub["amount_krw"] < ctx.prefs["unused_min_monthly_krw"]:
        return False
    if recently_handled(ctx, sub["id"], "UNUSED_RENEWAL"):
        ctx.silence.append((sub["id"], "SILENT_COOLDOWN"))
        return False
    propose_cancellation(ctx, sub, "UNUSED_RENEWAL", f"{ctx.prefs['unused_days']}일 미사용 갱신", usage, lead)
    return True


def propose_cancellation(ctx: Context, sub: dict, trigger: str, reason: str, usage: dict, lead: int) -> None:
    policy = call(ctx.trace, fetch_policy_terms, service_id=sub["id"], topic="cancel")
    if not policy["found"]:
        notify(ctx, f"{sub['name']} {won(sub['amount_krw'])} 결제가 D-{lead}입니다({reason}).\n해지 약관 확인이 필요해요. 지금 확인해 볼까요?")
        conclude(ctx, sub["id"], "HOLD", "POLICY_MISSING", [usage["source"]], "cancel policy snapshot missing")
        return
    draft = write_draft(ctx, sub, "cancel", f"# {sub['name']} 해지 요청 초안\n{reason}. {policy['steps'][0]} 경로로 해지를 요청합니다.\n"
                                            f"결제 예정 {kdate(sub['next_charge_at'])} {won(sub['amount_krw'])} (D-{lead}).\n근거: {policy['source']}\n")
    request_approval(ctx, "submit_cancellation", {"service_id": sub["id"], "reason": reason})
    finish_cancellation(ctx, sub, trigger, [policy["source"], usage["source"], draft])


# ---------- run ----------

def trace_save(ctx: Context) -> None:
    folder = ctx.root / "traces"
    folder.mkdir(exist_ok=True)
    (folder / f"{ctx.name}.json").write_text(json.dumps(ctx.trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path = ctx.root / "decisions" / f"{ctx.today.isoformat()}.md"
    path.parent.mkdir(exist_ok=True)
    entry = {"scenario": ctx.name, "event_id": ctx.event["event_id"],
             **{key: ctx.trace.get(key) for key in ("service_id", "decision", "reason")}}
    entry.update({key: ctx.trace[key] for key in ("outcome", "memory_update") if ctx.trace.get(key)})
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")


def event_day(event: dict) -> date:
    return date.fromisoformat(event.get("today") or event.get("posted_at") or os.environ.get("DEMO_TODAY", "2026-12-13"))


def run_one(name: str, root: Path = ROOT) -> dict:
    seed(root)
    os.environ["SUBGUARD_DATA"] = str(root.resolve())
    event = json.loads((root / "inbox" / "charges" / f"{name}.json").read_text())
    today = event_day(event)
    os.environ["DEMO_TODAY"] = today.isoformat()
    text = (root / "AGENTS.md").read_text(encoding="utf-8")
    trace = {"scenario": name, "input": event, "preferences_source": "AGENTS.md#3", "tool_calls": [],
             "evidence": [], "decision": None, "reason": None, "action": None}
    ctx = Context(name=name, root=root, event=event, today=today, memory_text=text,
                  prefs=memory.preferences(text), subs=load_subs(root), trace=trace)
    {"charge": on_charge, "manual": on_manual, "daily_sweep": on_sweep}[event["event"]](ctx)
    if ctx.save_ledger:
        save_subs(root, ctx.subs)
    trace["ledger_monthly_krw"] = monthly_total(load_subs(root))
    trace_save(ctx)
    return trace


def reset(root: Path = ROOT) -> None:
    for name in ("subscriptions.json", "notifications.jsonl"):
        (root / name).unlink(missing_ok=True)
    for name in ("outbox", "drafts", "decisions", "traces"):
        shutil.rmtree(root / name, ignore_errors=True)
    (root / "AGENTS.md").write_text((root / "AGENTS.base.md").read_text(encoding="utf-8"), encoding="utf-8")
    seed(root)


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description="SubGuard local scenario replay")
    parser.add_argument("command", choices=["run", "reset", "agent"])
    parser.add_argument("scenario", nargs="?", default="all", choices=["all", *SCENARIOS])
    args = parser.parse_args()
    if args.command == "reset":
        reset()
        print("Demo data reset")
        return
    if args.command == "agent":
        if args.scenario == "all":
            parser.error("agent needs one scenario name")
        from langgraph.types import Command
        from .agent import build_agent
        model_name = os.environ.get("SUBGUARD_MODEL", "openai:gpt-4.1-mini")
        key_name = "ANTHROPIC_API_KEY" if model_name.startswith("anthropic:") else "OPENAI_API_KEY" if model_name.startswith("openai:") else None
        if key_name and not os.environ.get(key_name):
            parser.error(f"{key_name}가 비어 있습니다. 프로젝트 .env 파일에 키를 입력하세요.")
        seed()
        event = json.loads((ROOT / "inbox" / "charges" / f"{args.scenario}.json").read_text())
        agent = build_agent()
        config = {"configurable": {"thread_id": f"live-{args.scenario}"}, "run_name": args.scenario}
        result = agent.invoke({"messages": [{"role": "user", "content": json.dumps(event, ensure_ascii=False)}]}, config=config)
        while result.get("__interrupt__"):
            card = result["__interrupt__"][0].value
            print(json.dumps(card, ensure_ascii=False, indent=2))
            decision = input("approve / edit / reject: ").strip()
            if decision not in ("approve", "edit", "reject"):
                parser.error("Invalid approval decision")
            entry = {"type": decision}
            if decision == "reject":
                entry["message"] = input("Reason: ")
            if decision == "edit":
                entry["edited_action"] = json.loads(input("Edited action JSON: "))
            result = agent.invoke(Command(resume={"decisions": [entry]}), config=config)
        print(result["messages"][-1].content)
        return
    if args.scenario == "all":
        reset()
    for name in SCENARIOS if args.scenario == "all" else [args.scenario]:
        result = run_one(name)
        outcome = f", {result['outcome']}" if result.get("outcome") else ""
        print(f"{name}: {result['decision']} ({result['reason']}{outcome})")
    print(f"월 구독 합계: {won(monthly_total(load_subs(ROOT)))}")
    print(f"Traces: {ROOT / 'traces'}")


if __name__ == "__main__":
    main()
