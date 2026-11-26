import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core import ReviewStore, attention_display, attention_record_context, is_focused_review_required, is_optional_context, read_json, table_attention_context, write_json


class ReviewWorkflowTests(unittest.TestCase):
    def test_repaired_quality_flag_keeps_exact_record_and_row(self):
        path = self.root / 'patients/case-test/his_review_queue.json'
        queue = read_json(path)
        queue['manual_quality_flags'] = [
            {'page_id': 'doc-001-p001', 'focus': '旧提醒', 'reason': '旧版已替换', 'review_required': False},
            {'page_id': 'doc-001-p001', 'focus': '第4条 PEF', 'reason': 'PEF 待确认',
             'related_record_id': 'repair-record', 'table_row_index': 3, 'target_field': 'PEF'}]
        write_json(path, queue)
        task = next(t for t in self.store.tasks('case-test') if t['category'] == 'page')
        flags = [a for a in task['attention'] if a['kind'] == 'quality_gate']
        self.assertFalse(flags[0]['review_required'])
        self.assertEqual(flags[1]['related_record_id'], 'repair-record')
        self.assertEqual(flags[1]['table_row_index'], 3)
        self.assertEqual(flags[1]['target_field'], 'PEF')

    def test_focused_policy_keeps_patient_specific_uncertainty(self):
        self.assertFalse(is_focused_review_required({"review_origin": "residual_text",
                                                    "reason": "Page heading", "source_text": "检查结果"}))
        self.assertFalse(is_focused_review_required({"reason": "BMI value blank", "source_text": "BMI kg/m²"}))
        self.assertTrue(is_focused_review_required({"reason": "皮下注射剂量不完整", "source_text": "0.1 ml"}))
        self.assertTrue(is_focused_review_required({"reason": "其他症状 ☑ 但内容不完整", "source_text": "☑其他"}))

    def test_quality_gate_is_required_and_source_traceable(self):
        queue_path = self.root / "patients/case-test/his_review_queue.json"
        queue = read_json(queue_path)
        queue["manual_quality_flags"] = [{"page_id": "doc-001-p001",
                                          "focus": "核对真实注射剂量", "reason": "手写剂量 OCR 不可靠"}]
        write_json(queue_path, queue)
        task = next(task for task in self.store.tasks("case-test") if task["category"] == "page")
        gate = next(item for item in task["attention"] if item["id"] == "quality:0")
        self.assertTrue(gate["review_required"])
        self.assertEqual(gate["focus"], "核对真实注射剂量")
        with self.assertRaisesRegex(ValueError, "reminder marked required"):
            self.decide(task["task_id"], "verified")
        self.decide(task["task_id"], "verified", attention_reviews={
            "uncertain:0": {"status": "confirmed"}, "quality:0": {"status": "confirmed"}})

    def test_only_obvious_non_patient_text_is_optional(self):
        self.assertTrue(is_optional_context({"reason": "List numbering fragments preceding instructions were already captured"}))
        self.assertTrue(is_optional_context({"reason": "Section heading"}))
        self.assertTrue(is_optional_context({"reason": "Address field label present but value is blank.",
                                             "source_text": "地址：___"}))
        self.assertFalse(is_optional_context({"reason": "Address field label present but value is blank.",
                                              "source_text": "地址：深圳市某区"}))
        self.assertFalse(is_optional_context({"reason": "报告标题中姓名不明确", "source_text": "姓名：张某"}))
        self.assertFalse(is_optional_context({"reason": "注射记录日期早于出生日期"}))
        self.assertFalse(is_optional_context({"reason": "model_claim_not_supported_by_ocr",
                                              "model_claim": "皮试结果阳性"}))

    def test_optional_context_does_not_block_page_completion(self):
        queue_path = self.root / "patients/case-test/his_review_queue.json"
        queue = read_json(queue_path)
        queue["uncertain_items"].append({"page_id": "doc-001-p001", "reason": "Section heading",
                                         "source_text": "检查结果"})
        write_json(queue_path, queue)
        task = next(task for task in self.store.tasks("case-test") if task["category"] == "page")
        self.assertFalse(task["attention"][1]["review_required"])
        self.decide("page:doc-001-p001", "verified")
        self.assertEqual(self.store.counts(self.store.tasks("case-test"),
                         self.store.latest_decisions("case-test"))["completed"], 1)

    def test_low_risk_repetitions_group_without_dropping_clinical_claims(self):
        case = self.root / "patients/case-test"
        queue_path = case / "his_review_queue.json"
        queue = read_json(queue_path)
        page = "doc-001-p001"
        queue["uncertain_items"].extend([
            {"page_id": page, "reason": "报告标题", "source_text": "肺功能检查报告"},
            {"page_id": page, "reason": "image reference not transcribed", "source_text": "![](images/0_0.jpg)"},
            {"page_id": page, "reason": "image reference not transcribed", "source_text": "![](images/0_1.jpg)"},
            {"page_id": page, "reason": "checkbox template only; no values entered", "source_text": "☐咳嗽"},
            {"page_id": page, "reason": "checkbox template only; no values entered", "source_text": "☐喘息"},
            {"page_id": page, "reason": "手写不清", "source_text": "主诉：鼻塞"},
            {"page_id": page, "reason": "model_claim_not_supported_by_ocr", "source_text": "检查结果", "model_claim": "阳性"},
            {"page_id": page, "reason": "model_claim_not_supported_by_ocr", "source_text": "检查结果", "model_claim": "阴性"},
        ])
        write_json(queue_path, queue)
        evidence_path = case / "evidence_pages.json"
        evidence = read_json(evidence_path)
        evidence["pages"][0]["image_refs"] = [{"reference": f"images/0_{index}.jpg", "exists": False}
                                              for index in range(2)]
        write_json(evidence_path, evidence)
        task = next(task for task in self.store.tasks("case-test") if task["category"] == "page")
        required = {item["id"] for item in task["attention"] if item["review_required"]}
        self.assertEqual(required, {"uncertain:0", "uncertain:2", "uncertain:4", "uncertain:7", "uncertain:8"})
        self.assertTrue(task["attention"][2]["all_page_images"])
        self.assertIn("2 张图像", task["attention"][2]["display_excerpt"])
        self.assertIn("2 处", task["attention"][4]["display_excerpt"])

    def test_reviewer_flag_on_optional_item_still_blocks_completion(self):
        queue_path = self.root / "patients/case-test/his_review_queue.json"
        queue = read_json(queue_path)
        queue["uncertain_items"].append({"page_id": "doc-001-p001", "reason": "Section heading",
                                         "source_text": "检查结果"})
        write_json(queue_path, queue)
        task = next(task for task in self.store.tasks("case-test") if task["category"] == "page")
        reviews = {"uncertain:0": {"status": "confirmed"}, "uncertain:1": {"status": "needs_change"}}
        self.assertEqual(self.store.counts([task], {task["task_id"]: {"resolution": "verified",
                                                                  "attention_reviews": reviews}})["completed"], 0)
        with self.assertRaisesRegex(ValueError, "flagged by the reviewer"):
            self.decide(task["task_id"], "verified", attention_reviews=reviews)

    def test_data_path_links_to_unique_record_only(self):
        records = [{"record_id": "evt-1", "data": {"test_result": "阳性"}},
                   {"record_id": "evt-2", "data": {"note": ""}}]
        self.assertEqual(attention_record_context({"data_path": "data.test_result"}, records),
                         {"related_record_id": "evt-1", "target_field": "test_result"})
        self.assertEqual(attention_record_context({"data_path": "data.note"}, records + [
            {"record_id": "evt-3", "data": {"note": ""}}]), {})

    def test_long_checkbox_template_is_summarized_without_clinical_guess(self):
        text = attention_display({"reason": "checkbox template only; no values entered",
                                  "source_text": "<td>既往症状</td><td>☐咳嗽☐喘息☐鼻塞</td>"})
        self.assertIn("既往症状", text)
        self.assertIn("原自动提取", text)

    def test_table_reminder_points_to_candidate_row_without_approving_value(self):
        record = {"record_id": "evt-table", "location": [52, 339, 934, 714],
                  "data": {"rows": [{"注射序号": str(index), "注射日期": str(index),
                                      "注射周期": "6-31" if index == 6 else "6-8" if index == 1 else ""}
                                     for index in range(1, 24)]}}
        context = table_attention_context({"source_text": "<td>6-31</td>",
                                           "reason": "ambiguous 注射周期 values"}, [record])
        self.assertEqual(context["table_row_index"], 5)
        self.assertIn("序号 6", context["display_excerpt"])
        self.assertIn("原自动提取", context["display_excerpt"])
        self.assertTrue(context["location_is_approximate"])
        blank = table_attention_context({"source_text": "<tr><td>23</td><td></td></tr>",
                                         "reason": "All clinical observation columns are empty"}, [record])
        self.assertEqual(blank["table_row_index"], 22)
        self.assertIn("预印序号", blank["display_excerpt"])

    def test_page_crops_are_visible_and_only_indexed_assets_can_be_served(self):
        case = self.root / "patients/case-test"
        crop = case / "source/doc-001/images/0_0.jpg"
        crop.parent.mkdir(parents=True)
        crop.write_bytes(b"example-jpeg")
        evidence_path = case / "evidence_pages.json"
        evidence = read_json(evidence_path)
        evidence["pages"][0]["image_refs"] = [
            {"reference": "images/0_0.jpg", "asset_path": "source/doc-001/images/0_0.jpg", "exists": True},
            {"reference": "images/missing.jpg", "asset_path": None, "exists": False},
        ]
        write_json(evidence_path, evidence)
        task = next(task for task in self.store.tasks("case-test") if task["category"] == "page")
        self.assertEqual(task["page_crops"][0]["reference"], "images/0_0.jpg")
        self.assertEqual(self.store.page_crop_path("case-test", "doc-001-p001", 0), crop.resolve())
        with self.assertRaisesRegex(FileNotFoundError, "missing"):
            self.store.page_crop_path("case-test", "doc-001-p001", 1)
        with self.assertRaises(FileNotFoundError):
            self.store.page_crop_path("case-test", "doc-001-p001", 2)
        evidence["pages"][0]["image_refs"][0]["asset_path"] = "original_pdfs/测试.pdf"
        write_json(evidence_path, evidence)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.store.page_crop_path("case-test", "doc-001-p001", 0)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        case = self.root / "patients" / "case-test"
        case.mkdir(parents=True)
        (case / "original_pdfs").mkdir()
        (case / "original_pdfs/测试.pdf").write_bytes(b"%PDF-test-source")
        pdf_hash = hashlib.sha256(b"%PDF-test-source").hexdigest()
        source = {"page_id": "doc-001-p001", "document_id": "doc-001", "pdf_page": 1,
                  "original_pdf": "original_pdfs/测试.pdf", "ocr_page": "evidence_pages.json#doc-001-p001"}
        write_json(case / "evidence_pages.json", {"pages": [{"page_id": "doc-001-p001", "document_id": "doc-001",
            "page_number_1_based": 1, "raw_mmd": "姓名：甲\n主诉：鼻塞",
            "det_blocks": [{"text": "主诉：鼻塞", "boxes_0_to_1000": [[120, 340, 420, 380]]}]}]})
        write_json(case / "his_candidate.json", {
            "case_id": "case-test", "status": "candidate_not_imported",
            "patient": {"display_name_candidate": "甲", "birth_date": None,
                        "identity_mentions_unverified": [], "import_status": "hold_for_identity_review"},
            "source_documents": [{"document_id": "doc-001", "title": "测试", "original_pdf": "original_pdfs/测试.pdf", "page_count": 1,
                                  "document_kind": "outpatient_record", "original_pdf_sha256": pdf_hash}],
            "clinical_records": [{"record_id": "evt-0001", "kind": "clinical_note", "occurred_at_candidate": None,
                                  "date_status": "unknown", "data": {"主诉": "鼻塞"},
                                  "verbatim_ocr_quote": "主诉：鼻塞", "source_refs": [source],
                                  "high_risk_action_review": False, "clinical_assertion_status": "unverified_ocr_model_candidate",
                                  "import_status": "hold_for_review"}],
            "encounter_candidates": [], "record_groups": {"clinical_note": ["evt-0001"]},
            "review_summary": {"source_page_count": 1}, "warnings": [],
        })
        write_json(case / "his_review_queue.json", {
            "case_id": "case-test",
            "manifest_issues": [
                {"code": "conflicting_name_candidates", "values": ["甲", "乙"], "source_pages": ["doc-001-p001"]},
                {"code": "conflicting_birth_date_candidates", "values": ["2000-01-01", "2001-01-01"], "source_pages": ["doc-001-p001"]},
            ],
            "uncertain_items": [{"page_id": "doc-001-p001", "reason": "手写不清", "source_text": "主诉：鼻塞"}],
        })
        write_json(case / "his_emr_document_candidates.json", {
            "documents": [{"local_document_id": "doc-001", "source_page_ids": ["doc-001-p001"],
                           "content": {"type": "doc", "content": []}, "text_status": "unverified_ocr_transcription"}],
        })
        self.store = ReviewStore(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def decide(self, task_id, resolution, revision=0, **extra):
        if task_id.startswith("page:") and "attention_reviews" not in extra:
            extra["attention_reviews"] = {"uncertain:0": {"status": "confirmed"}}
        return self.store.save_decision("case-test", task_id, {
            "reviewer": "测试医生", "resolution": resolution, "notes": "对照原 PDF 第 1 页确认",
            "expected_revision": revision, **extra,
        })

    def test_gate_corrections_publication_and_history(self):
        detail = self.store.case_detail("case-test")
        self.assertEqual(detail["review"]["total"], 3)
        self.assertEqual(len(detail["tasks"][0]["records"]), 1)
        self.assertEqual(len(detail["tasks"][0]["attention"]), 1)
        self.assertEqual(detail["tasks"][0]["records"][0]["location"], [120, 340, 420, 380])
        self.assertEqual(detail["tasks"][0]["content_start"], 340)
        with self.assertRaisesRegex(ValueError, "remain"):
            self.store.materialize("case-test")
        self.decide("page:doc-001-p001", "corrected", corrected_value="姓名：甲\n主诉：鼻炎",
                    record_overrides={"evt-0001": {"action": "corrected", "corrected_record": {
                        "kind": "clinical_note", "occurred_at_candidate": None, "data": {"主诉": "鼻炎"}}}})
        self.decide("issue:0", "corrected", corrected_value="甲")
        self.decide("issue:1", "corrected", corrected_value="2000-01-01")
        with self.assertRaisesRegex(RuntimeError, "changed elsewhere"):
            self.decide("page:doc-001-p001", "verified", revision=0)
        first = self.store.publish("case-test", "测试医生")
        self.assertEqual(first["version"], 1)
        published = self.store.published_case("case-test")
        self.assertEqual(published["patient"]["birth_date"], "2000-01-01")
        self.assertEqual(published["clinical_records"][0]["data"]["主诉"], "鼻炎")
        self.assertEqual(published["reviewed_clarifications"][0]["attention_review"]["status"], "confirmed")
        self.assertIn("鼻炎", str(published["reviewed_documents"][0]["content"]))
        self.assertEqual(read_json(self.root / "patients/case-test/his_candidate.json")["clinical_records"][0]["data"]["主诉"], "鼻塞")
        self.decide("page:doc-001-p001", "corrected", revision=1, corrected_value="姓名：甲\n主诉：鼻塞反复",
                    record_overrides={"evt-0001": {"action": "corrected", "corrected_record": {
                        "kind": "clinical_note", "occurred_at_candidate": None, "data": {"主诉": "鼻塞反复"}}}})
        restored = self.store.restore("case-test", "page:doc-001-p001", 1, 2, "测试医生")
        self.assertEqual(restored["revision"], 3)
        self.assertEqual(restored["restored_from"], 1)
        self.assertEqual(restored["resolution"], "draft")
        with self.assertRaisesRegex(ValueError, "remain"):
            self.store.publish("case-test", "测试医生")
        self.decide("page:doc-001-p001", "corrected", revision=3,
                    corrected_value=restored["corrected_value"], record_overrides=restored["record_overrides"])
        second = self.store.publish("case-test", "测试医生")
        self.assertEqual(second["version"], 2)
        self.assertEqual(self.store.published_case("case-test", 1)["publication"]["version"], 1)
        self.assertEqual(self.store.published_case("case-test", 2)["clinical_records"][0]["data"]["主诉"], "鼻炎")
        self.assertEqual(len(self.store.publication_versions("case-test")), 2)

    def test_unresolved_identity_cannot_be_published(self):
        with self.assertRaisesRegex(ValueError, "confirmed value"):
            self.decide("issue:0", "verified")
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            self.decide("issue:1", "corrected", corrected_value="2000/01/01")

    def test_batch_record_dates_round_trip_publish_and_restore(self):
        """One page revision can update several dates without altering sources."""
        path = self.root / 'patients/case-test/his_candidate.json'
        candidate = read_json(path)
        source_record = candidate['clinical_records'][0]
        for number, kind in [(2, 'diagnosis'), (3, 'medication')]:
            extra = json.loads(json.dumps(source_record))
            extra.update(record_id=f'evt-{number:04d}', kind=kind,
                         data={'内容': f'原字段{number}', '出生日期': '2000-01-01'})
            candidate['clinical_records'].append(extra)
        write_json(path, candidate)
        overrides = {record['record_id']: {'action': 'corrected', 'corrected_record': {
            'kind': record['kind'], 'occurred_at_candidate': '2026-06-05',
            'data': record['data']}} for record in candidate['clinical_records']}
        first = self.decide('page:doc-001-p001', 'draft', record_overrides=overrides)
        self.assertEqual(len(first['record_overrides']), 3)
        task = self.store.case_detail('case-test')['tasks'][0]
        self.assertEqual(task['decision']['record_overrides'], overrides)
        self.decide('page:doc-001-p001', 'corrected', revision=1, record_overrides=overrides)
        self.decide('issue:0', 'corrected', corrected_value='甲')
        self.decide('issue:1', 'corrected', corrected_value='2000-01-01')
        self.store.publish('case-test', '测试医生')
        published = self.store.published_case('case-test')
        self.assertEqual([r['occurred_at_candidate'] for r in published['clinical_records']],
                         ['2026-06-05'] * 3)
        self.assertEqual(published['clinical_records'][1]['data']['出生日期'], '2000-01-01')
        self.assertIsNone(read_json(path)['clinical_records'][0]['occurred_at_candidate'])
        restored = self.store.restore('case-test', 'page:doc-001-p001', 1, 2, '测试医生')
        self.assertEqual(restored['record_overrides'], overrides)
        self.assertEqual(restored['resolution'], 'draft')

    def publish_fixture(self):
        self.decide("page:doc-001-p001", "verified")
        self.decide("issue:0", "corrected", corrected_value="甲")
        self.decide("issue:1", "corrected", corrected_value="2000-01-01")
        return self.store.publish("case-test", "测试医生")

    def test_withdraw_preserves_reviews_snapshots_and_republishes_new_version(self):
        self.publish_fixture()
        state = self.store.latest_publication("case-test")
        before = self.store.latest_decisions("case-test")
        snapshot_path = self.store.runtime / "published/case-test/version-0001.json"
        snapshot_bytes = snapshot_path.read_bytes()
        withdrawn = self.store.withdraw("case-test", 1, state["event_id"], "测试医生")
        self.assertEqual(withdrawn["status"], "withdrawn")
        self.assertEqual(self.store.published_list(), [])
        self.assertEqual(self.store.published_list(include_withdrawn=True)[0]["status"], "withdrawn")
        with self.assertRaisesRegex(FileNotFoundError, "撤回"):
            self.store.published_case("case-test")
        self.assertEqual(self.store.published_case("case-test", 1)["publication"]["version"], 1)
        self.assertEqual(self.store.latest_decisions("case-test"), before)
        self.assertEqual(snapshot_path.read_bytes(), snapshot_bytes)
        with self.assertRaisesRegex(RuntimeError, "状态"):
            self.store.withdraw("case-test", 1, state["event_id"], "测试医生")
        self.assertEqual(self.store.publish("case-test", "测试医生")["version"], 2)

    def test_record_correction_reopens_only_target_page_and_preserves_snapshot(self):
        self.publish_fixture()
        before=self.store.published_case('case-test',1)
        target=self.store.record_review_target('case-test','evt-0001',1)
        self.assertEqual(target['page_id'],'doc-001-p001')
        self.store.begin_record_correction('case-test','evt-0001',{
            'version':1,'expected_event_id':target['publication_state']['event_id'],
            'expected_revision':target['expected_revision'],'reviewer':'更正医生'})
        self.assertEqual(self.store.latest_publication('case-test')['status'],'withdrawn')
        decisions=self.store.latest_decisions('case-test')
        self.assertEqual(decisions[target['task_id']]['resolution'],'draft')
        self.assertEqual(decisions['issue:0']['resolution'],'corrected')
        self.assertEqual(decisions['issue:1']['resolution'],'corrected')
        self.assertEqual(before['clinical_records'],self.store.published_case('case-test',1)['clinical_records'])
        self.assertEqual(decisions[target['task_id']]['attention_reviews']['uncertain:0']['status'],'confirmed')

    def test_record_correction_stale_revision_is_atomic(self):
        self.publish_fixture()
        target=self.store.record_review_target('case-test','evt-0001',1)
        with self.assertRaisesRegex(RuntimeError,'已被其他'):
            self.store.begin_record_correction('case-test','evt-0001',{
                'version':1,'expected_event_id':target['publication_state']['event_id'],
                'expected_revision':0,'reviewer':'更正医生'})
        self.assertEqual(self.store.latest_publication('case-test')['status'],'active')
        self.assertEqual(self.store.latest_decisions('case-test')[target['task_id']]['revision'],target['expected_revision'])
        self.assertEqual(self.store.latest_publication("case-test")["status"], "active")

    def test_date_correction_republication_updates_timeline_and_retains_original_version(self):
        from clinic_app.timeline import build_timeline, TimelineService
        from clinic_app.native import NativeBridge
        from unittest.mock import patch
        self.publish_fixture()
        patient={'id':'1','name':'测试患者','bus_no':'TEST'}
        service=TimelineService(NativeBridge(self.store))
        def current():
            with patch('clinic_app.timeline.sql_json',return_value={'patient':patient,'binding':'case-test','encounters':[]}):
                p,s,b,w=service.load('1')
                return build_timeline(p,s,b,withdrawn=w,export=True)
        before=current()
        self.assertEqual(before['total_events'],1)
        self.assertIsNone(before['groups'][0]['events'][0]['clinical_time'])
        target=self.store.record_review_target('case-test','evt-0001',1)
        self.store.begin_record_correction('case-test','evt-0001',{
            'version':1,'expected_event_id':target['publication_state']['event_id'],
            'expected_revision':target['expected_revision'],'reviewer':'核查医生'})
        self.assertTrue(current()['withdrawn']);self.assertEqual(current()['total_events'],0)
        original=self.store.published_case('case-test',1)['clinical_records'][0]
        self.decide(target['task_id'],'corrected',revision=target['expected_revision']+1,
            record_overrides={'evt-0001':{'action':'corrected','corrected_record':{
                'kind':original['kind'],'occurred_at_candidate':'2026-05-01','data':original['data']}}})
        self.store.publish('case-test','核查医生')
        after=current()
        self.assertFalse(after['withdrawn']);self.assertEqual(after['publication']['version'],2)
        self.assertEqual(after['groups'][0]['events'][0]['clinical_time'],'2026-05-01')
        self.assertEqual(before['groups'][0]['events'][0]['facts'],after['groups'][0]['events'][0]['facts'])
        self.assertIsNone(self.store.published_case('case-test',1)['clinical_records'][0]['occurred_at_candidate'])

    def test_legacy_publication_without_events_can_withdraw(self):
        self.publish_fixture()
        with self.store.connect() as db:
            db.execute("DELETE FROM publication_event")
        self.assertEqual(self.store.latest_publication("case-test")["event_id"], 0)
        self.assertEqual(self.store.withdraw("case-test", 1, 0, "测试医生")["status"], "withdrawn")

    def test_restore_publication_returns_changed_content_to_draft_only(self):
        self.publish_fixture()
        self.decide("page:doc-001-p001", "corrected", revision=1,
                    record_overrides={"evt-0001": {"action": "corrected", "corrected_record": {
                        "kind": "clinical_note", "data": {"主诉": "鼻炎"}}}})
        self.store.publish("case-test", "测试医生")
        state = self.store.latest_publication("case-test")
        token = self.store.review_state_token("case-test")
        result = self.store.restore_publication("case-test", 1, 2, state["event_id"], token, "测试医生")
        self.assertEqual(result["changed_tasks"], 1)
        latest = self.store.latest_decisions("case-test")
        self.assertEqual(latest["page:doc-001-p001"]["record_overrides"], {})
        self.assertEqual(latest["page:doc-001-p001"]["resolution"], "draft")
        self.assertEqual(latest["issue:0"]["revision"], 1)
        self.assertEqual(self.store.case_detail("case-test")["review"]["remaining"], 1)
        self.assertEqual(self.store.published_case("case-test", 2)["clinical_records"][0]["data"]["主诉"], "鼻炎")
        self.assertEqual(self.store.latest_publication("case-test")["status"], "withdrawn")

    def test_restore_publication_concurrency_check_is_atomic(self):
        self.publish_fixture()
        token = self.store.review_state_token("case-test")
        self.decide("page:doc-001-p001", "verified", revision=1)
        state = self.store.latest_publication("case-test")
        with self.assertRaisesRegex(RuntimeError, "审核内容"):
            self.store.restore_publication("case-test", 1, 1, state["event_id"], token, "测试医生")
        self.assertEqual(self.store.latest_publication("case-test")["status"], "active")
        self.assertEqual(self.store.latest_decisions("case-test")["page:doc-001-p001"]["revision"], 2)

    def test_restore_old_review_missing_new_signoff_and_original_candidate(self):
        self.decide("page:doc-001-p001", "verified")
        # Simulate an old completed review made before reminder-by-reminder signoff.
        with self.store.connect() as db:
            db.execute("UPDATE task_revision SET decision_json=? WHERE case_id=? AND task_id=?",
                       (json.dumps({"resolution":"verified","notes":"旧审核","record_overrides":{},"attention_reviews":{},"corrected_value":None}),
                        "case-test", "page:doc-001-p001"))
        result = self.store.restore("case-test", "page:doc-001-p001", 1, 1, "测试医生")
        self.assertEqual(result["resolution"], "draft")
        self.assertEqual(result["attention_reviews"], {})
        original = self.store.restore("case-test", "page:doc-001-p001", 0, 2, "测试医生")
        self.assertEqual(original["restored_from"], 0)
        self.assertEqual(original["record_overrides"], {})
        self.assertEqual(self.store.history("case-test", "page:doc-001-p001")[-1]["revision"], 0)

    def test_archived_source_history_visible_but_not_restorable(self):
        self.decide("page:doc-001-p001", "verified")
        with self.store.connect() as db:
            db.execute("CREATE TABLE archived_task_revision AS SELECT *, 'test-old-source' AS archive_tag FROM task_revision")
        history = self.store.history("case-test", "page:doc-001-p001")
        archived = next(item for item in history if item.get("archive_tag"))
        self.assertFalse(archived["can_restore"])
        self.assertIn("旧输入", archived["restore_block_reason"])

    def test_restore_publication_blocks_changed_input_and_empty_actor(self):
        self.publish_fixture()
        state = self.store.latest_publication("case-test")
        with self.assertRaisesRegex(ValueError, "姓名"):
            self.store.withdraw("case-test", 1, state["event_id"], "")
        candidate_path = self.root / "patients/case-test/his_candidate.json"
        candidate = read_json(candidate_path)
        candidate["clinical_records"][0]["data"]["主诉"] = "升级后的输入"
        write_json(candidate_path,candidate)
        with self.store.connect() as db:
            db.execute("UPDATE case_source SET source_sha256=? WHERE case_id=?", (self.store.source_digest("case-test"),"case-test"))
        with self.assertRaisesRegex(ValueError, "旧输入"):
            self.store.restore_publication("case-test", 1, 1, state["event_id"], self.store.review_state_token("case-test"), "测试医生")
        self.assertEqual(self.store.latest_publication("case-test")["status"], "active")

    def test_page_level_manifest_issue_does_not_require_separate_identity_decision(self):
        queue_path = self.root / "patients/case-test/his_review_queue.json"
        queue = read_json(queue_path)
        queue["manifest_issues"].insert(0, {"code": "referenced_image_missing", "page_id": "doc-001-p001"})
        write_json(queue_path, queue)
        self.decide("page:doc-001-p001", "verified", attention_reviews={
            "uncertain:0": {"status": "confirmed"}, "issue:0": {"status": "confirmed"}})
        self.decide("issue:1", "corrected", corrected_value="甲")
        self.decide("issue:2", "corrected", corrected_value="2000-01-01")
        self.assertEqual(self.store.materialize("case-test")["patient"]["display_name_candidate"], "甲")

    def test_field_only_correction_keeps_original_document_text(self):
        self.decide("page:doc-001-p001", "corrected", record_overrides={"evt-0001": {
            "action": "corrected", "corrected_record": {
                "kind": "clinical_note", "occurred_at_candidate": None, "data": {"主诉": "鼻炎"}}}})
        self.decide("issue:0", "corrected", corrected_value="甲")
        self.decide("issue:1", "corrected", corrected_value="2000-01-01")
        published = self.store.materialize("case-test")
        self.assertIn("鼻塞", str(published["reviewed_documents"][0]["content"]))
        self.assertIn("仅作证据", str(published["reviewed_documents"][0]["content"]))
        self.assertIn("审核后的结构化更正", str(published["reviewed_documents"][0]["content"]))
        self.assertIn("鼻炎", str(published["reviewed_documents"][0]["content"]))
        self.assertEqual(published["clinical_records"][0]["data"]["主诉"], "鼻炎")

    def test_page_correction_must_name_a_record_on_that_page(self):
        tasks = self.store.tasks("case-test")
        self.assertEqual(self.store.counts(tasks, {"page:doc-001-p001": {"resolution": "verified"}})["completed"], 0)
        with self.assertRaisesRegex(ValueError, "Every page reminder"):
            self.decide("page:doc-001-p001", "verified", attention_reviews={})
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.decide("page:doc-001-p001", "verified", attention_reviews={"other": {"status": "confirmed"}})
        with self.assertRaisesRegex(ValueError, "corrected reminder needs"):
            self.decide("page:doc-001-p001", "verified", attention_reviews={"uncertain:0": {"status": "corrected"}})
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.decide("page:doc-001-p001", "corrected", record_overrides={
                "evt-other": {"action": "exclude"}})
        with self.assertRaisesRegex(ValueError, "page with changes"):
            self.decide("page:doc-001-p001", "verified", record_overrides={
                "evt-0001": {"action": "exclude"}})

    def test_prepared_zip_import_never_overwrites_existing_case(self):
        archive = self.root / "case-test.zip"
        source = self.root / "patients/case-test"
        with zipfile.ZipFile(archive, "w") as package:
            for path in source.rglob("*"):
                if path.is_file():
                    package.write(path, arcname=f"case-test/{path.relative_to(source).as_posix()}")
        other = self.root / "other"
        imported = ReviewStore(other).import_case_zip(archive)
        self.assertEqual(imported["status"], "imported_to_review_queue_not_published")
        self.assertEqual(ReviewStore(other).case_detail("case-test")["review"]["total"], 3)
        with self.assertRaises(FileExistsError):
            ReviewStore(other).import_case_zip(archive)

    def test_source_change_blocks_reusing_review_decision(self):
        self.decide("page:doc-001-p001", "verified")
        path = self.root / "patients/case-test/evidence_pages.json"
        changed = read_json(path)
        changed["pages"][0]["raw_mmd"] = "modified"
        write_json(path, changed)
        with self.assertRaisesRegex(RuntimeError, "changed after review"):
            self.store.case_detail("case-test")


if __name__ == "__main__":
    unittest.main()
