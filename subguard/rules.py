"""Trigger checks from the system prompt §5, computed from the ledger, logs and AGENTS.md values.

The model is good at reading context and writing messages but unreliable at comparing numbers and
dates. assess() does those comparisons and returns facts, triggers and silence conditions; the
model still chooses the decision and runs the tools.
"""
import json
from datetime import date

from . import memory
from .tools import check_data_flow, data_dir, today, usage_records

DUPLICATE_WINDOW_DAYS = 7  # system prompt T4: same merchant and amount twice within 7 days
CANCEL_WORDS = ("차단", "해지", "끊어", "취소")
PRIORITY = ["T7", "T4", "T6", "T3", "T2", "T5", "T1"]  # system prompt §5.1
NEXT_STEP = {
    "T1": "search_receipts로 후보를 찾는다. 신뢰도가 id_confidence_threshold 미만이면 ASK, 이상이면 장부에 기록하고 SILENT",
    "T2": "fetch_policy_terms(topic=cancel) → /drafts/에 해지 초안 → submit_cancellation 승인 카드(ACT)",
    "T3": "가격 인상을 알리고 유지하면서 줄이는 선택지를 묻는다(ASK)",
    "T4": "refund_eligible이 true면 fetch_policy_terms(topic=refund) → 초안 → send_email 승인 카드(ACT), false면 HOLD",
    "T5": "fetch_policy_terms(topic=cancel) → /drafts/에 해지 초안 → submit_cancellation 승인 카드(ACT)",
    "T6": "GUARD: 해지 도구를 부르지 않고 무엇이 멈추는지·대안·절약액을 알린다",
    "T7": "RECOVER: fetch_policy_terms(topic=recovery)로 복구 3단계를 안내한다",
}


def _subs() -> list[dict]:
    path = data_dir() / "subscriptions.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def _memory() -> str:
    return (data_dir() / "AGENTS.md").read_text(encoding="utf-8")


def protection(text: str, sub: dict) -> dict:
    """§4 '필수' decides essential; §4 rows or a ledger keep flag mean kept; §5 rows mean declined."""
    protected = memory.protected_services(text)
    return {"essential": protected.get(sub["name"], {}).get("essential", False),
            "kept": sub["name"] in protected or bool(sub.get("keep")),
            "declined": sub["name"] in memory.declined_services(text)}


def recently_handled(service_id: str, reason: str, on: date, cooldown_days: int) -> str | None:
    """Grep /decisions/ for the same service and issue within the cooldown window."""
    folder = data_dir() / "decisions"
    for path in sorted(folder.glob("*.md")) if folder.exists() else []:
        try:
            age = (on - date.fromisoformat(path.stem)).days
        except ValueError:
            continue
        if not 0 <= age < cooldown_days:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line) if line.startswith("{") else {}
            except json.JSONDecodeError:
                continue
            if entry.get("service_id") == service_id and entry.get("reason") == reason and entry.get("decision") != "SILENT":
                return str(path.relative_to(data_dir()))
    return None


def earlier_charges(sub: dict, merchant: str, amount: int, posted: date) -> list[str]:
    """Dates of the same merchant and amount within DUPLICATE_WINDOW_DAYS before this charge."""
    dates = [r["at"][:10] for r in usage_records() if r["action"] == "charge" and r.get("merchant") == merchant
             and r.get("amount_krw") == amount and 0 <= (posted - date.fromisoformat(r["at"][:10])).days <= DUPLICATE_WINDOW_DAYS]
    last_seen = sub.get("last_seen_charge")
    if last_seen and 0 < (posted - date.fromisoformat(last_seen)).days <= DUPLICATE_WINDOW_DAYS:
        dates.append(last_seen)
    return sorted(set(dates))


def usage_count(service_id: str, days: int) -> int:
    cutoff = today().toordinal() - days
    return sum(1 for r in usage_records() if r["service_id"] == service_id and r["action"] == "used"
               and date.fromisoformat(r["at"][:10]).toordinal() >= cutoff)


class _Assessment:
    def __init__(self):
        self.triggers, self.silence, self.facts = [], [], {}

    def trigger(self, tid: str, name: str, service_id: str | None, **facts):
        self.triggers.append({"id": tid, "name": name, "service_id": service_id, "facts": facts, "next_step": NEXT_STEP[tid]})

    def quiet(self, reason: str, service_id: str | None, why: str):
        self.silence.append({"reason": reason, "service_id": service_id, "why": why})


def assess(event: dict) -> dict:
    text, subs = _memory(), _subs()
    prefs = memory.preferences(text)
    result = _Assessment()
    kind = event.get("event")
    if kind == "charge":
        _assess_charge(event, subs, prefs, text, result)
    elif kind == "manual":
        _assess_manual(event, subs, text, result)
    elif kind == "daily_sweep":
        targets = [s for s in subs if s["id"] == event["service_id"]] if event.get("service_id") else subs
        for sub in targets:
            _assess_sweep(sub, prefs, text, result)
    result.triggers.sort(key=lambda t: PRIORITY.index(t["id"]))
    top = result.triggers[0] if result.triggers else None
    return {"today": today().isoformat(), "event": kind, "facts": result.facts,
            "triggers": result.triggers, "silence": result.silence,
            "summary": (f"{top['id']} {top['name']} ({top['service_id']}) → {top['next_step']}" if top
                        else f"트리거 없음 → SILENT ({result.silence[0]['reason'] if result.silence else 'NO_TRIGGER'})"),
            "parameters": {k: prefs[k] for k in prefs if isinstance(prefs[k], (int, float, bool))}}


def _assess_charge(event, subs, prefs, text, result):
    merchant, amount = event["merchant_raw"], event["amount_krw"]
    posted = date.fromisoformat(event["posted_at"])
    matches = [s for s in subs if merchant in s["merchant_patterns"] and s["status"] != "canceled"]
    known = next((s for s in matches if s["amount_krw"] == amount), None)
    result.facts.update(merchant=merchant, amount_krw=amount,
                        ledger_matches=[{"id": s["id"], "name": s["name"], "amount_krw": s["amount_krw"]} for s in matches],
                        known_service=known["id"] if known else None)
    if known:
        earlier = earlier_charges(known, merchant, amount, posted)
        if earlier:
            if recently_handled(known["id"], "DUPLICATE_CHARGE", posted, prefs["renotify_cooldown_days"]):
                result.quiet("SILENT_COOLDOWN", known["id"], "같은 중복 결제를 이미 다룸")
            else:
                result.trigger("T4", "DUPLICATE_CHARGE", known["id"], earlier_charge_dates=earlier, this_charge=posted.isoformat(),
                               refund_inquiry_min_krw=prefs["refund_inquiry_min_krw"],
                               refund_eligible=amount >= prefs["refund_inquiry_min_krw"])
            return
        count = usage_count(known["id"], prefs["silence_usage_lookback_days"])
        result.quiet("SILENT_KNOWN_ACTIVE" if count >= prefs["silence_min_usage_count"] else "SILENT_KNOWN_CHARGE", known["id"],
                     f"장부에 있는 결제, 금액 일치, 최근 {prefs['silence_usage_lookback_days']}일 사용 {count}회")
        return
    if len(matches) == 1:
        hike = (amount - matches[0]["amount_krw"]) / matches[0]["amount_krw"] * 100
        result.facts["change_vs_single_match_pct"] = round(hike, 1)
    if amount < prefs["notify_min_amount_krw"]:
        result.quiet("SILENT_BY_THRESHOLD", None, f"{amount}원 < notify_min_amount_krw {prefs['notify_min_amount_krw']}원: 장부만 기록")
    result.trigger("T1", "UNKNOWN_CHARGE", None, reason="장부에 같은 가맹점·같은 금액의 구독이 없음",
                   note="같은 가맹점의 다른 금액 구독(예: APPLE.COM/BILL)은 다른 서비스일 수 있으니 search_receipts로 확인",
                   notify=amount >= prefs["notify_min_amount_krw"])


def _assess_manual(event, subs, text, result):
    sub = next((s for s in subs if s["id"] == event.get("service_id")), None)
    message = event.get("message", "")
    if sub is None:
        result.facts["service"] = None
        return
    guard = protection(text, sub)
    result.facts.update(service={"id": sub["id"], "name": sub["name"], "status": sub["status"]}, **guard)
    if sub["status"] == "pending_confirmation" and sub["name"] in message:
        result.quiet("USER_CONFIRMED_IDENTITY", sub["id"], "사용자가 정체를 확인함: 장부 확정, AGENTS.md §6에 한 줄 추가")
    elif any(word in message for word in CANCEL_WORDS):
        if guard["essential"]:
            result.trigger("T6", "ESSENTIAL_AT_RISK", sub["id"], requested=message)
        else:
            result.facts["cancel_request"] = "필수가 아닌 구독의 해지 요청: 멈추는 것을 확인한 뒤 submit_cancellation 승인 카드(ACT)"


def _assess_sweep(sub, prefs, text, result):
    guard = protection(text, sub)
    on = today()
    if guard["essential"]:
        flow = json.loads(check_data_flow.func(service_id=sub["id"]))
        if flow["verdict"] == "broken" or (flow["gap_days"] or 0) > prefs["essential_gap_days"]:
            if recently_handled(sub["id"], "BACKUP_GAP", on, prefs["renotify_cooldown_days"]):
                result.quiet("SILENT_COOLDOWN", sub["id"], "같은 백업 공백을 이미 알림")
            else:
                result.trigger("T7", "BACKUP_GAP", sub["id"], gap_days=flow["gap_days"], last_success_at=flow["last_success_at"],
                               essential_gap_days=prefs["essential_gap_days"])
    if not sub.get("next_charge_at"):
        return
    lead = (date.fromisoformat(sub["next_charge_at"]) - on).days
    quiet_reason = "SILENT_KEEP_SERVICE" if guard["kept"] else "SILENT_DECLINED" if guard["declined"] else None
    if sub["status"] == "trial" and 0 <= lead <= prefs["trial_lead_days"]:
        if quiet_reason:
            result.quiet(quiet_reason, sub["id"], "지키는 서비스 또는 거절 이력")
        elif recently_handled(sub["id"], "TRIAL_ENDING", on, prefs["renotify_cooldown_days"]):
            result.quiet("SILENT_COOLDOWN", sub["id"], "같은 체험 종료를 이미 다룸")
        else:
            result.trigger("T2", "TRIAL_ENDING", sub["id"], days_left=lead, trial_lead_days=prefs["trial_lead_days"],
                           amount_krw=sub["amount_krw"], next_charge_at=sub["next_charge_at"])
    elif sub["status"] == "active" and 0 <= lead <= prefs["renewal_lead_days"]:
        if guard["essential"]:
            result.quiet("SILENT_ESSENTIAL", sub["id"], "필수 구독에는 미사용 해지(T5)를 적용하지 않음")
            return
        if quiet_reason:
            result.quiet(quiet_reason, sub["id"], f"지키는 서비스 또는 거절 이력: {sub['next_charge_at']} {sub['amount_krw']}원 결제 예고만")
            return
        count = usage_count(sub["id"], prefs["unused_days"])
        worth = sub["amount_krw"] >= prefs["unused_min_monthly_krw"]
        result.facts.setdefault("renewals", []).append({"service_id": sub["id"], "days_left": lead, f"usage_{prefs['unused_days']}d": count,
                                                         "amount_krw": sub["amount_krw"], "amount_ge_unused_min": worth})
        if count == 0 and worth:
            if recently_handled(sub["id"], "UNUSED_RENEWAL", on, prefs["renotify_cooldown_days"]):
                result.quiet("SILENT_COOLDOWN", sub["id"], "같은 미사용 갱신을 이미 다룸")
            else:
                result.trigger("T5", "UNUSED_RENEWAL", sub["id"], days_left=lead, unused_days=prefs["unused_days"], usage_count=count,
                               amount_krw=sub["amount_krw"], unused_min_monthly_krw=prefs["unused_min_monthly_krw"])
