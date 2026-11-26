"""Explicit LOCAL SIMULATION acceptance via authenticated native application APIs.

No SQL writes to orders, billing, inventory or executions. Patient creation and
clinical actions use the same APIs as the native workstations. Run phases one at
a time; journal IDs never include credentials/tokens. No historical patient used.
"""
import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen
from .native import native_call, sql_json, NativeBridge, HOSPITAL_ID, literal
from .identity import NativeIdentity

ROOT=Path(__file__).resolve().parents[2]
CLINIC='331009000000010000';TECH='331011000000030010';CASH='322663815429754880'
NAME='过敏闭环验收患者（虚构）'

def login(user,org):
    session=native_call('','auth/login',{'userName':user,'password':os.environ['OPENHIS_SIM_ROLE_PASSWORD']})
    token=session['accessToken']
    native_call(token,'auth/selectTenant',{'tenantId':'1'})
    native_call(token,'auth/selectHospital',{'hospitalId':HOSPITAL_ID})
    available=native_call(token,'auth/getAvailableOrganizationUnits',{})
    target=next((x for x in available if str(x.get('id'))==org),None)
    if not target: raise RuntimeError(f'{user}: 科室不在授权列表')
    selected=native_call(token,'auth/selectOrganizationUnit',{'organizationUnitId':org})
    token=selected.get('accessToken',token) if isinstance(selected,dict) else token
    return token

def report_call(token,path,body=None):
    req=Request('http://127.0.0.1:8765/api/hospital/'+path,
        data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,
        headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    with urlopen(req,timeout=20) as response:return json.load(response)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('phase',choices=('auth','start','orders','settle','dispense','execute','report','finish','verify'));p.add_argument('--journal',required=True);a=p.parse_args()
    path=Path(a.journal);state=json.loads(path.read_text()) if path.exists() else {}
    def save():path.write_text(json.dumps(state,ensure_ascii=False,indent=2))
    def call(token,route,body):
        value=native_call(token,route,body);print(route,'OK');return value
    if a.phase=='auth':
        for user,org in (('yisheng',CLINIC),('shoufei',CASH),('yaofang',HOSPITAL_ID),('xinxike',TECH)):
            if user=='yaofang':
                r=native_call('','auth/login',{'userName':user,'password':os.environ['OPENHIS_SIM_ROLE_PASSWORD']});t=r['accessToken'];native_call(t,'auth/selectTenant',{'tenantId':'1'});native_call(t,'auth/selectHospital',{'hospitalId':HOSPITAL_ID});native_call(t,'auth/skipOrganizationUnitSelection',{})
            else:t=login(user,org)
            print(user,'authenticated with required scope')
        return
    if a.phase=='start':
        if state.get('start_completed'):raise RuntimeError('验收就诊已存在；不重复创建')
        token=login('yisheng',CLINIC)
        if not state.get('patient_id'):
            patient=call(token,'patient/createPatient',{'name':NAME,'activeFlag':True,'genderEnum':'FEMALE','birthDate':'1993-01-01'})
            state['patient_id']=str(patient['id']);save()
        actor,_=NativeIdentity().resolve({'Authorization':'Bearer '+token})
        if not state.get('encounter_id'):
            state.update(NativeBridge(None).register(actor,{'patient_id':state['patient_id'],'simulation':True,'organization_id':CLINIC,'request_id':'e2e-allergy-workflow-20261010-v1'}));save()
        state['doctor_id']=actor['practitioner_id']
        if not state.get('diagnosis_id'):
            call(token,'doctorStationEncounterManage/startOutpatientReception',{'encounterId':state['encounter_id'],'doctorId':state['doctor_id'],'operatorId':state['doctor_id']})
            diagnosis=call(token,'doctorStationDiagnosis/saveDoctorDiagnosis',{'encounterId':state['encounter_id'],'patientId':state['patient_id'],'diagnosisChildList':[{'conditionDefinitionId':'331009000000010501','conditionCode':'ALLERGY-LOCAL-01','conditionName':'过敏性鼻炎','mainDiagnosisFlag':1,'diagnosisSortNo':1,'verificationStatusEnum':1,'diagnosisDesc':'【虚构模拟验收】仅验证软件流程，不代表真实患者诊断'}]})
            state['diagnosis_id']=str(diagnosis['savedEncounterDiagnosisIds'][0]);save()
        did=sql_json(f"SELECT id::text FROM emr_document WHERE encounter_id={literal(state['encounter_id'])} AND patient_id={literal(state['patient_id'])} AND tenant_id=1 AND NOT is_deleted ORDER BY created_at LIMIT 1;")
        if not did:
            doc=call(token,'document/create',{'patientId':state['patient_id'],'encounterId':state['encounter_id'],'documentTypeCode':'ALLERGY_NOTE'});did=str(doc['id'])
        content={'type':'doc','content':[{'type':'paragraph','content':[{'type':'text','text':'【虚构模拟演练，非真实诊疗】过敏科闭环验收：症状、处方与结果均为软件测试数据，不关联真实病例。'}]}]}
        call(token,'document/save',{'documentId':did,'content':json.dumps(content,ensure_ascii=False),'saveVersion':True})
        state['document_id']=did;state['start_completed']=True
    else:
        if not state.get('encounter_id'):raise RuntimeError('先执行start阶段')
        eid=state['encounter_id'];pid=state['patient_id']
        context={'encounterId':eid,'patientId':pid}
        if a.phase=='orders':
            token=login('yisheng',CLINIC)
            common={'encounterDiagnosisIds':state['diagnosis_id'],'remark':'【虚构模拟验收】非真实诊疗'}
            lines=[{'lineOp':'CREATE','productTableName':'med_medication_definition','medicationPayload':dict(common,medicationDefinitionId='331010000000020005',quantity=1,unitCode='8',dose=200,doseUnitCode='ug',dispensePerDuration=7,methodCode='ALLERGY-INTRANASAL',rateCode='QD',dispenseLocationId='322954949549363200')}]
            for did in ('331010000000020101','331010000000020108'):
                lines.append({'lineOp':'CREATE','productTableName':'wkf_activity_definition','servicePayload':dict(common,activityDefinitionId=did,performOrgId=TECH,quantity=1,unitCode='6',executionCount=1)})
            if not state.get('requests'):
                if sql_json(f"SELECT to_json(EXISTS(SELECT 1 FROM med_medication_request WHERE encounter_id={eid} AND NOT is_deleted));"):raise RuntimeError('已有医嘱但无验收日志，不重复开立')
                call(token,'doctorStationAdvice/saveDoctorStationAdviceDraftBatch',dict(context,lines=lines))
            state['requests']=sql_json(f"SELECT json_agg(row_to_json(t)) FROM (SELECT id::text request_id,'med_medication_definition' product_table FROM med_medication_request WHERE encounter_id={eid} AND NOT is_deleted UNION ALL SELECT id::text,'wkf_activity_definition' FROM wkf_service_request WHERE encounter_id={eid} AND NOT is_deleted) t;")
            save()
            if sql_json(f"SELECT to_json(EXISTS(SELECT 1 FROM med_medication_request WHERE encounter_id={eid} AND status_enum<>'DRAFT' AND NOT is_deleted));"):raise RuntimeError('已经签发，不重复签发')
            call(token,'doctorStationAdvice/signDoctorStationAdviceBatch',dict(context,signTargets=[{'requestId':x['request_id'],'productTableName':x['product_table']} for x in state['requests']]))
        elif a.phase=='settle':
            token=login('shoufei',CASH)
            charges=sql_json(f"SELECT json_agg(id::text) FROM adm_charge_item WHERE encounter_id={eid} AND status_enum='PLANNED' AND NOT is_deleted;")
            if not charges:raise RuntimeError('没有待结算费用，不重复收费')
            preview=call(token,'outpatientCharge/preSettleOutpatientCharges',{'encounterId':eid,'chargeItemIds':charges})
            if float(preview['displayAmount'])!=0 or preview.get('insurancePreSettled'):raise RuntimeError('非零元自费模拟预结算，拒绝继续')
            value=call(token,'outpatientCharge/confirmOutpatientChargeSettlement',{'encounterId':eid,'chargeItemIds':charges,'paymentDraftId':str(preview['paymentDraftId']),'billDate':datetime.now().strftime('%Y-%m-%d %H:%M:%S'),'outcomeEnum':'COMPLETED','paymentDetails':[{'amount':0,'payChannelCode':'CASH'}]})
            state['settlement']=value
        elif a.phase=='dispense':
            session=native_call('','auth/login',{'userName':'yaofang','password':os.environ['OPENHIS_SIM_ROLE_PASSWORD']});token=session['accessToken'];native_call(token,'auth/selectTenant',{'tenantId':'1'});native_call(token,'auth/selectHospital',{'hospitalId':HOSPITAL_ID});native_call(token,'auth/skipOrganizationUnitSelection',{})
            value=call(token,'outpatientPharmacyDispense/pageEncounterMedicationDispenseSlips',{'encounterId':eid,'pageNo':1,'pageSize':50})
            state['dispense_preview']=value
            rows=value.get('content',value.get('rows',[]))
            if len(rows)!=1 or rows[0]['medicationId']!='331010000000020005' or rows[0]['lotNumber']!='SIM-ALLERGY-20261010-05':raise RuntimeError('不是精确SIM验收发药行，拒绝扣库')
            row=rows[0]
            before=sql_json("SELECT to_json(quantity) FROM wkf_inventory_item WHERE id=331010000000022005 AND lot_number='SIM-ALLERGY-20261010-05';")
            if 'stock_before' not in state:state['stock_before']=before;save()
            if row['statusEnum']=='PREPARATION':
                call(token,'outpatientPharmacyDispense/savePrepareOutpatientMedicationDispense',{'encounterId':eid,'preparerPractitionerId':'308791351298756608','lines':[{'dispenseId':row['dispenseId'],'dispenseLocationId':row['dispenseLocationId'],'lotNumber':row['lotNumber'],'quantity':'1'}]})
            elif row['statusEnum']!='IN_PROGRESS':raise RuntimeError('不是待配/待发药，不重复发药')
            state['dispensing']=call(token,'outpatientPharmacyDispense/dispenseOutpatientMedications',{'encounterId':eid,'lines':[{'dispenseId':row['dispenseId']}]})
            state['stock_after']=sql_json("SELECT to_json(quantity) FROM wkf_inventory_item WHERE id=331010000000022005 AND lot_number='SIM-ALLERGY-20261010-05';")
            assert float(state['stock_before'])-float(state['stock_after'])==120,'一瓶必须扣120喷'
        elif a.phase=='execute':
            token=login('xinxike',TECH)
            value=call(token,'medicalTechExecution/loadMedicalTechExecutionSheet',{'encounterId':eid,'encounterScope':'OUTPATIENT'})
            pending=[x for x in value['serviceLines'] if x.get('selectable')]
            if not pending:raise RuntimeError('没有可执行检查，不重复执行')
            state['execution']=call(token,'medicalTechExecution/batchPerformMedicalTechExecution',{'encounterId':eid,'encounterScope':'OUTPATIENT','serviceItems':[{'requestId':str(x['requestId']),'requestTable':'wkf_service_request'} for x in pending]})
        elif a.phase=='report':
            token=login('xinxike',TECH);value=report_call(token,'workflow/'+eid)
            for row in value['procedures']:
                if row['report_state'] in ('FINAL','AMENDED'):continue
                if row['report_state']=='DRAFT':
                    report_call(token,'simulation-result',dict(row['report_payload'],encounter_id=eid,procedure_id=row['id'],expected_revision=row['report_revision'],action='finalize'))
                    continue
                content='【完全虚构软件验收】FVC 3.20 L；FEV1 2.70 L；FEV1/FVC 84.4%。未由仪器检测，预计值与质量等级未提供。' if '肺通气' in row['name'] else '【完全虚构软件验收】屋尘螨d1 sIgE 0.20 kUA/L。非真实标本、非LIS结果；不用于诊断或推断致敏。'
                body={'encounter_id':eid,'procedure_id':row['id'],'simulation':True,'expected_revision':0,'action':'save','result':content,'conclusion':'本报告只验证软件闭环，不作临床解释、不建立过敏或哮喘诊断。'}
                saved=report_call(token,'simulation-result',body);body.update(expected_revision=saved['revision'],action='finalize');report_call(token,'simulation-result',body)
            state['reports_verified']=True
        elif a.phase=='finish':
            token=login('yisheng',CLINIC);value=report_call(token,'workflow/'+eid)
            assert all(x['status_enum']=='SETTLED' for x in value['charges'])
            assert all(x['status_enum']=='COMPLETED' for x in value['dispenses'])
            assert len(value['procedures'])==2 and all(x['report_state'] in ('FINAL','AMENDED') for x in value['procedures'])
            call(token,'doctorStationEncounterManage/completeOutpatientEncounter',{'encounterId':eid,'operatorId':state['doctor_id'],'summary':'【虚构模拟】原生结算、发药、医技执行和模拟报告回查验收完成'})
        elif a.phase=='verify':
            token=login('yisheng',CLINIC);state['verification']=report_call(token,'workflow/'+eid)
    state['last_phase']=a.phase;save();print(json.dumps({'phase':a.phase,'patient_id':state.get('patient_id'),'encounter_id':state.get('encounter_id')},ensure_ascii=False))

if __name__=='__main__':main()
