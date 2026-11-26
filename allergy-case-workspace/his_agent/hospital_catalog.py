"""Closed, versioned native software-operation surface. No caller-supplied URL.

Catalog generation is an offline developer action. Runtime contracts are always
read from the running HIS; newly discovered routes are never auto-enabled.
"""
import json
from pathlib import Path

from .errors import AgentError


NAV = {
 'patient':'PatientManagement','department':'DeptManagement','body':'BodystructureManagement',
 'chargeDiscountConfig':'ContractManagement','chargeType':'ContractManagement','code':'CodesystemManagement',
 'medicationCatalog':'Medicine','diagnosisCatalog':'Disease','serviceCatalog':'HealthcareServiceManagement',
 'procedureCatalog':'Diagnosistreatment','frequency':'Frequency','position':'Executelocation',
 'executeLocation':'Executelocation','orderTemplate':'OrderTemplate','supplier':'Supplier',
 'wardBed':'WardLocationManagement','warehouse':'WarehouseManagement','deviceCatalog':'Device',
 'labDevice':'Device','serviceDeviceBinding':'ActivityDeviceBinding','specimenDefinition':'SpecimenDefinition',
 'specimenTubeMerge':'SpecimenDefinition','serviceLocationTemplate':'ServiceLocation','registrationType':'Chargeopregister',
 'user':'UserManagement','tenantUser':'UserManagement','role':'RoleManagement','permission':'RoleManagement',
 'organizationUnit':'DeptManagement','setting':'SettingManagement','menu':'RoleManagement',
 'scheduledJob':'JobManagement','scheduledJobExecutionLog':'JobManagement','auditLog':'UserManagement',
 'document':'Emrtemplate','documentType':'Emrtemplate','template':'Emrtemplate','metadataField':'Emrtemplate',
 'encounterMetadata':'Emrtemplate','financeApproval':'FinanceApproval','cashierSettlementApproval':'CashierSettlementApproval',
 'priceAdjustment':'PriceAdjustment','priceAdjustmentDetail':'PriceAdjustmentDetail',
 'outpatientRegistration':'Chargeopregister','outpatientCharge':'Chargeopcharge','outpatientRefund':'Chargeoprefund',
 'outpatientDailySettlement':'Chargeopdayclose','outpatientFeeDetail':'Opfeedetail',
 'inpatientRegistration':'Chargeipregister','inpatientPrepay':'Chargeipprepay','inpatientSettle':'Chargeipsettle',
 'inpatientDailySettlement':'Chargeipdayclose','outpatientPharmacyPrescriptionReview':'PrescriptionReview',
 'outpatientPharmacyPrescriptionQuery':'OutpatientPrescriptionView','outpatientPharmacyReturnMedicine':'Medicinereturnop',
 'inpatientPharmacyReturnMedicine':'Medicinereturnip','inventoryDocumentDetail':'InvDocumentDetailWarehouse',
 'inventoryWarehouseInventoryDetail':'Invstocklist','inventoryPeriodBalanceDetail':'InvPeriodBalanceDetail',
}
NAV['position']='PositionManagement'

INVENTORY_NAV = {'Requisition':'requisition','ReturnToWarehouse':'returntowarehouse','StockIn':'stockin',
 'TransferIn':'transferin','TransferOut':'transferout','GainLoss':'gainloss','Stocktake':'stocktakeorder',
 'PurchaseOrder':'purchaseorder','InboundReceipt':'purchaseinbound','ReturnStockIn':'returnstockin',
 'ReturnToSupplier':'returntosupplier','StockOut':'stockout','DeptIssue':'issue','DeptIssueReturn':'issuereturn',
 'PurchaseRequest':'purchaserequest'}


def policy(group):
    """Actual native permissions or actual roles, never a username heuristic."""
    permissions=['Navigation.'+NAV[group]] if group in NAV else []
    roles=[];domain='administration';label='机构／账号与基础配置'
    if group in ('patient','patientAllergyHistory'):
        domain='patients';label='患者与过敏史';roles=['patient_manager'] if group=='patient' else ['doctor']
    elif group.startswith('inventory') or group=='basicInventoryOpening':
        domain='inventory';label='药库／药房／科室库存'
        roles=['warehouse_keeper']
        for segment,prefix,role in [('Warehouse','Wh','warehouse_keeper'),('Pharmacy','Ph','pharmacist'),('Department','Dept','nurse')]:
            start='inventory'+segment
            if group.startswith(start):
                roles=[role];suffix=group[len(start):]
                if suffix in INVENTORY_NAV:
                    code=prefix+INVENTORY_NAV[suffix]
                    if group=='inventoryDepartmentReturnToWarehouse':code='Deptreturn'
                    if group=='inventoryPharmacyRequisition':code='Phrequisition'
                    if group=='inventoryPharmacyReturnToWarehouse':code='Phareturntowarehouse'
                    if group=='inventoryPharmacyGainLoss':code='Phagainloss'
                    if group=='inventoryDepartmentRequisition':code='Deptrequisition'
                    permissions.append('Navigation.'+code)
    elif group.startswith('inpatientDoctor') or group.startswith('doctorStation'):
        domain='inpatient' if group.startswith('inpatient') else 'outpatient';label='住院医生站' if domain=='inpatient' else '门诊医生站';roles=['doctor']
    elif group.startswith(('nurseStation','inpatientNurse','outpatientNurse')):
        domain='nursing';label='护理／床位／医嘱执行';roles=['nurse']
    elif group.startswith(('inpatientPharmacy','outpatientPharmacy')):
        domain='pharmacy';label='审方／调配／发药／退药';roles=['pharmacist']
    elif group.startswith('mrms'):
        domain='medical_records';label='病案／编码／首页／质控／归档'
        names={'mrmsCaseRecordHomepage':'MrmsCaseRecordHomepage','mrmsCaseRecordVolume':'MrmsCaseRecordVolume',
               'mrmsOutpatientEmrQuery':'MrmsOutpatientEmrQuery','mrmsInpatientEmrQuery':'MrmsInpatientEmrQuery',
               'mrmsCaseRecordBorrow':'MrmsBorrow','mrmsCaseRecordQc':'MrmsQcWorkbench'}
        permissions.append('Navigation.'+names.get(group,'MrmsCaseRecordHomepage'));roles=['can_mrms_admin']
    elif group in ('financeApproval','cashierSettlementApproval','priceAdjustment','priceAdjustmentDetail'):
        domain='finance';label='财务审核／调价';roles=['can_finance_approve']
    elif group.startswith(('outpatientRegistration','outpatientCharge','outpatientRefund','outpatientDaily','outpatientFee','inpatientRegistration','inpatientPrepay','inpatientSettle','inpatientDaily','physicalExamCharge','physicalExamGroupCharge','physicalExamDaily')):
        domain='finance';label='挂号／预交／收费／退费／日结';roles=['cashier','accountant']
    elif group in ('document','documentType','template','metadataField','encounterMetadata'):
        domain='emr';label='电子病历／模板';roles=['doctor','nurse','can_mrms_admin']
    elif group.startswith(('outpatientSchedule','booking','scheduleTemplate','slotManage','calendarException','channelBooking','bedBooking','healthCheckup','queueBoard','medTechBooking')):
        domain='booking';label='排班／预约／床位预约／队列';roles=['scheduler']
    elif group.startswith(('peis','campus')):
        domain='health_exam' if group.startswith('peis') else 'campus';label='体检软件流程' if domain=='health_exam' else '校医院软件流程';roles=['health_exam_operator'] if domain=='health_exam' else ['campus_operator']
    elif group.startswith('print'):
        domain='printing';label='打印模板／任务／记录';permissions+=['Print.Templates.View','Print.PrintBinding.View','Print.PrintLog.View'];roles=['doctor','cashier','nurse','medical_records']
    elif group.startswith('pacs') or group.startswith('medicalTech'):
        domain='medical_tech';label='医技登记／已有结果查询';roles=['medical_technician']
    elif group.endswith('Report') or group in ('practitionerWorkload','traceNumberReport'):
        domain='analytics';label='统计／运营报表';permissions.append('Navigation.Analytics');roles=['accountant']
    return {'domain':domain,'label':label,'roles':roles,'permissions':list(dict.fromkeys(permissions))}


def excluded(group,method):
    if group in ('auth','applicationConfiguration','healthApplicationConfiguration'):
        return '登录／会话由连接器管理，不向模型公开令牌接口'
    if group=='tenant':return '跨租户维护超出当前本院适配范围'
    if group in ('pacsExamExecution','pacsReportCompose','pacsReportAudit','pacsReportPath','peisDeptExamDesk','medicalTechExecution'):
        return '需要具体检查执行／测量结果的部门暂不扩展；原明确SIM路径保留'
    if group in ('pacsSystemConfig','pacsDeviceConfig','labDevice','serviceDeviceBinding'):
        return '设备／外部系统连接配置暂不开放'
    local_insurance_report=group in ('inpatientInsuranceFeeDetailReport','outpatientInsuranceFeeDetailReport')
    if group in ('mrmsCaseRecordUpload','campusGfOpenApi') or (not local_insurance_report and ('Insurance' in method or 'insurance' in method)) or method.startswith(('upload','pushTo','sendTo','syncTo')):
        return '外部平台／医保联网操作尚未接入本地测试协议'
    if group=='scheduledJob' and method in ('runNow','create','update','changeStatus'):
        return '自动作业执行／启用另需确认处理器的实际副作用，当前只开放查看与删除'
    if group=='user' and method in ('resetPassword','changePassword'):
        return '既有账号密码变更由本机原生账号页面处理，避免破坏已配置连接'
    if group=='setting' and method in ('init','initDefinitions'):
        return '全局初始化由系统启动维护，非日常配置操作'
    return ''


class Catalog:
    def __init__(self,path=None):
        self.document=json.loads((Path(path) if path else Path(__file__).with_name('hospital_routes.json')).read_text())
        self.operations=self.document['operations']

    def get(self,key):
        if not isinstance(key,str) or key not in self.operations:raise AgentError('UNKNOWN_OPERATION','接口不在已审阅的本机软件目录中')
        op=self.operations[key]
        if op.get('excluded'):raise AgentError('OPERATION_UNAVAILABLE',op['excluded'])
        return op

    @staticmethod
    def permitted(actor,op):
        # Native @RequirePermission / login capability gates are mandatory,
        # including for administrators. Menu/role heuristics cannot override.
        granted=set(actor.get('permission_names') or [])
        if not set(op.get('native_required_permissions',[]))<=granted:return False
        if not all(actor.get(k) is True for k in op.get('native_required_capabilities',[])):return False
        if actor.get('is_admin'):return True
        if op.get('native_required_permissions') or op.get('native_required_capabilities'):return True
        return any(actor.get(r) or r in (actor.get('role_codes') or []) for r in op['roles']) or bool(set(op['permissions'])&granted)

    def list(self,actor=None,domain='',query='',page=1):
        if not isinstance(page,int) or isinstance(page,bool) or page<1 or len(query)>100:raise AgentError('INVALID_ARGUMENT','无效目录查询')
        values=[{'operation':key,**v,'enabled':not bool(v['excluded']),'account_permitted':self.permitted(actor,v) if actor else None} for key,v in self.operations.items() if (not domain or v['domain']==domain) and query.lower() in (key+' '+v['label']).lower()]
        return {'total':len(values),'page':page,'page_size':30,'pages':(len(values)+29)//30,'operations':values[(page-1)*30:page*30],
                'domains':sorted({v['domain'] for v in self.operations.values()}),'source':self.document['source'],
                'note':'account_permitted是适配层岗位／菜单权限预检；原生服务仍作最终业务与权限校验。接口目录开放不等于所有业务链已端到端验收。'}
