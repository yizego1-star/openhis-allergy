import argparse
import json
import tempfile
import unittest
from pathlib import Path

import ocr_pipeline as pipeline


class PipelineTests(unittest.TestCase):
    def test_page_split_ignores_trailing_empty_page_and_preserves_text(self):
        text = "第一页\n<--- Page Split --->\n第二页\n<--- Page Split --->\n"
        self.assertEqual(pipeline.pages_of(text), ["第一页\n", "第二页\n"])

    def test_ingest_keeps_all_files_and_flags_missing_image(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "one OCR document"
            (source / "images").mkdir(parents=True)
            (source / "sample.mmd").write_text(
                "姓名：测试\n![](images/0_0.jpg)\n![](images/0_1.jpg)\n<--- Page Split --->\n第二页\n",
                encoding="utf-8",
            )
            (source / "sample_det.mmd").write_text(
                "<|ref|>text<|/ref|><|det|>[[1,2,3,4]]<|/det|>\n姓名：测试\n"
                "<--- Page Split --->\n<|ref|>text<|/ref|><|det|>[[1,2,3,4]]<|/det|>\n第二页",
                encoding="utf-8",
            )
            (source / "images" / "0_0.jpg").write_bytes(b"image bytes")
            (source / "run.log").write_text("test log\n", encoding="utf-8")
            patient_root = root / "patients"
            args = argparse.Namespace(case_id="case-x", patient_label="测试", source=[str(source)], output=str(patient_root))
            self.assertEqual(pipeline.ingest(args), 0)
            case = patient_root / "case-x"
            manifest = json.loads((case / "manifest.json").read_text(encoding="utf-8"))
            evidence = json.loads((case / "evidence_pages.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["page_count"], 2)
            self.assertEqual(len(manifest["documents"][0]["assets"]), 4)
            self.assertEqual([issue["code"] for issue in manifest["issues"]],
                             ["layout_pdf_missing", "referenced_image_missing"])
            self.assertEqual(evidence["pages"][0]["det_blocks"][0]["text"], "姓名：测试")
            self.assertEqual(pipeline.verify(argparse.Namespace(case=str(case))), 0)
            (case / "source" / "doc-001" / "run.log").write_text("changed\n", encoding="utf-8")
            self.assertEqual(pipeline.verify(argparse.Namespace(case=str(case))), 1)

    def test_identity_conflicts_are_review_items(self):
        pages = [
            {"page_id": "doc-001-p001", "raw_mmd": "姓名：张甲乙 出生日期：2000-01-02"},
            {"page_id": "doc-001-p002", "raw_mmd": "姓名：张甲丙 出生年月：2000.1.3"},
        ]
        issues = pipeline.candidate_conflict_issues(pages)
        self.assertEqual([issue["code"] for issue in issues],
                         ["conflicting_name_candidates", "conflicting_birth_date_candidates"])

    def test_ready_gate_requires_exact_source_quote_and_page_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "ocr"
            source.mkdir()
            (source / "sample.mmd").write_text("姓名：测试甲\n主诉：鼻塞三年\n", encoding="utf-8")
            args = argparse.Namespace(case_id="case-y", patient_label="测试甲", source=[str(source)],
                                      output=str(root / "patients"))
            pipeline.ingest(args)
            case = root / "patients" / "case-y"
            manifest = pipeline.read_json(case / "manifest.json")
            draft = pipeline.read_json(case / "clinical_draft.json")
            draft["patient"] = {"identity_status": "verified", "name": "测试甲",
                                "identity_source_refs": ["doc-001-p001"], "identifiers": []}
            draft["events"] = [{"event_id": "evt-001", "event_type": "clinical_note",
                                "occurred_at": None, "date_status": "unknown", "data": {"complaint": "鼻塞三年"},
                                "source_text": "主诉：鼻塞三年", "source_refs": ["doc-001-p001"],
                                "review_status": "verified"}]
            draft["page_dispositions"] = [{"page_id": "doc-001-p001", "status": "reviewed",
                                           "kind": "clinical", "event_ids": ["evt-001"], "review_notes": None}]
            draft["issue_reviews"] = [{"issue_index": index, "status": "reviewed", "resolution": "source checked"}
                                      for index in range(len(manifest["issues"]))]
            pipeline.write_json(case / "clinical_draft.json", draft)
            self.assertEqual(pipeline.check_draft(argparse.Namespace(case=str(case), draft=None, ready=True)), 0)
            draft["events"][0]["source_text"] = "原文不存在的句子"
            pipeline.write_json(case / "clinical_draft.json", draft)
            self.assertEqual(pipeline.check_draft(argparse.Namespace(case=str(case), draft=None, ready=True)), 1)


if __name__ == "__main__":
    unittest.main()
