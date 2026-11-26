"""Narrow, source-audited repair of upstream simple-name schema collisions."""
import copy
import hashlib
import re
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

from .errors import AgentError

SOURCE=Path(__file__).resolve().parents[2]/'openhis-itai-pro/openhis-health-opensource/whale-health/health-application/src/main/java/com/openhis/health/application/outpatient/financial/registration'
HASHES={'dto/PaymentDetailDto.java':'2f1d3035b39e604f2e05ee025a69c261e76f137ea3e346d1ed793c2b9b72cb23',
        'request/PayRegisterFeeRequest.java':'e195601db7ff5ef8c70ef94ab9186c2cea6e9a89817c3be48197bb978d1e3b31',
        'service/OutpatientRegistrationAppService.java':'7c3ed808c8fec909c6c44f461d0d3b5bb506feb32c3c9e0c86be726c12af745d'}
FINANCIAL_HASHES={
 'charge/request/ConfirmOutpatientChargeSettlementRequest.java':'bf4bb02784044eba98da2bf2a76a1efa1d9843bc9adec12fbf64ca1f793caccf',
 'charge/dto/PaymentDetailSubmitDto.java':'79b8deaecfda2a77a9fc801ce25858ea4d45d7174a9a4e485aac00e7a620702d',
 'charge/service/OutpatientChargeAppService.java':'407942c2298377d2fb6a09b1e81822efba638ddfeb2e7596e488fafd8e226f52',
 'refund/request/ExecuteOutpatientBillRefundByPaymentRequest.java':'ea978a810ef76f617e2d59b23131a9e751106354bd3f52f3579bba293c15bb3e',
 'refund/service/OutpatientRefundAppService.java':'9b021b0001b70c06de20e5210c0d137e573bd7d121ff72b02ab68669344d3f52'}


def source_verified():
    try:return all(hashlib.sha256((SOURCE/path).read_bytes()).hexdigest()==expected for path,expected in HASHES.items())
    except OSError:return False


def financial_source_verified(kind):
    selected=[(path,expected) for path,expected in FINANCIAL_HASHES.items() if path.startswith(kind+'/')]
    try:return bool(selected) and all(hashlib.sha256((SOURCE.parent/path).read_bytes()).hexdigest()==expected for path,expected in selected)
    except OSError:return False


def settlement_metadata(key,value,prior=None):
    if key!='outpatientCharge.confirmOutpatientChargeSettlement':return value
    if not isinstance(value,dict):raise AgentError('INVALID_ARGUMENT','正式结算请求须为命名JSON对象')
    if not financial_source_verified('charge'):raise AgentError('CONTRACT_UNAVAILABLE','正式结算必填元数据的原生源码指纹变化，需复核契约')
    value=copy.deepcopy(value);prior=prior or {}
    if value.get('billDate') in (None,''):value['billDate']=prior.get('billDate') or datetime.now(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M:%S')
    if value.get('outcomeEnum') in (None,''):value['outcomeEnum']=prior.get('outcomeEnum') or 'COMPLETED'
    try:
        if not isinstance(value['billDate'],str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?',value['billDate']):raise ValueError()
        moment=datetime.fromisoformat(value['billDate'].replace(' ','T'))
        if moment.tzinfo is not None:raise ValueError()
    except (ValueError,TypeError,AttributeError):raise AgentError('INVALID_ARGUMENT','billDate须为本地结算时刻yyyy-MM-dd HH:mm:ss，不使用时区后缀') from None
    return value


def repair(route,body,schemas):
    schemas=copy.deepcopy(schemas);notes=[]
    if route=='outpatientRegistration/payRegisterFee':
        dto=schemas.get('PaymentDetailDto',{});props=dto.get('properties',{})
        if 'amount' in props and 'payAmount' not in props:
            if not source_verified():raise AgentError('CONTRACT_UNAVAILABLE','挂号支付明细的实时同名DTO冲突，原生源码指纹未匹配，不能猜字段')
            schemas['PaymentDetailDto']={'type':'object','additionalProperties':False,
                'properties':{'payChannelCode':{'type':'string'},'payAmount':{'anyOf':[{'type':'number','minimum':0},{'type':'string','pattern':r'^[0-9]+(?:\.[0-9]+)?$'}]},
                              'transactionNo':{'type':'string'},'accountId':{'type':'integer','format':'int64'},'accountCode':{'type':'string'}},
                'required':['payChannelCode','payAmount']}
            notes.append('原生OpenAPI的PaymentDetailDto短名与住院DTO冲突；本挂号接口按SHA256核对的原生请求导入及Java DTO使用payAmount，不能使用amount。未修改原生接口。')
    if route=='outpatientCharge/confirmOutpatientChargeSettlement':
        if not financial_source_verified('charge'):raise AgentError('CONTRACT_UNAVAILABLE','正式结算源码指纹变化，不能推断必填字段')
        root=schemas.get('ConfirmOutpatientChargeSettlementRequest',{})
        if root:
            root['required']=list(dict.fromkeys(root.get('required',[])+['paymentDraftId','encounterId','chargeItemIds','paymentDetails','billDate','outcomeEnum']))
            root['properties']['billDate'].update(type='string',minLength=1)
            root['properties']['outcomeEnum'].update(type='string',minLength=1)
        detail=schemas.get('PaymentDetailSubmitDto',{})
        if detail:
            detail['required']=list(dict.fromkeys(detail.get('required',[])+['amount','payChannelCode']))
            detail['properties']['amount']={'anyOf':[{'type':'number','minimum':0},{'type':'string','pattern':r'^[0-9]+(?:\.[0-9]+)?$'}]}
        notes.append('原生服务校验paymentDraftId、encounterId、chargeItemIds、paymentDetails、billDate、outcomeEnum必填。prepare缺省时自动补上海本地执行时刻及COMPLETED，并持久保存以保持幂等；结算是否成功仍以原生落账及回读为准。')
    if route=='outpatientRefund/executeOutpatientBillRefundByPayment' and financial_source_verified('refund'):
        notes.append('原生退费按原支付渠道生成退款明细；refundPaymentDetails可省略，billDate为空由服务取当前时刻。此请求没有outcomeEnum字段，不套用收费确认参数，不填写外部支付成功回执。')
    from .inpatient_contracts import patch_schema
    schemas,inpatient_notes=patch_schema(route,schemas);notes.extend(inpatient_notes)
    from .patient_contracts import patch_schema as patient_schema
    schemas,patient_notes=patient_schema(route,schemas);notes.extend(patient_notes)
    return schemas,notes


def normalize(schema):
    if isinstance(schema,list):return [normalize(v) for v in schema]
    if not isinstance(schema,dict):return schema
    value={k:normalize(v) for k,v in schema.items()}
    if 'type' not in value:
        if 'items' in value:value['type']='array'
        elif value.get('format') in ('int32','int64'):value['type']='integer'
        elif value.get('format') in ('float','double'):value['type']='number'
    return value
