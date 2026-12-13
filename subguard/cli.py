"""Repeatable scenario CLI with JSON traces and real approval interruptions."""
import argparse
import json
import os
import shutil
from datetime import date
from pathlib import Path

from .approval import run_approval
from .fixtures import ROOT, seed
from .config import load_env
from .tools import (search_receipts, get_usage_stats, check_data_flow,
                    fetch_policy_terms, notify_user)

SCENARIOS = ["s1-netflix", "s2-apple", "s2-confirm", "s2b-guard", "s2c-recover", "s3-trial", "s4-reject", "s4b-next", "s5-duplicate"]


def preferences(root: Path) -> dict:
    result = {}
    for line in (root / "AGENTS.md").read_text(encoding="utf-8").splitlines():
        cells = [x.strip() for x in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0].startswith("`"):
            key = cells[0].strip("`")
            raw = cells[1]
            try:
                result[key] = float(raw) if "." in raw else int(raw)
            except ValueError:
                result[key] = raw.lower() == "true" if raw.lower() in ("true", "false") else raw
    return result


def load_subs(root: Path) -> list[dict]:
    return json.loads((root / "subscriptions.json").read_text(encoding="utf-8"))


def save_subs(root: Path, subs: list[dict]) -> None:
    (root / "subscriptions.json").write_text(json.dumps(subs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def call(trace: dict, tool, **kwargs) -> dict:
    result = json.loads(tool.invoke(kwargs))
    trace["tool_calls"].append({"name": tool.name, "args": kwargs, "result": result})
    return result


def notify(trace: dict, message: str) -> None:
    call(trace, notify_user, message=message)


def trace_save(root: Path, name: str, trace: dict) -> None:
    folder = root / "traces"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(trace, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    day = trace["input"].get("today", trace["input"].get("posted_at", os.environ.get("DEMO_TODAY", "2026-12-13")))
    path = root / "decisions" / f"{day}.md"
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps({"scenario": name, "event_id": trace["input"]["event_id"], "service_id": trace.get("service_id"), "decision": trace["decision"], "reason": trace["reason"]}, ensure_ascii=False) + "\n")


def memory_keep(root: Path, reason: str) -> None:
    path = root / "AGENTS.md"
    text = path.read_text(encoding="utf-8")
    keep = f"| 쿠팡와우 | {reason} | – | 2026-12-13 |\n"
    reject = f"| 2026-12-13 | 쿠팡와우 | 해지 요청 | {reason} | 무기한 (지키는 서비스로 승격) |\n"
    heading4 = "- **필수** 표시는"
    heading5 = "- 거절을 받으면"
    if keep not in text:
        text = text.replace(heading4, keep + "\n" + heading4, 1)
    if reject not in text:
        text = text.replace(heading5, reject + "\n" + heading5, 1)
    path.write_text(text, encoding="utf-8")


def run_one(name: str, root: Path = ROOT) -> dict:
    seed(root)
    os.environ["SUBGUARD_DATA"] = str(root.resolve())
    os.environ.setdefault("DEMO_TODAY", "2026-12-13")
    event = json.loads((root / "inbox" / "charges" / f"{name}.json").read_text())
    prefs = preferences(root)
    subs = load_subs(root)
    by_id = {s["id"]: s for s in subs}
    trace = {"scenario": name, "input": event, "preferences_source": "AGENTS.md#3", "tool_calls": [], "evidence": [], "decision": None, "reason": None, "action": None}
    amount = event.get("amount_krw", 0)
    if name == "s1-netflix":
        s = by_id["netflix"]
        usage = call(trace, get_usage_stats, service_id="netflix", days=prefs["silence_usage_lookback_days"])
        s.update(last_seen_charge=event["posted_at"], next_charge_at="2027-01-12", usage_14d=usage["count"], last_used_at=usage["last_used_at"])
        trace.update(service_id=s["id"], decision="SILENT", reason="SILENT_KNOWN_ACTIVE", evidence=[usage["source"], "subscriptions.json"])
        assert usage["count"] >= prefs["silence_min_usage_count"] and amount == s["amount_krw"]
    elif name == "s2-apple":
        found = call(trace, search_receipts, query="APPLE.COM/BILL 9900")
        best = max(found["candidates"], key=lambda c: c["score"])
        assert best["score"] < prefs["id_confidence_threshold"]
        s = dict(id="millie", name=best["service"], merchant_patterns=[event["merchant_raw"]], amount_krw=amount,
                 cycle="monthly", next_charge_at="2027-01-12", billing_channel="apple", status="pending_confirmation",
                 confidence=best["score"], confirmed_by_user=False, keep=False, keep_reason=None, essential=False,
                 essential_reason=None, data_at_risk=False, last_seen_charge=event["posted_at"], usage_14d=0,
                 evidence=[best["source"]])
        subs.append(s)
        trace.update(service_id="millie", decision="ASK", reason="UNKNOWN_CHARGE", evidence=[c["source"] for c in found["candidates"]])
        if amount >= prefs["notify_min_amount_krw"]:
            notify(trace, f"APPLE.COM/BILL {amount:,}원은 밀리의 서재로 보입니다(가입 9/12, 신뢰도 {best['score']}). 맞나요?")
        trace["confirmation"] = "pending; use manual confirmation in a later run"
    elif name == "s2-confirm":
        s = by_id["millie"]
        assert s["status"] == "pending_confirmation" and "밀리의 서재" in event["message"]
        s.update(status="active", confirmed_by_user=True, confidence=1.0)
        memory = root / "AGENTS.md"
        content = memory.read_text(encoding="utf-8")
        fact = "| 2026-12-13 | `APPLE.COM/BILL` 9,900원 = **밀리의 서재** (사용자가 직접 확인) | 사용자 확인 |\n"
        if fact not in content:
            content = content.replace("- 추정과 확인을 구분해서 적는다.", fact + "\n- 추정과 확인을 구분해서 적는다.", 1)
            memory.write_text(content, encoding="utf-8")
        trace.update(service_id="millie", decision="SILENT", reason="USER_CONFIRMED_IDENTITY", evidence=["receipts/2026-09-12-millie-signup.md", "AGENTS.md#6"], action="ledger confirmed; future matching charges need no question")
    elif name == "s2b-guard":
        s = by_id["icloud-200"]
        found = call(trace, search_receipts, query="APPLE.COM/BILL 3300")
        flow = call(trace, check_data_flow, service_id=s["id"])
        assert s["essential"] and found["candidates"][0]["score"] >= prefs["id_confidence_threshold"]
        notify(trace, f"iCloud+ 200GB 월 {s['amount_krw']:,}원을 끊으면 사진·문서 백업이 멈춥니다.\n마지막 정상 백업 {flow['last_success_at']}; 현재 공백 {flow['gap_days']}일입니다.\n무료 5GB로 내리면 월 {s['amount_krw']:,}원 절약할 수 있습니다. 실제 차단은 직접 하셔야 합니다.")
        trace.update(service_id=s["id"], decision="GUARD", reason="ESSENTIAL_AT_RISK", evidence=["receipts/2025-11-02-icloud-plus.md", "usage_logs/2026-12.jsonl", "AGENTS.md#4"], action="no block or cancellation tool")
    elif name == "s2c-recover":
        os.environ["SUBGUARD_VARIANT"] = "2c"
        try:
            variant = json.loads((root / "variants" / "2c" / "subscriptions.json").read_text())
            s = next(x for x in variant if x["id"] == "icloud-200")
            flow = call(trace, check_data_flow, service_id=s["id"])
            policy = call(trace, fetch_policy_terms, service_id=s["id"], topic="recovery")
            assert flow["verdict"] == "broken" and policy["found"]
            notify(trace, f"{flow['gap_days']}일째 iCloud 백업이 멈춰 있습니다(월 {s['amount_krw']:,}원).\n① {policy['steps'][0]} ② {policy['steps'][1]}\n③ {policy['steps'][2]}. 결제 수단 확인은 직접 하셔야 합니다.")
            trace.update(service_id=s["id"], decision="RECOVER", reason="BACKUP_GAP", evidence=["variants/2c/usage.jsonl", policy["source"]], action="recovery instructions; no payment action", variant_state=s)
        finally:
            os.environ.pop("SUBGUARD_VARIANT", None)
    elif name in ("s3-trial", "s4-reject"):
        sid = "perplexity-pro" if name == "s3-trial" else "coupang-wow"
        s = by_id[sid]
        days = prefs["silence_usage_lookback_days"] if name == "s3-trial" else prefs["unused_days"]
        usage = call(trace, get_usage_stats, service_id=sid, days=days)
        policy = call(trace, fetch_policy_terms, service_id=sid, topic="cancel")
        assert policy["found"]
        lead = (date.fromisoformat(s["next_charge_at"]) - date.fromisoformat(event["today"])).days
        assert usage["count"] == 0
        if name == "s3-trial":
            assert lead <= prefs["trial_lead_days"]
            trigger, choice, reason = "TRIAL_ENDING", "approve", "미사용 체험 종료"
        else:
            assert lead <= 3 and s["amount_krw"] >= prefs["unused_min_monthly_krw"]
            trigger, choice, reason = "UNUSED_RENEWAL", "reject", "배송 때문에 계속 쓸 거야"
        draft = root / "drafts" / f"2026-12-13-{sid}-cancel.md"
        draft.parent.mkdir(exist_ok=True)
        draft.write_text(f"# {s['name']} 해지 요청 초안\n{reason}. {policy['steps'][0]} 경로로 해지를 요청합니다.\n근거: {policy['source']}\n", encoding="utf-8")
        before = sorted(p.name for p in (root / "outbox").glob("*.json")) if (root / "outbox").exists() else []
        approval = run_approval("submit_cancellation", {"service_id": sid, "reason": reason}, choice, reason)
        after = sorted(p.name for p in (root / "outbox").glob("*.json")) if (root / "outbox").exists() else []
        trace["tool_calls"].append({"name": "submit_cancellation", "args": {"service_id": sid, "reason": reason}, "interrupt": approval["interrupt"], "resume": approval["resume"]})
        trace.update(service_id=sid, decision="ACT" if choice == "approve" else "REJECTED", reason=trigger if choice == "approve" else "user rejected: " + reason,
                     evidence=[policy["source"], usage["source"], str(draft.relative_to(root))], approval=approval, outbox_before=before, outbox_after=after)
        if choice == "approve":
            assert len(after) == len(before) + 1
            s["status"] = "canceled"
            trace["savings_krw"] = s["amount_krw"]
            trace["action"] = "cancellation recorded"
        else:
            assert after == before
            s.update(keep=True, keep_reason=reason)
            memory_keep(root, reason)
            trace["memory_update"] = "AGENTS.md §4, §5"
            trace["action"] = "none; rejection remembered"
    elif name == "s4b-next":
        s = by_id["coupang-wow"]
        assert s["keep"] and "쿠팡와우" in (root / "AGENTS.md").read_text()
        trace.update(service_id=s["id"], decision="SILENT", reason="SILENT_KEEP_SERVICE", evidence=["AGENTS.md#4", "subscriptions.json"], action="no notification")
    elif name == "s5-duplicate":
        s = by_id["youtube-premium"]
        rows = [json.loads(x) for x in (root / "usage_logs" / "2026-12.jsonl").read_text().splitlines()]
        earlier = [r for r in rows if r["action"] == "charge" and r.get("merchant") == event["merchant_raw"] and r.get("amount_krw") == amount]
        assert earlier and amount >= prefs["refund_inquiry_min_krw"]
        policy = call(trace, fetch_policy_terms, service_id=s["id"], topic="refund")
        assert policy["found"]
        subject = f"[환불 요청] {event['posted_at']} YouTube Premium 중복 결제"
        body = f"{event['posted_at']}에 {amount:,}원 중복 결제를 확인했습니다. 환불 검토를 요청드립니다. 승인번호는 확인 후 제공하겠습니다. 근거: {policy['source']}"
        draft = root / "drafts" / "2026-12-13-youtube-refund.md"
        draft.parent.mkdir(exist_ok=True)
        draft.write_text(subject + "\n\n" + body + "\n", encoding="utf-8")
        before = sorted(p.name for p in (root / "outbox").glob("*.json"))
        args = {"to": policy["contact"], "subject": subject, "body": body}
        approval = run_approval("send_email", args, "approve")
        after = sorted(p.name for p in (root / "outbox").glob("*.json"))
        assert len(after) == len(before) + 1
        trace["tool_calls"].append({"name": "send_email", "args": args, "interrupt": approval["interrupt"], "resume": approval["resume"]})
        trace.update(service_id=s["id"], decision="ACT", reason="DUPLICATE_CHARGE", evidence=[policy["source"], "usage_logs/2026-12.jsonl", str(draft.relative_to(root))], approval=approval, outbox_before=before, outbox_after=after, action="refund inquiry recorded; refund not confirmed")
    save_subs(root, subs)
    trace_save(root, name, trace)
    return trace


def reset(root: Path = ROOT) -> None:
    for name in ("subscriptions.json", "notifications.jsonl"):
        (root / name).unlink(missing_ok=True)
    for name in ("outbox", "drafts", "decisions", "traces"):
        shutil.rmtree(root / name, ignore_errors=True)
    (root / "AGENTS.md").write_text((root / "AGENTS.base.md").read_text(), encoding="utf-8")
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
        print(f"{name}: {result['decision']} ({result['reason']})")
    print(f"Traces: {ROOT / 'traces'}")


if __name__ == "__main__":
    main()
