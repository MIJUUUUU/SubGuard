"""Seven domain tools. Execution tools only write to local outbox."""
import json
import os
from datetime import date, datetime
from pathlib import Path

from langchain.tools import tool

from .memory import preferences


def data_dir() -> Path:
    return Path(os.environ.get("SUBGUARD_DATA", Path(__file__).resolve().parent.parent / "data")).resolve()


def today() -> date:
    return date.fromisoformat(os.environ.get("DEMO_TODAY", date.today().isoformat()))


def _read_jsonl(paths: list[Path]) -> list[dict]:
    """Rows up to today from every given log, oldest first. Rows dated after today are not yet known."""
    rows = [json.loads(line) for path in paths for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return sorted((r for r in rows if date.fromisoformat(r["at"][:10]) <= today()), key=lambda r: r["at"])


def usage_files() -> list[Path]:
    return sorted((data_dir() / "usage_logs").glob("*.jsonl"))


def usage_records() -> list[dict]:
    return _read_jsonl(usage_files())


def _sources(paths: list[Path]) -> str:
    return ", ".join(str(p.relative_to(data_dir())) for p in paths)


def _snapshot(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").split("```json\n", 1)[1].split("\n```", 1)[0])


def _outbox(kind: str, payload: dict) -> str:
    folder = data_dir() / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    # Append-only: number after the highest existing file and never open an existing one.
    numbers = [int(p.stem.rsplit("-", 1)[1]) for p in folder.glob(f"{kind}-*.json") if p.stem.rsplit("-", 1)[1].isdigit()]
    path = folder / f"{kind}-{max(numbers, default=0) + 1:03d}.json"
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps({"tool": kind, "at": today().isoformat(), **payload}, ensure_ascii=False, indent=2))
    return json.dumps({"status": "recorded", "path": str(path.relative_to(data_dir()))}, ensure_ascii=False)


# Evidence weights for identifying a charge from receipts (charge-identifier prompt).
SCORE_WEIGHTS = {"amount": 0.40, "alive": 0.25, "recent_1_cycle": 0.20, "recent_2_cycles": 0.10, "same_day": 0.15}
AMBIGUITY_FACTOR = 0.75  # another candidate with the same amount: never be sure


def score_receipt(record: dict, amount: int | None, siblings: int) -> tuple[float, dict]:
    """Confidence 0..1 from the evidence in one receipt, with the reasons behind it."""
    basis = {}
    if amount is not None and record["amount_krw"] == amount:
        basis["amount"] = SCORE_WEIGHTS["amount"]
    if record["status"] in ("active", "trial"):
        basis["alive"] = SCORE_WEIGHTS["alive"]
    if record.get("last_charge"):
        last = date.fromisoformat(record["last_charge"])
        age = (today() - last).days
        if 0 <= age <= 35:
            basis["recent_1_cycle"] = SCORE_WEIGHTS["recent_1_cycle"]
        elif 0 <= age <= 70:
            basis["recent_2_cycles"] = SCORE_WEIGHTS["recent_2_cycles"]
        if abs(last.day - today().day) <= 3:
            basis["same_day"] = SCORE_WEIGHTS["same_day"]
    score = sum(basis.values())
    if siblings > 1:
        score *= AMBIGUITY_FACTOR
        basis["ambiguity"] = f"x{AMBIGUITY_FACTOR} (같은 금액 후보 {siblings}건)"
    return round(score, 2), basis


@tool
def search_receipts(query: str, days: int = 400) -> str:
    """Search receipt snapshots by merchant, service name, and amount. Each candidate gets a confidence computed from amount, status, recency and billing day, with its basis."""
    terms = query.lower().split()
    amounts = [int(t.replace(",", "")) for t in terms if t.replace(",", "").isdigit()]
    amount = amounts[0] if amounts else None
    hits = []
    for path in sorted((data_dir() / "receipts").glob("*.md")):
        record = _snapshot(path)
        if not any(term in (record["merchant"] + " " + record["service"] + " " + str(record["amount_krw"])).lower() for term in terms):
            continue
        if amount is not None and record["amount_krw"] != amount:
            continue
        record["source"] = str(path.relative_to(data_dir()))
        hits.append(record)
    for record in hits:
        siblings = sum(other["amount_krw"] == record["amount_krw"] for other in hits)
        record["score"], record["score_basis"] = score_receipt(record, amount, siblings)
    return json.dumps({"candidates": sorted(hits, key=lambda r: -r["score"])}, ensure_ascii=False)


DECISIONS = ("SILENT", "ASK", "HOLD", "GUARD", "RECOVER", "ACT")


def append_decision(entry: dict) -> str:
    """Append one decision as a JSON line to /decisions/{today}.md, the format cooldown checks read."""
    folder = data_dir() / "decisions"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{today().isoformat()}.md"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return str(path.relative_to(data_dir()))


@tool
def record_decision(event_id: str, decision: str, reason: str, service_id: str | None = None,
                    evidence: list[str] | None = None, summary: str = "", outcome: str | None = None,
                    memory_update: list[str] | None = None) -> str:
    """Record this event's decision in /decisions/. The only way to write there; record SILENT too.

    decision: one of SILENT, ASK, HOLD, GUARD, RECOVER, ACT. reason: the reason code (e.g. TRIAL_ENDING,
    SILENT_KEEP_SERVICE). outcome: approved / rejected / pending after an approval card.
    memory_update: AGENTS.md sections you changed, e.g. ["AGENTS.md §5"].
    """
    if decision not in DECISIONS:
        return json.dumps({"status": "refused", "error": f"decision은 {', '.join(DECISIONS)} 중 하나여야 합니다."}, ensure_ascii=False)
    entry = {"source": "agent", "event_id": event_id, "service_id": service_id, "decision": decision, "reason": reason}
    entry.update({k: v for k, v in (("outcome", outcome), ("memory_update", memory_update), ("evidence", evidence), ("summary", summary)) if v})
    return json.dumps({"status": "recorded", "path": append_decision(entry)}, ensure_ascii=False)


@tool
def check_triggers(event: dict) -> str:
    """Compute the §5 triggers (T1–T7) and silence conditions for one input event from the ledger, logs and AGENTS.md values.

    Pass the event exactly as received. Use its result instead of comparing amounts, dates or thresholds yourself.
    """
    from .rules import assess  # rules imports this module
    return json.dumps(assess(event), ensure_ascii=False)


@tool
def get_usage_stats(service_id: str, days: int = 30) -> str:
    """Count service usage in the requested lookback window; return last use and used/unused verdict."""
    cutoff = today().toordinal() - days
    rows = [r for r in usage_records() if r["service_id"] == service_id and r["action"] == "used" and date.fromisoformat(r["at"][:10]).toordinal() >= cutoff]
    return json.dumps({"service_id": service_id, "count": len(rows), "last_used_at": max((r["at"][:10] for r in rows), default=None), "verdict": "used" if rows else "unused", "source": _sources(usage_files())}, ensure_ascii=False)


@tool
def check_data_flow(service_id: str) -> str:
    """Inspect last successful backup and failures. The 2c variant represents an interrupted backup."""
    variant = os.environ.get("SUBGUARD_VARIANT") == "2c"
    paths = [data_dir() / "variants" / "2c" / "usage.jsonl"] if variant else usage_files()
    rows = _read_jsonl(paths)
    own = [r for r in rows if r["service_id"] == service_id]
    successes = [r for r in own if r["action"] == "backup_success"]
    failures = [r for r in own if r["action"] == "backup_failed"]
    last = max(successes, key=lambda r: r["at"]) if successes else None
    gap = (today() - date.fromisoformat(last["at"][:10])).days if last else None
    # covers comes only from the log; an empty list means "not recorded", never a guess.
    return json.dumps({"service_id": service_id, "source": _sources(paths), "last_success_at": last["at"] if last else None, "gap_days": gap, "covers": last.get("covers", []) if last else [], "verdict": "broken" if failures and (not last or failures[-1]["at"] > last["at"]) else "ok" if last else "no_data", "failure_reason": failures[-1].get("reason") if failures else None}, ensure_ascii=False)


@tool
def fetch_policy_terms(service_id: str, topic: str = "cancel") -> str:
    """Read a local policy snapshot for cancel/refund/recovery. Never infer missing terms."""
    # The ledger says which policy governs a subscription (e.g. iCloud+ → Apple); default is its own id.
    ledger = data_dir() / "subscriptions.json"
    subs = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else []
    filename = next((s.get("policy") or s["id"] for s in subs if s["id"] == service_id), service_id)
    path = data_dir() / "policies" / f"{filename}.md"
    if not path.exists():
        return json.dumps({"found": False, "missing": str(path.relative_to(data_dir()))}, ensure_ascii=False)
    snapshot = _snapshot(path)
    terms = snapshot["topics"].get(topic)
    if not terms:
        return json.dumps({"found": False, "missing": f"{filename}: {topic}"}, ensure_ascii=False)
    return json.dumps({"found": True, **terms, "source": str(path.relative_to(data_dir())), "source_url": snapshot["source_url"], "captured_at": snapshot["captured_at"], "stale": (today() - date.fromisoformat(snapshot["captured_at"])).days > 30}, ensure_ascii=False)


def _notifications() -> list[dict]:
    path = data_dir() / "notifications.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def _append_notification(record: dict) -> None:
    with (data_dir() / "notifications.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


@tool
def notify_user(message: str, buttons: list[str] | None = None, reply: bool = False) -> str:
    """Notify the user in at most three lines.

    reply=True answers the user's own message and is sent now. Otherwise, when AGENTS.md
    daily_batch is true, the notice is queued and sent with the day's single digest.
    """
    if len(message.splitlines()) > 3:
        return json.dumps({"status": "refused", "error": "알림은 3줄 이내여야 합니다."}, ensure_ascii=False)
    memory_file = data_dir() / "AGENTS.md"
    batch = not reply and memory_file.exists() and preferences(memory_file.read_text(encoding="utf-8")).get("daily_batch") is True
    record = {"id": len(_notifications()) + 1, "at": today().isoformat(), "kind": "reply" if reply else "notice",
              "status": "queued" if batch else "sent", "message": message, "buttons": buttons or []}
    _append_notification(record)
    return json.dumps({"status": record["status"], "id": record["id"], "path": "notifications.jsonl"}, ensure_ascii=False)


def deliver_digest(day: str) -> str | None:
    """Send every queued notice of a day as one message. Append-only: the digest lists what it delivered."""
    rows = _notifications()
    delivered = {i for r in rows if r.get("kind") == "digest" for i in r["items"]}
    queued = [r for r in rows if r.get("status") == "queued" and r["at"] == day and r["id"] not in delivered]
    if not queued:
        return None
    when = date.fromisoformat(day)
    header = f"{when.month}/{when.day}({'월화수목금토일'[when.weekday()]}) SubGuard 알림 {len(queued)}건"
    text = "\n".join([header, *(f"{n}) {r['message']}" for n, r in enumerate(queued, 1))])
    _append_notification({"id": len(rows) + 1, "at": day, "kind": "digest", "status": "sent",
                          "items": [r["id"] for r in queued], "message": text})
    return text


def queued_days() -> list[str]:
    rows = _notifications()
    delivered = {i for r in rows if r.get("kind") == "digest" for i in r["items"]}
    return sorted({r["at"] for r in rows if r.get("status") == "queued" and r["id"] not in delivered})


@tool
def send_email(to: str, subject: str, body: str) -> str:
    """Approval required. Record a refund or cancellation email in local outbox."""
    return _outbox("send_email", {"to": to, "subject": subject, "body": body})


@tool
def submit_cancellation(service_id: str, reason: str, effective: str = "immediate") -> str:
    """Approval required. Record a cancellation request in local outbox."""
    subscriptions = json.loads((data_dir() / "subscriptions.json").read_text(encoding="utf-8"))
    target = next((s for s in subscriptions if s["id"] == service_id), None)
    # Refusals are returned, not raised, so the agent sees them and the run continues.
    if target is None:
        return json.dumps({"status": "refused", "error": f"장부에 없는 서비스: {service_id}"}, ensure_ascii=False)
    if target["essential"]:
        return json.dumps({"status": "refused", "error": "필수 구독은 해지하지 않습니다. 끄려면 사용자가 직접 해야 합니다."}, ensure_ascii=False)
    return _outbox("submit_cancellation", {"service_id": service_id, "reason": reason, "effective": effective})
