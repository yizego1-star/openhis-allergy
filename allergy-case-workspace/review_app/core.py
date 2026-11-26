"""Local allergy-case review and publication domain logic.

Source OCR, PDFs, and model candidates are immutable. Review decisions are
append-only SQLite revisions; publication creates a separate versioned,
read-only snapshot. This is a research HIS module, not clinical sign-off.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any


CASE_RE = re.compile(r"^case-[A-Za-z0-9_-]+$")
RESOLVED = {"verified", "corrected", "not_applicable"}
DECISIONS = RESOLVED | {"draft", "unresolved"}
IMAGE_REFERENCE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    path.chmod(0o600)


def plain_summary(value: Any, limit: int = 110) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")


def normalized_excerpt(value: Any) -> str:
    text = re.sub(r"<[^>]*>", "", str(value or ""))
    return "".join(char.lower() for char in text if char.isalnum())[:240]


def normalized_full(value: Any) -> str:
    text = re.sub(r"<[^>]*>", "", str(value or ""))
    return "".join(char.lower() for char in text if char.isalnum())


def locate_on_page(page: dict[str, Any], excerpt: Any) -> list[int] | None:
    """Return an approximate 0-1000 PDF-page box, or None when uncertain."""
    queries = excerpt if isinstance(excerpt, list) else [excerpt]
    best_score = 0.0
    best_box: list[int] | None = None
    for query in queries:
        needle = normalized_excerpt(query)
        if len(needle) < 4:
            continue
        for block in page.get("det_blocks", []):
            haystack = normalized_excerpt(block.get("text"))
            boxes = block.get("boxes_0_to_1000") or []
            if not haystack or not boxes:
                continue
            if needle in haystack or haystack in needle:
                score = min(len(needle), len(haystack)) / max(4, min(len(needle), len(haystack)))
            else:
                match = difflib.SequenceMatcher(None, needle, haystack, autojunk=False).find_longest_match()
                score = match.size / max(4, min(len(needle), len(haystack)))
            if score <= best_score:
                continue
            try:
                box = [min(int(item[0]) for item in boxes), min(int(item[1]) for item in boxes),
                       max(int(item[2]) for item in boxes), max(int(item[3]) for item in boxes)]
            except (IndexError, TypeError, ValueError):
                continue
            if not (0 <= box[0] < box[2] <= 1000 and 0 <= box[1] < box[3] <= 1000):
                continue
            best_score, best_box = score, box
    return best_box if best_score >= 0.42 else None


def page_content_start(page: dict[str, Any]) -> int:
    starts = []
    for block in page.get("det_blocks", []):
        for box in block.get("boxes_0_to_1000") or []:
            try:
                y = int(box[1])
            except (IndexError, TypeError, ValueError):
                continue
            if 0 <= y <= 900:
                starts.append(y)
    return min(starts) if starts else 0


def table_attention_context(item: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    """Explain OCR table fragments without treating them as verified clinical facts."""
    raw = str(item.get("source_text") or "")
    cells = [re.sub(r"<[^>]*>", "", value).strip() for value in re.findall(r"<td[^>]*>(.*?)</td>", raw, re.I | re.S)]
    if not cells:
        return {}
    nonempty = [cell for cell in cells if cell]
    if not nonempty:
        return {}
    matches: list[tuple[dict[str, Any], int, dict[str, Any]]] = []
    for record in records:
        rows = record.get("data", {}).get("rows")
        if not isinstance(rows, list):
            continue
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            values = [str(value).strip() for value in row.values() if value is not None]
            distinctive = [cell for cell in nonempty if len(cell) >= 3]
            matched = all(cell in values for cell in distinctive) if distinctive else nonempty[0] == str(row.get("注射序号", ""))
            if matched:
                matches.append((record, index, row))
    if len(matches) != 1:
        return {}
    record, index, row = matches[0]
    number = str(row.get("注射序号") or index + 1)
    reason = str(item.get("reason") or "").lower()
    if "all clinical observation columns" in reason:
        label = f"表格左侧序号 {number} 的一行：识别为仅有预印序号、其余栏位空白。请看原件是否真的没有手写内容。"
    elif "column misalignment" in reason:
        label = f"表格左侧序号 {number} 的一行：原自动提取为“注射日期 {row.get('注射日期', '')}、注射周期 {row.get('注射周期', '')}”。请对照原件核对列是否对应。"
    else:
        label = f"表格左侧序号 {number} 的一行：原自动提取的“注射周期”为“{row.get('注射周期', '')}”。请核对原件上实际写的内容及所属列。"
    context: dict[str, Any] = {"display_excerpt": label, "related_record_id": record["record_id"],
                               "table_row_index": index}
    box = record.get("location")
    if isinstance(box, list) and len(box) == 4 and 0 <= index < len(record["data"]["rows"]):
        # OCR detects this table as a single block. The row highlight is only
        # an approximate navigation aid; never present it as a precise OCR box.
        x0, y0, x1, y1 = box
        row_top = y0 + (y1 - y0) * .20
        row_height = (y1 - row_top) / len(record["data"]["rows"])
        top = int(row_top + index * row_height)
        bottom = min(y1, int(row_top + (index + 1) * row_height) + 2)
        context["location"] = [x0, top, x1 if "all clinical observation columns" in reason else min(x1, x0 + int((x1 - x0) * .55)), bottom]
        context["location_is_approximate"] = True
    return context


def is_optional_context(item: dict[str, Any]) -> bool:
    """Keep source text, but do not require a separate click for explicit boilerplate."""
    reason = str(item.get("reason") or "").lower()
    claim = str(item.get("model_claim") or "")
    source = re.sub(r"<[^>]*>", " ", str(item.get("source_text") or ""))
    if "model_claim_not_supported_by_ocr" in reason:
        return claim.startswith("每日治疗时间：")
    if claim:
        return False
    # A model may describe a populated patient header as boilerplate. Keep it
    # mandatory whenever the excerpt itself carries a plausible patient fact.
    if re.search(r"(?:姓名|患者|出生|诊断|用药|药品|处方|结果|剂量|血压|心率)\s*[:：]|\d{4}[-/年]\d{1,2}|\d{3,}", source):
        return False
    administrative = ("address", "telephone", "phone", "contact", "地址", "电话", "联系信息")
    unfilled = ("blank", "empty", "not populated", "not filled", "no content", "空白", "为空", "无内容", "未填写")
    if any(term in reason for term in administrative) and any(term in reason for term in unfilled):
        remaining = re.sub(r"(?i)address|telephone|phone|contact|地址|电话|联系|本人|家属|[\W_]+", "", source)
        if not remaining:
            return True
    if re.search(r"姓名|出生|身份|诊断|用药|剂量|数值|日期|时间|手写|错误|不清|\b(?:name|identity|birth|diagnos\w*|medicat\w*|dose|value|date|time|illegib\w*|unclear|error)\b", reason):
        return False
    if any(marker in reason for marker in (
        "list numbering fragments preceding", "section heading",
        "facility header/address and phone fields not part of a clinical event",
        "header address and phone are blank and not represented by an event",
        "page title/header not part of any event", "page title/header not represented",
        "page header/title not represented", "institution name and address/phone line not linked",
        "报告页眉信息，未包含临床数据", "报告标题", "页眉标题", "页面标题", "文书标题",
        "机构名称/报告标题", "模板说明文字", "报告免责声明",
        "administrative notice text not represented", "standard advisory notice to patient",
        "告知性说明，非患者临床事件", "告知性说明文字，非具体诊疗事件",
        "告知性文书内容，非具体诊疗事件",
    )):
        return True
    return False


def is_focused_review_required(item: dict[str, Any]) -> bool:
    """Require a separate answer only for patient-specific, consequential uncertainty.

    All other excerpts remain visible with the PDF and all pages still require
    review. This policy is opt-in for newly staged OCR-v2 cases only.
    """
    if item.get("review_origin") == "residual_text":
        return False
    reason = str(item.get("reason") or "").lower()
    claim = str(item.get("model_claim") or "")
    source = str(item.get("source_text") or "")
    if "☑" in reason or (item.get("source_scope") != "whole_ocr_page" and len(source) < 300 and "☑" in source):
        return True
    if claim and "model_claim_not_supported_by_ocr" in reason:
        return bool(re.search(r"\d|诊断|药|治疗|注射|剂量|结果|阳性|阴性|name|birth", claim, re.I))
    if is_optional_context(item):
        return False
    if re.search(r"image reference|image content|embedded image|图片引用|图像引用|报告标题|页眉|section heading", reason):
        return False
    if re.search(r"blank|empty|unfilled|unchecked|placeholder|未填写|为空|空白|未勾选|占位", reason):
        return False
    if re.search(r"signature|signer|签名|签署", reason) and not re.search(r"日期.*(早于|不同|矛盾|错误)|date.*(differ|earlier|wrong)", reason):
        return False
    return bool(re.search(
        r"姓名|身份|不同名字|出生|诊断|剂量|注射|给药|用药|药物|家族史|病史|检查结果|检测结果|化验|数值|单位|勾选|结果|日期.*(早于|不同|矛盾|错误)|"
        r"patient name|identity|birth|diagnos|dose|injection|medicat|prescri|test result|measurement|value|column misalignment|"
        r"different names|date.*(differ|earlier|wrong)", reason, re.I))


def is_image_reference_only(item: dict[str, Any]) -> bool:
    """A Markdown image path is a viewing cue, not one independent clinical fact."""
    reason = str(item.get("reason") or "").lower()
    source = str(item.get("source_text") or "")
    return (bool(re.search(r"image|图像|图片|图表", reason))
            and bool(IMAGE_REFERENCE.search(source))
            and not IMAGE_REFERENCE.sub("", source).strip())


def is_blank_checkbox_template(item: dict[str, Any]) -> bool:
    """Only group boxes explicitly described as an unfilled form, not treatment choices."""
    reason = str(item.get("reason") or "").lower()
    return ("checkbox template only; no values entered" in reason
            or "空白模板中的复选框选项，未勾选，不代表实际检查结果" in reason)


def attention_record_context(item: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    path = str(item.get("data_path") or "")
    if path.startswith("data."):
        field = path.split(".", 2)[1]
        matches = [record for record in records if field in record.get("data", {})]
        if len(matches) == 1:
            return {"related_record_id": matches[0]["record_id"], "target_field": field}
    if item.get("source_scope") == "whole_ocr_page":
        return {}
    needle = normalized_full(item.get("source_text"))
    if not 8 <= len(needle) <= 240:
        return {}
    matches = []
    for record in records:
        haystack = normalized_full(record.get("verbatim_ocr_quote"))
        if needle in haystack or (len(haystack) >= 15 and haystack in needle and len(needle) <= len(haystack) * 2):
            matches.append(record)
    if len(matches) == 1:
        return {"related_record_id": matches[0]["record_id"]}
    if len(needle) > 80:
        return {}
    aliases = {"ethnicity": "民族", "request_reason": "申请原因", "spo2": "SpO2",
               "pef_expected_value": "PEF预计值", "pef_personal_best": "PEF个人最佳值",
               "physician_signature": "医师签名", "technician_signature": "技师签名"}
    key_matches = []
    for record in records:
        matched_keys = [key for key in record.get("data", {})
                        if any(len(term) >= 3 and term in needle for term in
                               {normalized_full(key), normalized_full(aliases.get(key.lower(), ""))})]
        if matched_keys:
            key_matches.append((record, matched_keys))
    if len(key_matches) == 1:
        record, keys = key_matches[0]
        return {"related_record_id": record["record_id"],
                **({"target_field": keys[0]} if len(keys) == 1 else {})}
    return {}


def attention_display(item: dict[str, Any]) -> str | None:
    reason = str(item.get("reason") or "")
    claim = str(item.get("model_claim") or "").strip()
    if claim:
        path = str(item.get("data_path") or "").removeprefix("data.")
        return f"候选字段 {path}：{plain_summary(claim, 145)}。请核对原件，尤其不要把空白选项当作已填写结果。"
    if is_optional_context(item):
        return "通用说明、标题或编号残片；原文仍保留，通常不需作为患者诊疗信息录入。"
    raw = str(item.get("source_text") or "")
    if "checkbox template only" in reason.lower():
        clean = " ".join(re.sub(r"<[^>]*>", " ", raw).split())
        section = clean.split("☐", 1)[0].strip(" ：、")
        section = section if 1 <= len(section) <= 24 else "本页选项区"
        return f"{section}：原自动提取为均未勾选。请看原件是否确有勾选；若有，录入对应的患者信息。"
    if len(raw) > 250:
        return f"{plain_summary(reason, 90)}；原文较长，请重点核对数值、勾选或实际操作。"
    return None


class ReviewStore:
    def __init__(self, workspace: Path):
        self.workspace = workspace.resolve()
        self.patients = self.workspace / "patients"
        self.runtime = self.workspace / ".review-runtime"
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runtime.chmod(0o700)
        self.db_path = self.runtime / "review.sqlite3"
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS case_source (
                    case_id TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL, fixed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_revision (
                    case_id TEXT NOT NULL, task_id TEXT NOT NULL, revision INTEGER NOT NULL,
                    decision_json TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL,
                    restored_from INTEGER, PRIMARY KEY(case_id, task_id, revision)
                );
                CREATE TABLE IF NOT EXISTS publication (
                    case_id TEXT NOT NULL, version INTEGER NOT NULL, file_name TEXT NOT NULL,
                    sha256 TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(case_id, version)
                );
                CREATE TABLE IF NOT EXISTS publication_event (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL,
                    action TEXT NOT NULL, version INTEGER NOT NULL,
                    reviewer TEXT NOT NULL, created_at TEXT NOT NULL
                );
            """)
        self.db_path.chmod(0o600)

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        return db

    def case_root(self, case_id: str) -> Path:
        if not CASE_RE.fullmatch(case_id):
            raise ValueError("Invalid case ID")
        root = (self.patients / case_id).resolve()
        if root.parent != self.patients.resolve() or not root.is_dir():
            raise FileNotFoundError("Case not found")
        return root

    def source(self, case_id: str) -> dict[str, Any]:
        root = self.case_root(case_id)
        files = ("his_candidate.json", "his_review_queue.json", "his_emr_document_candidates.json", "evidence_pages.json")
        if any(not (root / name).is_file() for name in files):
            raise ValueError("Case has no complete HIS staging package")
        return {name: read_json(root / name) for name in files}

    def source_digest(self, case_id: str) -> str:
        root = self.case_root(case_id)
        digest = hashlib.sha256()
        for name in ("his_candidate.json", "his_review_queue.json", "his_emr_document_candidates.json", "evidence_pages.json"):
            digest.update(name.encode("utf-8"))
            digest.update((root / name).read_bytes())
        return digest.hexdigest()

    def check_fixed_source(self, case_id: str) -> None:
        with self.connect() as db:
            row = db.execute("SELECT source_sha256 FROM case_source WHERE case_id=?", (case_id,)).fetchone()
        if row is not None and row["source_sha256"] != self.source_digest(case_id):
            raise RuntimeError("Source case package changed after review began; old decisions cannot be reused")

    def case_list(self) -> list[dict[str, Any]]:
        result = []
        for root in sorted(self.patients.glob("case-*")):
            try:
                data = self.source(root.name)
            except (ValueError, FileNotFoundError, json.JSONDecodeError):
                continue
            tasks = self.tasks(root.name, data)
            latest = self.latest_decisions(root.name)
            counts = self.counts(tasks, latest)
            result.append({"case_id": root.name,
                           "display_name": data["his_candidate.json"]["patient"]["display_name_candidate"],
                           "page_count": data["his_candidate.json"]["review_summary"]["source_page_count"],
                           "review": counts, "latest_publication": self.latest_publication(root.name)})
        return result

    def import_case_zip(self, archive: Path) -> dict[str, Any]:
        """Import one complete, preprocessed case bundle; never replace an existing case."""
        with zipfile.ZipFile(archive) as package:
            infos = package.infolist()
            if not infos or len(infos) > 3000:
                raise ValueError("ZIP is empty or contains too many entries")
            roots = {PurePosixPath(info.filename).parts[0] for info in infos if info.filename}
            if len(roots) != 1:
                raise ValueError("ZIP must contain exactly one case-ID top-level folder")
            case_id = roots.pop()
            if not CASE_RE.fullmatch(case_id):
                raise ValueError("ZIP top-level folder must be a case ID, such as case-004")
            if (self.patients / case_id).exists():
                raise FileExistsError("Case already exists; import under a new case ID instead of overwriting review history")
            total = 0
            names = set()
            for info in infos:
                path = PurePosixPath(info.filename)
                if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != case_id:
                    raise ValueError("Unsafe ZIP path")
                if info.filename in names:
                    raise ValueError("Duplicate ZIP entry")
                names.add(info.filename)
                if stat.S_ISLNK((info.external_attr >> 16) & 0xFFFF):
                    raise ValueError("ZIP symlinks are not allowed")
                total += info.file_size
                if total > 350 * 1024 * 1024:
                    raise ValueError("Uncompressed case bundle exceeds 350 MB")
            with tempfile.TemporaryDirectory(prefix="case-import-", dir=self.runtime) as temporary:
                staged = Path(temporary) / case_id
                for info in infos:
                    relative = PurePosixPath(info.filename)
                    target = Path(temporary).joinpath(*relative.parts)
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True, mode=0o700)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with package.open(info) as source, target.open("wb") as destination:
                        while chunk := source.read(1024 * 1024):
                            destination.write(chunk)
                    target.chmod(0o600)
                required = ("his_candidate.json", "his_review_queue.json",
                            "his_emr_document_candidates.json", "evidence_pages.json")
                if any(not (staged / name).is_file() for name in required):
                    raise ValueError("Case bundle lacks HIS candidate, review queue, EMR documents, or OCR evidence")
                candidate = read_json(staged / "his_candidate.json")
                evidence = read_json(staged / "evidence_pages.json")
                queue = read_json(staged / "his_review_queue.json")
                emr_candidates = read_json(staged / "his_emr_document_candidates.json")
                if (candidate.get("case_id") != case_id or queue.get("case_id") != case_id
                        or candidate.get("status") != "candidate_not_imported"
                        or not candidate.get("source_documents") or not candidate.get("clinical_records")
                        or not evidence.get("pages")
                        or len(evidence["pages"]) != candidate.get("review_summary", {}).get("source_page_count")):
                    raise ValueError("Case ID or OCR page count does not match candidate")
                for document in candidate.get("source_documents", []):
                    relative = PurePosixPath(document["original_pdf"])
                    if relative.is_absolute() or '..' in relative.parts or relative.parts[0] != "original_pdfs":
                        raise ValueError("Unsafe source PDF path")
                    path = staged.joinpath(*relative.parts)
                    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != document["original_pdf_sha256"]:
                        raise ValueError("Original PDF missing or changed")
                self.tasks(case_id, {"his_candidate.json": candidate, "his_review_queue.json": queue,
                                     "his_emr_document_candidates.json": emr_candidates,
                                     "evidence_pages.json": evidence})
                staged.chmod(0o700)
                self.patients.mkdir(parents=True, exist_ok=True)
                os.replace(staged, self.patients / case_id)
        return {"case_id": case_id, "page_count": len(evidence["pages"]),
                "status": "imported_to_review_queue_not_published"}

    def tasks(self, case_id: str, data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        data = data or self.source(case_id)
        candidate = data["his_candidate.json"]
        queue = data["his_review_queue.json"]
        pages = data["evidence_pages.json"]["pages"]
        page_by_id = {page["page_id"]: page for page in pages}
        documents = {item["document_id"]: item for item in candidate["source_documents"]}
        records_by_page: dict[str, list[dict[str, Any]]] = {page_id: [] for page_id in page_by_id}
        for record in candidate["clinical_records"]:
            # A record is reviewed with its first source page; every source page
            # still has to be reviewed before publication.
            refs = record.get("source_refs") or []
            if not refs or refs[0].get("page_id") not in records_by_page:
                raise ValueError(f"Clinical record {record.get('record_id')} has no valid source page")
            page_id = refs[0]["page_id"]
            records_by_page[page_id].append({
                "record_id": record["record_id"], "kind": record["kind"],
                "occurred_at_candidate": record.get("occurred_at_candidate"),
                "data": record["data"], "verbatim_ocr_quote": record.get("verbatim_ocr_quote", ""),
                "high_risk_action_review": record.get("high_risk_action_review", False),
                "location": locate_on_page(page_by_id[page_id], record.get("verbatim_ocr_quote")),
            })
        attention_by_page: dict[str, list[dict[str, Any]]] = {page_id: [] for page_id in page_by_id}
        seen_image_pages: set[str] = set()
        seen_blank_checkbox_pages: set[str] = set()
        blank_checkbox_counts = Counter(item.get("page_id") for item in queue.get("uncertain_items", [])
                                        if is_blank_checkbox_template(item))
        seen_exact_reminders: dict[str, set[tuple[str, str, str, str]]] = {page_id: set() for page_id in page_by_id}
        for index, item in enumerate(queue.get("uncertain_items", [])):
            page_id = item.get("page_id")
            if page_id not in attention_by_page:
                raise ValueError(f"Uncertain source item {index} has no valid PDF page")
            context = table_attention_context(item, records_by_page[page_id])
            if not context.get("related_record_id"):
                context.update(attention_record_context(item, records_by_page[page_id]))
            review_required = (is_focused_review_required(item) if queue.get("review_policy") == "focused_v2"
                               else not is_optional_context(item))
            image_group = is_image_reference_only(item)
            if image_group:
                review_required = review_required and page_id not in seen_image_pages
                seen_image_pages.add(page_id)
            checkbox_group = is_blank_checkbox_template(item)
            if checkbox_group:
                review_required = review_required and page_id not in seen_blank_checkbox_pages
                seen_blank_checkbox_pages.add(page_id)
            exact_key = (" ".join(str(item.get("reason") or "").lower().split()),
                         normalized_full(item.get("source_text")),
                         normalized_full(item.get("model_claim")), str(item.get("data_path") or ""))
            if exact_key[1] and exact_key in seen_exact_reminders[page_id]:
                review_required = False
            seen_exact_reminders[page_id].add(exact_key)
            attention_by_page[page_id].append({
                "id": f"uncertain:{index}", "kind": "source_uncertainty",
                "excerpt": item.get("source_text") or "", "reason": item.get("reason") or "",
                "location": locate_on_page(page_by_id[page_id], item.get("source_text")),
                "review_required": review_required,
                "display_excerpt": (f"请逐一核对本页 {len(page_by_id[page_id].get('image_refs', []))} 张图像或曲线；"
                                    "若有检查结果或手写信息未录入，请补充到本页记录。"
                                    if image_group and review_required else
                                    f"本页有 {blank_checkbox_counts[page_id]} 处自动判为未勾选的模板区域；"
                                    "请对照原件确认没有实际勾选，若有请补充对应记录。"
                                    if checkbox_group and review_required else attention_display(item)),
                "all_page_images": image_group and review_required,
                **context,
            })
        for index, item in enumerate(queue.get("manual_quality_flags", [])):
            page_id = item.get("page_id")
            if page_id not in attention_by_page:
                raise ValueError(f"Quality flag {index} has no valid PDF page")
            focus = str(item.get("focus") or "").strip()
            reason = str(item.get("reason") or "").strip()
            if not focus or not reason:
                raise ValueError(f"Quality flag {index} needs a focus and reason")
            attention_by_page[page_id].append({
                "id": f"quality:{index}", "kind": "quality_gate", "excerpt": focus,
                "reason": reason, "display_excerpt": reason, "focus": focus,
                "location": None, "review_required": item.get("review_required", True),
                **{key: item[key] for key in ("related_record_id", "target_field", "table_row_index") if key in item},
            })
        identity_issues: list[tuple[int, dict[str, Any]]] = []
        for index, issue in enumerate(queue.get("manifest_issues", [])):
            if issue.get("code") in {"conflicting_name_candidates", "conflicting_birth_date_candidates"}:
                identity_issues.append((index, issue))
            else:
                page_id = issue.get("page_id") or next(iter(issue.get("source_pages") or []), None)
                if page_id not in attention_by_page:
                    raise ValueError(f"Source issue {index} has no valid PDF page")
                attention_by_page[page_id].append({
                    "id": f"issue:{index}", "kind": "source_issue",
                    "excerpt": issue.get("reference") or issue.get("code") or "",
                    "reason": issue.get("code") or "", "location": None, "review_required": True,
                })
        tasks: list[dict[str, Any]] = []
        for page in pages:
            page_id = page["page_id"]
            doc = documents.get(page["document_id"], {})
            number = page.get("page_number_1_based") or int(page_id.rsplit("-p", 1)[1])
            records = records_by_page[page_id]
            attention = attention_by_page[page_id]
            tasks.append({"task_id": f"page:{page_id}", "category": "page",
                          "priority": "high" if attention or any(record["high_risk_action_review"] for record in records) else "normal",
                          "title": f"{doc.get('title', page['document_id'])} · 第 {number} 页",
                          "page_id": page_id, "document_id": page["document_id"],
                          "pdf_page": number, "content_start": page_content_start(page),
                          "page_crops": [{"index": index, "reference": ref["reference"],
                                          "exists": ref["exists"]}
                                         for index, ref in enumerate(page.get("image_refs", []))],
                          "source_page_ids": [page_id],
                          "current_value": page["raw_mmd"], "records": records, "attention": attention,
                          "summary": f"{len(records)} 条提取信息 · {sum(item.get('review_required', True) for item in attention)} 处重点提醒",
                          "help": "对照左侧原件检查本页所有信息与提醒；需要修改时直接编辑对应字段。"})
        for index, issue in identity_issues:
            code = issue["code"]
            refs = issue.get("source_pages") or [issue.get("page_id")]
            refs = [ref for ref in refs if ref in page_by_id]
            titles = {"conflicting_name_candidates": "确认患者姓名",
                      "conflicting_birth_date_candidates": "确认出生日期"}
            tasks.append({"task_id": f"issue:{index}", "category": "issue", "priority": "critical",
                          "issue_code": code, "title": titles.get(code, code),
                          "page_id": refs[0] if refs else None, "source_page_ids": refs,
                          "current_value": issue, "summary": plain_summary(issue.get("values")),
                          "source_locations": {ref: locate_on_page(page_by_id[ref], issue.get("values") or []) for ref in refs},
                          "help": "请从原件明确确认，不要直接照抄自动提取的候选值。"})
        return tasks

    def latest_decisions(self, case_id: str) -> dict[str, dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT r.task_id, r.revision, r.decision_json, r.reviewer, r.created_at
                FROM task_revision r JOIN (
                  SELECT task_id, MAX(revision) AS latest FROM task_revision
                  WHERE case_id=? GROUP BY task_id
                ) x ON x.task_id=r.task_id AND x.latest=r.revision
                WHERE r.case_id=?
            """, (case_id, case_id)).fetchall()
        return {row["task_id"]: {**json.loads(row["decision_json"]), "revision": row["revision"],
                                 "reviewer": row["reviewer"], "reviewed_at": row["created_at"]} for row in rows}

    @staticmethod
    def counts(tasks: list[dict[str, Any]], decisions: dict[str, dict[str, Any]]) -> dict[str, int]:
        def complete(task: dict[str, Any]) -> bool:
            decision = decisions.get(task["task_id"], {})
            if decision.get("resolution") not in RESOLVED:
                return False
            if task["category"] == "page":
                reviews = decision.get("attention_reviews") or {}
                return all(reviews.get(item["id"], {}).get("status") in {"confirmed", "corrected"}
                           for item in task["attention"] if item.get("review_required", True)) and not any(
                    review.get("status") in {"needs_change", "unresolved"} for review in reviews.values())
            return True

        completed = sum(complete(task) for task in tasks)
        unresolved = sum(decisions.get(task["task_id"], {}).get("resolution") == "unresolved" for task in tasks)
        return {"total": len(tasks), "completed": completed,
                "remaining": len(tasks) - completed, "unresolved": unresolved}

    def case_detail(self, case_id: str) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        data = self.source(case_id)
        tasks = self.tasks(case_id, data)
        latest = self.latest_decisions(case_id)
        candidate = data["his_candidate.json"]
        return {"case_id": case_id, "patient": candidate["patient"],
                "source_documents": candidate["source_documents"],
                "review": self.counts(tasks, latest),
                "latest_publication": self.latest_publication(case_id),
                "review_state_token": self.review_state_token(case_id),
                "tasks": [{**task, "decision": latest.get(task["task_id"])} for task in tasks]}

    def page_detail(self, case_id: str, page_id: str) -> dict[str, Any]:
        data = self.source(case_id)
        for page in data["evidence_pages.json"]["pages"]:
            if page["page_id"] == page_id:
                return {"page_id": page_id, "raw_mmd": page["raw_mmd"],
                        "document_id": page_id.rsplit("-p", 1)[0],
                        "pdf_page": int(page_id.rsplit("-p", 1)[1]),
                        "image_refs": page.get("image_refs", [])}
        raise FileNotFoundError("Page not found")

    def page_crop_path(self, case_id: str, page_id: str, index: int) -> Path:
        page = self.page_detail(case_id, page_id)
        refs = page["image_refs"]
        if index < 0 or index >= len(refs):
            raise FileNotFoundError("OCR crop not found")
        ref = refs[index]
        if not ref.get("exists") or not ref.get("asset_path"):
            raise FileNotFoundError("OCR crop is missing; review the original PDF")
        root = self.case_root(case_id)
        allowed = (root / "source" / page["document_id"] / "images").resolve()
        path = (root / ref["asset_path"]).resolve()
        if not path.is_relative_to(allowed) or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            raise ValueError("Unsafe OCR crop path")
        if not path.is_file():
            raise FileNotFoundError("OCR crop file not found")
        return path

    def pdf_path(self, case_id: str, document_id: str) -> Path:
        data = self.source(case_id)["his_candidate.json"]
        for document in data["source_documents"]:
            if document["document_id"] == document_id:
                path = (self.case_root(case_id) / document["original_pdf"]).resolve()
                if path.parent != (self.case_root(case_id) / "original_pdfs").resolve():
                    raise ValueError("Invalid source PDF path")
                if hashlib.sha256(path.read_bytes()).hexdigest() != document["original_pdf_sha256"]:
                    raise RuntimeError("Original PDF changed; review is blocked until the source is repaired")
                return path
        raise FileNotFoundError("Document not found")

    def page_image_path(self, case_id: str, page_id: str) -> Path:
        page = self.page_detail(case_id, page_id)
        pdf = self.pdf_path(case_id, page["document_id"])
        cache = self.runtime / "page-images" / case_id
        cache.mkdir(parents=True, exist_ok=True, mode=0o700)
        cache.chmod(0o700)
        output = cache / f"{page_id}.png"
        if output.is_file():
            return output
        converter = shutil.which("pdftoppm")
        if not converter:
            bundled = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/bin/override/pdftoppm"
            converter = str(bundled) if bundled.is_file() else None
        if not converter:
            raise RuntimeError("PDF page renderer pdftoppm is unavailable")
        with tempfile.TemporaryDirectory(prefix="render-", dir=cache) as temporary:
            prefix = Path(temporary) / "page"
            subprocess.run([converter, "-f", str(page["pdf_page"]), "-l", str(page["pdf_page"]),
                            "-singlefile", "-scale-to", "1800", "-png", str(pdf), str(prefix)],
                           check=True, capture_output=True, timeout=60)
            rendered = prefix.with_suffix(".png")
            if not rendered.is_file() or rendered.stat().st_size == 0:
                raise RuntimeError("PDF page rendering produced no image")
            rendered.replace(output)
            output.chmod(0o600)
        return output

    def validate_decision(self, task: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
        resolution = value.get("resolution")
        if resolution not in DECISIONS:
            raise ValueError("Invalid resolution")
        reviewer = str(value.get("reviewer") or "").strip()
        if not reviewer or len(reviewer) > 80:
            raise ValueError("Reviewer name is required (max 80 characters)")
        notes = str(value.get("notes") or "").strip()
        if len(notes) > 5000:
            raise ValueError("Review note is too long")
        corrected_value = value.get("corrected_value") or None
        record_overrides = value.get("record_overrides") or {}
        attention_reviews = value.get("attention_reviews") or {}
        date_reviews = value.get("date_reviews") or {}
        if task["category"] == "page":
            if resolution == "not_applicable":
                raise ValueError("Every original PDF page must be reviewed")
            if corrected_value is not None and (not isinstance(corrected_value, str) or not corrected_value.strip()):
                raise ValueError("Corrected page text must be nonempty")
            if not isinstance(record_overrides, dict):
                raise ValueError("Record changes must be an object")
            if not isinstance(attention_reviews, dict):
                raise ValueError("Attention reviews must be an object")
            allowed_attention = {item["id"] for item in task["attention"]}
            required_attention = {item["id"] for item in task["attention"] if item.get("review_required", True)}
            for attention_id, review in attention_reviews.items():
                if attention_id not in allowed_attention or not isinstance(review, dict):
                    raise ValueError("Attention review does not belong to this PDF page")
                if review.get("status") not in {"confirmed", "corrected", "needs_change", "unresolved"}:
                    raise ValueError("Invalid attention review status")
            if resolution in RESOLVED:
                if any(attention_reviews.get(item_id, {}).get("status") not in {"confirmed", "corrected"}
                       for item_id in required_attention):
                    raise ValueError("Every page reminder marked required must be confirmed or corrected before completion")
                if any(review.get("status") in {"needs_change", "unresolved"}
                       for review in attention_reviews.values()):
                    raise ValueError("A reminder flagged by the reviewer must be resolved before page completion")
                if any(review["status"] == "corrected" for review in attention_reviews.values()) and not (
                        corrected_value is not None or record_overrides):
                    raise ValueError("A corrected reminder needs a saved page or record change")
            allowed = {record["record_id"] for record in task["records"]}
            for record_id, override in record_overrides.items():
                if record_id not in allowed or not isinstance(override, dict):
                    raise ValueError("Record change does not belong to this PDF page")
                action = override.get("action")
                if action == "exclude":
                    continue
                corrected_record = override.get("corrected_record")
                if action != "corrected" or not isinstance(corrected_record, dict) or not isinstance(corrected_record.get("data"), dict):
                    raise ValueError("Corrected record must include edited fields")
                if corrected_record.get("kind") not in {"visit", "test", "diagnosis", "medication", "procedure", "immunotherapy", "history", "clinical_note", "other", "consent", "instruction", "signature", "administrative_note", "medication_options"}:
                    raise ValueError("Invalid corrected record kind")
            try:
                from .date_review import review_key, valid_confirmation
            except ImportError:
                from date_review import review_key, valid_confirmation
            if not isinstance(date_reviews,dict):raise ValueError('Date reviews must be an object')
            targets={}
            for record in task['records']:
                override=record_overrides.get(record['record_id']) or {}
                if override.get('action')=='exclude':continue
                effective={**record,**(override.get('corrected_record') or {})}
                targets[review_key(record['record_id'])]=(effective,0)
                rows=(effective.get('data') or {}).get('rows')
                if isinstance(rows,list):
                    for i,row in enumerate(rows):
                        if isinstance(row,dict) and '注射日期' in row:targets[review_key(record['record_id'],i+1)]=(effective,i+1)
            for key,review in date_reviews.items():
                belongs=(key in allowed or any(re.fullmatch(re.escape(record_id)+r':row:[1-9]\d*',key) for record_id in allowed))
                if not belongs or not isinstance(review,dict):raise ValueError('日期核查项不属于本页记录')
                if review.get('state')!='unknown_confirmed' or not str(review.get('reason') or '').strip() or len(str(review['reason']))>500:
                    raise ValueError('请填写原件无明确日期的核查说明（最多500字）')
            # A later content change invalidates the old date confirmation. Do
            # not carry it onto a different row/result after editing or restore.
            date_reviews={key:review for key,review in date_reviews.items() if key in targets
                and valid_confirmation(targets[key][0],review,targets[key][1])}
            if resolution == "verified" and (corrected_value is not None or record_overrides):
                raise ValueError("A page with changes must be saved as corrected")
            if resolution == "corrected" and corrected_value is None and not record_overrides:
                raise ValueError("There is no page or field correction to save")
        if task["category"] == "issue" and task.get("issue_code") in {
            "conflicting_name_candidates", "conflicting_birth_date_candidates"
        } and resolution in RESOLVED:
            if resolution != "corrected" or not isinstance(corrected_value, str) or not corrected_value.strip():
                raise ValueError("Identity conflict needs a confirmed value from the original PDF")
            if task["issue_code"] == "conflicting_birth_date_candidates":
                try:
                    datetime.strptime(corrected_value, "%Y-%m-%d")
                except ValueError as error:
                    raise ValueError("Birth date must be YYYY-MM-DD") from error
        if resolution in RESOLVED and not notes:
            raise ValueError("A short evidence note is required for a completed review")
        return {"resolution": resolution, "notes": notes,
                "corrected_value": corrected_value if resolution in {"corrected", "draft", "unresolved"} else None,
                "record_overrides": record_overrides if task["category"] == "page" else {},
                "date_reviews": date_reviews if task["category"] == "page" else {},
                "attention_reviews": attention_reviews if task["category"] == "page" else {}}

    def save_decision(self, case_id: str, task_id: str, value: dict[str, Any]) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        task = next((task for task in self.tasks(case_id) if task["task_id"] == task_id), None)
        if task is None:
            raise FileNotFoundError("Review task not found")
        normalized = self.validate_decision(task, value)
        expected = value.get("expected_revision")
        if not isinstance(expected, int) or expected < 0:
            raise ValueError("expected_revision is required")
        reviewer = str(value["reviewer"]).strip()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source_digest = self.source_digest(case_id)
            pinned = db.execute("SELECT source_sha256 FROM case_source WHERE case_id=?", (case_id,)).fetchone()
            if pinned is None:
                db.execute("INSERT INTO case_source VALUES (?,?,?)", (case_id, source_digest, now()))
            elif pinned["source_sha256"] != source_digest:
                raise RuntimeError("Source case package changed during review")
            current = db.execute("SELECT MAX(revision) FROM task_revision WHERE case_id=? AND task_id=?",
                                 (case_id, task_id)).fetchone()[0] or 0
            if current != expected:
                raise RuntimeError("Review changed elsewhere; refresh before saving")
            revision = current + 1
            created_at = now()
            db.execute("INSERT INTO task_revision VALUES (?,?,?,?,?,?,?)",
                       (case_id, task_id, revision, json.dumps(normalized, ensure_ascii=False),
                        reviewer, created_at, None))
        return {**normalized, "revision": revision, "reviewer": reviewer, "reviewed_at": created_at}

    def history(self, case_id: str, task_id: str) -> list[dict[str, Any]]:
        if not any(task["task_id"] == task_id for task in self.tasks(case_id)):
            raise FileNotFoundError("Review task not found")
        with self.connect() as db:
            rows = db.execute("""SELECT revision,decision_json,reviewer,created_at,restored_from
                                 FROM task_revision WHERE case_id=? AND task_id=? ORDER BY revision DESC""",
                              (case_id, task_id)).fetchall()
            archived = []
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archived_task_revision'").fetchone():
                archived = db.execute("SELECT * FROM archived_task_revision WHERE case_id=? AND task_id=? ORDER BY created_at DESC, revision DESC",
                                      (case_id, task_id)).fetchall()
        result = [{**json.loads(row["decision_json"]), "revision": row["revision"],
                 "reviewer": row["reviewer"], "reviewed_at": row["created_at"],
                 "restored_from": row["restored_from"], "can_restore": True} for row in rows]
        result.extend({**json.loads(row["decision_json"]), "revision": row["revision"],
                       "reviewer": row["reviewer"], "reviewed_at": row["created_at"],
                       "archive_tag": row["archive_tag"], "can_restore": False,
                       "restore_block_reason": "旧输入已升级；仅供对照，不能覆盖当前修复数据"} for row in archived)
        result.append({"revision": 0, "resolution": "draft", "notes": "本次输入的原始候选内容，尚未核对",
                       "reviewer": "系统", "reviewed_at": "", "record_overrides": {},
                       "attention_reviews": {}, "corrected_value": None, "can_restore": True})
        return result

    def restore(self, case_id: str, task_id: str, target_revision: int,
                expected_revision: int, reviewer: str) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        task = next((task for task in self.tasks(case_id) if task["task_id"] == task_id), None)
        if task is None:
            raise FileNotFoundError("Review task not found")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT MAX(revision) FROM task_revision WHERE case_id=? AND task_id=?",
                                 (case_id, task_id)).fetchone()[0] or 0
            if current != expected_revision:
                raise RuntimeError("Review changed elsewhere; refresh before restoring")
            if target_revision == 0:
                decision = {"record_overrides": {}, "attention_reviews": {}, "corrected_value": None,
                            "notes": "已恢复本次输入的原始候选，请重新核对"}
            else:
                row = db.execute("SELECT decision_json FROM task_revision WHERE case_id=? AND task_id=? AND revision=?",
                                 (case_id, task_id, target_revision)).fetchone()
                if row is None:
                    raise FileNotFoundError("Review revision not found")
                decision = json.loads(row["decision_json"])
            # Restore content, not an obsolete sign-off. Completion requires a new review.
            decision = self.validate_decision(task, {**decision, "resolution": "draft", "reviewer": reviewer})
            created_at = now()
            db.execute("INSERT INTO task_revision VALUES (?,?,?,?,?,?,?)",
                       (case_id, task_id, current + 1, json.dumps(decision, ensure_ascii=False), reviewer.strip(), created_at, target_revision))
        return {**decision, "revision": current + 1, "reviewer": reviewer,
                "reviewed_at": created_at, "restored_from": target_revision}

    def materialize(self, case_id: str) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        data = self.source(case_id)
        tasks = self.tasks(case_id, data)
        decisions = self.latest_decisions(case_id)
        counts = self.counts(tasks, decisions)
        if counts["remaining"]:
            raise ValueError(f"{counts['remaining']} review task(s) remain; publication is blocked")
        candidate = copy.deepcopy(data["his_candidate.json"])
        candidate["status"] = "clinician_reviewed_research_snapshot"
        candidate["patient"].pop("identity_mentions_unverified", None)
        for index, issue in enumerate(data["his_review_queue.json"]["manifest_issues"]):
            if issue["code"] == "conflicting_name_candidates":
                decision = decisions[f"issue:{index}"]
                candidate["patient"]["display_name_candidate"] = decision["corrected_value"].strip()
            if issue["code"] == "conflicting_birth_date_candidates":
                decision = decisions[f"issue:{index}"]
                candidate["patient"]["birth_date"] = decision["corrected_value"].strip()
        candidate["patient"]["import_status"] = "reviewed_for_research_module"
        candidate["patient"]["name_check_level"] = "reviewed_for_research_module"
        records = []
        for record in candidate["clinical_records"]:
            page_id = record["source_refs"][0]["page_id"]
            decision = decisions[f"page:{page_id}"]
            override = decision.get("record_overrides", {}).get(record["record_id"])
            if override and override["action"] == "exclude":
                continue
            if override and override["action"] == "corrected":
                corrected = override["corrected_record"]
                record["kind"] = corrected["kind"]
                record["occurred_at_candidate"] = corrected.get("occurred_at_candidate")
                record["data"] = corrected["data"]
                record["date_status"] = "reviewed"
            record["clinical_assertion_status"] = "reviewed_for_research_module"
            record["import_status"] = "published_to_read_only_case_library"
            record["review"] = {key: decision[key] for key in ("resolution", "notes", "reviewer", "reviewed_at", "revision")}
            record["review"]["source_page_id"] = page_id
            record["review"]["date_reviews"] = {key:value for key,value in decision.get('date_reviews',{}).items()
                if key==record['record_id'] or key.startswith(record['record_id']+':row:')}
            if override:
                record["review"]["field_action"] = override["action"]
            records.append(record)
        candidate["clinical_records"] = records
        grouped: dict[str, list[str]] = {}
        for record in records:
            grouped.setdefault(record["kind"], []).append(record["record_id"])
        candidate["record_groups"] = grouped
        outpatient_ids = {doc["document_id"] for doc in candidate["source_documents"]
                          if doc.get("document_kind") == "outpatient_record"}
        encounters: dict[str, dict[str, Any]] = {}
        for record in records:
            when = record.get("occurred_at_candidate")
            if record["kind"] != "visit" or not isinstance(when, str) or "T" not in when:
                continue
            try:
                minute = datetime.fromisoformat(when).isoformat(timespec="minutes")
            except ValueError:
                continue
            refs = [ref for ref in record["source_refs"] if ref["document_id"] in outpatient_ids]
            if not refs:
                continue
            key = f"{refs[0]['document_id']}:{minute}"
            group = encounters.setdefault(key, {"encounter_candidate_id": f"enc-reviewed-{len(encounters)+1:03d}",
                                                "occurred_at_candidate": minute, "visit_record_ids": [],
                                                "source_page_ids": [], "import_status": "published_to_read_only_case_library"})
            group["visit_record_ids"].append(record["record_id"])
            group["source_page_ids"].extend(ref["page_id"] for ref in refs)
        for encounter in encounters.values():
            encounter["source_page_ids"] = sorted(set(encounter["source_page_ids"]))
        candidate["encounter_candidates"] = sorted(encounters.values(), key=lambda item: item["occurred_at_candidate"])
        candidate["reviewed_clarifications"] = []
        for index, item in enumerate(data["his_review_queue.json"].get("uncertain_items", [])):
            decision = decisions.get(f"page:{item.get('page_id')}")
            candidate["reviewed_clarifications"].append({"source": item,
                "reviewed_with_page": item.get("page_id"),
                "page_review_revision": decision["revision"] if decision else None,
                "attention_review": decision.get("attention_reviews", {}).get(f"uncertain:{index}") if decision else None})
        for index, item in enumerate(data["his_review_queue.json"].get("manual_quality_flags", [])):
            decision = decisions.get(f"page:{item.get('page_id')}")
            candidate["reviewed_clarifications"].append({"source": item,
                "reviewed_with_page": item.get("page_id"),
                "page_review_revision": decision["revision"] if decision else None,
                "attention_review": decision.get("attention_reviews", {}).get(f"quality:{index}") if decision else None})
        by_page = {page["page_id"]: page for page in data["evidence_pages.json"]["pages"]}
        reviewed_documents = []
        for document in data["his_emr_document_candidates.json"]["documents"]:
            content = []
            for page_id in document["source_page_ids"]:
                page_decision = decisions[f"page:{page_id}"]
                raw = page_decision.get("corrected_value") or by_page[page_id]["raw_mmd"]
                page_number = int(page_id.rsplit("-p", 1)[1])
                content.append({"type": "heading", "attrs": {"level": 2},
                                "content": [{"type": "text", "text": f"第 {page_number} 页"}]})
                if not page_decision.get("corrected_value"):
                    content.append({"type": "paragraph", "content": [{"type": "text",
                        "text": "以下为原始 OCR 转录，仅作证据；与审核后的结构化更正不一致时，以更正记录为准。"}]})
                content.extend({"type": "paragraph", "content": [{"type": "text", "text": line}]}
                               for line in raw.splitlines() if line.strip())
                overrides = page_decision.get("record_overrides") or {}
                if overrides:
                    content.append({"type": "heading", "attrs": {"level": 3},
                                    "content": [{"type": "text", "text": "审核后的结构化更正"}]})
                    for record_id, override in overrides.items():
                        if override.get("action") == "exclude":
                            correction = f"候选记录 {record_id}：审核后排除。"
                        else:
                            correction = f"候选记录 {record_id}：" + json.dumps(
                                override.get("corrected_record"), ensure_ascii=False, separators=(",", ":"))
                        content.append({"type": "paragraph", "content": [{"type": "text", "text": correction}]})
            reviewed_documents.append({**document, "content": {"type": "doc", "content": content},
                                       "text_status": "reviewed_for_research_module",
                                       "import_status": "published_to_read_only_case_library"})
        candidate["reviewed_documents"] = reviewed_documents
        candidate["review_summary"] = {**candidate["review_summary"], **counts,
                                       "completed_at": now()}
        candidate["review_decisions"] = [{"task_id": task["task_id"], **decisions[task["task_id"]]}
                                         for task in tasks]
        candidate["review_state_sha256"] = hashlib.sha256(json.dumps(
            [(task["task_id"], decisions[task["task_id"]]["revision"]) for task in tasks],
            ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        candidate["warnings"].append("Published in local allergy case library only; native OpenHIS patient/encounter tables are unchanged.")
        return candidate

    def publish(self, case_id: str, reviewer: str) -> dict[str, Any]:
        reviewer = reviewer.strip()
        if not reviewer or len(reviewer) > 80:
            raise ValueError("Publisher name is required")
        snapshot = self.materialize(case_id)
        source_root = self.case_root(case_id)
        for document in snapshot["source_documents"]:
            path = (source_root / document["original_pdf"]).resolve()
            if path.parent != (source_root / "original_pdfs").resolve() or not path.is_file():
                raise ValueError("Original PDF missing or outside case directory")
            if hashlib.sha256(path.read_bytes()).hexdigest() != document["original_pdf_sha256"]:
                raise RuntimeError("Original PDF changed after candidate generation; publication blocked")
        root = self.runtime / "published" / case_id
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT task_id,MAX(revision) AS revision FROM task_revision
                                 WHERE case_id=? GROUP BY task_id ORDER BY task_id""", (case_id,)).fetchall()
            task_revisions = {row["task_id"]: row["revision"] for row in rows}
            current_fingerprint = hashlib.sha256(json.dumps(
                [(decision["task_id"], task_revisions.get(decision["task_id"]))
                 for decision in snapshot["review_decisions"]],
                ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
            if current_fingerprint != snapshot["review_state_sha256"]:
                raise RuntimeError("Review changed during publication; retry after refreshing")
            version = (db.execute("SELECT MAX(version) FROM publication WHERE case_id=?", (case_id,)).fetchone()[0] or 0) + 1
            snapshot["publication"] = {"version": version, "publisher": reviewer, "published_at": now()}
            snapshot["source_package_sha256"] = self.source_digest(case_id)
            path = root / f"version-{version:04d}.json"
            if path.exists():
                raise RuntimeError("An unpublished snapshot file already uses this version; refusing to overwrite it")
            write_json(path, snapshot)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            db.execute("INSERT INTO publication VALUES (?,?,?,?,?,?)",
                       (case_id, version, path.name, digest, reviewer, snapshot["publication"]["published_at"]))
            db.execute("INSERT INTO publication_event (case_id,action,version,reviewer,created_at) VALUES (?,?,?,?,?)",
                       (case_id, "publish", version, reviewer, snapshot["publication"]["published_at"]))
        return {**snapshot["publication"], "case_id": case_id, "sha256": digest}

    def latest_publication(self, case_id: str) -> dict[str, Any] | None:
        with self.connect() as db:
            return self.publication_state(case_id, db)

    def publication_state(self, case_id: str, db: sqlite3.Connection) -> dict[str, Any] | None:
        row = db.execute("SELECT version,sha256,reviewer,created_at FROM publication WHERE case_id=? ORDER BY version DESC LIMIT 1",
                         (case_id,)).fetchone()
        if row is None:
            return None
        event = db.execute("SELECT * FROM publication_event WHERE case_id=? ORDER BY event_id DESC LIMIT 1", (case_id,)).fetchone()
        return {**dict(row), "status": "withdrawn" if event and event["action"] != "publish" else "active",
                "event_id": event["event_id"] if event else 0,
                "changed_by": event["reviewer"] if event else row["reviewer"],
                "changed_at": event["created_at"] if event else row["created_at"]}

    def review_state_token(self, case_id: str, db: sqlite3.Connection | None = None) -> str:
        if db is None:
            with self.connect() as connection:
                return self.review_state_token(case_id, connection)
        rows = db.execute("SELECT task_id,MAX(revision) AS revision FROM task_revision WHERE case_id=? GROUP BY task_id ORDER BY task_id",
                          (case_id,)).fetchall()
        return hashlib.sha256(json.dumps([(row["task_id"], row["revision"]) for row in rows], separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def check_publication_action(state: dict[str, Any] | None, expected_version: int, expected_event_id: int, reviewer: str) -> None:
        if not reviewer.strip() or len(reviewer.strip()) > 80:
            raise ValueError("请填写操作人姓名（最多80字）")
        if not state:
            raise FileNotFoundError("尚无发布版本")
        if state["version"] != expected_version or state["event_id"] != expected_event_id:
            raise RuntimeError("发布状态已被其他操作更新，请刷新后重试")

    def withdraw(self, case_id: str, expected_version: int, expected_event_id: int, reviewer: str) -> dict[str, Any]:
        self.case_root(case_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self.publication_state(case_id, db)
            self.check_publication_action(state, expected_version, expected_event_id, reviewer)
            if state["status"] != "active":
                raise ValueError("病例已撤回，可直接继续审核")
            db.execute("INSERT INTO publication_event (case_id,action,version,reviewer,created_at) VALUES (?,?,?,?,?)",
                       (case_id, "withdraw", state["version"], reviewer.strip(), now()))
            return self.publication_state(case_id, db)

    def record_review_target(self, case_id: str, record_id: str, version: int | None = None) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        snapshot = self.published_case(case_id, version)
        if snapshot.get('source_package_sha256') != self.source_digest(case_id):
            raise ValueError('该历史版来自旧输入，不能直接更正；请先查看当前输入及原件')
        record = next((r for r in snapshot['clinical_records'] if r['record_id'] == record_id), None)
        if record is None:
            raise FileNotFoundError('发布版中不存在这条记录')
        targets = [task for task in self.tasks(case_id) if task['category'] == 'page'
                   and any(r['record_id'] == record_id for r in task.get('records', []))]
        if len(targets) != 1:
            raise ValueError('该记录不能唯一定位到当前审核页，禁止猜测修改位置')
        task = targets[0]
        decision = self.latest_decisions(case_id).get(task['task_id']) or {}
        return {'case_id': case_id, 'record_id': record_id, 'task_id': task['task_id'],
                'page_id': task['page_id'], 'pdf_page': task['pdf_page'],
                'document_id': task['document_id'], 'expected_revision': decision.get('revision', 0),
                'publication_state': self.latest_publication(case_id)}

    def begin_record_correction(self, case_id: str, record_id: str, value: dict[str, Any]) -> dict[str, Any]:
        target = self.record_review_target(case_id, record_id, int(value['version']))
        if target['publication_state']['version'] != int(value['version']):
            raise ValueError('只能更正当前发布版；旧版请使用历史版本恢复')
        reviewer = str(value.get('reviewer') or '').strip()
        task = next(t for t in self.tasks(case_id) if t['task_id'] == target['task_id'])
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.check_fixed_source(case_id)
            state = self.publication_state(case_id, db)
            self.check_publication_action(state, int(value['version']), int(value['expected_event_id']), reviewer)
            current = db.execute('SELECT revision,decision_json FROM task_revision WHERE case_id=? AND task_id=? ORDER BY revision DESC LIMIT 1',
                                 (case_id, target['task_id'])).fetchone()
            revision = current['revision'] if current else 0
            if revision != value.get('expected_revision'):
                raise RuntimeError('该页已被其他操作更新，请刷新后重试')
            saved = json.loads(current['decision_json']) if current else {}
            draft = self.validate_decision(task, {**saved, 'resolution': 'draft', 'reviewer': reviewer})
            # Preserve all existing changes and confirmations. Only this page
            # needs completion again, and old snapshots remain immutable.
            db.execute('INSERT INTO task_revision VALUES (?,?,?,?,?,?,?)',
                       (case_id, target['task_id'], revision+1, json.dumps(draft, ensure_ascii=False), reviewer, now(), revision or None))
            if state['status'] == 'active':
                db.execute('INSERT INTO publication_event(case_id,action,version,reviewer,created_at) VALUES(?,?,?,?,?)',
                           (case_id, 'withdraw', state['version'], reviewer, now()))
        return {**target, 'status': 'withdrawn', 'revision': revision+1}

    def restore_publication(self, case_id: str, target_version: int, expected_version: int,
                            expected_event_id: int, expected_review_state: str, reviewer: str) -> dict[str, Any]:
        self.check_fixed_source(case_id)
        snapshot = self.published_case(case_id, target_version)
        source_digest = self.source_digest(case_id)
        if snapshot.get("source_package_sha256", source_digest) != source_digest:
            raise ValueError("该发布版使用旧输入，不能覆盖当前修复数据；请逐页对照历史内容")
        tasks = {task["task_id"]: task for task in self.tasks(case_id)}
        saved = {item["task_id"]: item for item in snapshot["review_decisions"]}
        if set(saved) != set(tasks):
            raise ValueError("该发布版的页面或审核步骤已变化，不能整例恢复")
        prepared = {task_id: self.validate_decision(tasks[task_id], {**item, "resolution": "draft", "reviewer": reviewer})
                    for task_id, item in saved.items()}
        changed = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            state = self.publication_state(case_id, db)
            self.check_publication_action(state, expected_version, expected_event_id, reviewer)
            if self.review_state_token(case_id, db) != expected_review_state:
                raise RuntimeError("审核内容已被其他操作更新，请刷新后恢复")
            self.check_fixed_source(case_id)
            for task_id, item in saved.items():
                # Older snapshots lack a source digest. Their decisions must still belong
                # to the current live history; archived source generations cannot be reused.
                origin = db.execute("SELECT decision_json FROM task_revision WHERE case_id=? AND task_id=? AND revision=?",
                                    (case_id, task_id, item["revision"])).fetchone()
                if origin is None or any(item.get(key) != value for key, value in json.loads(origin["decision_json"]).items()):
                    raise ValueError("该发布版来自旧输入存档，不能覆盖当前修复数据")
                current = db.execute("SELECT revision,decision_json FROM task_revision WHERE case_id=? AND task_id=? ORDER BY revision DESC LIMIT 1",
                                     (case_id, task_id)).fetchone()
                current_value = self.validate_decision(tasks[task_id], {**json.loads(current["decision_json"]), "resolution": "draft", "reviewer": reviewer})
                if current_value == prepared[task_id]:
                    continue
                db.execute("INSERT INTO task_revision VALUES (?,?,?,?,?,?,?)", (case_id, task_id, current["revision"] + 1,
                           json.dumps(prepared[task_id], ensure_ascii=False), reviewer.strip(), now(), item["revision"]))
                changed += 1
            db.execute("INSERT INTO publication_event (case_id,action,version,reviewer,created_at) VALUES (?,?,?,?,?)",
                       (case_id, "restore", target_version, reviewer.strip(), now()))
        return {"case_id": case_id, "restored_version": target_version, "changed_tasks": changed,
                "status": "withdrawn", "message": "已恢复到审核草稿；变更的步骤需重新核对，发布版未被覆盖"}

    def publication_versions(self, case_id: str) -> list[dict[str, Any]]:
        self.case_root(case_id)
        with self.connect() as db:
            rows = db.execute("SELECT version,sha256,reviewer,created_at FROM publication WHERE case_id=? ORDER BY version DESC",
                              (case_id,)).fetchall()
        return [dict(row) for row in rows]

    def published_case(self, case_id: str, version: int | None = None) -> dict[str, Any]:
        state = self.latest_publication(case_id)
        if version is None and state and state["status"] == "withdrawn":
            raise FileNotFoundError("病例已撤回，当前无有效发布版")
        with self.connect() as db:
            if version is None:
                row = db.execute("SELECT file_name,sha256 FROM publication WHERE case_id=? ORDER BY version DESC LIMIT 1",
                                 (case_id,)).fetchone()
            else:
                row = db.execute("SELECT file_name,sha256 FROM publication WHERE case_id=? AND version=?",
                                 (case_id, version)).fetchone()
        if row is None:
            raise FileNotFoundError("Published case not found")
        path = self.runtime / "published" / case_id / row["file_name"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise RuntimeError("Published case snapshot checksum mismatch")
        return {**read_json(path), "publication_state": state}

    def published_list(self, query: str = "", include_withdrawn: bool = False) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT case_id,MAX(version) AS version FROM publication GROUP BY case_id ORDER BY case_id").fetchall()
        result = []
        for row in rows:
            state = self.latest_publication(row["case_id"])
            if state["status"] == "withdrawn" and not include_withdrawn:
                continue
            record = self.published_case(row["case_id"], row["version"])
            name = record["patient"]["display_name_candidate"] or ""
            if query and query not in name and query not in row["case_id"]:
                continue
            result.append({"case_id": row["case_id"], "display_name": name,
                           "birth_date": record["patient"].get("birth_date"),
                           "version": row["version"],
                           "record_count": len(record["clinical_records"]),
                           "status": state["status"], "event_id": state["event_id"],
                           "published_at": record["publication"]["published_at"]})
        return result
