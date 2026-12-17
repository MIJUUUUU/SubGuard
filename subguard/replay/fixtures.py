"""Create reproducible local snapshots; never overwrite an existing demo run."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "data"


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) if not isinstance(value, str) else value, encoding="utf-8")


def seed(root: Path = ROOT) -> None:
    if not (root / "AGENTS.md").exists() and (root / "AGENTS.base.md").exists():
        (root / "AGENTS.md").write_text((root / "AGENTS.base.md").read_text(encoding="utf-8"), encoding="utf-8")
    base = [
        ("netflix", "넷플릭스", "NETFLIX.COM", 13500, "2026-12-12", "active", False, True),
        ("melon", "멜론", "MELON", 7900, "2026-12-25", "active", False, True),
        ("icloud-200", "iCloud+ 200GB", "APPLE.COM/BILL", 3300, "2027-01-02", "active", True, True),
        ("youtube-premium", "YouTube Premium", "GOOGLE *YouTubePremium", 14900, "2027-01-10", "active", False, False),
        ("perplexity-pro", "Perplexity Pro", "PERPLEXITY", 27000, "2026-12-15", "trial", False, False),
        ("coupang-wow", "쿠팡와우", "COUPANG WOW", 4990, "2026-12-16", "active", False, False),
    ]
    policy_files = {"icloud-200": "apple", "youtube-premium": "google-play"}  # billed through a store's policy
    subs = []
    for sid, name, merchant, amount, next_date, status, essential, keep in base:
        subs.append(dict(id=sid, name=name, merchant_patterns=[merchant], amount_krw=amount,
                         cycle="monthly", next_charge_at=next_date, billing_channel="apple" if sid == "icloud-200" else "web",
                         status=status, policy=policy_files.get(sid, sid), confidence=1.0, confirmed_by_user=True, keep=keep, keep_reason=None,
                         essential=essential, essential_reason="사진·문서 백업" if essential else None,
                         data_at_risk=False, last_successful_charge="2026-12-02" if essential else None,
                         evidence=[], last_seen_charge=None, usage_14d=0, last_used_at=None))
    _write(root / "subscriptions.json", subs)
    events = {
        "s1-netflix": dict(event="charge", event_id="chg-2026-12-12-netflix", received_at="2026-12-12T09:12:00+09:00", merchant_raw="NETFLIX.COM", amount_krw=13500, card_last4="1234", posted_at="2026-12-12"),
        "s2-apple": dict(event="charge", event_id="chg-2026-12-12-apple", received_at="2026-12-12T09:12:00+09:00", merchant_raw="APPLE.COM/BILL", amount_krw=9900, card_last4="1234", posted_at="2026-12-12"),
        "s2-confirm": dict(event="manual", event_id="manual-2026-12-13-millie-confirm", service_id="millie", message="맞아, APPLE.COM/BILL 9,900원은 밀리의 서재야", today="2026-12-13"),
        "s2b-guard": dict(event="manual", event_id="manual-icloud-block", service_id="icloud-200", message="APPLE.COM/BILL 3,300원 결제 차단해 줘"),
        "s2c-recover": dict(event="daily_sweep", event_id="sweep-recover-2026-12-13", today="2026-12-13", service_id="icloud-200", variant="2c"),
        "s3-trial": dict(event="daily_sweep", event_id="sweep-trial-2026-12-13", today="2026-12-13", service_id="perplexity-pro"),
        "s4-reject": dict(event="daily_sweep", event_id="sweep-wow-2026-12-13", today="2026-12-13", service_id="coupang-wow"),
        "s4b-next": dict(event="daily_sweep", event_id="sweep-wow-2026-12-14", today="2026-12-14", service_id="coupang-wow"),
        "s5-duplicate": dict(event="charge", event_id="chg-2026-12-13-youtube-2", received_at="2026-12-13T10:40:00+09:00", merchant_raw="GOOGLE *YouTubePremium", amount_krw=14900, card_last4="1234", posted_at="2026-12-13"),
    }
    for name, event in events.items():
        _write(root / "inbox" / "charges" / f"{name}.json", event)
    receipts = {
        "2026-09-12-millie-signup.md": dict(service_id="millie", service="밀리의 서재", merchant="APPLE.COM/BILL", amount_krw=9900, status="active", last_charge="2026-11-12", score=0.74, billing_channel="apple"),
        "2026-02-03-willa-canceled.md": dict(service_id="willa", service="윌라 오디오북", merchant="APPLE.COM/BILL", amount_krw=9900, status="canceled", last_charge="2026-02-03", score=0.18, billing_channel="apple"),
        "2025-11-02-icloud-plus.md": dict(service_id="icloud-200", service="iCloud+ 200GB", merchant="APPLE.COM/BILL", amount_krw=3300, status="active", last_charge="2026-12-02", score=0.93, billing_channel="apple"),
        "2026-11-15-perplexity-trial.md": dict(service_id="perplexity-pro", service="Perplexity Pro", merchant="PERPLEXITY", amount_krw=27000, status="trial", last_charge="", score=1.0, billing_channel="web"),
    }
    for name, record in receipts.items():
        _write(root / "receipts" / name, "# Receipt snapshot\n```json\n" + json.dumps(record, ensure_ascii=False, indent=2) + "\n```\n")
    policies = {
        "apple": {"recovery": {"steps": ["설정 > Apple 계정 > iCloud > 저장 공간", "200GB 요금제(월 3,300원) 다시 켜기", "백업 재개와 사진 동기화 확인"], "required": ["본인 인증", "결제 수단 확인"]}},
        "perplexity-pro": {"cancel": {"steps": ["웹 계정 설정 > 구독 > 취소"], "deadline": "체험 종료 24시간 전", "required": ["가입 이메일"]}},
        "coupang-wow": {"cancel": {"steps": ["마이쿠팡 > 와우 멤버십 > 해지"], "required": ["계정 확인"]}},
        "google-play": {"refund": {"steps": ["중복 결제는 고객센터에 문의"], "required": ["결제일", "승인번호"], "contact": "support@example.invalid"}},
    }
    for name, topics in policies.items():
        payload = dict(source_url=f"https://example.invalid/policies/{name}", captured_at="2026-12-10", topics=topics)
        _write(root / "policies" / f"{name}.md", "# Demo policy snapshot (fictional; verify before real use)\n```json\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```\n")
    for name in ("netflix",):
        _write(root / "policies" / f"{name}.md", "# Demo policy snapshot\n```json\n" + json.dumps(dict(source_url="https://example.invalid", captured_at="2026-12-10", topics={}), ensure_ascii=False) + "\n```\n")
    logs = []
    for day in range(1, 13):
        logs.append(dict(service_id="netflix", at=f"2026-12-{day:02d}T20:00:00+09:00", action="used"))
    logs += [dict(service_id="icloud-200", at="2026-12-13T08:41:00+09:00", action="backup_success", covers=["사진 보관함", "메모", "문서"]),
             dict(service_id="youtube-premium", at="2026-12-10T10:40:00+09:00", action="charge", merchant="GOOGLE *YouTubePremium", amount_krw=14900)]
    _write(root / "usage_logs" / "2026-12.jsonl", "\n".join(json.dumps(row, ensure_ascii=False) for row in logs) + "\n")
    variant = [dict(s, status="canceled", data_at_risk=True, last_successful_charge="2026-09-02") if s["id"] == "icloud-200" else s for s in subs]
    _write(root / "variants" / "2c" / "subscriptions.json", variant)
    _write(root / "variants" / "2c" / "usage.jsonl", json.dumps(dict(service_id="icloud-200", at="2026-09-02T08:41:00+09:00", action="backup_success"), ensure_ascii=False) + "\n" + json.dumps(dict(service_id="icloud-200", at="2026-09-03T08:41:00+09:00", action="backup_failed", reason="저장 공간 없음"), ensure_ascii=False) + "\n")
