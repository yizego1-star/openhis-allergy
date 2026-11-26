#!/usr/bin/env python3
"""Losslessly map audited CSV repairs into review candidates; never infer facts.

Run with the review service stopped. Old packages and SQLite are archived first.
Changed task revisions move to an archive table; unchanged decisions stay live.
"""
import argparse
import csv
import json
import re
import shutil
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

import ocr_pipeline as intake
from build_his_candidate import emr_document_candidates

WORKSPACE = Path(__file__).resolve().parents[1]
PROJECT = WORKSPACE.parent
sys.path.insert(0, str(WORKSPACE / 'review_app'))
from core import ReviewStore

def csv_rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        headers = reader.fieldnames
        rows = list(reader)
    if not headers or len(headers) != len(set(headers)) or any(None in row or None in row.values() for row in rows):
        raise ValueError(f'Invalid CSV width: {path}')
    if '阿罗格' in path.name and len(headers) != 32:
        raise ValueError(f'Expected 32 injection columns: {path}')
    return headers, rows


def essential_uncertainty(row):
    text = ' '.join(row.values())
    if not re.search('待(?:人工)?核对|无法判断|疑似', text):
        return False
    field = row.get('字段', '')
    return not re.search('电话|联系|住址|地址|签名|医生姓名|护士姓名', field)


def injection_uncertainty_keys(row):
    return [key for key, value in row.items()
            if re.search('待(?:人工)?核对|无法判断|疑似', str(value)) and '签名' not in key]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--intake', type=Path, required=True)
    parser.add_argument('--repair-plan', type=Path, required=True,
                        help='Local JSON with case_ids, hashes, and targets')
    args = parser.parse_args()
    source = args.intake.resolve()
    plan = intake.read_json(args.repair_plan)
    repaired = source / 'repaired_documents_v3_all_tables_field_complete'
    for name, expected in plan['hashes'].items():
        matches = list(repaired.glob(f'*/{name}'))
        if len(matches) != 1 or intake.sha256_file(matches[0]) != expected:
            raise ValueError(f'Missing or unexpected repair hash: {name}')
    for path in (source / 'table_field_recovery').glob('*字段恢复.csv'):
        csv_rows(path)
    store = ReviewStore(WORKSPACE)
    tag = datetime.now().strftime('%Y%m%d-%H%M%S')
    archive = PROJECT / 'archive' / f'before-v3-{tag}'
    archive.mkdir(parents=True, mode=0o700)
    with store.connect() as db, sqlite3.connect(archive / 'review.sqlite3') as backup:
        db.backup(backup)
    inputs = PROJECT / 'deepseek-OCR-input'
    if inputs.exists():
        raise FileExistsError('Unified input already exists; do not reapply blindly')
    inputs.mkdir(mode=0o700)
    summaries = []
    for case_id in plan['case_ids']:
        root = store.case_root(case_id)
        store.check_fixed_source(case_id)
        manifest = intake.read_json(root / 'manifest.json')
        candidate = intake.read_json(root / 'his_candidate.json')
        name = candidate['patient']['display_name_candidate']
        patient_input = inputs / 'cases' / name
        patient_input.mkdir(parents=True, mode=0o700)
        shutil.copytree(root / 'original_pdfs', patient_input / 'original_pdfs')
        for doc in manifest['documents']:
            shutil.copytree(root / 'source' / doc['document_id'], patient_input / 'ocr' / doc['source_folder_name'])
        if (root / 'review_priorities.json').exists():
            shutil.copy2(root / 'review_priorities.json', patient_input / 'review_priorities.json')
        if case_id not in plan['targets']:
            summaries.append({'case_id': case_id, 'patient': name, 'changed_pages': [], 'page_count': manifest['page_count']})
            continue
        target = plan['targets'][case_id]
        title, expected_pages = target['document_title'], target['page_count']
        remote = next(repaired.glob(title + '__*'))
        # Replace the input copy; the old package and original inputs remain archived.
        old_input = patient_input / 'ocr' / title
        shutil.move(str(old_input), str(archive / (case_id + '-old-input')))
        shutil.copytree(remote, old_input)
        shutil.copytree(root, archive / case_id)
        stage = archive / (case_id + '-stage')
        stage.mkdir()
        doc_index = next(i for i, d in enumerate(manifest['documents'], 1) if d['source_folder_name'] == title)
        doc, new_pages, issues = intake.scan_document(old_input, stage, doc_index)
        if doc['page_count'] != expected_pages or doc['layout_page_count'] != expected_pages:
            raise ValueError(f'Page count mismatch: {case_id}')
        if any(issue['code'] in {'referenced_image_missing', 'page_count_det_mismatch'} for issue in issues):
            raise ValueError(f'Invalid repaired evidence: {issues}')
        evidence = intake.read_json(root / 'evidence_pages.json')
        previous = {p['page_id']: p for p in evidence['pages']}
        changed = {p['page_id'] for p in new_pages if p['raw_mmd'] != previous[p['page_id']]['raw_mmd']}
        fields = sorted(remote.glob('*字段恢复.csv'))
        tables = []
        for path in fields:
            number = int(re.search(r'原PDF第(\d+)页', path.name)[1])
            page_id = f'{doc["document_id"]}-p{number:03d}'
            headers, rows = csv_rows(path)
            changed.add(page_id)
            tables.append((path, page_id, headers, rows))
        new_by_id = {p['page_id']: p for p in new_pages}
        evidence['pages'] = [new_by_id.get(p['page_id'], p) for p in evidence['pages']]
        candidate['clinical_records'] = [r for r in candidate['clinical_records'] if not any(ref['page_id'] in changed for ref in r['source_refs'])]
        queue = intake.read_json(root / 'his_review_queue.json')
        for item in queue.get('uncertain_items', []):
            if item.get('page_id') in changed:
                item['review_origin'] = 'residual_text'
                item['reason'] = '旧版提醒（v3 已替换，保留溯源）'
        for item in queue.get('manual_quality_flags', []):
            if item['page_id'] in changed:
                item['review_required'] = False
        for path, page_id, headers, rows in tables:
            record_id = 'v3-' + page_id
            number = int(page_id.rsplit('p', 1)[1])
            injection = '阿罗格' in path.name
            record = {'record_id': record_id, 'kind': 'immunotherapy' if injection else 'clinical_note',
                      'occurred_at_candidate': None, 'date_status': 'unknown',
                      'data': {'table_title': path.stem, 'table_columns': headers, 'rows': rows},
                      'source_refs': [{'page_id': page_id, 'document_id': doc['document_id'], 'pdf_page': number,
                                       'original_pdf': f'original_pdfs/{title}.pdf', 'ocr_page': 'evidence_pages.json#' + page_id}],
                      'verbatim_ocr_quote': new_by_id[page_id]['raw_mmd'],
                      'high_risk_action_review': injection, 'model_uncertain': True,
                      'clinical_assertion_status': 'unverified_field_recovery_candidate', 'import_status': 'hold_for_review',
                      'suggested_his_target': 'emr_document_only_until_row_review',
                      'provenance': {'method': 'lossless_csv_mapping_no_llm', 'csv': path.name, 'sha256': intake.sha256_file(path)}}
            candidate['clinical_records'].append(record)
            for index, row in enumerate(rows):
                if injection:
                    uncertain_fields = injection_uncertainty_keys(row)
                    if not uncertain_fields:
                        continue
                    focus = f'注射第 {row.get("注射序号", index + 1)} 条：' + '、'.join(uncertain_fields)
                elif essential_uncertainty(row):
                    focus = f'{row.get("区段", "")} · {row.get("字段", "")}：{row.get("值", "")}；{row.get("备注", "")}'
                else:
                    continue
                queue.setdefault('manual_quality_flags', []).append({'page_id': page_id, 'focus': focus,
                    'reason': focus + '。对照原件确认；看不清时保留待核对，不补猜。',
                    'related_record_id': record_id, 'table_row_index': index, 'review_required': True})
        # A changed text page without CSV must never lose its review candidate.
        table_pages = {table[1] for table in tables}
        for page_id in changed - table_pages:
            page = new_by_id[page_id]
            record_id = 'v3-text-' + page_id
            number = page['page_number_1_based']
            candidate['clinical_records'].append({'record_id': record_id, 'kind': 'clinical_note',
                'occurred_at_candidate': None, 'data': {'病例文字': page['raw_mmd']},
                'verbatim_ocr_quote': page['raw_mmd'], 'high_risk_action_review': False,
                'source_refs': [{'page_id': page_id, 'document_id': doc['document_id'], 'pdf_page': number,
                                 'original_pdf': f'original_pdfs/{title}.pdf'}], 'import_status': 'hold_for_review',
                'clinical_assertion_status': 'unverified_ocr_candidate'})
        candidate['record_groups'] = {kind: [r['record_id'] for r in candidate['clinical_records'] if r['kind'] == kind]
                                      for kind in {r['kind'] for r in candidate['clinical_records']}}
        # Rebuild encounter associations after replacing page records.
        live_ids = {r['record_id'] for r in candidate['clinical_records']}
        candidate['encounter_candidates'] = [e for e in candidate['encounter_candidates'] if all(r in live_ids for r in e['visit_record_ids'])]
        for encounter in candidate['encounter_candidates']:
            encounter['same_page_record_ids'] = [r['record_id'] for r in candidate['clinical_records']
                if any(ref['page_id'] in encounter['source_page_ids'] for ref in r['source_refs'])]
        candidate['review_summary']['record_candidate_count'] = len(live_ids)
        candidate['review_summary']['record_kinds'] = dict(Counter(r['kind'] for r in candidate['clinical_records']))
        candidate['source_update'] = {'version': 'v3', 'changed_pages': sorted(changed), 'method': 'lossless_csv_mapping_no_llm',
                                    'legacy_model_outputs': 'Historical v2 outputs; do not rebuild v3 from the old model draft.'}
        queue['review_policy'] = 'focused_v2'
        queue['high_risk_record_ids'] = [r['record_id'] for r in candidate['clinical_records'] if r['high_risk_action_review']]
        manifest['documents'][doc_index - 1] = doc
        old_source = root / 'source' / doc['document_id']
        shutil.move(str(old_source), str(archive / (case_id + '-old-source')))
        shutil.move(str(stage / 'source' / doc['document_id']), str(old_source))
        for filename, value in [('manifest.json', manifest), ('evidence_pages.json', evidence),
                                ('his_candidate.json', candidate), ('his_review_queue.json', queue)]:
            intake.write_json(root / filename, value)
        intake.write_json(root / 'his_emr_document_candidates.json', emr_document_candidates(root, candidate))
        with store.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS archived_task_revision AS SELECT *, CAST(NULL AS TEXT) AS archive_tag FROM task_revision WHERE 0')
            for page_id in changed:
                task_id = 'page:' + page_id
                db.execute('INSERT INTO archived_task_revision SELECT *, ? FROM task_revision WHERE case_id=? AND task_id=?', (tag, case_id, task_id))
                db.execute('DELETE FROM task_revision WHERE case_id=? AND task_id=?', (case_id, task_id))
            db.execute('UPDATE case_source SET source_sha256=?, fixed_at=? WHERE case_id=?', (store.source_digest(case_id), tag, case_id))
        store.case_detail(case_id)
        summaries.append({'case_id': case_id, 'patient': name, 'changed_pages': sorted(changed), 'page_count': manifest['page_count'],
                          'csv_tables': len(tables), 'essential_flags': sum(f.get('review_required', True) for f in queue['manual_quality_flags'])})
    shutil.copytree(source, inputs / 'provenance' / 'v3-all-tables')
    files = {str(p.relative_to(inputs)): intake.sha256_file(p) for p in inputs.rglob('*') if p.is_file()}
    intake.write_json(inputs / 'input_manifest.json', {'version': 'v3-unified', 'cases': summaries, 'files_sha256': files, 'archive': str(archive)})
    print(json.dumps({'inputs': str(inputs), 'archive': str(archive), 'cases': summaries}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
