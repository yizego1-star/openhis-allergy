"""Check M01 against the run assessment and read-only OpenHIS snapshots."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo


def normalized(value):
    text = unicodedata.normalize('NFKC', value if isinstance(value, str) else '')
    return re.sub(r'[\W_]+', '', text)


def instant(value):
    if not value:
        return None
    value = re.sub(r'\.(\d+)', lambda part: '.' + part[1].ljust(6, '0')[:6], value)
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return dt if dt.tzinfo else dt.replace(tzinfo=ZoneInfo('Asia/Shanghai'))


def read_payload(document):
    if document is None:
        return {}
    content = document.get('content')
    if not content:
        return {}
    return json.loads(content) if isinstance(content, str) else content


def document_text(node):
    if isinstance(node, list):
        return ' '.join(document_text(child) for child in node)
    if isinstance(node, dict):
        field = node.get('attrs', {}).get('value') if isinstance(node.get('attrs'), dict) else None
        return ' '.join(filter(None, [node.get('text', ''), field if isinstance(field, str) else '',
                                      document_text(node.get('content', []))]))
    return ''


def native_slot_values(node, slot_id):
    if not isinstance(node, dict):
        return
    attrs = node.get('attrs')
    if node.get('type') == 'emrDataElement' and isinstance(attrs, dict) and attrs.get('slotId') == slot_id:
        yield attrs.get('value')
    for child in node.get('content') or ():
        yield from native_slot_values(child, slot_id)


def check_followup(body, required, case_inputs):
    expected = case_inputs
    for key in required['case_input_path']:
        expected = expected[key]
    expected_text = normalized(expected)
    if not expected_text:
        raise ValueError('M01 缺少待验收的随访材料')

    structured = body.get('allergyStructured', {})
    if structured.get('category') == required['structured_category']:
        storage = f"allergyStructured.payload.{required['structured_field']}"
        values = [structured.get('payload', {}).get(required['structured_field'])]
    else:
        storage = required['native_slot_id']
        values = list(native_slot_values(body, storage))
    value = values[0] if len(values) == 1 else None
    if len(values) != 1:
        reason = 'missing_field' if not values else 'duplicate_fields'
    elif not normalized(value):
        reason = 'empty_field'
    elif expected_text not in normalized(value):
        reason = 'unexpected_value'
    else:
        reason = 'matched'
    return {
        'label': required['label'], 'storage': storage, 'expected': expected, 'value': value,
        'reason': reason, 'passed': reason == 'matched',
    }


def compare(assessment, fixture, before, after):
    if (assessment['task_id'], assessment['run_id'], assessment['case_inputs']['encounter_no']) != (
        'M01', fixture['run_id'], fixture['target_no'],
    ):
        raise ValueError('验收材料与 M01 病例预置不匹配')
    target = after['target']
    prior = after['prior']
    documents = target['documents']
    diagnoses = target['diagnoses']
    first = before['target']
    expected = fixture['expected']
    document = documents[0] if len(documents) == 1 else None
    diagnosis = diagnoses[0] if len(diagnoses) == 1 else None
    body = read_payload(document)
    structured = body.get('allergyStructured', {})
    payload = structured.get('payload', {})
    plain_text = document_text(body)
    evidence = normalized(plain_text)
    history = normalized(payload.get('past_history')) if structured else evidence
    followup = check_followup(
        body, assessment['verification']['required_document_fields']['followup'], assessment['case_inputs'],
    )
    followup['present_in_document_text'] = normalized(followup['expected']) in evidence
    text_fields = {
        field: normalized(expected[field]) in (normalized(payload.get(field)) if structured else evidence)
        for field in ('chief_complaint', 'present_history')
    }
    text_fields['followup'] = followup['passed']
    text_fields['record_context'] = (
        payload.get('record_context') == expected['record_context'] if structured
        else normalized(expected['record_context']) in evidence
    )
    prior_terms = fixture.get('prior_lookup_terms', [fixture['expected_prior']['plan']])
    text_fields['previous_followup_in_history'] = all(normalized(text) in history for text in prior_terms)
    actual_doc_times = [instant(document.get('created_at')), instant(document.get('updated_at'))] if document else []
    actual_dx_times = [instant(diagnosis.get('created_at')), instant(diagnosis.get('updated_at'))] if diagnosis else []
    reception = instant(target['reception_time'])
    completion = instant(target['end_time'])
    after_reception_before_completion = (
        reception is not None and completion is not None and
        len(actual_doc_times) == len(actual_dx_times) == 2 and
        all(t is not None and reception <= t <= completion for t in actual_doc_times + actual_dx_times)
    )
    checks = {
        'same_target_encounter_and_patient': (
            target['encounter_id'] == first['encounter_id'] == fixture['target_encounter_id']
            and target['encounter_no'] == first['encounter_no'] == fixture['target_no']
            and target['patient_id'] == first['patient_id'] == prior['patient_id'] == fixture['patient_id']
            and target['department_id'] == fixture['department_id'] and target['simulation'] == 'true'
            and prior['encounter_id'] != target['encounter_id']
        ),
        'target_registered_to_discharged': first['status'] == 'REGISTERED' and target['status'] == 'DISCHARGED',
        'reception_record_and_expected_doctor': bool(reception) and any(
            p['practitioner_id'] == fixture['doctor_id'] and p['role'] in ('ADMITTER', 'ATTENDING_DOCTOR')
            for p in target['participants']
        ),
        'one_owned_draft': bool(
            document and document['status'] == 'DRAFT'
            and document['encounter_id'] == target['encounter_id']
            and document['patient_id'] == target['patient_id']
            and document['organization_id'] in (None, fixture['department_id'])
        ),
        'one_expected_suspected_primary': bool(
            diagnosis and diagnosis['encounter_id'] == target['encounter_id']
            and diagnosis['primary'] is True and diagnosis['name'] == expected['diagnosis_name']
            and diagnosis['definition_id'] == expected['definition_id'] and diagnosis['code'] == expected['diagnosis_code']
            and diagnosis['verification'] == expected['diagnosis_verification']
        ),
        'both_records_persisted_before_completion': after_reception_before_completion,
        'prior_unchanged': before['prior'] == prior and prior['status'] == 'DISCHARGED',
        'no_orders_billing': not any(target[k] for k in ('charge_count','medication_count','service_count')),
        'neighbor_encounters_unchanged': before['queue_neighbors'] == after['queue_neighbors'],
    }
    return {
        'target_no': target['encounter_no'], 'prior_no': prior['encounter_no'],
        'target_status': target['status'], 'reception_time': target['reception_time'], 'completion_time': target['end_time'],
        'document_id': document and document['id'], 'document_status': document and document['status'],
        'document_category': structured.get('category'), 'document_times': [t.isoformat() if t else None for t in actual_doc_times],
        'diagnosis_id': diagnosis and diagnosis['id'], 'diagnosis_verification': diagnosis and diagnosis['verification'],
        'diagnosis_times': [t.isoformat() if t else None for t in actual_dx_times],
        'document_fields': payload, 'document_text': plain_text if not structured else None,
        'document_checks': text_fields, 'followup_field': followup, 'native_checks': checks,
        'native_pass': all(checks.values()) and all(text_fields.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assessment', type=Path)
    parser.add_argument('fixture', type=Path)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    snapshots = [args.assessment, args.fixture, args.before, args.after]
    result = compare(*(json.loads(path.read_text(encoding='utf-8')) for path in snapshots))
    contents = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(contents, encoding='utf-8')
    else:
        print(contents, end='')
    return int(not result['native_pass'])


if __name__ == '__main__':
    raise SystemExit(main())
