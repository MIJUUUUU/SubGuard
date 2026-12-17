"""Seven domain tools. Execution tools only write to local outbox."""
import json
import os
from datetime import date, datetime
from pathlib import Path

from langchain.tools import tool


def data_dir() -> Path:
    return Path(os.environ.get("SUBGUARD_DATA", Path(__file__).resolve().parent.parent / "data")).resolve()


def today() -> date:
    return date.fromisoformat(os.environ.get("DEMO_TODAY", date.today().isoformat()))


def _records() -> list[dict]:
    path = data_dir() / "usage_logs" / "2026-12.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _snapshot(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8").split("```json\n", 1)[1].split("\n```", 1)[0])


def _outbox(kind: str, payload: dict) -> str:
    folder = data_dir() / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    index = len(list(folder.glob(f"{kind}-*.json"))) + 1
    path = folder / f"{kind}-{index:03d}.json"
    path.write_text(json.dumps({"tool": kind, "at": today().isoformat(), **payload}, ensure_ascii=False, indent=2), encoding="utf-8")
    return json.dumps({"status": "recorded", "path": str(path.relative_to(data_dir()))}, ensure_ascii=False)


@tool
def search_receipts(query: str, days: int = 400) -> str:
    """Search receipt snapshots by merchant, service name, and amount. Return candidates with evidence and confidence."""
    terms = query.lower().split()
    hits = []
    for path in sorted((data_dir() / "receipts").glob("*.md")):
        record = _snapshot(path)
        if any(term in (record["merchant"] + " " + record["service"] + " " + str(record["amount_krw"])).lower() for term in terms):
            if any(term.isdigit() for term in terms) and str(record["amount_krw"]) not in terms:
                continue
            record["source"] = str(path.relative_to(data_dir()))
            hits.append(record)
    return json.dumps({"candidates": hits}, ensure_ascii=False)


@tool
def get_usage_stats(service_id: str, days: int = 30) -> str:
    """Count service usage in the requested lookback window; return last use and used/unused verdict."""
    cutoff = today().toordinal() - days
    rows = [r for r in _records() if r["service_id"] == service_id and r["action"] == "used" and date.fromisoformat(r["at"][:10]).toordinal() >= cutoff]
    return json.dumps({"service_id": service_id, "count": len(rows), "last_used_at": max((r["at"][:10] for r in rows), default=None), "verdict": "used" if rows else "unused", "source": "usage_logs/2026-12.jsonl"}, ensure_ascii=False)


@tool
def check_data_flow(service_id: str) -> str:
    """Inspect last successful backup and failures. The 2c variant represents an interrupted backup."""
    variant = os.environ.get("SUBGUARD_VARIANT") == "2c"
    path = data_dir() / "variants" / "2c" / "usage.jsonl" if variant else data_dir() / "usage_logs" / "2026-12.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    own = [r for r in rows if r["service_id"] == service_id]
    successes = [r for r in own if r["action"] == "backup_success"]
    failures = [r for r in own if r["action"] == "backup_failed"]
    last = max(successes, key=lambda r: r["at"]) if successes else None
    gap = (today() - date.fromisoformat(last["at"][:10])).days if last else None
    return json.dumps({"service_id": service_id, "last_success_at": last["at"] if last else None, "gap_days": gap, "covers": last.get("covers", ["사진 보관함", "문서"]) if last else [], "verdict": "broken" if failures and (not last or failures[-1]["at"] > last["at"]) else "ok" if last else "no_data", "failure_reason": failures[-1].get("reason") if failures else None}, ensure_ascii=False)


@tool
def fetch_policy_terms(service_id: str, topic: str = "cancel") -> str:
    """Read a local policy snapshot for cancel/refund/recovery. Never infer missing terms."""
    filename = {"icloud-200": "apple", "youtube-premium": "google-play"}.get(service_id, service_id)
    path = data_dir() / "policies" / f"{filename}.md"
    if not path.exists():
        return json.dumps({"found": False, "missing": str(path.relative_to(data_dir()))}, ensure_ascii=False)
    snapshot = _snapshot(path)
    terms = snapshot["topics"].get(topic)
    if not terms:
        return json.dumps({"found": False, "missing": f"{filename}: {topic}"}, ensure_ascii=False)
    return json.dumps({"found": True, **terms, "source": str(path.relative_to(data_dir())), "source_url": snapshot["source_url"], "captured_at": snapshot["captured_at"], "stale": (today() - date.fromisoformat(snapshot["captured_at"])).days > 30}, ensure_ascii=False)


@tool
def notify_user(message: str, buttons: list[str] | None = None) -> str:
    """Write a concise notification to notifications.jsonl. At most three lines."""
    if len(message.splitlines()) > 3:
        return json.dumps({"status": "refused", "error": "알림은 3줄 이내여야 합니다."}, ensure_ascii=False)
    path = data_dir() / "notifications.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": today().isoformat(), "message": message, "buttons": buttons or []}, ensure_ascii=False) + "\n")
    return json.dumps({"status": "notified", "path": str(path.relative_to(data_dir()))}, ensure_ascii=False)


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
