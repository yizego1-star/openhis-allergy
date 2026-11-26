"""Synthetic ordinary-catalog/cash-ledger fixture, never the live hospital."""
import copy
from datetime import datetime
from zoneinfo import ZoneInfo

from his_agent.engine import digest
from his_agent.errors import Uncertain
from his_agent.schema import validate
from .fakes import CONTRACTS, NativeFixture


def spec():
    return {'name':'隔离多账号完整测试','patient':{'name':'隔离多账号测试甲','idCard':'990000198601010016','phone':'13800000101','workCompany':'隔离流程测试','address':'虚构测试地址','birthDate':'1986-01-01','genderEnum':'UNKNOWN'},
        'department_id':'10','medication_code':'MD0022','medication_name':'替米沙坦片','specification':'40mg','diagnosis':'高血压',
        'dose':40,'dose_unit_label':'mg','days':28,'quantity':1,'unit_label':'盒','rate_code':'QD','method_label':'口服',
        'clinical_note':{'主诉':'发现血压升高1年，复诊评估','现病史':'测试指令明确提供血压140/90mmHg','处理意见':'监测血压，规律服药，按期复诊'},
        'schedule_name':'隔离多账号测试排班','slot_capacity':10,'service_type_name':'普通号','max_cash':100,
        'preferred_lot':'001-002','pharmacy_name':'门诊西药房','preparer_name':'admin'}


class TaskFixture(NativeFixture):
    def __init__(self):
        super().__init__()
        self.roles.pop('medical_technician')
        self.roles['information']={**self.roles['doctor'],'doctor':False,'patient_manager':True,'scheduler':True,'user_id':'104','practitioner_id':'114','department_id':'30'}
        self.people=[];self.encounters=[];self.schedules=[];self.slots=[];self.payments=[];self.invoices=[]
        self.catalog=[{'id':'11','name':'替米沙坦片','bus_no':'MD0022','total_volume':'40mg','dose_unit_code':'4','def_encounter_unit_code':'2','split_unit_code':'1','package_unit_code':'2','package_unit_ratio':28}]
        self.data['patient'].update(native_test=True)
        self.data['encounter'].update(simulation=False,status_enum='PLANNED',bus_no='FIXTURE-ENCOUNTER-ONLY')
        self.data['inventory']=[{'id':'9001','item_id':'11','lot_number':'001-002','quantity':280,'unit_code':'1','location_id':'31'}]
        self.data['accounts']=[{'id':'8001','balance':0}]
        self.fail_route='';self.pre_settle_amount=28;self.schedule_conflict=False

    def hospital(self,token,route,body=None,write=False):
        if route=='agent-test-state':
            result=copy.deepcopy({'patients':self.people,'encounters':self.encounters,'schedules':self.schedules,'slots':self.slots,'medication_catalog':self.catalog,'payments':self.payments,'invoices':self.invoices,'payment_details':[]})
            if body.get('encounter_id'):result['clinical']=self.context(token,body['encounter_id'])
            result['fingerprint']=digest(result)
            return result
        return super().hospital(token,route,body,write)

    def native(self,token,route,body=None,write=False):
        contract=CONTRACTS[route]
        validate(body or {},contract['request_schema'],contract['components'])
        if not write:
            if route=='outpatientRegistration/loadRegisterFormInit':
                return {'contractOptions':[{'value':'801','label':'自费'}],'contractCategoryById':{'801':'1'},'contractInsuranceProfileById':{'801':{'ybFlag':False}},'serviceTypeOptions':[{'value':'701','label':'普通号'}]}
            if route=='bookingRegister/listBookableSlots':return {'slots':copy.deepcopy(self.slots)}
            if route=='outpatientSchedule/previewPublishScheduleConflicts':return {'hasConflict':self.schedule_conflict,'conflicts':[]}
            if route=='template/listForStation':return [{'id':'4001','documentTypeCode':'OUTPATIENT_NOTE'}]
            if route.endswith('/initDoctorStationAdvice'):return {'methodOptions':[{'value':'ORAL','label':'口服'}]}
            if route.endswith('/loadPharmacyDispensePageInit'):
                return {'pharmacyOrganizationOptions':[{'value':'31','label':'门诊西药房'}], 'preparerCandidatePage':{'content':[{'practitionerId':'119','displayName':'admin'}]}}
            return super().native(token,route,body,write)
        result={}
        d=self.data
        if route=='patient/createPatient':
            import re
            minimal={k:v for k,v in body.items() if k in ('name','genderEnum','birthDate','idCard','phone','address')}
            self.people.append({'id':'1001','bus_no':'FIXTURE-PATIENT-ONLY',**{re.sub(r'(?<!^)(?=[A-Z])','_',k).lower():v for k,v in minimal.items()}})
            self.data['patient'].update(name=body['name'],bus_no='FIXTURE-PATIENT-ONLY')
            result={'id':'1001','name':body['name'],'busNo':'FIXTURE-PATIENT-ONLY'}
        elif route=='patient/editPatient':
            import re
            self.people[0].update({re.sub(r'(?<!^)(?=[A-Z])','_',k).lower():v for k,v in body.items()})
            result={'id':'1001','name':body['name']}
        elif route=='outpatientSchedule/createSchedule':
            self.schedules.append({'id':'6001','name':body['name'],'status_enum':'draft','active_flag':False});result={'scheduleId':'6001'}
        elif route=='outpatientSchedule/publishSchedule':
            assert self.schedules[0]['status_enum']=='draft'
            self.schedules[0].update(status_enum='active',active_flag=True)
        elif route=='outpatientSchedule/provisionSlotBatch':
            assert self.schedules[0]['status_enum']=='active'
            # The real Java SlotTemplateRequest requires LocalDateTime, not
            # LocalTime. Keep this fixture strict enough to catch wire drift.
            for item in body['slotTemplates']:
                assert 'T' in item['startTime'] and 'T' in item['endTime']
                assert datetime.fromisoformat(item['startTime']).tzinfo is None
                assert datetime.fromisoformat(item['endTime']).tzinfo is None
            self.slots.append({'id':'6002','slotId':'6002','schedule_id':'6001','scheduleId':'6001','remainingCount':10,'capacity':10,'fullFlag':False});result={'slotIds':['6002'],'generatedCount':1}
        elif route=='outpatientRegistration/preRegisterSettlement':
            day=datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()
            self.encounters.append({'id':'2001','patient_id':'1001','organization_id':'10','status_enum':'PLANNED','start_time':day+'T10:00:00'})
            self.payments.append({'id':'8801','encounter_id':'2001','status_enum':'DRAFT','display_amount':5,'payment_no':'REG-FIXTURE'})
            d['charges'].append({'id':'7100','product_id':'701','status_enum':'PLANNED','total_price':5})
            self.slots[0]['remainingCount']-=1
            result={'encounterId':'2001','paymentDraftId':'8801','totalAmount':5,'insurancePreSettled':False}
        elif route=='outpatientRegistration/payRegisterFee':
            assert body['paymentDetails']==[{'payAmount':'5','payChannelCode':'CASH'}]
            self.payments[0]['status_enum']='SUCCESS';d['charges'][0]['status_enum']='SETTLED';d['encounter']['status_enum']='REGISTERED'
            result={'encounterId':'2001','status':'SUCCESS','paymentId':'8801','invoiceId':'8901'}
        elif route.endswith('/saveDoctorDiagnosis'):
            d['diagnoses']=[{'id':'3101','primary_flag':True,'condition_definition_name':body['diagnosisChildList'][0]['conditionDefinitionName']}]
        elif route.endswith('/saveDoctorStationAdviceDraftBatch'):
            p=body['lines'][0]['medicationPayload']
            d['medications']=[{'id':'4101','medication_id':'11','status_enum':'DRAFT','quantity':p['quantity'],'dose':p['dose'],'dose_unit_code':p['doseUnitCode'],'method_code':p['methodCode'],'dispense_per_duration':p['dispensePerDuration'],'rate_code':p['rateCode'],'unit_code':p['unitCode'],'prescription_no':'RX-FIXTURE-ONLY'}]
        elif route.endswith('/signDoctorStationAdviceBatch'):
            d['medications'][0]['status_enum']='ACTIVE'
            d['charges'].append({'id':'7101','product_id':'11','status_enum':'PLANNED','total_price':28})
            d['dispenses']=[{'id':'5101','med_req_id':'4101','medication_id':'11','status_enum':'PREPARATION','quantity':1,'unit_code':'2','lot_number':None}]
        elif route.endswith('/preSettleOutpatientCharges'):
            self.payments.append({'id':'8802','encounter_id':'2001','status_enum':'DRAFT','display_amount':self.pre_settle_amount,'payment_no':'RX-PAY-FIXTURE'})
            result={'displayAmount':self.pre_settle_amount,'insurancePreSettled':False,'paymentDraftId':'8802'}
        elif route.endswith('/confirmOutpatientChargeSettlement'):
            assert body['paymentDetails']==[{'amount':'28','payChannelCode':'CASH'}]
            self.payments[-1]['status_enum']='SUCCESS';d['charges'][-1]['status_enum']='SETTLED'
            self.invoices.append({'id':'8902','payment_id':'8802','amount':28})
        elif route.endswith('/savePrepareOutpatientMedicationDispense'):
            d['dispenses'][0].update(status_enum='IN_PROGRESS',lot_number=body['lines'][0]['lotNumber'])
        elif route.endswith('/dispenseOutpatientMedications'):
            d['dispenses'][0].update(status_enum='COMPLETED',dispense_quantity=1)
            d['inventory'][0]['quantity']-=28
        else:
            result=super().native(token,route,body,write)
            if route==self.fail_route:raise Uncertain()
            return result
        self.writes.append((route,copy.deepcopy(body)))
        if route==self.fail_route:raise Uncertain()
        return result
