"""Audited defaults for two diagnosis readers that unbox nullable page fields."""
import copy
import hashlib

from .errors import AgentError
from .temporal import ROOT

ROUTES = {'doctorStationDiagnosis/getConditionDefinitionMetadata',
          'inpatientDoctorStationDiagnosis/getConditionDefinitionMetadata'}
SOURCES = {
 'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/query/AbstractPageQuery.java': '01acdc93cf293e77caff906444d600183f2cb1105bd69236d95e13db6a23347b',
 'whale-health/health-application/src/main/java/com/openhis/health/application/shared/pagination/AbstractHealthPageRequest.java': '4b11b969c87ba3cad8699ff2444290b505ca7fc861bd71b726a09b39f2d1cf56',
 'whale-health/health-application/src/main/java/com/openhis/health/application/shared/pagination/PageQueryBinder.java': '1aae86cc01047e56f5567f03437c38ea229a117dabaf0657549779401c427742',
 'whale-health/health-domain/src/main/java/com/openhis/health/domain/clinical/conditiondefinition/service/ConditionDefinitionQueryService.java': '4414fc605fc43c3653220cb17df22c3c26dbe20eeb1dce63f09b90111b26ee0e',
 'whale-health/health-application/src/main/java/com/openhis/health/application/outpatient/doctorstation/diagnosis/service/DoctorStationDiagnosisAppService.java': 'cf02a24dee69da78f1d0b7e52e03f70d7154601e8f9c8ae4435dee7f3e366d73',
 'whale-health/health-application/src/main/java/com/openhis/health/application/outpatient/doctorstation/diagnosis/request/PageConditionDefinitionRequest.java': '352f79a88efa854e585c0bdffa5ee0dc48f46c6298bf1e6f71512beada651762',
 'whale-health/health-application/src/main/java/com/openhis/health/application/inpatient/doctorstation/diagnosis/service/InpatientDoctorStationDiagnosisAppService.java': '66c64457224c036e7716ee4f11ef00a2f4ddd1b2ca0b7ac690a92ed062d52d01',
 'whale-health/health-application/src/main/java/com/openhis/health/application/inpatient/doctorstation/diagnosis/request/PageConditionDefinitionRequest.java': '2ae5fe492804b2a80e497845f7cbd1381ef96e0876426148e50713b0615b885c'}
DEFAULTS = {'pageNo': 1, 'pageSize': 10}


def verified():
    try:
        return all(hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == expected for path, expected in SOURCES.items())
    except OSError:
        return False


def prepare(route, value):
    if route not in ROUTES:
        return value
    if not verified():
        raise AgentError('CONTRACT_UNAVAILABLE', '诊断目录分页源码变化，需复核原生默认规则')
    if not isinstance(value, dict):
        raise AgentError('INVALID_ARGUMENT', '诊断目录查询须为命名JSON对象')
    value = copy.deepcopy(value)
    for key, default in DEFAULTS.items():
        if value.get(key) is None:
            value[key] = default
    return value


def patch_schema(route, body, schemas):
    if route not in ROUTES:
        return schemas, []
    if not verified():
        raise AgentError('CONTRACT_UNAVAILABLE', '诊断目录分页源码变化，不能猜测默认参数')
    schemas = copy.deepcopy(schemas)
    root = schemas.get(body.get('$ref', '').split('/')[-1])
    if not isinstance(root, dict):
        raise AgentError('CONTRACT_UNAVAILABLE', '诊断目录分页请求结构无法可靠定位')
    props = root.setdefault('properties', {})
    for key, default in DEFAULTS.items():
        props.setdefault(key, {}).update(type='integer', format='int32', default=default)
    return schemas, ['原生诊断目录直接拆箱可空分页参数；按已核对分页基类默认补pageNo=1、pageSize=10。显式页码、页大小、关键字与筛选保留；分页结果不代表已读完全部目录。']
