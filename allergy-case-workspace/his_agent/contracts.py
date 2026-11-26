"""Closed operation registry; routes are never supplied by the model."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Operation:
    route: str
    role: str
    description: str
    surface: str = 'native'
    example: object = None


READS = {
    'note_list': Operation('document/getList', 'doctor', '本轮病历列表'),
    'note_content': Operation('document/getContent', 'doctor', '读取本轮指定文书', example={'documentId': '文书ID'}),
    'diagnosis_catalog': Operation('doctorStationDiagnosis/getConditionDefinitionMetadata', 'doctor', '查询真实诊断目录'),
    'advice_init': Operation('doctorStationAdvice/initDoctorStationAdvice', 'doctor', '用法、单位、频次与自费合同初始化'),
    'advice_catalog': Operation('doctorStationAdvice/pageDoctorStationAdviceCatalog', 'doctor', '实时可开药品与检查目录'),
    'advice_list': Operation('doctorStationAdvice/pageDoctorStationAdvice', 'doctor', '本轮原生医嘱'),
    'advice_binds': Operation('doctorStationAdvice/getDoctorStationAdviceOrderBindInfo', 'doctor', '用法及项目关联'),
    'execution_locations': Operation('doctorStationAdvice/listActivityExecutionLocations', 'doctor', '项目可执行科室'),
    'pharmacy_init': Operation('outpatientPharmacyDispense/loadPharmacyDispensePageInit', 'pharmacist', '药房初始化及有效调配人员'),
    'dispense_slips': Operation('outpatientPharmacyDispense/pageEncounterMedicationDispenseSlips', 'pharmacist', '本轮调配发药明细与批次'),
    'execution_sheet': Operation('medicalTechExecution/loadMedicalTechExecutionSheet', 'medical_technician', '本科室本轮可执行检查'),
}

WRITES = {
    'register': Operation('register', 'doctor', '为绑定患者新建免挂号费模拟门诊', 'hospital', {}),
    'start_reception': Operation('doctorStationEncounterManage/startOutpatientReception', 'doctor', '接诊本轮模拟门诊', example={}),
    'note_create': Operation('document/create', 'doctor', '创建本轮专科病历；先查询已有文书，避免重复', example={'documentTypeCode': 'ALLERGY_NOTE'}),
    'note_save': Operation('document/save', 'doctor', '保存本轮草稿；content为原生编辑器JSON字符串，保留结构及未知项', example={'documentId': '文书ID', 'content': '{"type":"doc","content":[]}', 'saveVersion': True}),
    'diagnoses_save': Operation('doctorStationDiagnosis/saveDoctorDiagnosis', 'doctor', '保存本轮诊断，使用真实目录ID', example={'diagnosisChildList': []}),
    'advice_save': Operation('doctorStationAdvice/saveDoctorStationAdviceDraftBatch', 'doctor', '保存药品和检查医嘱草稿，按原生目录及单位', example={'lines': []}),
    'advice_sign': Operation('doctorStationAdvice/signDoctorStationAdviceBatch', 'doctor', '签发本轮医嘱，进入原生流转', example={'signTargets': []}),
    'settle_zero': Operation('outpatientCharge/preSettleOutpatientCharges', 'cashier', '仅零元、自费、无医保的模拟结算；预结算后校验并确认', 'compound', {'charge_item_ids': []}),
    'pharmacy_prepare': Operation('outpatientPharmacyDispense/savePrepareOutpatientMedicationDispense', 'pharmacist', '调配本轮SIM批次；调配和核发人员须符合原生规则', example={'preparerPractitionerId': '调配药师ID', 'lines': []}),
    'pharmacy_dispense': Operation('outpatientPharmacyDispense/dispenseOutpatientMedications', 'pharmacist', '核发本轮已调配的SIM药品，原生系统扣模拟库存', example={'lines': []}),
    'tests_execute': Operation('medicalTechExecution/batchPerformMedicalTechExecution', 'medical_technician', '执行本科室本轮模拟检查', example={'serviceItems': [], 'encounterScope': 'OUTPATIENT'}),
    'report_save': Operation('simulation-result', 'medical_technician', '保存明确标记的模拟报告草稿，不能编造真实测量', 'hospital', {'procedure_id': '执行ID', 'expected_revision': 0, 'result': '用户提供的模拟结果或未测量说明', 'conclusion': '仅流程模拟，非真实测量'}),
    'report_finalize': Operation('simulation-result', 'medical_technician', '审核已经保存的同一版模拟报告', 'hospital', {'procedure_id': '执行ID', 'expected_revision': 1, 'result': '与草稿一致', 'conclusion': '与草稿一致'}),
    'report_amend': Operation('simulation-result', 'medical_technician', '更正已审核模拟报告，保留原版并说明原因', 'hospital', {'procedure_id': '执行ID', 'expected_revision': 2, 'result': '更正内容', 'conclusion': '更正结论', 'reason': '用户确认的更正原因'}),
    'finish': Operation('doctorStationEncounterManage/completeOutpatientEncounter', 'doctor', '核对本轮全部流转及报告后完诊', example={'summary': '本轮模拟接诊总结'}),
}
DRAFT_OPERATIONS = {'register', 'start_reception', 'note_create', 'note_save', 'diagnoses_save', 'advice_save'}
CONTEXT_FIELDS = {'patientId', 'patient_id', 'encounterId', 'encounter_id', 'organizationId', 'organization_id',
                  'operatorId', 'doctorId', 'tenantId', 'hospitalId'}


def registry():
    return {'read': {k: {'description': v.description, 'role': v.role, 'route': v.route} for k, v in READS.items()},
            'write': {k: {'description': v.description, 'role': v.role, 'route': v.route, 'example': v.example} for k, v in WRITES.items()}}
