"""Audited admission/prepay entry gates; clinical decisions stay with the model."""
import copy
import hashlib
from decimal import Decimal,InvalidOperation,ROUND_HALF_UP
from .errors import AgentError
from .temporal import ROOT

REGISTER='inpatientRegistration.submitInpatientRegistration'
PREPAY='inpatientPrepay.collectPrepayAdvanceDeposit'
CORE=('organizationId','wardId','startTime','contractId','operatorId')
SOURCES={
 'inpatient/financial/registration/service/InpatientRegistrationAppService.java':'f232aeb4a9240d833f475529ae89aadbd503a823646f5bc9933d8ca321079c97',
 'inpatient/financial/registration/request/SubmitRegistrationRequest.java':'ce2200e3f0e42efce881f12821fce97afe7433d7f473cb6e6d262350d53dd0fc',
 'shared/inpatient/AdmissionDiagnosisSubmitGate.java':'22599f44445785850047a692679cc2e79ce09e12635a70dacf746c42fe066a01',
 'inpatient/financial/prepay/service/InpatientPrepayAppService.java':'eaa9ce8b3eea12ea82e1de2f3d6ddd38f843299268369ef272fda3761ee63b34',
 'inpatient/financial/prepay/request/CollectPrepayAdvanceDepositRequest.java':'f10323a49881e23f724287603184f7d0c38f552ea7d02dbf6cd1c600c25b8246'}
APP=ROOT/'whale-health/health-application/src/main/java/com/openhis/health/application'

def verified():
    try:
        return (all(hashlib.sha256((APP/p).read_bytes()).hexdigest()==h for p,h in SOURCES.items())
            and hashlib.sha256((ROOT/'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/utils/MonetaryAmountSupport.java').read_bytes()).hexdigest()=='40e0dfb8ff07ea304528a19924a160c4a6d8d69c35012ad71feea98f16c1ed67')
    except OSError:return False

def diagnosis_errors(rows):
    if not isinstance(rows,list) or not rows:return ['直登登记须填写入院诊断']
    errors=[];primary=0;tcm=[];groups={};pending=set()
    for row in rows:
        if not isinstance(row,dict):errors.append('入院诊断行不能为空');continue
        if not isinstance(row.get('primaryFlag'),bool):errors.append('是否主诊断不能为空')
        if row.get('primaryFlag') is True:primary+=1
        if row.get('conditionDefinitionId') is None and row.get('encounterDiagnosisId') is None:errors.append('入院诊断须指定诊断目录')
        if row.get('tcmFlag') is True:
            tcm.append(row);group=str(row.get('tcmSyndromeGroup') or '').strip()
            if group:groups[group]=groups.get(group,0)+1
            else:pending.add(str(row.get('conditionDefinitionId')))
    if not primary:errors.append('入院诊断须至少一条主诊断')
    if not tcm:
        if len(rows)!=1:errors.append('西医入院诊断仅允许一条主诊断')
    else:
        if len(tcm)!=2 or pending and len(pending)!=2 or any(n!=2 for n in groups.values()):errors.append('中医入院诊断须一病一症两条')
        if sum(r.get('primaryFlag') is True for r in tcm)!=1:errors.append('中医入院诊断须且仅疾病行为主诊断')
    return list(dict.fromkeys(errors))

def payment_errors(amount,rows):
    if not isinstance(rows,list) or not rows:return ['收取预交金须提供支付明细']
    try:
        numbers=[Decimal(str(r['amount'])) for r in rows]
        if not all(n.is_finite() and n>0 for n in numbers):raise ValueError()
        if any(r.get('payChannelCode')!='CASH' for r in rows):return ['本任务仅支持本地CASH测试账']
        if sum(numbers).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)!=Decimal(str(amount)).quantize(Decimal('.01'),rounding=ROUND_HALF_UP):return ['支付明细合计与主金额不一致']
    except (KeyError,TypeError,ValueError,InvalidOperation):return ['支付明细须有有效的正数金额']
    return []

def prepare(key,value,actor):
    if key not in (REGISTER,PREPAY):return value
    if not verified():raise AgentError('CONTRACT_UNAVAILABLE','住院登记／预交的原生必填及前置条件源码已变化，需复核')
    value=copy.deepcopy(value);missing=[];conditions=[]
    if not isinstance(value,dict):raise AgentError('INVALID_ARGUMENT','住院登记／预交须用命名对象')
    practitioner=str(actor.get('practitioner_id') or '')
    if value.get('operatorId') not in (None,'',str(actor.get('user_id')),practitioner):raise AgentError('SCOPE_MISMATCH','不能冒充其他住院操作人')
    if practitioner and value.get('operatorId') in (None,'',str(actor.get('user_id')),practitioner):value['operatorId']=practitioner
    if key==REGISTER:
        missing=[k for k in CORE if value.get(k) in (None,'')]
        if not value.get('patientId'):
            if not value.get('idCard'):missing.append('patientId或idCard')
            if not value.get('patientName'):missing.append('patientName')
        if not value.get('encounterId'):conditions+=diagnosis_errors(value.get('admissionDiagnoses'))
        elif value.get('admissionDiagnoses'):conditions.append('有医生申请时入院诊断以申请为准，登记不可提交或修改入院诊断')
        amount=value.get('advanceDepositAmount')
        if amount is not None:
            try:
                number=Decimal(str(amount))
                if not number.is_finite():raise ValueError()
                if number>0:conditions+=payment_errors(amount,value.get('paymentDetails'))
            except (ValueError,InvalidOperation):conditions.append('预交金额须为有限数值')
    else:
        missing=[k for k in ('patientId','encounterId','amount','paymentDetails') if value.get(k) in (None,'',[])]
        try:
            number=Decimal(str(value.get('amount')))
            if not number.is_finite() or number<=0:raise ValueError()
            conditions+=payment_errors(number,value.get('paymentDetails'))
        except (ValueError,InvalidOperation):conditions.append('预交金额须为正数')
    if missing or conditions:
        evidence={'missing_fields':missing,'business_requirements':conditions,
            'next_operations':['inpatientRegistration.loadInpatientRegistrationContext','inpatientDoctorStationDiagnosis.getConditionDefinitionMetadata'] if key==REGISTER else ['inpatientPrepay.loadInpatientPrepayPageInit','inpatientPrepay.listPrepayPaymentRecords']}
        if key==REGISTER:evidence['registration_dictionary_payload']={}
        raise AgentError('INVALID_ARGUMENT','提交前住院契约检查：'+('缺少 '+', '.join(missing)+'；' if missing else '')+'；'.join(conditions)+'。费用性质、科室、诊断与支付渠道从原生上下文取得；临床诊断由模型评估选择，不自动编造。',evidence)
    return value

def patch_schema(route,schemas):
    key=route.replace('/','.',1)
    if key not in (REGISTER,PREPAY):return schemas,[]
    if not verified():raise AgentError('CONTRACT_UNAVAILABLE','住院登记／预交契约源码变化')
    schemas=copy.deepcopy(schemas)
    name='SubmitRegistrationRequest' if key==REGISTER else 'CollectPrepayAdvanceDepositRequest'
    schema=schemas.get(name,{})
    if schema:
        required=list(CORE) if key==REGISTER else ['patientId','encounterId','amount','paymentDetails']
        schema['required']=list(dict.fromkeys(schema.get('required',[])+required))
        if key==REGISTER:
            schema['properties']['contractId']['x-openhis-value-source']='inpatientRegistration.loadInpatientRegistrationContext({}).contractOptions；与原UI一致使用空对象加载全局费用字典，organizationId过滤可能不含全局自费合同'
            schema['properties']['operatorId']['x-openhis-context']='当前执行账号的practitioner_id，由适配层绑定'
        detail=schemas.get('AdmissionDiagnosisSubmitDto',{})
        if detail:detail['required']=list(dict.fromkeys(detail.get('required',[])+['primaryFlag']))
    notes=['原生住院登记必需科室、病区、入院时间、费用性质与操作人；直登还须至少一条有效入院主诊断，有申请登记不重复提交诊断。操作人绑定当前账号practitioner_id。原UI以loadInpatientRegistrationContext({})加载全局费用字典；传科室过滤时可能无全局自费合同，不猜ID或新建合同。临床初步／待查诊断须由模型依据题目和原生目录选择，不能编造确诊。'] if key==REGISTER else ['原生住院预交要求患者、住院就诊、正数金额、CASH明细合计匹配；操作人绑定当前账号，账户和收款结果仍由原生业务裁决并回读。']
    return schemas,notes

def prewrite_rejection(key,payload,error):
    """Only exact first-gate failures whose predicate is visible in the request."""
    if key!=REGISTER or not verified() or error.get('http_status')!=400 or error.get('native_error_code')!='EX-IP-REG-001':return None
    message=error.get('native_message')
    if message=='请补齐住院科室、病区、入院时间、费用性质与操作人' and any(payload.get(k) is None for k in CORE):return 'admission_missing_core'
    if message=='请选择患者或填写身份证号' and payload.get('patientId') is None and not str(payload.get('idCard') or '').strip():return 'admission_missing_patient'
    if message=='新建患者时姓名不能为空' and payload.get('patientId') is None and not str(payload.get('patientName') or '').strip():return 'admission_missing_name'
    if not payload.get('encounterId') and message in diagnosis_errors(payload.get('admissionDiagnoses')):return 'admission_diagnosis_structure'
    return None
