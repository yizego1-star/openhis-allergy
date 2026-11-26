"""Read-only acceptance against the local simulation hospital.

Writes only an optional JSON test artifact, never patient/business data.
Run from workspace parent with PYTHONPATH=allergy-case-workspace:allergy-case-workspace/review_app.
"""
import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from review_app.core import ReviewStore
from clinic_app.native import DOCKER, NativeBridge, sql_json
from clinic_app.timeline import HOSPITAL_ID, TimelineService, build_timeline

TABLES=('adm_patient','adm_encounter','adm_encounter_participant','adm_encounter_diagnosis','adm_account',
        'emr_document','emr_document_version','cln_condition','cln_observation','cln_procedure',
        'med_medication_request','med_medication_dispense','wkf_service_request',
        'wkf_inventory_item','inventory_lock','fin_cashier_settlement','allergy_history_binding',
        'allergy_simulation_report_revision')

def fingerprints(workspace):
    fields=[f"'{table}',(SELECT jsonb_build_object('count',count(*),'md5',md5(COALESCE(string_agg(md5(row_to_json(t)::text),'' ORDER BY md5(row_to_json(t)::text)),''))) FROM {table} t)" for table in TABLES]
    db=sql_json('BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY; SELECT jsonb_build_object('+','.join(fields)+'); COMMIT;')
    files={str(p.relative_to(workspace)):hashlib.sha256(p.read_bytes()).hexdigest()
        for root in (workspace/'.review-runtime/published',workspace/'patients') for p in sorted(root.rglob('*'))
        if p.is_file() and (p.suffix=='.pdf' or ('published' in p.parts and p.suffix=='.json'))}
    return {'business_tables':db,'published_and_originals':files}

def run(workspace, current_encounter=None):
    initial=fingerprints(workspace)
    service=TimelineService(NativeBridge(ReviewStore(workspace)))
    actor={'tenant_id':'1','hospital_id':HOSPITAL_ID,'is_admin':True}
    reports=[]
    for listed in service.patients(actor)['patients']:
        patient,snapshot,bundle,withdrawn=service.load(listed['id'])
        if not snapshot:continue
        result=build_timeline(patient,snapshot,bundle,export=True)
        events=[e for g in result['groups'] for e in g['events']]
        refs={e['record_id'] for x in events for e in x['evidence'] if e.get('record_id')}
        assert {r['record_id'] for r in snapshot['clinical_records']}==refs, 'Historical source coverage gap'
        for purpose in ('tests','medications'):
            scoped=build_timeline(patient,snapshot,bundle,purpose=purpose,export=True)
            assert {e['id'] for g in scoped['groups'] for e in g['events']}<={e['id'] for e in events}
        item={'case_id':snapshot['case_id'],'publication_version':snapshot['publication']['version'],
              'source_records':len(snapshot['clinical_records']),'covered_source_records':len(refs),
              'groups':result['total_groups'],'events':result['total_events'],'counts':result['counts']}
        if current_encounter and any(e.get('encounter_id') == current_encounter for e in events):
            current=current_encounter
            assert {'note','test','procedure','dispense','medication','request','diagnosis','visit'}<= {e['kind'] for e in events if e.get('encounter_id')==current}
            prior=build_timeline(patient,snapshot,bundle,before_encounter=current,export=True)
            assert not any(e.get('encounter_id')==current for g in prior['groups'] for e in g['events'])
            assert prior['publication'] is None and not prior['scope']['original_pages_available']
            item['before_current_events']=prior['total_events']
            item['current_encounter_event_types']=sorted({e['kind'] for e in events if e.get('encounter_id')==current})
        reports.append(item)
    final=fingerprints(workspace)
    assert initial==final,'Acceptance changed source/business data or concurrent changes occurred'
    return {'checks':'passed','cases':reports,'fingerprints':final,'writes_to_business_data':False}

def compare_dump(dump):
    """Compare COPY rows to the pre-work pg_dump without restoring any database."""
    tables=(*TABLES,'adm_charge_item','adm_invoice')
    table_args=[f'--table=public.{table}' for table in tables]
    # pg_restore's -t matches an unqualified relation; pg_dump accepts schema.table.
    restore_args=[arg for table in tables for arg in ('--table',table)]
    with dump.open('rb') as source:
        old=subprocess.run([DOCKER,'exec','-i','openhis-postgres','pg_restore','--data-only','--file=-',*restore_args],
            stdin=source,capture_output=True,check=True).stdout.decode()
    live=subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','--data-only',*table_args],
        capture_output=True,check=True).stdout.decode()
    def copy_rows(text):
        rows={};current=None
        for line in text.splitlines():
            if line.startswith('COPY public.') and line.endswith(' FROM stdin;'):
                current=line.split()[1].split('.')[1];rows[current]=[]
            elif line=='\\.':current=None
            elif current is not None:rows[current].append(line)
        return {table:{'rows':len(values),'sha256':hashlib.sha256('\n'.join(sorted(values)).encode()).hexdigest()}
            for table,values in rows.items()}
    before,after=copy_rows(old),copy_rows(live)
    assert set(before)==set(tables)==set(after),'Missing protected table in dump comparison'
    assert before==after,'Business data changed since pre-work database backup'
    return {'unchanged_from_pre_work_dump':True,'tables':after}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=Path('allergy-case-workspace'))
    parser.add_argument('--output',type=Path);parser.add_argument('--compare',type=Path)
    parser.add_argument('--baseline-dump',type=Path)
    parser.add_argument('--current-encounter');args=parser.parse_args()
    result=run(args.workspace,args.current_encounter)
    if args.compare:
        previous=json.loads(args.compare.read_text())
        assert previous['fingerprints']==result['fingerprints'],'Business data changed since the baseline'
        result['unchanged_since_baseline']=True
    if args.baseline_dump:result['database_backup_comparison']=compare_dump(args.baseline_dump)
    if args.output:args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('fingerprints','database_backup_comparison')},ensure_ascii=False,indent=2))
    if args.baseline_dump:print('All 20 protected business tables unchanged from pre-work database backup.')
