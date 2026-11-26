"""Exercise real PostgreSQL transactions in an empty disposable schema only.

Copies table STRUCTURES, never real patient rows. Native Java is never called.
Always drops precisely the schema this invocation created. Production clinical
tables and immutable historical files are fingerprinted before/after.
"""
import argparse
import copy
import json
import re
import secrets
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from clinic_app.accept_timeline import fingerprints
from clinic_app.encounter_archive import EncounterArchive,TABLES,READ_ONLY_TABLES
from clinic_app.native import DOCKER,HOSPITAL_ID,literal,sql_json


def run(workspace):
    before=fingerprints(workspace)
    schema='allergy_archive_test_'+secrets.token_hex(6)
    assert re.fullmatch('allergy_archive_test_[a-f0-9]{12}',schema)
    created=False;server=None;thread=None;checks=[]
    all_tables=set(TABLES+READ_ONLY_TABLES+('adm_patient','adm_organization','allergy_native_audit',
        'med_medication_definition','wkf_activity_definition','ter_concept','ter_code_system'))
    def query(statement):
        result=subprocess.run([DOCKER,'exec','-i','openhis-postgres','psql','-X','-q','-U','postgres','-d','whale',
            '-v','ON_ERROR_STOP=1','-At'],input=f'SET search_path TO {schema},pg_catalog;\n'+statement,
            text=True,capture_output=True,timeout=25)
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode,result.args,output=result.stdout,stderr=result.stderr)
        output=result.stdout.strip()
        return json.loads(output) if output else None
    def seed(table,**values):
        defaults={'tenant_id':1,'is_deleted':False,'version':0,'created_at':'2026-10-21T01:00:00+00:00'}
        columns=query(f"SELECT json_object_agg(a.attname,format_type(a.atttypid,a.atttypmod)) FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='{schema}' AND c.relname='{table}' AND a.attnum>0 AND NOT a.attisdropped")
        values={k:v for k,v in {**defaults,**values}.items() if k in columns}
        def value(v):
            if v is None:return 'NULL'
            if isinstance(v,bool):return str(v).lower()
            if isinstance(v,(int,float)):return str(v)
            return literal(v)
        query(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join(value(v)+'::'+columns[k] for k,v in values.items())});")
    actor={'tenant_id':'1','hospital_id':HOSPITAL_ID,'department_id':'10','user_id':'123','practitioner_id':'100','is_admin':True,'doctor':True}
    pid='800001';current='1810000000000000001';prior='1810000000000000000';other='1810000000000000002';actual='1810000000000000003'
    try:
        sql_json(f'CREATE SCHEMA {schema};');created=True
        query('\n'.join(f'CREATE TABLE {schema}.{t} AS SELECT * FROM public.{t} WITH NO DATA;' for t in sorted(all_tables)))
        query(f"CREATE SEQUENCE {schema}.audit_ids; ALTER TABLE allergy_native_audit ALTER COLUMN id SET DEFAULT nextval('{schema}.audit_ids'); ALTER TABLE allergy_native_audit ALTER COLUMN created_at SET DEFAULT now();")
        seed('adm_organization',id=10,parent_id=int(HOSPITAL_ID),name='隔离测试科室',class_enum='CLINIC')
        for p in (800001,800002):seed('adm_patient',id=p,name=f'隔离患者{p}',bus_no=f'ONLY-TEST-{p}')
        def visit(eid,p=800001,sim=True,date='2026-10-21T01:00:00+00:00'):
            seed('adm_encounter',id=int(eid),patient_id=p,organization_id=10,bus_no=('SIM-' if sim else 'OP-')+eid,
                class_enum='AMB',class_json=json.dumps({'simulation':sim,'source':'local-simulation-bridge'}),
                status_enum='IN_PROGRESS',start_time=date)
            seed('adm_encounter_participant',id=int(eid)+10,encounter_id=int(eid),practitioner_id=100,role_code='ADMITTER',status_enum='ACTIVE')
            if sim:seed('allergy_simulation_registration',request_id='fixture-'+eid,patient_id=p,encounter_id=int(eid),organization_id=10,user_id=123)
        visit(prior,date='2026-05-01T01:00:00+00:00');visit(current);visit(other,p=800002);visit(actual,p=800002,sim=False)
        seed('emr_document',id=2001,patient_id=pid,encounter_id=current,status='DRAFT',content=json.dumps({'content':[{'text':'CURRENT_ONLY'}]}),version_no=1)
        seed('emr_document',id=2002,patient_id=pid,encounter_id=prior,status='DRAFT',content=json.dumps({'content':[{'text':'BASELINE_KEPT'}]}),version_no=1)
        seed('emr_document_version',id=2101,document_id=2001,version_number=1,content='IMMUTABLE_VERSION')
        seed('med_medication_definition',id=77,name='隔离测试药品')
        seed('wkf_activity_definition',id=78,name='隔离测试检查')
        seed('med_medication_request',id=3001,patient_id=int(pid),encounter_id=int(current),medication_id=77,status_enum='COMPLETED',quantity=2,unit_code='瓶',dose=1,dose_unit_code='喷',method_code='鼻用',rate_code='QD')
        seed('med_medication_dispense',id=3002,patient_id=int(pid),encounter_id=int(current),med_req_id=3001,medication_id=77,status_enum='PREPARATION',quantity=1,limit_time='2099-01-01T00:00:00+00:00',unit_code='瓶')
        seed('med_medication_dispense',id=3003,patient_id=int(pid),encounter_id=int(current),med_req_id=3001,medication_id=77,status_enum='COMPLETED',quantity=1,dispense_quantity=1,prepare_time='2026-10-21T01:00:00+00:00',unit_code='瓶')
        seed('wkf_service_request',id=4001,patient_id=int(pid),encounter_id=int(current),activity_id=78,status_enum='COMPLETED',execution_count=1)
        seed('cln_procedure',id=4002,patient_id=int(pid),encounter_id=int(current),request_id=4001,request_table='wkf_service_request',status_enum='COMPLETED',occurrence_slot_active=True)
        seed('allergy_simulation_report_revision',id=4101,procedure_id=4002,revision=1,state='FINAL',payload=json.dumps({'result':'TEST_ONLY','conclusion':'非真实测量'}),reason='隔离报告')
        seed('adm_charge_item',id=5001,patient_id=int(pid),encounter_id=int(current),total_price=0,unit_price=0,status_enum='DRAFT')
        seed('adm_account',id=6001,patient_id=int(pid),encounter_id=int(current),balance=0)
        seed('fin_payment_reconciliation',id=6002,patient_id=int(pid),encounter_id=int(current),display_amount=0,tendered_amount=0,status_enum='SUCCESS')
        seed('wkf_inventory_item',id=7001,item_table='med_medication_definition',item_id=77,quantity=100)
        bridge=Mock()
        def patient(actor,patient_id):
            row=query(f"SELECT json_build_object('id',id::text,'name',name,'bus_no',bus_no) FROM adm_patient WHERE id={int(patient_id)} AND tenant_id=1 AND NOT is_deleted")
            if not row:raise FileNotFoundError('fixture patient')
            return row
        bridge.patient.side_effect=patient
        service=EncounterArchive(bridge,query=query)
        def change_body(preview,mode='reset'):
            v=preview['visit'];return {'encounter_id':v['id'],'patient_id':v['patient_id'],'expected_version':v['version'],
                'guard_token':preview['guard_token'],'mode':mode,'confirm_bus_no':v['bus_no'],'confirmed':True,'reason':'隔离验收：场景A结束'}
        preview=service.preview(actor,current)
        assert preview['can_archive'];assert preview['guard_token']==service.preview(actor,current)['guard_token']
        checks.append('stable_preview_and_exact_counts')
        baseline=query(f"SELECT jsonb_build_object('stock',(SELECT jsonb_agg(to_jsonb(t)) FROM wkf_inventory_item t),'finance',(SELECT jsonb_agg(to_jsonb(t)) FROM fin_payment_reconciliation t),'versions',(SELECT jsonb_agg(to_jsonb(t)) FROM emr_document_version t),'reports',(SELECT jsonb_agg(to_jsonb(t)) FROM allergy_simulation_report_revision t),'other',(SELECT to_jsonb(e) FROM adm_encounter e WHERE e.id={other}),'prior',(SELECT to_jsonb(e) FROM adm_encounter e WHERE e.id={prior}))")
        # A late writer between Python validation and the locked SQL guard must
        # abort the ENTIRE archive, including the audit append.
        race={'pending':True}
        def raced(statement):
            if 'LOCK TABLE ' in statement and race['pending']:
                race['pending']=False
                query("UPDATE emr_document SET content="+literal(json.dumps({'content':[{'text':'NEWER_CLINICAL'}]}))+" WHERE id=2001;")
            return query(statement)
        with patch.object(service,'query',side_effect=raced):
            try:service.change(actor,change_body(preview));raise AssertionError('race accepted')
            except RuntimeError:pass
        assert query('SELECT count(*) FROM allergy_native_audit')==0
        assert query(f'SELECT to_json(NOT is_deleted) FROM adm_encounter WHERE id={current}')
        checks.append('late_writer_rolls_back_all_flags_and_audit')
        preview=service.preview(actor,current)
        seed('adm_charge_item',id=5002,patient_id=int(pid),encounter_id=int(current),total_price=10,status_enum='PLANNED')
        assert not service.preview(actor,current)['can_archive']
        try:service.change(actor,change_body(preview));raise AssertionError('stale guard accepted')
        except RuntimeError:pass
        query('UPDATE adm_charge_item SET is_deleted=true WHERE id=5002;')
        checks.append('real_money_and_stale_scope_rejected')
        # Exercise the actual HTTP routes, using only this isolated DB adapter.
        sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'review_app'))
        import server as review_server
        class TestHandler(review_server.Handler):
            identity=None;clinic=None
            def log_message(self,*args):pass
        TestHandler.bridge=bridge;TestHandler.actor=actor
        server=ThreadingHTTPServer(('127.0.0.1',0),TestHandler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def request(path,body=None):
            r=Request(f'http://127.0.0.1:{server.server_port}/api/hospital'+path,
                data=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
            try:
                with urlopen(r,timeout=25) as response:return response.status,json.load(response)
            except HTTPError as e:return e.code,json.load(e)
        with patch.object(review_server,'EncounterArchive',side_effect=lambda _:service):
            preview=request(f'/encounters/{current}/archive-preview')[1]
            assert request('/archive-encounter',change_body(preview))[0]==200
            listing=request(f'/patients/{pid}/encounters')[1]
            assert current not in {v['id'] for v in listing['visits']}
            assert prior in {v['id'] for v in listing['visits']}
            assert len(listing['archived'])==1
            archive_id=listing['archived'][0]['archive_id']
            status,archive=request(f'/patients/{pid}/encounter-archives/{archive_id}/view')
            assert status==200 and archive['read_only']
            serialized=json.dumps(archive,ensure_ascii=False)
            assert 'NEWER_CLINICAL' in serialized and 'TEST_ONLY' in serialized and '隔离测试药品' in serialized
            assert 'BASELINE_KEPT' not in serialized
            assert request('/archive-encounter',change_body(preview))[0]==409
            assert request(f'/patients/800002/encounter-archives/{archive_id}/view')[0]==404
            checks.append('http_reset_list_archive_read_and_duplicate_rejection')
            # A new native (not SIM) draft encounter has a safe delete path;
            # native care with a signature is never swept away as a simulation.
            draft=request(f'/encounters/{actual}/archive-preview?mode=delete')[1]
            assert draft['can_archive']
            assert request(f'/encounters/{actual}/archive-preview?mode=reset')[1]['can_archive'] is True
            seed('emr_document',id=2003,patient_id='800002',encounter_id=actual,status='SIGNED',content='SIGNED_REAL')
            assert request(f'/encounters/{actual}/archive-preview?mode=delete')[1]['can_archive'] is False
            query("UPDATE emr_document SET status='DRAFT' WHERE id=2003;")
            draft=request(f'/encounters/{actual}/archive-preview?mode=delete')[1]
            assert request('/archive-encounter',change_body(draft,'delete'))[0]==200
            checks.append('native_draft_delete_but_signed_native_care_protected')
        for table in ('adm_encounter','emr_document','med_medication_request','med_medication_dispense','wkf_service_request','cln_procedure','adm_charge_item'):
            where=f"id={current}" if table=='adm_encounter' else f"encounter_id={literal(current) if table=='emr_document' else current}"
            assert query(f'SELECT count(*) FROM {table} WHERE {where} AND NOT is_deleted')==0,table
        checks.append('doctor_pharmacy_medtech_zero_fee_and_model_source_rows_excluded')
        after=query(f"SELECT jsonb_build_object('stock',(SELECT jsonb_agg(to_jsonb(t)) FROM wkf_inventory_item t),'finance',(SELECT jsonb_agg(to_jsonb(t)) FROM fin_payment_reconciliation t),'versions',(SELECT jsonb_agg(to_jsonb(t)) FROM emr_document_version t),'reports',(SELECT jsonb_agg(to_jsonb(t)) FROM allergy_simulation_report_revision t),'other',(SELECT to_jsonb(e) FROM adm_encounter e WHERE e.id={other}),'prior',(SELECT to_jsonb(e) FROM adm_encounter e WHERE e.id={prior}))")
        assert baseline==after
        checks.append('stock_finance_versions_reports_prior_and_other_patient_unchanged')
        # The same patient is immediately eligible for a fresh scenario. No
        # original encounter identity or idempotency key is silently reused.
        assert query(f"SELECT count(*) FROM adm_encounter WHERE patient_id={pid} AND id={current} AND NOT is_deleted AND status_enum IN ('REGISTERED','IN_PROGRESS','ON_HOLD')")==0
        visit('1810000000000000004')
        assert {v['id'] for v in service.listing(actor,pid)['visits']}=={prior,'1810000000000000004'}
        checks.append('same_patient_can_start_an_independent_new_scenario')
    finally:
        if server:server.shutdown();server.server_close()
        if thread:thread.join(timeout=2)
        if created:sql_json(f'DROP SCHEMA {schema} CASCADE;')
    assert fingerprints(workspace)==before,'Production business/source data changed during isolated acceptance'
    return {'checks':'passed','isolated_postgresql_scenarios':checks,'temporary_schema_removed':True,
            'production_business_tables_originals_and_publications_unchanged':True,
            'real_patient_writes':False,'real_stock_or_payment_writes':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,default=Path('allergy-case-workspace'))
    parser.add_argument('--output',type=Path);args=parser.parse_args()
    try:result=run(args.workspace)
    except subprocess.CalledProcessError as error:
        print((error.stderr or '')[:2000],file=sys.stderr);raise
    if args.output:args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))
