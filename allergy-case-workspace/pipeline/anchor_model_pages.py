#!/usr/bin/env python3
"""Conservatively anchor model drafts to OCR without inventing clinical facts.

Only pages that failed the existing source-quote validator are touched. Every
change is audited and the original response is retained in model_pages/history.
Unsupported model claims are moved to a review queue, never treated as facts.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import llm_extract as model
import ocr_pipeline as intake


def prune_unsupported(value: Any, source: str, path: str, removed: list[dict[str, Any]]) -> Any:
    if isinstance(value, dict):
        return {key: prune_unsupported(child, source, f"{path}.{key}", removed)
                for key, child in value.items() if child is not None}
    if isinstance(value, list):
        return [prune_unsupported(child, source, f"{path}[{index}]", removed)
                for index, child in enumerate(value)]
    if value is not None and not model.value_supported_by_quote(value, source):
        removed.append({"data_path": path, "model_claim": value})
        return None
    return value


def anchor(record: dict[str, Any], page: dict[str, Any]) -> dict[str, Any]:
    result = record["parsed"]
    raw = page["raw_mmd"]
    if not raw.strip():
        raise ValueError(f"Cannot anchor an empty OCR page: {page['page_id']}")
    audit: list[dict[str, Any]] = []
    for field in ("events", "patient_mentions", "uncertain_items", "residual_text"):
        retained = []
        for index, item in enumerate(result[field]):
            quote = item.get("source_text")
            if not isinstance(quote, str) or not quote.strip() or quote not in raw:
                item["source_text"] = raw
                item["source_scope"] = "whole_ocr_page"
                audit.append({"location": f"{field}[{index}].source_text",
                              "action": "replaced_nonliteral_quote_with_whole_page",
                              "original_model_quote": quote})
            if field == "events":
                removed: list[dict[str, Any]] = []
                item["data"] = prune_unsupported(item["data"], raw, "data", removed)
                if any(not model.value_supported_by_quote(value, item["source_text"])
                       for value in model.data_leaves(item["data"])):
                    item["source_text"] = raw
                    item["source_scope"] = "whole_ocr_page"
                    audit.append({"location": f"events[{index}].source_text",
                                  "action": "expanded_quote_to_support_data_values"})
                for claim in removed:
                    result["uncertain_items"].append({
                        "reason": "model_claim_not_supported_by_ocr; check original PDF image",
                        "source_text": raw, "source_scope": "whole_ocr_page",
                        "event_index": index, **claim,
                    })
                    audit.append({"location": f"events[{index}].{claim['data_path']}",
                                  "action": "moved_unsupported_value_to_review",
                                  "model_claim": claim["model_claim"]})
                if removed:
                    item["uncertain"] = True
            elif field == "patient_mentions" and not model.value_supported_by_quote(item.get("value"), raw):
                result["uncertain_items"].append({
                    "reason": "identity_mention_not_supported_by_ocr; check original PDF image",
                    "source_text": raw, "source_scope": "whole_ocr_page",
                    "model_claim": item.get("value"),
                })
                audit.append({"location": f"patient_mentions[{index}]",
                              "action": "moved_unsupported_identity_to_review",
                              "model_claim": item.get("value")})
                continue
            retained.append(item)
        result[field] = retained
    errors = model.validate_page_result(result, page)
    if errors:
        raise ValueError(f"Anchor still fails on {page['page_id']}: {errors}")
    updated = {**record, "parsed": result, "validation_errors": [], "status": "valid",
               "local_anchor_audit": audit, "requires_pdf_review": bool(audit)}
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    args = parser.parse_args()
    root = Path(args.case).resolve()
    evidence = intake.read_json(root / "evidence_pages.json")
    changed = 0
    for page in evidence["pages"]:
        path = root / "model_pages" / f"{page['page_id']}.json"
        if not path.exists():
            continue
        record = intake.read_json(path)
        if record.get("status") != "needs_repair" or not isinstance(record.get("parsed"), dict):
            continue
        try:
            updated = anchor(record, page)
        except (ValueError, KeyError, TypeError) as error:
            print(f"{page['page_id']}: left for manual review ({error})")
            continue
        model.archive_page_record(path)
        intake.write_json(path, updated)
        changed += 1
        print(f"{page['page_id']}: anchored to OCR; PDF review still required")
    print(f"Anchored {changed} page(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
