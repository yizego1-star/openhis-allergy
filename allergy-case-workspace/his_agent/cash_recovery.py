"""Evidence-only recovery of a scoped local CASH registration submission.

Never resends a payment. Absence alone never establishes a failed submission.
"""
import json
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from .contract_repairs import source_verified,financial_source_verified
from .errors import AgentError


def recover(hospital,oid):
    e=hospital.e;row=e.store.operation(oid);s=hospital.get(row['scenario_id'])
    kinds={'outpatientRegistration.payRegisterFee':'registration','outpatientCharge.confirmOutpatientChargeSettlement':'charge'}
    kind=kinds.get(row['operation'])
    if row['state']!='UNKNOWN' or s['mode']=='revoked' or not kind:return None
    if not e.workspace.authorization(list(s['data']['connections']),'hospital',s['data']['scope']):return None
    payload=row['body']['payload'];lines=payload.get('paymentDetails',[])
    if not lines or any(x.get('payChannelCode')!='CASH' for x in lines) or payload.get('clientScanResult'):return None
    pid=str(payload.get('paymentDraftId',''));preparation=None
    preparing='outpatientRegistration.preRegisterSettlement' if kind=='registration' else 'outpatientCharge.preSettleOutpatientCharges'
    for candidate in e.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND operation=? AND state IN ('DONE','RECONCILED_DONE')",(s['id'],preparing)):
        prior=e.store.operation(candidate['id'])
        if str((prior['result'] or {}).get('paymentDraftId',''))==pid:preparation=prior;break
    if not preparation:return None
    body=preparation['body']['payload']
    encounter_id=str(preparation['result'].get('encounterId','') if kind=='registration' else body.get('encounterId',''))
    patient_id=str(body.get('patientId',''))
    if kind=='charge':
        if str(payload.get('encounterId',''))!=encounter_id:return None
        for candidate in e.store.db.execute("SELECT id FROM operation WHERE scenario_id=? AND operation='outpatientRegistration.preRegisterSettlement' AND state IN ('DONE','RECONCILED_DONE')",(s['id'],)):
            registration=e.store.operation(candidate['id'])
            if str((registration['result'] or {}).get('encounterId',''))==encounter_id:
                patient_id=str(registration['body']['payload'].get('patientId',''));break
        if not patient_id and len(s['data']['scope'].get('patient_ids',[]))==1:patient_id=s['data']['scope']['patient_ids'][0]
    if not patient_id or not encounter_id:return None
    doctors=[cid for cid,a in s['data']['connections'].items() if a.get('doctor') and (kind=='charge' or str(a.get('department_id'))==str(body.get('organizationId')) and str(a.get('practitioner_id'))==str(body.get('practitionerId')))]
    infos=[cid for cid,a in s['data']['connections'].items() if a.get('patient_manager')]
    if len(doctors)!=1 or not infos:return None
    _,info=hospital.actor(infos[0],'patient.getPatient',s)
    patient=e.client.native(info['token'],'patient/getPatient',{'value':patient_id})
    if str(patient.get('id'))!=patient_id:return None
    doctor=e.connection(doctors[0])
    query={
        'patient_name':patient['name'],'id_card':patient.get('idCard',''),
        'date':datetime.fromtimestamp(preparation['created'],ZoneInfo('Asia/Shanghai')).date().isoformat(),
        'medication_code':'RECONCILIATION'}
    if kind=='charge':query['encounter_id']=encounter_id
    state=e.client.hospital(doctor['token'],'agent-test-state',query)
    payments=[p for p in state.get('payments',[]) if str(p.get('id'))==pid and str(p.get('patient_id'))==patient_id and str(p.get('encounter_id'))==encounter_id]
    encounters=[v for v in state.get('encounters',[]) if str(v.get('id'))==encounter_id and str(v.get('patient_id'))==patient_id]
    if len(payments)!=1 or len(encounters)!=1:return None
    payment=payments[0];encounter=encounters[0]
    details=[d for d in state.get('payment_details',[]) if str(d.get('reconciliation_id'))==pid]
    invoices=[v for v in state.get('invoices',[]) if str(v.get('payment_id'))==pid]
    expected=Decimal(str(preparation['result']['totalAmount' if kind=='registration' else 'displayAmount']))
    if Decimal(str(payment.get('display_amount')))!=expected:return None
    error=(row['result'] or {}).get('upstream_error',{})
    charges=[]
    if kind=='charge':
        wanted=set(map(str,payload.get('chargeItemIds',[])))
        if not wanted or wanted!=set(map(str,body.get('chargeItemIds',[]))):return None
        bound=payment.get('charge_item_ids','')
        if wanted!=set(map(str,bound if isinstance(bound,list) else str(bound).split(','))):return None
        charges=[c for c in state.get('clinical',{}).get('charges',[]) if str(c.get('id')) in wanted]
        if len(charges)!=len(wanted):return None
    cash=[d for d in details if d.get('pay_enum')=='CASH']
    placeholders=[d for d in details if d.get('pay_enum')=='CASHIER' and d.get('result_enum')=='DRAFT' and not d.get('return_amount')]
    outcome=None
    if payment.get('status_enum')=='SUCCESS' and encounter.get('status_enum') in ('REGISTERED','IN_PROGRESS','DISCHARGED'):
        if cash and len(cash)==len(details) and sum((Decimal(str(d.get('amount',0))) for d in cash),Decimal(0))==expected and all(c.get('status_enum')=='SETTLED' for c in charges):
            outcome='done'
    elif (kind=='registration' and payment.get('status_enum')=='DRAFT' and encounter.get('status_enum')=='PLANNED' and not details and not invoices
          and error.get('http_status')==400 and error.get('native_error_code')=='PAY-VAL-002' and source_verified()):
        # This audited gate precedes any payment posting or external call.
        outcome='not_applied'
    elif (kind=='charge' and payment.get('status_enum')=='DRAFT' and not cash and len(placeholders)==len(details) and not invoices
          and sum((Decimal(str(d.get('amount',0))) for d in placeholders),Decimal(0))==expected
          and all(c.get('status_enum')=='PLANNED' for c in charges) and error.get('http_status')==400
          and error.get('native_error_code')=='PAYMENT_RECONCILIATION_001' and financial_source_verified('charge')):
        message=error.get('native_message','')
        if (message=='EX-OPC-401: 结算时间不能为空' and not payload.get('billDate') or
            message=='EX-OPC-401: 支付结果不能为空' and not payload.get('outcomeEnum')):outcome='not_applied'
    proof={'kind':'native_cash_'+kind+'_readback','payment_id':pid,'patient_id':patient_id,'encounter_id':encounter_id,
           'payment_state':payment.get('status_enum'),'encounter_state':encounter.get('status_enum'),
           'expected_amount':str(expected),'receipt_count':len(cash),'draft_detail_count':len(placeholders),'invoice_count':len(invoices),
           'charge_states':{str(c['id']):c.get('status_enum') for c in charges},
           'native_fingerprint':state.get('fingerprint'),'outcome':outcome or 'unknown'}
    if not outcome:return proof
    result={**(row['result'] or {}),'native_verification':proof}
    result['code']='NATIVE_OUTCOME_CONFIRMED' if outcome=='done' else 'NATIVE_NOT_APPLIED'
    if outcome=='done':result.update(paymentId=pid,encounterId=encounter_id)
    with e.store.transaction():
        changed=e.store.db.execute("UPDATE operation SET state=?,result=? WHERE id=? AND state='UNKNOWN'",
            ('RECONCILED_DONE' if outcome=='done' else 'RECONCILED_NOT_APPLIED',json.dumps(result,ensure_ascii=False),oid)).rowcount
        if changed and outcome=='not_applied':e.store.db.execute('UPDATE operation SET digest=digest||? WHERE id=?',(':'+oid,oid))
        if changed:e.store.audit('automatic_native_reconciled',oid,proof)
    return proof
