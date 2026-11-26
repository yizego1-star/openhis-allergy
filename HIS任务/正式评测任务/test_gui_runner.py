import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from gui_runner import read_bank, trace_summary
from 验收工具.m01_verify import check_followup


class M01FollowupTests(TestCase):
    def setUp(self):
        tasks, _ = read_bank()
        self.rule = tasks["M01"]["verification"]["required_document_fields"]["followup"]
        self.followup = "下次复诊核对晚间喷嚏频次和记录完整性。"
        self.inputs = {"clinical_material": {"本次门诊病历": {"下次复诊与随访安排": self.followup}}}

    def test_title_only_fails_and_saved_native_field_passes(self):
        field = {"type": "emrDataElement", "attrs": {"slotId": self.rule["native_slot_id"], "value": ""}}
        heading = {"type": "text", "text": "复诊安排与宣教" + self.followup}
        document = {"type": "doc", "content": [{"type": "paragraph", "content": [heading, field]}]}
        check = check_followup(document, self.rule, self.inputs)
        self.assertFalse(check["passed"])
        self.assertEqual(check["reason"], "empty_field")
        field["attrs"]["value"] = self.followup
        self.assertTrue(check_followup(document, self.rule, self.inputs)["passed"])

    def test_structured_field_requires_revisit_category_and_followup_key(self):
        structured = {"category": "note", "payload": {"followup": self.followup, "plan": self.followup}}
        document = {"allergyStructured": structured}
        self.assertFalse(check_followup(document, self.rule, self.inputs)["passed"])
        structured["category"] = "outpatient_revisit"
        self.assertTrue(check_followup(document, self.rule, self.inputs)["passed"])
        del structured["payload"]["followup"]
        self.assertFalse(check_followup(document, self.rule, self.inputs)["passed"])


class VisualMetricsTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.trace = Path(temporary.name) / "trace.jsonl"
        image = b"test screenshot fixture"
        (self.trace.parent / "frame.png").write_bytes(image)
        self.screenshot = {
            "action": "screenshot", "windowId": 10, "status": "returned",
            "artifact": "frame.png", "sha256": hashlib.sha256(image).hexdigest(),
        }
        self.events = [
            {"action": "start", "policy": "openhis-cu-visual-v2", "trace_schema": 2},
            self.screenshot.copy(),
            {"action": "pressKey", "windowId": 10, "frame_sequence": 2, "status": "dispatched"},
            self.screenshot.copy(),
            {"action": "end"},
        ]

    def metrics(self, readback=4, stopped_at=None):
        payloads = [
            {"task_id": "G03-CU", "run": "trace", "mode": "cu", "sequence": number,
             "at": f"2026-11-26T00:00:{number:02d}Z", **details}
            for number, details in enumerate(self.events, 1)
        ]
        self.trace.write_text("\n".join(map(json.dumps, payloads)), encoding="utf-8")
        return trace_summary(self.trace, "cu", "G03-CU", "2026-11-26T00:00:00Z", readback, stopped_at)

    def test_counts_visual_inputs_and_reports_blocked_calls_after_readback(self):
        self.events.insert(4, {"action": "getState", "status": "failed", "policy_blocked": True})
        result = self.metrics()
        self.assertEqual(result["gui_actions"], 1)
        self.assertEqual(result["observations"], 2)
        self.assertEqual(result["elapsed_seconds"], 4)
        self.assertEqual(result["policy_blocked_tool_calls"], 1)
        self.assertEqual(result["nonvisual_dispatch_sequences"], [])

    def test_late_nonvisual_call_invalidates_strict_completion(self):
        self.events.insert(4, {"action": "getState", "status": "returned"})
        with self.assertRaisesRegex(ValueError, "非视觉"):
            self.metrics()
        stopped = self.metrics(readback=None, stopped_at="2026-11-26T00:00:06Z")
        self.assertEqual(stopped["nonvisual_dispatch_sequences"], [5])

    def test_rejects_stale_readback_and_frame_for_wrong_window(self):
        with self.assertRaisesRegex(ValueError, "进一步 GUI 动作"):
            self.metrics(readback=2)
        self.events[2]["windowId"] = 20
        with self.assertRaisesRegex(ValueError, "前置截图"):
            self.metrics()

    def test_incomplete_run_requires_stop_time(self):
        self.events.pop()
        with self.assertRaisesRegex(ValueError, "未正常结束"):
            self.metrics()
        stopped = self.metrics(readback=None, stopped_at="2026-11-26T00:00:05Z")
        self.assertIsNone(stopped["final_readback_sequence"])
