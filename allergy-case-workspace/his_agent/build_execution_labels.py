"""Offline Chinese labels from existing AppService Javadocs, for log display."""
import argparse
import json
import re
from pathlib import Path
from .build_hospital_catalog import java_mask

VERBS={'preSettle':'预结算','preview':'预览','get':'查询','find':'查找','list':'查询','query':'查询',
 'page':'分页查询','load':'加载','create':'创建','save':'保存','update':'修改','edit':'修改',
 'delete':'删除','remove':'移除','submit':'提交','approve':'审核','agree':'审核同意','reject':'驳回',
 'withdraw':'撤回','publish':'发布','provision':'生成号源','execute':'执行','sign':'签发','cancel':'取消',
 'register':'登记','confirm':'确认','batch':'批量处理','export':'导出','init':'初始化','set':'设置'}

def build(catalog,root):
    sources={};result={}
    for key,op in catalog['operations'].items():
        if op['excluded']:continue
        source=op.get('source');text=''
        if source:
            if source not in sources:sources[source]=(root/source).read_text()
            text=sources[source]
        method=key.split('.')[-1];masked=java_mask(text)
        match=re.search(r'\bpublic\s+[^;{}]*?\b'+re.escape(method)+r'\s*\(',masked)
        title=''
        if match:
            end=text.rfind('*/',0,match.start());start=text.rfind('/**',0,end)
            if start>=0 and end>=0 and not re.search(r'[;{}]',masked[end+2:match.start()]):
                lines=[re.sub(r'<[^>]+>','',line.strip().lstrip('*').strip()) for line in text[start+3:end].splitlines()]
                title=next((line for line in lines if re.search(r'[\u4e00-\u9fff]',line) and not line.startswith('@')),'')[:100]
        verb=next((v for k,v in VERBS.items() if method.startswith(k)),'业务操作')
        result[key]=op['label']+' · '+(title or verb)
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);a=p.parse_args()
    base=Path(__file__).parent;data=build(json.loads((base/'hospital_routes.json').read_text()),a.repo)
    (base/'execution_labels.json').write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'display_labels':len(data)}))
