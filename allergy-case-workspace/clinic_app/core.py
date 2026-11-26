"""Published-source archive and versioned allergy simulation workflows.

Source history is immutable. New clinical simulation records are isolated from
native dispensing/charging/execution tables. No diagnosis, dose or signatory is
inferred from OCR or test positivity.
"""
import copy
import json
import math
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from review_app.clinical_time import chronological_snapshot

def field(key,label,kind='text',options=None):
 return {'key':key,'label':label,'type':kind,**({'options':options} if options else {})}

FORMS = {
 'outpatient_revisit': {'label':'门诊复诊病历（完整模板）','fields':[
  field('record_context','记录用途','choice',['实际诊疗记录','模拟演练（非真实诊疗）']),
  field('visit_date','复诊日期','date'),field('history_provider','病史提供者 / 可靠程度'),
  field('chief_complaint','主诉','long'),field('present_history','现病史与本次变化','long'),
  field('past_history','既往史与已审核历史摘要','long'),field('allergy_history','食物、药物与严重反应史','long'),
  field('family_history','家族史','long'),field('personal_history','个人史、环境暴露及生活影响','long'),
  field('current_treatment','当前治疗、依从性与不良反应','long'),field('vitals','生命体征（注明单位）'),
  field('examination','体格检查','long'),field('tests','辅助检查（区分历史与本次）','long'),
  field('diagnosis','本次诊断及状态','long'),field('differential','诊断依据与鉴别','long'),
  field('plan','检查、治疗及脱敏评估计划','long'),field('education','宣教与紧急就医指征','long'),
  field('followup','下次复诊与随访安排','long')]},
 'diagnosis': {'label':'诊断与鉴别','fields':[field('encounter_id','关联模拟就诊','relation'),field('diagnosis_name','诊断名称'),field('code','编码（已知时）'),field('code_system','编码体系 / 版本（有编码时）'),field('verification','诊断状态','choice',['疑似','确认','排除']),field('classification','类别','choice',['本次主要诊断','本次其他诊断','既往诊断']),field('evidence','诊断依据与鉴别','long')]},
 'encounter': {'label':'模拟就诊','fields':[field('visit_type','就诊类型','choice',['初诊','复诊']),field('occurred_at','就诊时间','datetime'),field('chief_complaint','主诉','long'),field('history_provider','病史提供者 / 监护人'),field('location','诊室')]},
 'note': {'label':'专科病历','fields':[field('encounter_id','关联模拟就诊','relation'),field('chief_complaint','主诉','long'),field('present_history','现病史与时序','long'),field('symptoms','鼻 / 眼 / 气道 / 皮肤 / 胃肠表现','long'),field('exposure','暴露诱因、发作频率与季节','long'),field('impact','睡眠、活动及生活影响','long'),field('past_history','既往史与既往治疗','long'),field('family_history','家族过敏史','long'),field('allergy_history','食物、药物与严重反应史','long'),field('examination','查体及生命体征','long'),field('diagnosis','诊断及状态（疑似 / 确认 / 排除）','long'),field('evidence','依据与鉴别诊断','long'),field('plan','检查、治疗与随访计划','long')]},
 'allergy': {'label':'临床过敏 / 反应史','fields':[field('allergen','过敏原 / 药物 / 食物'),field('category','类别','choice',['吸入性','食物','药物','接触','昆虫毒液','其他']),field('verification','结论状态','choice',['患者报告','疑似','医生确认','排除','未确定']),field('reaction','反应表现','long'),field('severity','严重程度','choice',['轻','中','重','未确定']),field('occurred_at','反应时间','datetime'),field('evidence','证据及暴露—反应关系','long')]},
 'test': {'label':'检查结果','fields':[field('method','检查类型','choice',['过敏原点刺','特异性IgE','总IgE','组分检测','斑贴','药物皮试','肺功能','舒张 / 激发试验','FeNO','PEF','其他']),field('item','项目'),field('occurred_at','检查时间','datetime'),field('result','原始结果（保留 >、++ 等）'),field('unit','单位'),field('reference','方法 / 参考范围 / 试验阶段'),field('controls','阳性及阴性对照、读数时间'),field('quality','试剂批号 / 质量信息'),field('interpretation','医生解释（致敏不等于临床过敏）','long')]},
 'order': {'label':'模拟医嘱','fields':[field('encounter_id','关联模拟就诊','relation'),field('order_type','类型','choice',['药物','检查','处置','转诊']),field('item','药物 / 项目'),field('dose','剂量（仅药物）'),field('unit','剂量单位'),field('route','途径'),field('frequency','频次'),field('duration','疗程 / 起止时间'),field('indication','适应证及注意事项','long')]},
 'ait_plan': {'label':'脱敏疗程','fields':[field('allergen','治疗过敏原'),field('indication','适应证及临床证据','long'),field('product','产品'),field('route','途径','choice',['SCIT','SLIT']),field('protocol','医生确认的方案版本'),field('consent','知情同意','choice',['已确认','未确认']),field('consent_reference','知情同意文书 / 记录位置'),field('start_date','开始日期','date'),field('observation_minutes','SCIT 医生要求的最短观察分钟数（至少30；SLIT不适用）'),field('safety_plan','禁忌核查 / 反应处理与观察计划','long'),field('goals','疗程目标及随访','long')]},
 'injection': {'label':'逐次脱敏与观察','fields':[field('plan_id','关联脱敏疗程','relation'),field('scheduled_at','计划治疗时间','datetime'),field('recent_symptoms','近三天症状及当前状态','long'),field('last_reaction','上次局部 / 全身反应','long'),field('premedication','当前用药 / 抗组胺用药'),field('delay','漏针 / 延期情况'),field('pre_pef','注射前 PEF 原值'),field('pef_unit','PEF 单位 / 指标定义'),field('doctor_decision','本次适合治疗的评估及依据','long'),field('product','本次产品'),field('batch','批号'),field('expiry','有效期','date'),field('bottle','瓶号 / 浓度'),field('dose','医生确认本次容量'),field('unit','容量单位','choice',['ml']),field('adjustment','剂量调整原因'),field('site','注射部位','choice',['左','右']),field('identity_checked','患者身份核查','choice',['已核查','未核查']),field('product_checked','产品、批号、剂量复核','choice',['已核查','未核查']),field('started_at','实际执行开始时间','datetime'),field('observed_until','观察结束时间','datetime'),field('post_pef','注射后 PEF 原值'),field('reaction','局部 / 全身反应及处置（无反应也需明确记录）','long'),field('outcome','观察结局 / 离院评估','long'),field('next_date','医生安排的下次日期','date')]},
 'followup': {'label':'随访','fields':[field('due_date','随访日期','date'),field('purpose','随访目标','long'),field('symptoms','症状 / 控制状态变化','long'),field('adherence','治疗依从性'),field('reaction','不良反应及处理','long'),field('result','随访结果 / 下次安排','long')]},
 'reaction': {'label':'不良 / 严重过敏反应','fields':[field('trigger','触发事件 / 关联治疗'),field('occurred_at','发生时间','datetime'),field('manifestations','局部 / 全身表现','long'),field('severity','严重程度及评估依据'),field('treatment','处理及转诊经过','long'),field('outcome','转归'),field('action_plan','医生确认的后续行动计划','long')]},
 'assessment': {'label':'控制评估与量表','fields':[field('instrument','工具 / 量表','choice',['鼻炎症状与影响','哮喘控制评估','SCORAD','EASI','UAS7','其他医生批准工具']),field('version','版本 / 年龄适用范围 / 授权'),field('occurred_at','评估时间','datetime'),field('items','分项原始记录','long'),field('score','医生记录的总分（不自动补零）'),field('interpretation','医生解释','long')]},
 'procedure': {'label':'专科处置 / 生物制剂 / 激发试验登记','fields':[field('type','类型','choice',['处置','生物制剂','食物激发','药物激发','其他']),field('indication','适应证'),field('protocol','批准方案 / 版本'),field('consent','知情同意','choice',['已确认','未确认']),field('consent_reference','知情同意文书 / 记录位置'),field('safety','禁忌核查 / 监护 / 应急配置','long'),field('details','处理计划或既往过程（本模块不下发执行）','long')]},
 'education': {'label':'宣教与行动计划','fields':[field('topic','主题'),field('approved_version','医生批准的资料版本'),field('content','内容及个体化行动计划','long'),field('recipient','患者 / 监护人'),field('delivery','告知方式 / 理解情况')]},
}

TRANSITIONS = {
 'diagnosis': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'encounter': {'save':('doctor',{'new','in_progress'},'in_progress'),'complete':('doctor',{'in_progress'},'completed'),'amend':('doctor',{'completed'},'completed')},
 'note': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'allergy': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'test': {'save':('staff',{'new','draft'},'draft'),'record':('staff',{'new','draft'},'recorded'),'sign':('doctor',{'recorded'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'order': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'cancel':('doctor',{'draft','signed'},'cancelled')},
 'ait_plan': {'save':('doctor',{'new','draft'},'draft'),'approve':('doctor',{'new','draft'},'active'),'pause':('doctor',{'active'},'paused'),'resume':('doctor',{'paused'},'active'),'complete':('doctor',{'active','paused'},'completed')},
 'injection': {'save':('staff',{'new','scheduled'},'scheduled'),'approve':('doctor',{'scheduled'},'approved'),'inject':('nurse',{'approved'},'observing'),'finish':('nurse',{'observing'},'completed'),'cancel':('doctor',{'scheduled','approved'},'cancelled'),'amend':('doctor',{'completed'},'completed')},
 'followup': {'save':('staff',{'new','planned'},'planned'),'complete':('staff',{'planned'},'completed'),'amend':('doctor',{'completed'},'completed')},
 'reaction': {'save':('staff',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'assessment': {'save':('staff',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'procedure': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
 'education': {'save':('doctor',{'new','draft'},'draft'),'sign':('doctor',{'new','draft'},'signed'),'amend':('doctor',{'signed'},'signed')},
}

def allowed(actor, role):
 return bool(actor.get(role)) if role != 'staff' else bool(actor.get('doctor') or actor.get('nurse'))

def timestamp(value):
 try:
  moment = datetime.fromisoformat(str(value).replace('Z','+00:00'))
  if moment.tzinfo is None: raise ValueError()
  return moment
 except (ValueError,TypeError): raise ValueError('时间必须包含时区，不能猜测历史时间')

def display_value(value):
 if value is None: return '未记录'
 if isinstance(value, bool): return '是' if value else '否'
 if isinstance(value, dict): return '；'.join(f'{k}：{display_value(v)}' for k,v in value.items())
 if isinstance(value, list): return '；'.join(display_value(v) for v in value)
 return str(value) or '未记录'

def comparison_rows(records):
 """Verbatim comparisons, never infer units/stages or compute a diagnosis.

 Each result column is its own metric; BEST and percent-predicted are not
 interchangeable. Unknown stages remain conspicuous rather than plotted.
 """
 rows=[]
 for record in records:
  if record['kind']!='test': continue
  data=record['data']
  measurements=data.get('measurements',data.get('指标',[]))
  if not isinstance(measurements,list): continue
  stage=data.get('phase') or data.get('试验阶段') or '阶段未记录，需对照报告'
  for measurement in measurements:
   if not isinstance(measurement,dict): continue
   item=measurement.get('indicator') or measurement.get('name')
   if not isinstance(item,str) or not item.strip(): continue
   for key,label in [('BEST','BEST 原值'),('%Pred','预计值百分比'),('pct_pred','预计值百分比')]:
    if key not in measurement: continue
    rows.append({'item':item,'column':label,'value':display_value(measurement[key]),
     'stage':stage,'occurred_at':record.get('history_time') or record.get('occurred_at_candidate'),
     'record_id':record['record_id'],'uncertainty_retained':record.get('uncertainty_retained',False)})
 return rows

def table_structure_warning(data):
 columns=data.get('table_columns',[])
 rows=data.get('rows',[])
 if not isinstance(columns,list) or not isinstance(rows,list) or not rows:return ''
 declared={column for column in columns if isinstance(column,str)}
 present={key for row in rows if isinstance(row,dict) for key in row}
 missing=declared-present
 return f'原识别表头有{len(missing)}项未进入逐行字段；此表尚非完整字段恢复版，请以原件为准。' if missing else ''

class ClinicStore:
 def __init__(self, review):
  self.review = review
  self.db_path = review.runtime / 'clinic.sqlite3'
  with self.connect() as db:
   db.executescript('''CREATE TABLE IF NOT EXISTS clinic_revision (
     id TEXT NOT NULL, version INTEGER NOT NULL, tenant_id TEXT NOT NULL, department_id TEXT NOT NULL,
     case_id TEXT NOT NULL, category TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
     actor_id TEXT NOT NULL, actor_name TEXT NOT NULL, practitioner_id TEXT, created_at TEXT NOT NULL,
     action TEXT NOT NULL, reason TEXT NOT NULL, source_version INTEGER NOT NULL,
     PRIMARY KEY(id,version));
     CREATE TABLE IF NOT EXISTS clinic_audit(id INTEGER PRIMARY KEY AUTOINCREMENT,
     actor_id TEXT NOT NULL, tenant_id TEXT NOT NULL, case_id TEXT, action TEXT NOT NULL, created_at TEXT NOT NULL);
     CREATE INDEX IF NOT EXISTS clinic_patient_idx ON clinic_revision(tenant_id,department_id,case_id);''')

 def connect(self):
  db=sqlite3.connect(self.db_path,timeout=10);db.row_factory=sqlite3.Row;return db

 def audit(self,actor,action,case_id=None):
  with self.connect() as db: db.execute('INSERT INTO clinic_audit(actor_id,tenant_id,case_id,action,created_at) VALUES(?,?,?,?,?)',
   (actor['user_id'],actor['tenant_id'],case_id,action,datetime.now(timezone.utc).isoformat()))

 def active_source(self,case_id): return self.review.published_case(case_id)

 def archive(self,actor,case_id):
  source=self.active_source(case_id)
  self.audit(actor,'view_archive',case_id)
  records=chronological_snapshot(source)['clinical_records']
  for record in records:
   record['display_rows']=[{'label':k,'value':display_value(v)} for k,v in record['data'].items() if k not in {'rows','table_columns','table_headers','表头显示名'}]
   record['structure_warning']=table_structure_warning(record['data'])
   record['uncertainty_retained']=bool(record['structure_warning'] or re.search('待(?:人工)?核对|无法判断|疑似|未确定|未提取|未识别',json.dumps(record['data'],ensure_ascii=False)))
  return {'case_id':case_id,'patient':source['patient'],'publication':source['publication'],
   'records':records,'documents':source.get('source_documents',[]),'resources':self.resources(actor,case_id),
   'comparison_rows':comparison_rows(records),
   'source_sha256':source.get('source_package_sha256'), 'mode':'reviewed_history_and_separate_simulation'}

 def resources(self,actor,case_id=None):
  with self.connect() as db:
   rows=db.execute('''SELECT c.* FROM clinic_revision c JOIN (SELECT id,MAX(version) version FROM clinic_revision GROUP BY id) latest
    ON c.id=latest.id AND c.version=latest.version WHERE c.tenant_id=? AND c.department_id=?''',(actor['tenant_id'],actor['department_id'])).fetchall()
  active={x['case_id'] for x in self.review.published_list()}
  return [self.serialize(x) for x in rows if x['case_id'] in active and (case_id is None or x['case_id']==case_id)]

 @staticmethod
 def serialize(row):
  result=dict(row);result['payload']=json.loads(result['payload']);result['simulation']=True;return result

 def history(self,actor,record_id):
  with self.connect() as db:
   rows=db.execute('SELECT * FROM clinic_revision WHERE id=? AND tenant_id=? AND department_id=? ORDER BY version DESC',
    (record_id,actor['tenant_id'],actor['department_id'])).fetchall()
  if not rows: raise FileNotFoundError('记录不存在或无访问权限')
  self.active_source(rows[0]['case_id']);self.audit(actor,'view_history',rows[0]['case_id'])
  return [self.serialize(x) for x in rows]

 def save(self,actor,body):
  case_id=str(body.get('case_id') or '')
  source=self.active_source(case_id)
  category=str(body.get('category') or '')
  if category not in FORMS: raise ValueError('未知记录类型')
  action=str(body.get('action') or 'save')
  transition=TRANSITIONS[category].get(action)
  if not transition: raise ValueError('不支持此操作')
  role,states,next_status=transition
  if not allowed(actor,role) or not actor.get('practitioner_id'): raise PermissionError('当前岗位不能执行此操作')
  payload=body.get('payload')
  if not isinstance(payload,dict): raise ValueError('记录内容格式不正确')
  fields={x['key']:x for x in FORMS[category]['fields']}
  if set(payload)-set(fields): raise ValueError('存在未定义字段，拒绝静默丢弃')
  if any(not isinstance(v,str) or len(v)>20000 for v in payload.values()): raise ValueError('字段必须为文本且不超过20000字')
  for key,value in payload.items():
   spec=fields[key]
   if value and spec.get('options') and value not in spec['options']: raise ValueError('选项无效：'+spec['label'])
   if value and spec['type']=='datetime': timestamp(value)
   if value and spec['type']=='date': datetime.strptime(value,'%Y-%m-%d')
  reason=str(body.get('reason') or '').strip()
  if action in {'amend','pause','resume','cancel'} and not reason: raise ValueError('此操作必须填写理由')
  if len(reason)>2000: raise ValueError('理由过长')
  record_id=str(body.get('id') or uuid.uuid4())
  if not re.fullmatch('[a-zA-Z0-9-]{1,80}',record_id): raise ValueError('记录编号不合法')
  expected=int(body.get('expected_version',0))
  with self.connect() as db:
   db.execute('BEGIN IMMEDIATE')
   current=db.execute('SELECT * FROM clinic_revision WHERE id=? ORDER BY version DESC LIMIT 1',(record_id,)).fetchone()
   if current and (current['case_id']!=case_id or current['tenant_id']!=actor['tenant_id'] or current['department_id']!=actor['department_id'] or current['category']!=category):
    raise PermissionError('不能跨患者、科室或记录类型覆盖')
   if expected!=(current['version'] if current else 0): raise RuntimeError('记录已被其他人更新，请刷新后重试')
   status=current['status'] if current else 'new'
   if status not in states: raise ValueError('当前状态不能执行此操作；签署内容请使用更正')
   if current and current['status']=='draft' and current['actor_id']!=actor['user_id'] and action=='save': raise PermissionError('不能覆盖其他人的草稿')
   if current and action in {'pause','resume','complete','cancel'} and category=='ait_plan': payload=json.loads(current['payload'])
   if current and category=='injection' and action in {'inject','finish'}:
    old=json.loads(current['payload'])
    frozen=['plan_id','recent_symptoms','last_reaction','premedication','delay','pre_pef','pef_unit','doctor_decision','product','batch','expiry','bottle','dose','unit','adjustment','site']
    if any(payload.get(k,'')!=old.get(k,'') for k in frozen): raise ValueError('护士不能改变医生已批准的治疗内容；请医生重新评估')
    if action=='finish' and any(payload.get(k)!=old.get(k) for k in ['started_at','identity_checked','product_checked']): raise ValueError('观察结束不能改变实际执行时间或执行核查')
   self.validate_clinical(db,actor,case_id,category,action,payload,record_id)
   # Recheck active publication while holding the simulation write transaction.
   if self.active_source(case_id)['publication']['version']!=source['publication']['version']: raise RuntimeError('发布版本已变化，请刷新')
   stamp=datetime.now(timezone.utc).isoformat()
   db.execute('INSERT INTO clinic_revision VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
    (record_id,expected+1,actor['tenant_id'],actor['department_id'],case_id,category,next_status,json.dumps(payload,ensure_ascii=False),
     actor['user_id'],actor['display_name'],actor.get('practitioner_id'),stamp,action,reason,source['publication']['version']))
   db.execute('INSERT INTO clinic_audit(actor_id,tenant_id,case_id,action,created_at) VALUES(?,?,?,?,?)',
    (actor['user_id'],actor['tenant_id'],case_id,category+':'+action,stamp))
   return self.serialize(db.execute('SELECT * FROM clinic_revision WHERE id=? AND version=?',(record_id,expected+1)).fetchone())

 def relation(self,db,actor,case_id,record_id,category):
  row=db.execute('SELECT * FROM clinic_revision WHERE id=? ORDER BY version DESC LIMIT 1',(record_id,)).fetchone()
  if not row or row['case_id']!=case_id or row['tenant_id']!=actor['tenant_id'] or row['department_id']!=actor['department_id'] or row['category']!=category:
   raise ValueError('关联记录不存在或不属于同一患者 / 科室')
  return row

 def validate_clinical(self,db,actor,case_id,category,action,p,record_id):
  def require_fields(keys):
   missing=[x for x in keys if not str(p.get(x,'')).strip()]
   if missing: raise ValueError('请填写：'+'、'.join(next(f['label'] for f in FORMS[category]['fields'] if f['key']==x) for x in missing))
  required=[]
  if category=='encounter': required=['visit_type','occurred_at','chief_complaint']
  if category in {'note','order','diagnosis'}:
   encounter=self.relation(db,actor,case_id,p.get('encounter_id'), 'encounter')
   if encounter['status']=='completed' and action not in {'amend','cancel'}: raise ValueError('就诊已完成，不能继续新增或修改医嘱 / 草稿')
  if category=='note' and action in {'sign','amend'}: required=['chief_complaint','diagnosis','evidence','plan']
  if category=='diagnosis' and action in {'sign','amend'}:
   required=['diagnosis_name','verification','classification','evidence']
   if p.get('code'):required+=['code_system']
  if category=='allergy' and action in {'sign','amend'}: required=['allergen','category','verification','reaction','evidence']
  if category=='order' and action=='sign':
   required=['item','order_type','indication']
   if p.get('order_type')=='药物': required+=['dose','unit','route','frequency']
  if category=='ait_plan' and action in {'approve','resume'}:
   required=['allergen','indication','product','route','protocol','safety_plan','consent_reference','start_date']
   if p.get('consent')!='已确认': raise ValueError('需先确认知情同意')
   if p.get('route')=='SCIT':
    try:
     minimum=int(p.get('observation_minutes',''))
     if minimum<30:raise ValueError()
    except (ValueError,TypeError):raise ValueError('SCIT 需由医生明确最短观察分钟数，且不得低于30分钟')
  if category=='injection':
   plan=self.relation(db,actor,case_id,p.get('plan_id'),'ait_plan')
   plan_data=json.loads(plan['payload'])
   if plan_data.get('route')!='SCIT': raise ValueError('注射流程只适用于 SCIT；SLIT 不作为注射执行')
   if action in {'save','approve','inject'} and plan['status']!='active': raise ValueError('疗程尚未批准、已暂停或已结束')
   if action in {'approve','inject','finish','amend'}:
    required=['recent_symptoms','last_reaction','doctor_decision','product','batch','expiry','bottle','dose','unit','site']
    if p.get('product')!=plan_data.get('product'): raise ValueError('本次产品与疗程不一致')
    try:
     amount=float(p.get('dose',''))
     if not math.isfinite(amount) or amount<=0: raise ValueError()
    except ValueError: raise ValueError('本次容量须为明确正数；不支持推算剂量')
   if action=='inject':
    required+=['started_at']
    require_fields(required)
    if p.get('identity_checked')!='已核查' or p.get('product_checked')!='已核查': raise ValueError('需完成患者身份及产品 / 剂量复核')
    if timestamp(p['started_at']).date()>datetime.strptime(p['expiry'],'%Y-%m-%d').date(): raise ValueError('产品已过有效期')
    if timestamp(p['started_at'])>datetime.now(timezone.utc): raise ValueError('实际执行时间不能在未来')
   if action in {'finish','amend'}:
    required+=['started_at','observed_until','reaction','outcome']
    require_fields(required)
    elapsed=(timestamp(p.get('observed_until'))-timestamp(p.get('started_at'))).total_seconds()
    minimum=max(30,int(plan_data.get('observation_minutes') or 30))
    if elapsed<minimum*60: raise ValueError(f'SCIT 观察尚不足医生要求的{minimum}分钟，不能标记流程完成')
    if timestamp(p['observed_until'])>datetime.now(timezone.utc): raise ValueError('观察结束不能使用未来时间')
  if category=='test' and action in {'record','sign','amend'}: required=['method','item','occurred_at','result']
  if category=='followup':
   required=['due_date','purpose']+(['result'] if action in {'complete','amend'} else [])
  if category=='reaction' and action in {'sign','amend'}: required=['trigger','occurred_at','manifestations','severity','treatment','outcome']
  if category=='assessment' and action in {'sign','amend'}: required=['instrument','version','occurred_at','items','interpretation']
  if category=='procedure' and action in {'sign','amend'}:
   required=['type','indication','protocol','safety','details','consent_reference']
   if p.get('consent')!='已确认': raise ValueError('需确认知情同意；此处仅登记，不下发激发 / 生物制剂执行')
  if category=='education' and action in {'sign','amend'}: required=['topic','approved_version','content','recipient','delivery']
  require_fields(required)
  if category=='encounter' and action=='complete':
   notes=db.execute("SELECT c.* FROM clinic_revision c WHERE c.case_id=? AND c.tenant_id=? AND c.department_id=? AND c.category='note' AND c.version=(SELECT MAX(x.version) FROM clinic_revision x WHERE x.id=c.id)",(case_id,actor['tenant_id'],actor['department_id'])).fetchall()
   if not any(n['status']=='signed' and json.loads(n['payload']).get('encounter_id')==record_id for n in notes): raise ValueError('需先签署本次专科病历')
