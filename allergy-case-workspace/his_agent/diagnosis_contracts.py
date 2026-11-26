"""Verification-state bounds omitted by the native Swagger generator."""
import copy
import hashlib
from .errors import AgentError
from .temporal import ROOT

ROUTES = {'doctorStationDiagnosis/saveDoctorDiagnosis', 'inpatientDoctorStationDiagnosis/saveDoctorDiagnosis'}
SOURCES = {'whale-health/health-application/src/main/java/com/openhis/health/application/outpatient/doctorstation/diagnosis/request/SaveEncounterDiagnosisChildRequest.java': '3c491aae9ffc7cc2da5cf3ad0d3f835e2d6982c8ef31c257b5220208da4c75d3', 'whale-health/health-application/src/main/java/com/openhis/health/application/inpatient/doctorstation/diagnosis/request/SaveEncounterDiagnosisChildRequest.java': 'e431d3ec2377a797d8760b1975525f7bb1dd1ec7987ae4020b13d19636dfe262', 'whale-health/health-domain/src/main/java/com/openhis/health/domain/administration/encounter/service/EncounterDomainService.java': '63f0627227aa36f158ec28dda30d2485b1d660cde2a910e728e6c4811498c40b', 'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/constants/DoctorStationDiagnosisConstants.java': 'a879d0b13593b14eabe9ec3650d8e29e198f581e3a4ccd1aa38fcd07809d3a06'}


def patch_schema(route, body, schemas):
    if route not in ROUTES:
        return schemas, []
    try:
        verified = all(hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == value for path, value in SOURCES.items())
    except OSError:
        verified = False
    if not verified:
        raise AgentError('CONTRACT_UNAVAILABLE', '诊断验证态源码已变化，需复核原生范围和省略语义')
    schemas = copy.deepcopy(schemas)
    try:
        root = schemas[body['$ref'].split('/')[-1]]
        ref = root['properties']['diagnosisChildList']['items']['$ref']
        child = schemas[ref.split('/')[-1]]
        field = child['properties']['verificationStatusEnum']
    except (KeyError, TypeError, AttributeError):
        raise AgentError('CONTRACT_UNAVAILABLE', '无法可靠定位诊断验证态契约') from None
    field.update(type='integer', format='int32', minimum=1, maximum=6, nullable=True)
    return schemas, ['验证态按原生1至6保存并回读；2=疑似、3=鉴别诊断。新建省略沿用原生已确认默认；修改省略保留原值。旧记录未存验证态则为null／历史未记录，不能推定为确诊；临床判断须显式选择。']
