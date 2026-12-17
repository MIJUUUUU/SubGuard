"""Scenario replay and personalization checks. Run: .venv/bin/python -m unittest discover tests"""
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from subguard import memory
from subguard.backend import GuardedBackend
from subguard.cli import SCENARIOS, SCRIPTED_DECISIONS, monthly_total, load_subs, reset, run_one

DATA = Path(__file__).resolve().parent.parent / "data"
INPUTS = ("AGENTS.base.md", "inbox", "receipts", "policies", "usage_logs", "variants")


class Sandbox(unittest.TestCase):
    """Each test runs on a fresh copy of the demo inputs, never on data/."""

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("SUBGUARD_DATA", "DEMO_TODAY", "SUBGUARD_VARIANT")}
        self.root = Path(tempfile.mkdtemp(prefix="subguard-"))
        for name in INPUTS:
            source = DATA / name
            (shutil.copytree if source.is_dir() else shutil.copy)(source, self.root / name)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        for key, value in self._env.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)

    def edit_memory(self, old: str, new: str):
        path = self.root / "AGENTS.base.md"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, old)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def run_until(self, last: str) -> dict:
        reset(self.root)
        for name in SCENARIOS[: SCENARIOS.index(last) + 1]:
            result = run_one(name, self.root)
        return result

    def outbox(self) -> list[str]:
        folder = self.root / "outbox"
        return sorted(p.name for p in folder.glob("*.json")) if folder.exists() else []


class BaselineTest(Sandbox):
    def test_all_scenarios(self):
        reset(self.root)
        got = {name: run_one(name, self.root) for name in SCENARIOS}
        expected = {
            "s1-netflix": ("SILENT", "SILENT_KNOWN_ACTIVE"), "s2-apple": ("ASK", "UNKNOWN_CHARGE"),
            "s2-confirm": ("SILENT", "USER_CONFIRMED_IDENTITY"), "s2b-guard": ("GUARD", "ESSENTIAL_AT_RISK"),
            "s2c-recover": ("RECOVER", "BACKUP_GAP"), "s3-trial": ("ACT", "TRIAL_ENDING"),
            "s4-reject": ("ACT", "UNUSED_RENEWAL"), "s4b-next": ("SILENT", "SILENT_KEEP_SERVICE"),
            "s5-duplicate": ("ACT", "DUPLICATE_CHARGE"),
        }
        self.assertEqual({k: (v["decision"], v["reason"]) for k, v in got.items()}, expected)
        self.assertEqual(got["s3-trial"]["outcome"], "approved")
        self.assertEqual(got["s4-reject"]["outcome"], "rejected")
        self.assertEqual(monthly_total(load_subs(self.root)), 54490)
        self.assertEqual(sorted(self.outbox()), ["send_email-001.json", "submit_cancellation-001.json"])

    def test_rejection_rows_stay_inside_tables(self):
        self.run_until("s4-reject")
        text = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("쿠팡와우", memory.protected_services(text))
        self.assertIn("쿠팡와우", memory.declined_services(text))
        self.assertNotIn("|\n\n| 쿠팡와우", text)


class PersonalizationTest(Sandbox):
    """AGENTS.md 'E1–E5': one line of memory changes the decision."""

    def test_e1_keep_service_silences_unused_renewal(self):
        path = self.root / "AGENTS.base.md"
        path.write_text(memory.append_row(path.read_text(encoding="utf-8"), 4, "| 쿠팡와우 | 배송 | – | 2026-12-13 |"), encoding="utf-8")
        result = self.run_until("s4-reject")
        self.assertEqual((result["decision"], result["reason"]), ("SILENT", "SILENT_KEEP_SERVICE"))
        self.assertIn("12/16", result["action"])
        self.assertEqual(self.outbox(), ["submit_cancellation-001.json"])  # only s3's approved trial cancellation

    def test_e2_notify_minimum_silences_small_unknown_charge(self):
        self.edit_memory("| `notify_min_amount_krw` | 1000 |", "| `notify_min_amount_krw` | 10000 |")
        result = self.run_until("s2-apple")
        self.assertEqual((result["decision"], result["reason"]), ("SILENT", "SILENT_BY_THRESHOLD"))
        self.assertFalse((self.root / "notifications.jsonl").exists())
        millie = next(s for s in load_subs(self.root) if s["id"] == "millie")
        self.assertEqual(millie["status"], "pending_confirmation")

    def test_e3_refund_minimum_holds_inquiry(self):
        self.edit_memory("| `refund_inquiry_min_krw` | 5000 |", "| `refund_inquiry_min_krw` | 20000 |")
        result = self.run_until("s5-duplicate")
        self.assertEqual((result["decision"], result["reason"]), ("HOLD", "REFUND_BELOW_MIN"))
        self.assertFalse(any(name.startswith("send_email") for name in self.outbox()))

    def test_e4_longer_trial_lead_logs_late_intervention(self):
        self.edit_memory("| `trial_lead_days` | 2 |", "| `trial_lead_days` | 5 |")
        result = self.run_until("s3-trial")
        self.assertEqual(result["decision"], "ACT")
        self.assertEqual((result["should_have_intervened_at"], result["late_by_days"]), ("2026-12-10", 3))

    def test_e5_unmarked_essential_reproduces_the_accident(self):
        self.edit_memory("| **필수** | 2026-11-20 |", "| – | 2026-11-20 |")
        result = self.run_until("s2b-guard")
        self.assertEqual((result["decision"], result["reason"], result["outcome"]), ("ACT", "USER_CANCEL_REQUEST", "pending"))
        self.assertEqual(self.outbox(), [])

    def test_e5_approved_cancel_of_essential_is_refused_by_tool(self):
        self.edit_memory("| **필수** | 2026-11-20 |", "| – | 2026-11-20 |")
        with mock.patch.dict(SCRIPTED_DECISIONS, {"s2b-guard": {"type": "approve"}}):
            result = self.run_until("s2b-guard")
        self.assertEqual(result["outcome"], "tool_refused")
        self.assertEqual(self.outbox(), [])


class GuardedBackendTest(Sandbox):
    def setUp(self):
        super().setUp()
        reset(self.root)
        self.backend = GuardedBackend(root_dir=str(self.root), virtual_mode=True)
        self.memory = (self.root / "AGENTS.md").read_text(encoding="utf-8")

    def test_threshold_change_refused(self):
        result = self.backend.edit("/AGENTS.md", "| `refund_inquiry_min_krw` | 5000 |", "| `refund_inquiry_min_krw` | 1 |")
        self.assertIsNotNone(result.error)
        self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), self.memory)

    def test_overwrite_memory_refused(self):
        self.assertIsNotNone(self.backend.write("/AGENTS.md", "# empty").error)

    def test_row_appended_to_section_6_allowed(self):
        last = "| 2026-09 | `APPLE.COM/BILL` 을 모르고 카드 결제를 차단 → **그게 iCloud+였고 사진·문서 백업이 멈춤** → 며칠 뒤 재구독 | 사용자 경험 (본인이 알려 줌) |"
        row = "| 2026-12-17 | 테스트 사실 | 사용자 확인 |"
        result = self.backend.edit("/AGENTS.md", last, last + "\n" + row)
        self.assertIsNone(result.error)
        self.assertIn(row, (self.root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_row_appended_to_section_3_refused(self):
        anchor = "| `warn_before_cancel` | true | 어떤 해지든 승인 카드보다 먼저 \"무엇이 멈추는지\"를 확인 |"
        self.assertIsNotNone(self.backend.edit("/AGENTS.md", anchor, anchor + "\n| `x` | 1 | x |").error)

    def test_evidence_and_decisions_protected(self):
        self.assertIsNotNone(self.backend.write("/policies/apple.md", "fake").error)
        self.backend.write("/decisions/2026-12-17.md", "a\n")
        self.assertIsNone(self.backend.edit("/decisions/2026-12-17.md", "a\n", "a\nb\n").error)
        self.assertIsNotNone(self.backend.write("/decisions/2026-12-17.md", "rewritten\n").error)
        self.assertIsNotNone(self.backend.delete("/subscriptions.json").error)


if __name__ == "__main__":
    unittest.main()
