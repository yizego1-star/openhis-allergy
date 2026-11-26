#!/usr/bin/env python3
"""Build a source-traceable, read-only HIS import candidate from a model draft.

This is a staging format, not a database dump or an authorization to import.
Every candidate remains pending review. No encounter, diagnosis, medication, or
immunotherapy administration is asserted as a completed HIS transaction.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import ocr_pipeline as intake


TARGETS = {
    "visit": "adm_encounter_candidate",
    "diagnosis": "adm_encounter_diagnosis_candidate",
    "test": "cln_observation_or_emr_document_candidate",
    "medication": "medication_order_or_emr_document_candidate",
    "immunotherapy": "emr_document_only_until_row_review",
    "clinical_note": "emr_document_candidate",
    "history": "emr_document_candidate",
    "consent": "emr_document_candidate",
    "instruction": "emr_document_candidate",
    "procedure": "emr_document_candidate",
}
HIGH_RISK_TYPES = {"immunotherapy", "medication", "medication_options", "procedure"}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pdf_page_count(path: Path) -> int | None:
    if not shutil.which("pdfinfo"):
        return None
    result = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True, check=True)
    for line in result.stdout.splitlines():
        if line.startswith("Pages:"):
            return int(line.split(":", 1)[1].strip())
    raise ValueError(f"pdfinfo did not report a page count: {path}")


def locator(page_id: str, documents: dict[str, dict[str, Any]]) -> dict[str, Any]:
    doc_id, page_str = page_id.rsplit("-p", 1)
    doc = documents[doc_id]
    return {"page_id": page_id, "document_id": doc_id,
            "pdf_page": int(page_str), "original_pdf": doc["original_pdf"],
            "ocr_page": "evidence_pages.json#" + page_id}


def normalize_datetime(value: str) -> str | None:
    if not value or "T" not in value:
        return None
    try:
        return datetime.fromisoformat(value).isoformat(timespec="minutes")
    except ValueError:
        return None


def paragraph(value: str) -> dict[str, Any]:
    return {"type": "paragraph", "content": [{"type": "text", "text": value}]}


def quality_flags(root: Path, page_ids: set[str]) -> list[dict[str, str]]:
    """Carry source-audit priorities into the review queue without inventing facts."""
    path = root / "review_priorities.json"
    if not path.is_file():
        return []
    sidecar = intake.read_json(path)
    flags = sidecar.get("must_review")
    if sidecar.get("schema_version") != "1.0" or not isinstance(flags, list):
        raise ValueError("Invalid review priorities sidecar")
    result = []
    for index, item in enumerate(flags):
        if not isinstance(item, dict) or item.get("page_id") not in page_ids:
            raise ValueError(f"Quality flag {index} has no valid PDF page")
        focus, reason = item.get("focus"), item.get("reason")
        if not isinstance(focus, str) or not focus.strip() or not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"Quality flag {index} needs a focus and reason")
        result.append({"page_id": item["page_id"], "focus": focus.strip(), "reason": reason.strip()})
    return result


def data_values(value: Any):
    if isinstance(value, dict):
        for child in value.values():
            yield from data_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from data_values(child)
    elif value is not None:
        yield value


def is_unselected_template_event(event: dict[str, Any]) -> bool:
    """Do not promote visibly unselected form options to patient facts.

    The original model event is retained in model_draft.json and summarized in
    the review queue; a clinician can still use the source PDF to add a real
    marked choice during page review.
    """
    data = event.get("data") or {}
    source = str(event.get("source_text") or "")
    if any(mark in source for mark in ("☑", "☒", "✓", "✔")):
        return False
    status = str(data.get("status") or "").lower() if isinstance(data, dict) else ""
    if status in {"blank_template_no_recorded_values", "blank/uncompleted template", "blank_template"}:
        return True
    values = [str(value).strip() for value in data_values(data) if str(value).strip()]
    if any(re.search(r"[:：]\s*(?!☐|□|$)[\u4e00-\u9fffA-Za-z0-9]", value) for value in values):
        return False
    return bool(values) and all(value.startswith(("☐", "□")) for value in values)


def emr_document_candidates(root: Path, candidate: dict[str, Any]) -> dict[str, Any]:
    """Create HIS EMR-shaped, unimported OCR transcriptions (not clinical facts)."""
    pages = intake.read_json(root / "evidence_pages.json")["pages"]
    by_doc: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for page in pages:
        by_doc[page["page_id"].rsplit("-p", 1)[0]].append(page)
    documents = []
    for source in candidate["source_documents"]:
        content = []
        for page in by_doc[source["document_id"]]:
            page_number = int(page["page_id"].rsplit("-p", 1)[1])
            content.append({"type": "heading", "attrs": {"level": 2},
                            "content": [{"type": "text", "text": f"第 {page_number} 页"}]})
            content.extend(paragraph(line) for line in page["raw_mmd"].splitlines() if line.strip())
        documents.append({"local_document_id": source["document_id"],
                          "patient_local_case_id": candidate["case_id"],
                          "title_candidate": source["title"] + "（OCR 转录，待核对）",
                          "document_type_code": None, "encounter_id": None,
                          "content_format": "tiptap_prosemirror_json",
                          "content": {"type": "doc", "content": content},
                          "source_pdf": source["original_pdf"],
                          "source_page_ids": [page["page_id"] for page in by_doc[source["document_id"]]],
                          "import_status": "hold_for_review",
                          "text_status": "unverified_ocr_transcription"})
    return {"schema_version": "his-emr-candidate-0.1", "case_id": candidate["case_id"],
            "status": "candidate_not_imported", "documents": documents,
            "warning": "OCR transcriptions are not signed clinical records; source PDFs remain authoritative."}


def build(root: Path, display_name: str | None, name_pdf_page: str | None) -> dict[str, Any]:
    manifest = intake.read_json(root / "manifest.json")
    draft = intake.read_json(root / "model_draft.json")
    evidence = intake.read_json(root / "evidence_pages.json")
    if len(draft["page_dispositions"]) != manifest["page_count"]:
        raise ValueError("Model draft does not cover every OCR page")
    docs: list[dict[str, Any]] = []
    for item in manifest["documents"]:
        doc_id = item["document_id"]
        folder_name = item["source_folder_name"]
        pdf = root / "original_pdfs" / (folder_name + ".pdf")
        if not pdf.is_file():
            raise ValueError(f"Missing original PDF for {doc_id}: {pdf}")
        original_pages = pdf_page_count(pdf)
        if original_pages is not None and original_pages != item["page_count"]:
            raise ValueError(f"Original PDF/OCR page count mismatch for {doc_id}: "
                             f"{original_pages} != {item['page_count']}")
        docs.append({"document_id": doc_id, "title": folder_name,
                     "document_kind": "outpatient_record" if "门(急)诊" in folder_name else "case_book",
                     "original_pdf": str(pdf.relative_to(root)),
                     "original_pdf_sha256": sha256_file(pdf),
                     "page_count": item["page_count"],
                     "original_pdf_page_count_check": original_pages,
                     "ocr_source": f"source/{doc_id}",
                     "review_status": "pending_content_review"})
    by_id = {doc["document_id"]: doc for doc in docs}
    for page in evidence["pages"]:
        location = locator(page["page_id"], by_id)
        if location["pdf_page"] > by_id[location["document_id"]]["page_count"]:
            raise ValueError(f"OCR page beyond source PDF: {page['page_id']}")
    if display_name and not name_pdf_page:
        raise ValueError("A display name needs a visually checked source PDF page")
    if name_pdf_page and name_pdf_page not in {page["page_id"] for page in evidence["pages"]}:
        raise ValueError("Name evidence page does not exist")
    flags = quality_flags(root, {page["page_id"] for page in evidence["pages"]})
    flagged_pages = {flag["page_id"] for flag in flags}

    records: list[dict[str, Any]] = []
    template_events: list[dict[str, Any]] = []
    by_group: dict[str, list[str]] = defaultdict(list)
    page_events: dict[str, list[str]] = defaultdict(list)
    for event in draft["events"]:
        if is_unselected_template_event(event) and event["source_refs"][0] not in flagged_pages:
            template_events.append({"event_id": event["event_id"],
                                    "page_id": event["source_refs"][0],
                                    "reason": "unselected_or_blank_template_not_a_patient_fact"})
            continue
        kind = event["event_type"]
        source_refs = [locator(page_id, by_id) for page_id in event["source_refs"]]
        high_risk = kind in HIGH_RISK_TYPES
        record = {"record_id": event["event_id"], "kind": kind,
                  "occurred_at_candidate": event.get("occurred_at"),
                  "date_status": event.get("date_status", "unknown"),
                  "data": event["data"], "verbatim_ocr_quote": event["source_text"],
                  "source_refs": source_refs,
                  "suggested_his_target": TARGETS.get(kind, "emr_document_candidate"),
                  "clinical_assertion_status": "unverified_ocr_model_candidate",
                  "import_status": "hold_for_review",
                  "model_uncertain": event.get("model_uncertain", False),
                  "high_risk_action_review": high_risk}
        records.append(record)
        by_group[kind].append(record["record_id"])
        for page_id in event["source_refs"]:
            page_events[page_id].append(record["record_id"])

    # A visit candidate requires an explicit dated visit on an outpatient PDF.
    # Group only exact matching minute timestamps; do not infer clinical linkage.
    encounter_groups: dict[str, dict[str, Any]] = {}
    for record in records:
        if record["kind"] != "visit" or record["date_status"] != "explicit":
            continue
        outpatient_refs = [ref for ref in record["source_refs"]
                           if by_id[ref["document_id"]]["document_kind"] == "outpatient_record"]
        if not outpatient_refs:
            continue
        when = normalize_datetime(record["occurred_at_candidate"])
        if when is None:
            continue
        key = f"{outpatient_refs[0]['document_id']}:{when}"
        group = encounter_groups.setdefault(key, {"encounter_candidate_id": f"enc-{len(encounter_groups)+1:03d}",
                                                  "occurred_at_candidate": when,
                                                  "visit_record_ids": [], "source_page_ids": [],
                                                  "same_page_record_ids": [],
                                                  "association_rule": "same outpatient PDF page only",
                                                  "import_status": "hold_for_review"})
        group["visit_record_ids"].append(record["record_id"])
        group["source_page_ids"].extend(ref["page_id"] for ref in outpatient_refs)
    for group in encounter_groups.values():
        group["source_page_ids"] = sorted(set(group["source_page_ids"]))
        group["same_page_record_ids"] = sorted(set(
            record_id for page_id in group["source_page_ids"] for record_id in page_events[page_id]
        ))

    normalized_pages = []
    for page in evidence["pages"]:
        record_path = root / "model_pages" / f"{page['page_id']}.json"
        model_record = intake.read_json(record_path)
        if model_record.get("status") != "valid":
            raise ValueError(f"Unvalidated model page: {page['page_id']}")
        if model_record.get("local_anchor_audit"):
            normalized_pages.append({"page_id": page["page_id"],
                                     "audit": model_record["local_anchor_audit"]})

    patient = {"local_case_id": manifest["case_id"],
               "display_name_candidate": display_name,
               "name_evidence": locator(name_pdf_page, by_id) if name_pdf_page else None,
               "name_check_level": "assistant_visual_check_not_clinician" if display_name else "unverified",
               "birth_date": None, "sex": None, "identifiers": [],
               "identity_mentions_unverified": draft["patient_mentions_unverified"],
               "import_status": "hold_for_identity_review"}
    warnings = ["No HIS database rows have been created.",
                "A diagnosis/test mention may be an order, result, past history, or template; the original page must decide.",
                "Immunotherapy rows are document evidence only, not administration records.",
                "Before benchmark use, set an as-of time and hide later records and answer-bearing diagnoses."]
    return {"schema_version": "his-staging-0.1", "case_id": manifest["case_id"],
            "status": "candidate_not_imported", "patient": patient,
            "source_documents": docs,
            "emr_document_candidates_file": "his_emr_document_candidates.json",
            "encounter_candidates": sorted(encounter_groups.values(), key=lambda item: item["occurred_at_candidate"]),
            "clinical_records": sorted(records, key=lambda item: (
                item["occurred_at_candidate"] is None,
                item["occurred_at_candidate"] or "", item["record_id"])),
            "record_groups": dict(by_group),
            "review_summary": {"source_pdf_count": len(docs), "source_page_count": manifest["page_count"],
                               "record_candidate_count": len(records),
                               "record_kinds": dict(Counter(record["kind"] for record in records)),
                               "source_anchor_pages": [item["page_id"] for item in normalized_pages],
                               "manifest_issue_count": len(manifest["issues"]),
                               "uncertain_item_count": len(draft["uncertain_items"]),
                               "high_risk_record_count": sum(record["high_risk_action_review"] for record in records),
                               "template_event_count": len(template_events),
                               "quality_flag_count": len(flags),
                               "review_queue_file": "his_review_queue.json"},
            "warnings": warnings,
            "template_events_not_promoted": template_events,
            "provenance": {"ocr_pages": "evidence_pages.json", "model_draft": "model_draft.json",
                           "model_page_responses": "model_pages/", "source_anchor_audit": "his_review_queue.json"}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--display-name", help="only after visual review of an original PDF page")
    parser.add_argument("--name-pdf-page", help="page ID supporting --display-name")
    args = parser.parse_args()
    root = Path(args.case).resolve()
    existing = root / "his_candidate.json"
    if existing.is_file() and intake.read_json(existing).get("source_update", {}).get("version") == "v3":
        raise ValueError("This case has v3 CSV repairs. Its model_draft is historical v2; rebuilding would discard repaired fields. Use a versioned source upgrade instead.")
    candidate = build(root, args.display_name, args.name_pdf_page)
    manifest = intake.read_json(root / "manifest.json")
    draft = intake.read_json(root / "model_draft.json")
    anchor_audits = []
    for page in intake.read_json(root / "evidence_pages.json")["pages"]:
        record = intake.read_json(root / "model_pages" / f"{page['page_id']}.json")
        if record.get("local_anchor_audit"):
            anchor_audits.append({"page_id": page["page_id"], "audit": record["local_anchor_audit"]})
    review_queue = {"case_id": manifest["case_id"], "status": "pending_review",
                    "review_policy": "focused_v2" if (root / "review_priorities.json").is_file() else "standard",
                    "manual_quality_flags": quality_flags(root, {page["page_id"] for page in
                                                           intake.read_json(root / "evidence_pages.json")["pages"]}),
                    "template_events_not_promoted": candidate["template_events_not_promoted"],
                    "manifest_issues": manifest["issues"],
                    "uncertain_items": draft["uncertain_items"],
                    "patient_mentions_unverified": draft["patient_mentions_unverified"],
                    "source_anchor_audits": anchor_audits,
                    "high_risk_record_ids": [record["record_id"] for record in candidate["clinical_records"]
                                             if record["high_risk_action_review"]]}
    intake.write_json(root / "his_candidate.json", candidate)
    intake.write_json(root / "his_review_queue.json", review_queue)
    intake.write_json(root / "his_emr_document_candidates.json", emr_document_candidates(root, candidate))
    print(f"Built {root / 'his_candidate.json'}: {len(candidate['clinical_records'])} records, "
          f"{len(candidate['encounter_candidates'])} encounter candidates; import blocked for review")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
