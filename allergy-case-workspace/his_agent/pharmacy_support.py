"""Original two-person pharmacy rule and evidence-only preparation recovery.

No payment, dispense, stock rewrite or re-submission is performed here.
"""
import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

from .errors import AgentError

ROUTE='outpatientPharmacyDispense/savePrepareOutpatientMedicationDispense'
INIT='outpatientPharmacyDispense/loadPharmacyDispensePageInit'
ROOT=Path(__file__).resolve().parents[2]/'openhis-itai-pro/openhis-health-opensource'
SOURCES={
 'whale-health/health-application/src/main/java/com/openhis/health/application/outpatient/pharmacy/dispense/service/OutpatientPharmacyDispenseAppService.java':'30fdeef777795f454d35500f0cc48cd12c986244404ed10eec553dd01c5593af',
 'whale-health/health-domain/src/main/java/com/openhis/health/domain/medication/medicationdispense/service/MedicationDispenseDomainService.java':'90f9da69c5314136990c05bf0991af69dc6123e5d493739ee58778366b42e1c8',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/infrastructure/transaction/AppServiceAspect.java':'6262be6a18e7cc2934a0dd699be6cb52de78b6d314f1b5913e853f945a02de15'}


def verified():
    try:return all(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()==h for p,h in SOURCES.items())
    except OSError:return False


def bind_preparer(e,c,value):
    """Use the existing native picker, never a guessed ID or another login."""
    if not verified():raise AgentError('CONTRACT_UNAVAILABLE','药房双人调配规则的原生源码指纹已变化，请复核')
    if isinstance(value.get('preparerPractitionerId'),bool):raise AgentError('INVALID_ARGUMENT','调配药师主键不能是布尔值')
    operator=str(c['actor'].get('practitioner_id') or '')
    if not operator:raise AgentError('PHARMACIST_REQUIRED','当前药房账号没有有效从业者身份')
    candidates={};seen_pages=set()
    for page in range(1,21):
        result=e.client.native(c['token'],INIT,{'pageNo':page,'pageSize':100})
        rows=(result or {}).get('preparerCandidatePage')
        if not isinstance(rows,dict) or not isinstance(rows.get('content'),list):raise AgentError('CONTRACT_UNAVAILABLE','原生调配药师候选分页无法确认')
        content=rows['content'];page_ids=tuple(str(r.get('practitionerId','')) for r in content)
        if page_ids in seen_pages:raise AgentError('CONTRACT_UNAVAILABLE','原生调配药师候选重复分页，未提交业务')
        seen_pages.add(page_ids)
        for row in content:
            pid=str(row.get('practitionerId') or '')
            if pid.isdecimal() and pid!=operator:candidates.setdefault(pid,row)
        if rows.get('last') is True or not content or ('totalPages' in rows and page>=int(rows['totalPages'])):break
        if len(content)<100 and 'last' not in rows and 'totalPages' not in rows:break
    else:raise AgentError('CONTRACT_UNAVAILABLE','原生调配药师超过候选分页上限，未猜测人员')
    if not candidates:raise AgentError('DISTINCT_PREPARER_REQUIRED','原系统要求调配人与当前登录核发药师不同，当前原生候选没有另一位有效药师；不能冒用身份或绕过双人规则')
    value=copy.deepcopy(value);given=value.get('preparerPractitionerId');requested='' if given in (None,'') else str(given)
    if requested and requested!=operator:
        if requested not in candidates:raise AgentError('PREPARER_NOT_ELIGIBLE','指定调配人不在原生有效候选中；请用pharmacy_init实时候选重新准备',{'eligible_preparer_ids':list(candidates)})
        return value
    department=str(c['actor'].get('department_id') or '')
    ordered=sorted(candidates.values(),key=lambda r:(str(r.get('orgId') or '')!=department,int(r['practitionerId'])))
    value['preparerPractitionerId']=str(ordered[0]['practitionerId'])
    return value


def recover(e,oid):
    """Recognize only this audited, transaction-bound pharmacy operation."""
    row=e.store.operation(oid);s=e.store.scenario(row['scenario_id']);d=s['data']
    if row['state']!='UNKNOWN' or s['mode']=='revoked' or row['operation'] not in ('pharmacy_prepare','outpatientPharmacyDispense.savePrepareOutpatientMedicationDispense') or not verified() or not e.checkpoints.enabled:return None
    if d.get('kind')=='native_test':return None
    if d.get('kind')=='hospital':
        scope=d['scope'];ids=list(d['connections']);payload=row['body'].get('payload',{})
        if not e.workspace.authorization(ids,'hospital',scope):return None
    else:
        scope={k:v for k,v in d.items() if k not in ('authorization_source','reviewed_reports')}
        if not e.workspace.authorization([d['connection_id']],'simulation',scope):return None
        payload=row['body']
    connection=e.checkpoints.control_connection(s['id'],row['connection_id'])
    evidence=e.client.hospital(connection['token'],'agent-capture/status',{'task_id':s['id'],'operation_id':oid})
    calls=evidence.get('operation_calls',[])
    if evidence.get('archived') or evidence.get('operation_gaps')!=0 or evidence.get('operation_unresolved')!=0 or len(calls)!=1:return None
    call=calls[0];body_hash=hashlib.sha256(json.dumps(payload,ensure_ascii=False).encode()).hexdigest()
    if call.get('route')!='/api/app/'+ROUTE or call.get('body_hash')!=body_hash or not call.get('bound') or not call.get('ended'):return None
    eid=str(payload.get('encounterId') or d.get('encounter_id') or '')
    snap=e.client.context(connection['token'],eid)
    if str(snap['encounter']['id'])!=eid:return None
    if d.get('kind')!='hospital' and (snap['patient']['id']!=d['patient_id'] or not snap['encounter'].get('simulation')):return None
    lines=payload.get('lines',[]);wanted={str(x.get('dispenseId')) for x in lines}
    if not wanted or len(wanted)!=len(lines):return None
    dispenses={str(r['id']):r for r in snap.get('dispenses',[]) if str(r['id']) in wanted}
    if set(dispenses)!=wanted or any(str(r.get('encounter_id',eid))!=eid for r in dispenses.values()):return None
    outcome=None
    if call['http_status']==400 and evidence.get('operation_changes')==0 and all(r.get('status_enum')=='PREPARATION' and not r.get('preparer_id') and not r.get('prepare_time') for r in dispenses.values()):outcome='not_applied'
    elif call['http_status']==200 and evidence.get('operation_changes',0)>0:
        footprint=evidence.get('operation_rows',[])
        unchanged=footprint and all(r.get('current_matches') is True and r.get('last_operation')==oid and r.get('last_sequence')==r.get('sequence') for r in footprint)
        affected={str(r['key'].get('id')) for r in footprint if r['table']=='med_medication_dispense'}
        def matches(line):
            r=dispenses[str(line['dispenseId'])]
            return (r.get('status_enum')=='IN_PROGRESS' and str(r.get('preparer_id'))==str(payload.get('preparerPractitionerId')) and r.get('prepare_time')
                and str(r.get('location_id'))==str(line.get('dispenseLocationId')) and r.get('lot_number')==line.get('lotNumber') and Decimal(str(r.get('quantity')))==Decimal(str(line.get('quantity'))))
        if unchanged and wanted<=affected and all(matches(line) for line in lines):outcome='done'
    proof={'kind':'native_pharmacy_prepare_readback','outcome':outcome or 'unknown','operation_id':oid,'encounter_id':eid,'dispense_ids':sorted(wanted),'native_http_status':call['http_status'],'native_change_count':evidence.get('operation_changes'),'native_fingerprint':snap['fingerprint']}
    if not outcome:return proof
    result={**(row['result'] or {}),'code':'NATIVE_NOT_APPLIED' if outcome=='not_applied' else 'NATIVE_OUTCOME_CONFIRMED','native_verification':proof}
    if outcome=='done':result.update(processedDispenseIds=sorted(wanted),recovered=True)
    with e.store.transaction():
        changed=e.store.db.execute("UPDATE operation SET state=?,result=? WHERE id=? AND state='UNKNOWN'",('RECONCILED_NOT_APPLIED' if outcome=='not_applied' else 'RECONCILED_DONE',json.dumps(result,ensure_ascii=False),oid)).rowcount
        if changed and outcome=='not_applied':e.store.db.execute('UPDATE operation SET digest=digest||? WHERE id=?',(':'+oid,oid))
        if changed:e.store.db.execute('UPDATE operation_capture SET completed=1 WHERE operation_id=?',(oid,))
        if changed:e.store.audit('automatic_native_reconciled',oid,proof)
    return proof
