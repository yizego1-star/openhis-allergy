"""Install two blank native outpatient templates, without touching patient data.

Run only for the user's requested template installation, after a PG backup.
The existing standard outpatient template supplies the native editor layout.
"""
import copy
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from clinic_app.native import sql_json,literal

CODE='ALLERGY_REVISIT_20261009'

def build_template(standard):
 doc=copy.deepcopy(standard)
 def reset(node):
  if node.get('type')=='emrDataElement': node['attrs']['value']=''
  if node.get('attrs',{}).get('name')=='formTitle':
   node['content']=[{'type':'text','text':'过敏科门诊复诊病历','marks':[{'type':'bold'}]}]
  for child in node.get('content',[]):reset(child)
 reset(doc)
 extra=[
  ('记录用途','实际诊疗 / 模拟演练；模拟记录请明确标注'),
  ('病史提供者与可靠程度','填写本人 / 监护人及可靠程度'),
  ('当前治疗、依从性与不良反应','核对药名、实际用法、漏用、脱敏间隔与上次反应；未知请注明'),
  ('诊断依据与鉴别','区分已确认、疑似与待排除；历史结果注明日期'),
  ('复诊安排与宣教','记录复诊日期、观察指标、用药核对及紧急就医指征')]
 paragraphs=[]
 for n,(label,placeholder) in enumerate(extra):
  paragraphs.append({'type':'paragraph','attrs':{'name':'allergyRevisit'+str(n)},'content':[
   {'type':'text','text':label+'：','marks':[{'type':'bold'}]},
   {'type':'emrDataElement','attrs':{'slotId':'allergy-revisit-'+str(n),'elementId':'','labelSnapshot':label,'value':'',
    'placeholder':placeholder,'widgetOverride':'multiline','optionsJson':'[]','editable':True}}]})
 index=next(i for i,node in enumerate(doc['content']) if node.get('attrs',{}).get('name')=='signBlock')
 doc['content'][index:index]=paragraphs
 return doc

def install():
 row=sql_json("SELECT json_build_object('content',content) FROM emr_template WHERE tenant_id=1 AND code IS NOT NULL AND document_type_code='OUTPATIENT_RECORD' AND encounter_class_code='AMB' AND scope_level='HOSPITAL' AND is_enabled AND NOT is_deleted ORDER BY id LIMIT 1")
 if not row:raise RuntimeError('未找到现有原生门诊标准模板')
 content=literal(json.dumps(build_template(json.loads(row['content'])),ensure_ascii=False))
 rows=[]
 for n,org in enumerate(['331009000000010000','322663218269917184']):
  rows.append("(%s,1,%s,%s,'OUTPATIENT_RECORD',%s,'DEPARTMENT','AMB',%s,true,localtimestamp,1,false)" %
   (331009000000010700+n,literal('过敏科门诊复诊（完整模板）'),literal(CODE+'_'+str(n)),org,content))
 return sql_json("WITH added AS (INSERT INTO emr_template(id,tenant_id,name,code,document_type_code,organization_id,scope_level,encounter_class_code,content,is_enabled,created_at,created_by,is_deleted) VALUES %s ON CONFLICT DO NOTHING RETURNING id) SELECT json_build_object('installed',count(*)) FROM added" % ','.join(rows))

if __name__=='__main__':print(json.dumps(install(),ensure_ascii=False))
