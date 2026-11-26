"""Evidence-only recognition of audited binding or first prewrite-gate rejection."""
import hashlib
import json
import re
from .temporal import ROOT

SOURCES={
 'whale-framework/whale-web/src/main/java/com/openhis/whale/web/api/AppServiceControllerRegistrar.java':'7309c18eefd730b82b5412c287db7146faebc35341cea9c1baa4aba7fabae45a',
 'whale-framework/whale-web/src/main/java/com/openhis/whale/web/config/FlexibleLocalDateTimeDeserializer.java':'f9dd131c0a1f6bb3d10002c59e5cffda35d2cac42e7588435add2486c2c5cd30',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/AgentCaptureFilter.java':'be07457e82454538ae53bf69f478b7154b1d5dadf228546b75b26fa0a6d6cbf2',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/AgentCaptureTransaction.java':'e4b0cd9713a43c094428f2dd7c72e4b3c4fa54d44926683d300ad78ce866a241',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/AppServiceAspect.java':'6262be6a18e7cc2934a0dd699be6cb52de78b6d314f1b5913e853f945a02de15'}

def verified():
    try:return all(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()==h for p,h in SOURCES.items())
    except OSError:return False

def recover(e,oid):
    row=e.store.operation(oid);s=e.store.scenario(row['scenario_id']);d=s['data']
    if row['state']!='UNKNOWN' or s['mode']=='revoked' or not e.checkpoints.enabled or not verified():return None
    error=(row['result'] or {}).get('upstream_error',{})
    message=error.get('native_message','')
    binding_error=error.get('native_error_code')=='INVALID_ARGUMENT' and bool(re.match(r'Cannot deserialize value of type |字段类型不符: 参数 ',message))
    if not binding_error and row['operation'] not in ('inpatientRegistration.submitInpatientRegistration','patient.createPatient','patient_create'):return None
    if d.get('kind')=='hospital':
        ids=list(d['connections']);scope=d['scope'];payload=row['body']['payload']
        route=e.hospital.catalog.get(row['operation'])['route']
    elif d.get('kind')=='native_test':
        from .tasks import WRITE
        op=WRITE.get(row['operation'])
        if not op or op.surface!='native':return None
        ids=list(dict.fromkeys(v['connection_id'] for v in d['connections'].values()))
        scope={'max_cash':d['spec'].get('max_cash',0)};payload=row['body'];route=op.route
    else:
        from .contracts import WRITES
        op=WRITES.get(row['operation'])
        if not op or op.surface!='native':return None
        ids=[d['connection_id']];scope={k:v for k,v in d.items() if k not in ('authorization_source','reviewed_reports')}
        payload=row['body'];route=op.route
    from .inpatient_contracts import prewrite_rejection
    gate=prewrite_rejection(route.replace('/','.',1),payload,error) if not binding_error else None
    if not binding_error and not gate:
        from .patient_contracts import prewrite_rejection as patient_rejection
        gate=patient_rejection(route.replace('/','.',1),payload,error)
    if not binding_error and not gate:return None
    kind='simulation' if d.get('kind') not in ('hospital','native_test') else 'hospital'
    entry=e.hospital.catalog.get(route.replace('/','.',1))
    source=ROOT/entry['source']
    # A scheduled method can opt out of the transaction aspect. Its unbound
    # receipt would not prove that the method was never invoked.
    if not source.name.endswith('AppService.java') or 'SchedulableJob' in source.read_text():return None
    if not e.workspace.authorization(ids,kind,scope):return None
    connection=e.checkpoints.control_connection(s['id'],row['connection_id'])
    evidence=e.client.hospital(connection['token'],'agent-capture/status',{'task_id':s['id'],'operation_id':oid})
    calls=evidence.get('operation_calls',[])
    if (evidence.get('archived') or evidence.get('operation_changes')!=0 or evidence.get('operation_gaps')!=0
        or evidence.get('operation_unresolved')!=(0 if gate else 1) or len(calls)!=1):return None
    call=calls[0];body_hash=hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode()).hexdigest()
    if (call.get('route')!='/api/app/'+route or call.get('body_hash')!=body_hash or call.get('bound') is not bool(gate)
        or call.get('ended') is not True or call.get('http_status')!=(400 if gate else 200)):return None
    proof={'kind':'native_prewrite_gate_rejection' if gate else 'native_preinvocation_binding_rejection','outcome':'not_applied','operation_id':oid,
           'native_change_count':0,'transaction_bound':bool(gate),'request_hash_matched':True,
           'native_error_code':error['native_error_code'],'source_verified':True}
    if gate:proof['audited_gate']=gate
    result={**row['result'],'code':'NATIVE_OPERATION_REJECTED' if gate else 'NATIVE_PARAMETER_REJECTED','message':'已核验原生明确拒绝且未发生业务变更，无需连接页登记；修正要求后重新准备，未重发原请求。','native_verification':proof}
    with e.store.transaction():
        changed=e.store.db.execute("UPDATE operation SET state='RECONCILED_NOT_APPLIED',result=?,digest=digest||? WHERE id=? AND state='UNKNOWN'",(json.dumps(result,ensure_ascii=False),':'+oid,oid)).rowcount
        if changed:
            e.store.db.execute('UPDATE operation_capture SET completed=1 WHERE operation_id=?',(oid,))
            e.store.audit('automatic_native_reconciled',oid,proof)
    return proof
