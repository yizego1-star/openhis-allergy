"""Existing-admin control plane for observation only; business reads are scoped.

Uses the existing private journal and audit table. No patient creation, clinical
write, permission grant, operation replay, or database reset is provided here.
"""
import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from his_agent import __version__
from his_agent.observation import RunStore, ensure_schema, installed
from .agent_execution_log import AgentExecutionLog
from .native import HOSPITAL_ID, sql_json

ROOT=Path(__file__).resolve().parents[2]
ID_LIMIT=200


def environment():
    base=Path(__file__).resolve().parents[1]
    names=['his_agent/engine.py','his_agent/mcp.py','his_agent/schema.py','his_agent/observation.py',
           'clinic_app/run_observation.py','clinic_app/agent_execution_log.py']
    fingerprints={name:hashlib.sha256((base/name).read_bytes()).hexdigest() for name in names}
    ui=ROOT/'openhis-itai-pro/openhis-pro-ui/apps/web-ele/src'
    for name in ('views/admin/agent-execution-logs/runs-panel.vue','components/doctor-station/diagnosis/services/verification-state.ts'):
        path=ui/name
        fingerprints['frontend/'+name]=hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else 'unknown'
    routes=base/'his_agent/hospital_routes.json'
    return {'adapter_version':__version__,'source_fingerprints':fingerprints,
            'fingerprint_scope':'listed_files_only','interface_catalog_sha256':hashlib.sha256(routes.read_bytes()).hexdigest(),
            'postgres_read_only':True,'cross_database_atomic':False,
            'native_running_build':'not_observed_in_this_snapshot','dsh_per_call_runtime':'unknown','dui_controller':'unknown'}


class RunObservation:
    def __init__(self,path=None,query=None):
        self.logs=AgentExecutionLog(path,query);self.query=query or sql_json

    @contextmanager
    def access(self,actor,write=False):
        self.logs.require_admin(actor)
        path=self.logs.path
        if not path.exists():raise ValueError('尚无适配器日志，请先连接已有HIS适配器；不会另建业务库')
        if path.is_symlink():raise PermissionError('日志路径不可为符号链接')
        mode='rw' if write else 'ro'
        db=sqlite3.connect(path.as_uri()+'?mode='+mode,uri=True,timeout=2,isolation_level=None)
        db.row_factory=sqlite3.Row
        try:
            db.execute('PRAGMA foreign_keys=ON')
            if write:ensure_schema(db)
            else:db.execute('PRAGMA query_only=ON')
            yield RunStore(db)
        finally:db.close()

    def listing(self,actor,filters):
        with self.access(actor) as store:
            if not installed(store.db):return {'installed':False,'runs':[],'message':'运行观测迁移尚未安装；原业务可继续，历史模型不回填'}
            return store.listing(filters)

    def detail(self,actor,run_id):
        with self.access(actor) as store:return store.detail(run_id)

    def create(self,actor,body):
        self.logs.require_admin(actor)
        if not isinstance(body,dict):raise ValueError('运行声明须为JSON对象')
        with self.access(actor,True) as store:
            result=store.create(body,str(actor.get('user_id','operator')))
            if not result['snapshots']:self.capture(store,result['run_id'],'start',actor)
            return store.detail(result['run_id'])

    def change(self,actor,run_id,action,body):
        self.logs.require_admin(actor)
        if not isinstance(body,dict):raise ValueError('观测动作须为JSON对象')
        with self.access(actor,True) as store:
            actor_id=str(actor.get('user_id','operator'))
            if action=='bind':
                store.bind_scope(run_id,body.get('scenario_id'),actor_id)
                self.capture(store,run_id,'prewrite_scope',actor)
            elif action=='model':return store.declare_model(run_id,body,actor_id)
            elif action=='snapshot':
                if store.is_closed(run_id):raise ValueError('已结束运行不补造新的终点或过去快照')
                self.capture(store,run_id,'checkpoint',actor)
            elif action=='close':
                if not store.is_closed(run_id):self.capture(store,run_id,'end',actor)
                return store.close(run_id,body.get('reason') or '操作者停止／结束本轮；不判临床正确性',actor_id)
            elif action=='dui-event':return store.dui_event(run_id,body,actor_id)
            else:raise ValueError('未知观测动作')
            return store.detail(run_id)

    def capture(self,store,run_id,phase,actor,persist=True):
        began=time.time();run=store.detail(run_id);patients=set();encounters=set();roles=set();missing=[]
        for sid in run['scenarios']:
            row=store.db.execute('SELECT data FROM scenario WHERE id=?',(sid,)).fetchone()
            if not row:missing.append('bound_scenario_missing');continue
            data=json.loads(row[0]);scope=data.get('scope') or {}
            for value in [data.get('patient_id')]+list(scope.get('patient_ids') or []):
                if str(value or '').isdigit() and 0<int(value)<10**19:patients.add(str(value))
            for value in [data.get('encounter_id')]+list(scope.get('encounter_ids') or []):
                if str(value or '').isdigit() and 0<int(value)<10**19:encounters.add(str(value))
            roles.update(k for k in (data.get('connections') or {}) if k in ('doctor','cashier','information','pharmacist','medical_technician','nurse'))
            if data.get('doctor_user_id'):roles.add('doctor')
        if len(patients)>ID_LIMIT or len(encounters)>ID_LIMIT:
            missing.append('scope_too_large');patients=set();encounters=set()
        if not patients:missing.append('patient_scope_not_yet_bound')
        snapshot={'phase':phase,'capture_started':began,'environment':environment(),
                  'scope':{'patient_ids':sorted(patients),'encounter_ids':sorted(encounters),'catalog':'SIM-ALLERGY in this hospital',
                           'observed_bound_roles':sorted(roles),'roles_source':'bound_scenario_metadata','operator_department':str(actor.get('department_id') or 'unknown')},
                  'missing':missing,'scope_isolation':'explicit_bound_ids_only','clinical_correctness':'not_assessed'}
        # EMR uses varchar encounter IDs while clinical tables use bigint.
        # Validated decimal literals in quotes preserve both native types.
        pids=','.join("'"+p+"'" for p in sorted(patients)) or 'NULL'
        eids=','.join("'"+e+"'" for e in sorted(encounters)) or 'NULL'
        # IDs originate in explicit, validated journal bindings; no arbitrary
        # SQL, table names or patient search text is accepted from the client.
        org=f"SELECT id FROM adm_organization WHERE tenant_id=1 AND (id={HOSPITAL_ID} OR parent_id={HOSPITAL_ID})"
        q=f"""BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SELECT jsonb_build_object(
         'pg_observed_at',clock_timestamp()::text,
         'patients',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',p.id::text,'version',p.version,'is_deleted',p.is_deleted)) FROM adm_patient p WHERE p.tenant_id=1 AND p.organization_id IN ({org}) AND p.id IN ({pids})),'[]'::jsonb),
         'encounters',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',e.id::text,'patient_id',e.patient_id::text,'state',e.status_enum,'version',e.version)) FROM adm_encounter e WHERE e.tenant_id=1 AND e.organization_id IN ({org}) AND e.id IN ({eids})),'[]'::jsonb),
         'accounts',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',a.id::text,'encounter_id',a.encounter_id::text,'patient_id',a.patient_id::text,'balance',a.balance::text,'state',a.status_enum,'version',a.version)) FROM adm_account a WHERE a.tenant_id=1 AND NOT a.is_deleted AND a.encounter_id IN (SELECT e.id FROM adm_encounter e WHERE e.tenant_id=1 AND e.organization_id IN ({org}) AND e.id IN ({eids}))),'[]'::jsonb),
         'documents',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id::text,'encounter_id',d.encounter_id::text,'state',d.status,'version',d.version_no,'saved_versions',(SELECT count(*) FROM emr_document_version v WHERE v.document_id=d.id AND v.tenant_id=1 AND NOT v.is_deleted))) FROM emr_document d JOIN adm_encounter e ON e.id::text=d.encounter_id AND e.tenant_id=d.tenant_id WHERE d.tenant_id=1 AND NOT d.is_deleted AND e.organization_id IN ({org}) AND e.id IN ({eids})),'[]'::jsonb),
         'diagnoses',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id::text,'encounter_id',d.encounter_id::text,'verification',d.verification_status_enum,'version',d.version)) FROM adm_encounter_diagnosis d JOIN adm_encounter e ON e.id=d.encounter_id AND e.tenant_id=d.tenant_id WHERE d.tenant_id=1 AND NOT d.is_deleted AND e.organization_id IN ({org}) AND e.id IN ({eids})),'[]'::jsonb),
         'prescriptions',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id::text,'encounter_id',d.encounter_id::text,'state',d.status_enum,'version',d.version,'quantity',d.quantity::text,'unit',d.unit_code)) FROM med_medication_request d WHERE d.tenant_id=1 AND NOT d.is_deleted AND d.org_id IN ({org}) AND d.encounter_id IN ({eids})),'[]'::jsonb),
         'services',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id::text,'encounter_id',d.encounter_id::text,'state',d.status_enum,'version',d.version)) FROM wkf_service_request d WHERE d.tenant_id=1 AND NOT d.is_deleted AND d.org_id IN ({org}) AND d.encounter_id IN ({eids})),'[]'::jsonb),
         'sim_medication_catalog',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',d.id::text,'code',d.bus_no,'version',d.version,'active',d.active_flag,'dose_unit',d.dose_unit_code,'split_unit',d.split_unit_code) ORDER BY d.id) FROM med_medication_definition d WHERE d.tenant_id=1 AND NOT d.is_deleted AND d.org_id={HOSPITAL_ID} AND d.bus_no LIKE 'SIM-ALLERGY-%'),'[]'::jsonb),
         'sim_inventory',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',i.id::text,'medication_id',d.id::text,'code',d.bus_no,'lot',i.lot_number,'quantity',i.quantity::text,'unit',i.unit_code,'version',i.version,'state',i.inventory_status_enum) ORDER BY i.id) FROM wkf_inventory_item i JOIN med_medication_definition d ON d.id=i.item_id AND i.item_table='med_medication_definition' AND d.tenant_id=i.tenant_id WHERE i.tenant_id=1 AND NOT i.is_deleted AND NOT d.is_deleted AND d.org_id={HOSPITAL_ID} AND d.bus_no LIKE 'SIM-ALLERGY-%'),'[]'::jsonb)
        ); COMMIT;"""
        try:
            value=self.query(q)
            if not isinstance(value,dict):raise ValueError('invalid snapshot response')
            snapshot['business']=value
            if patients-{p['id'] for p in value.get('patients',[])}:snapshot['missing'].append('scoped_patient_unavailable')
            if encounters-{e['id'] for e in value.get('encounters',[])}:snapshot['missing'].append('scoped_encounter_unavailable')
            snapshot['catalog_sha256']=hashlib.sha256(json.dumps(value.get('sim_medication_catalog',[]),sort_keys=True,separators=(',',':')).encode()).hexdigest()
            snapshot['pg_repeatable_read']=True
        except Exception as error:
            snapshot['missing'].append('business_snapshot_unavailable:'+type(error).__name__)
            snapshot['pg_repeatable_read']=False
        snapshot['capture_ended']=time.time();snapshot['complete']=not snapshot['missing']
        if persist:store.append_snapshot(run_id,snapshot)
        return snapshot
