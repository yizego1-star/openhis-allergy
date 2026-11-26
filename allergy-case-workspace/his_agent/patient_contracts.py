"""Source-audited patient entry contracts; unknown never means male or female."""
import copy
import hashlib

from .errors import AgentError
from .temporal import ROOT

CREATE='patient.createPatient'
EDIT='patient.editPatient'
GENDERS=('MALE','FEMALE','UNKNOWN')
SOURCES={
 'whale-health/health-application/src/main/java/com/openhis/health/application/basic/patient/service/PatientAppService.java':'e0a675bb5051c060330df73f7b9c1925810d821323c1b52f4c5c9e45966d6f86',
 'whale-health/health-application/src/main/java/com/openhis/health/application/basic/patient/mapper/PatientMapper.java':'db35831ecb92777b4aca15bc08aae3a7212351ca060affc351f61b2dd5cc90f2',
 'whale-health/health-application/src/main/java/com/openhis/health/application/basic/patient/request/CreatePatientRequest.java':'60708e0816aa05b93a2ea9ffe28b639e2d0b7bb8c648329b022a7a16d7124b6f',
 'whale-health/health-application/src/main/java/com/openhis/health/application/basic/patient/request/UpdatePatientRequest.java':'9e8d5da904192a7d8277abab302e391aacb51c1fa81ce1716e3f5defba1a00b5',
 'whale-health/health-domain/src/main/java/com/openhis/health/domain/administration/patient/service/PatientDomainService.java':'60eed860e63d2d3caa5be2553ae6e6f07bf1c1ebd476e15d4892a71280dd869d',
 'whale-health/health-domain/src/main/java/com/openhis/health/domain/administration/patient/entity/Patient.java':'fa6b7330c7dba52f41ca07f176b005d9498e7728a587af32d0c6f50eb47a8033',
 'whale-health/health-domain/src/main/java/com/openhis/health/domain/administration/patient/command/RegisterPatientCommand.java':'36c27e06edf50c9a861554b0c027103585ae14f736e45ef2767d4edcf29618c1',
 'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/enums/AdministrativeGender.java':'2a6555c6e5b2e528f586a6c45cbd2e572046ea101585c8fe67be7943ae769964',
 'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/utils/EnumUtil.java':'95e5e4a3c843d5326304bbc4ee3ad22629dbfc04947ca3ae685bc28d6b8e87ac',
 'whale-health/health-domain-shared/src/main/java/com/openhis/health/domain/share/constants/ErrorCodeConstants.java':'4ca5476a26353bc1c42eb2ac10f0d75401edbacf8761e5b5f816c454962c1c81',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/infrastructure/sequence/BusinessSequenceService.java':'f135535f891e4dcedfd525a74c95c31b51da23b012ba4167d6b072063d0f3aee',
 'whale-framework/whale-core/src/main/java/com/openhis/whale/core/application/util/StringUtils.java':'10ff259e5582c85005a536c214607995ecc6c19e271073485030cbea4f177a27'}


def verified():
    try:return all(hashlib.sha256((ROOT/path).read_bytes()).hexdigest()==expected for path,expected in SOURCES.items())
    except OSError:return False


def trim(value):
    # Match Java String.trim(), not Python's broader Unicode whitespace rules.
    return value.strip(''.join(chr(n) for n in range(33))) if isinstance(value,str) else value


def prepare(key,value):
    if key not in (CREATE,EDIT):return value
    if not verified():raise AgentError('CONTRACT_UNAVAILABLE','患者建档／改档的原生必填与未知性别语义源码已变化，需复核')
    if not isinstance(value,dict):raise AgentError('INVALID_ARGUMENT','患者建档／改档须使用命名对象')
    value=copy.deepcopy(value)
    if key==CREATE and (not isinstance(value.get('name'),str) or not trim(value['name'])):
        raise AgentError('INVALID_ARGUMENT','建档须提供患者姓名；性别未提供会保存原生UNKNOWN（未知），不推断男女或出生日期。',
                         {'missing_fields':['name'],'next_operations':['patient.init']})
    gender=trim(value.get('genderEnum'))
    if key==CREATE and gender in (None,''):
        value['genderEnum']='UNKNOWN'
    elif gender not in (None,''):
        if gender not in GENDERS:raise AgentError('INVALID_ARGUMENT','genderEnum须使用原生MALE／FEMALE／UNKNOWN编码；不能把未知猜成男女。',{'next_operations':['patient.init']})
        value['genderEnum']=gender
    # An update is not a new patient. Never replace omitted/blank/known existing
    # values with UNKNOWN or infer age/birthDate/identity from other fields.
    return value


def patch_schema(route,schemas):
    key=route.replace('/','.',1)
    if key not in (CREATE,EDIT):return schemas,[]
    if not verified():raise AgentError('CONTRACT_UNAVAILABLE','患者建档／改档契约源码已变化')
    schemas=copy.deepcopy(schemas)
    root=schemas.get('CreatePatientRequest' if key==CREATE else 'UpdatePatientRequest')
    if root:
        required=['name','genderEnum'] if key==CREATE else ['id']
        root['required']=list(dict.fromkeys(root.get('required',[])+required))
        gender=root.get('properties',{}).get('genderEnum')
        if gender is not None and key==CREATE:
            gender.update(type='string',enum=list(GENDERS),**{'x-openhis-missing-value':'UNKNOWN：原生未知值，不是已知性别；prepare仅在新建缺省时补充'})
    notes=['原生建档最小必填为姓名和行政性别。新建时缺省／空性别由prepare映射为原生UNKNOWN（未知）；不猜男女、不补生日、年龄或证件。显式已知性别保留，非法编码在提交前拒绝。原生patient.init.sex可核对。'] if key==CREATE else [
        '原生改档不是新建；缺省性别不会自动补UNKNOWN。先读取当前档案并按原生完整改档语义保留应保留字段，避免空值覆盖；不从姓名或证件推断临床资料。']
    return schemas,notes


def prewrite_rejection(key,payload,error):
    """Recognize only exact missing-field gates before any patient persistence.

    The sequence allocator is part of the original transaction; we never rewind
    any sequence. A closed, bound rollback receipt with zero changes/gaps is
    independently required by binding_recovery, not inferred from an empty list.
    """
    if key!=CREATE or not verified() or not isinstance(payload,dict):return None
    if error.get('http_status')!=400 or error.get('native_error_code')!='PATIENT_001':return None
    name=trim(payload.get('name'));gender=trim(payload.get('genderEnum'))
    if gender not in (None,'',*GENDERS):return None
    if error.get('native_message')=='患者姓名不能为空' and name in (None,''):
        return 'patient_missing_name'
    if error.get('native_message')=='患者性别不能为空' and isinstance(name,str) and name and gender in (None,''):
        return 'patient_missing_gender'
    return None


def record_unknown_gender(store,oid,key,before,after):
    if key==CREATE and isinstance(before,dict) and trim(before.get('genderEnum')) in (None,'') and after.get('genderEnum')=='UNKNOWN':
        store.audit('patient_unknown_gender_applied',oid,{'field':'genderEnum','value':'UNKNOWN','source':'native_AdministrativeGender','clinical_fact_inferred':False})
