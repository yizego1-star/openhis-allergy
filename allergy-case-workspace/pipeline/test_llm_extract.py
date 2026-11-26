import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import llm_extract as llm
import ocr_pipeline as intake


class ModelStageTests(unittest.TestCase):
    def test_replaced_page_record_is_archived(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "doc-001-p001.json"
            output.write_text('{"old": true}', encoding="utf-8")
            llm.archive_page_record(output)
            self.assertFalse(output.exists())
            self.assertEqual((output.parent / "history" / "doc-001-p001.attempt-001.json").read_text(),
                             '{"old": true}')

    def test_parse_json_and_exact_source_validation(self):
        page = {"page_id": "doc-001-p001", "raw_mmd": "主诉：鼻塞三年", "image_refs": []}
        result = llm.parse_json_content('```json\n{"page_id":"doc-001-p001","page_kind":"clinical",'
                                        '"patient_mentions":[],"events":[],"uncertain_items":[],'
                                        '"residual_text":[{"reason":"not assigned","source_text":"主诉：鼻塞三年"}],'
                                        '"image_review_needed":false}\n```')
        self.assertEqual(llm.validate_page_result(result, page), [])
        result["residual_text"][0]["source_text"] = "不存在的文本"
        self.assertIn("residual_text[0] needs an exact source_text on this page",
                      llm.validate_page_result(result, page))

    def test_event_data_must_be_supported_by_its_quote(self):
        page = {"page_id": "doc-001-p001", "raw_mmd": "肺功能检查\nFEV1 3.57 L", "image_refs": []}
        result = {"page_id": page["page_id"], "page_kind": "clinical", "patient_mentions": [],
                  "events": [{"event_type": "test", "source_text": "肺功能检查",
                              "data": {"name": "肺功能检查", "FEV1": 3.57}}],
                  "uncertain_items": [], "residual_text": [], "image_review_needed": False}
        self.assertTrue(any("absent from source_text" in error
                            for error in llm.validate_page_result(result, page)))
        result["events"][0]["source_text"] = page["raw_mmd"]
        self.assertEqual(llm.validate_page_result(result, page), [])
        self.assertTrue(llm.value_supported_by_quote("第一项\n第二项", "第一项\n\n第二项"))

    def test_fake_api_extracts_and_merges_without_secret_in_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "ocr"
            source.mkdir()
            (source / "sample.mmd").write_text("姓名：测试甲\n主诉：鼻塞三年\n", encoding="utf-8")
            intake.ingest(argparse.Namespace(case_id="case-test", patient_label="测试甲",
                                             source=[str(source)], output=str(root / "patients")))
            case = root / "patients" / "case-test"
            env_file = root / ".env.local"
            env_file.write_text("LLM_API_KEY=sample-secret-for-test\nLLM_BASE_URL=https://example.test/v1\n"
                                "LLM_MODEL=test-model\n", encoding="utf-8")
            result = {"page_id": "doc-001-p001", "page_kind": "clinical", "patient_mentions": [],
                      "events": [{"event_type": "clinical_note", "occurred_at": None,
                                  "date_status": "unknown", "source_text": "主诉：鼻塞三年",
                                  "data": {"complaint": "鼻塞三年"}, "uncertain": False}],
                      "uncertain_items": [], "residual_text": [], "image_review_needed": False}
            response = {"choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}]}
            args = argparse.Namespace(case=str(case), env_file=str(env_file), limit=1, include_images=False,
                                      token_parameter="max_completion_tokens", max_output_tokens=1000, timeout=5)
            with patch.object(llm, "request_chat", return_value=response) as fake_request:
                self.assertEqual(llm.extract(args), 0)
                self.assertEqual(fake_request.call_count, 1)
                self.assertEqual(llm.extract(args), 0)
                self.assertEqual(fake_request.call_count, 1)
            saved = (case / "model_pages" / "doc-001-p001.json").read_text(encoding="utf-8")
            self.assertNotIn("sample-secret-for-test", saved)
            self.assertEqual(llm.merge(argparse.Namespace(case=str(case))), 0)
            draft = intake.read_json(case / "model_draft.json")
            self.assertEqual(draft["events"][0]["review_status"], "pending")
            self.assertEqual(draft["events"][0]["source_refs"], ["doc-001-p001"])


if __name__ == "__main__":
    unittest.main()
