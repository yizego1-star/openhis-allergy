"""Offline catalog compiler; never invoked by MCP or against business writes."""
import argparse
import hashlib
import json
import re
from pathlib import Path

from .hospital_catalog import excluded,policy

# Exactly ReadOnlyTransactionAspect. Other names are not native read-only
# transactions and require an explicit, source-pinned read review.
READ_PREFIX=('get','find','list','query','search','count','exists','check')
MUTATION=re.compile(r'\.(?:save|create|update|delete|remove|insert|submit|confirm|execute|register|allocate|bootstrap|ensure|refresh|flush|persist|revoke|grant|enable|disable|reset|lock|unlock|issue|approve|reject|sync|generate|prepare|setValue|initDefinitions|getOrCreate|getOrInit|loadOrCreate)[A-Za-z0-9_]*\s*\(')


def java_mask(text):
    """Keep source offsets, excluding braces/calls inside comments and strings."""
    pattern=r'/\*.*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
    return re.sub(pattern,lambda m:''.join('\n' if c=='\n' else ' ' for c in m.group()),text,flags=re.S)


def methods(text):
    masked=java_mask(text);result={}
    pattern=r'\b(public|private|protected)\s+(?:(?:static|final|synchronized)\s+)*[\w<>?,.\[\] ]+\s+(\w+)\s*\('
    for match in re.finditer(pattern,masked):
        pos=match.end();depth=1;end=pos
        while end<len(masked) and depth:
            depth+=(masked[end]=='(')-(masked[end]==')');end+=1
        opening=masked.find('{',end)
        if opening<0 or ';' in masked[end:opening]:continue
        close=opening+1;depth=1
        while close<len(masked) and depth:
            depth+=(masked[close]=='{')-(masked[close]=='}');close+=1
        prefix_start=max(masked.rfind('}',0,match.start()),masked.rfind(';',0,match.start()),masked.rfind('{',0,match.start()))+1
        prefix=text[prefix_start:match.start()];prefix_mask=masked[prefix_start:match.start()]
        required=[]
        for annotation in re.finditer(r'@RequirePermission\b',prefix_mask):
            suffix=prefix[annotation.start():]
            literal=re.match(r'@RequirePermission\s*\(\s*(?:value\s*=\s*)?"([^"]*)"',suffix)
            if literal:required.append(literal.group(1))
            elif re.match(r'@RequirePermission\s*(?:\(\s*\))?\s*(?:@|$)',suffix):required.append('')
            else:required.append('__UNRESOLVED_NATIVE_PERMISSION__')
        params=[];chunk='';angle=paren=0
        for ch in text[pos:end-1]+',':
            if ch==',' and angle==0 and paren==0:
                value=re.sub(r'@\w+(?:\s*\([^)]*\))?','',chunk).replace('final ','').strip();chunk=''
                parts=value.rsplit(None,1)
                if len(parts)==2:params.append({'name':parts[1],'type':parts[0].replace(' ','')})
            else:
                chunk+=ch;angle+=(ch=='<')-(ch=='>');paren+=(ch=='(')-(ch==')')
        result.setdefault(match.group(2),[]).append({'visibility':match.group(1),'parameters':params,
            'body':masked[opening+1:close-1],'required_permissions':required})
    return result


def method_source(text,name):
    entries=methods(text).get(name,[])
    return entries[0]['body'] if entries else ''


def source_requirements(all_methods,name):
    required=set();capabilities=set();seen=set()
    def visit(key):
        if key in seen:return
        seen.add(key)
        for entry in all_methods.get(key,[]):
            required.update(entry['required_permissions']);body=entry['body']
            if 'assertFinanceApprovalRole(' in body:capabilities.add('can_finance_approve')
            if 'assertMrmsAdminRole(' in body:capabilities.add('can_mrms_admin')
            for called in re.findall(r'(?<![.\w])(?:this\.)?(\w+)\s*\(',body):
                if called in all_methods:visit(called)
    visit(name)
    return sorted(required),sorted(capabilities)


def build(document,repo):
    sources={}
    for path in repo.rglob('*AppService.java'):
        group=path.stem[:-10];group=group[:1].lower()+group[1:]
        text=path.read_text();sources[group]=(path,text,methods(text))
    overrides_path=Path(__file__).with_name('hospital_read_overrides.json')
    overrides=json.loads(overrides_path.read_text()) if overrides_path.exists() else {}
    operations={}
    for route,item in sorted(document['paths'].items()):
        if not re.fullmatch(r'/api/app/[A-Za-z][A-Za-z0-9]*/[A-Za-z][A-Za-z0-9]*',route) or 'post' not in item:continue
        group,name=route.split('/')[-2:];source,text,parsed=sources.get(group,(None,'',{}));entries=parsed.get(name,[]);body='\n'.join(x['body'] for x in entries)
        native_read=name.lower().startswith(READ_PREFIX)
        pinned_read=overrides.get(group+'.'+name)==hashlib.sha256(text.encode()).hexdigest()
        prefix_ok=native_read or pinned_read
        kind='read' if prefix_ok and body and not MUTATION.search(body) else 'write'
        # Known eager bootstrap and export/file-generation operations are writes.
        if name.startswith(('refresh','preSettle','export','generate')) or group=='mrmsCaseRecordHomepage' and name in ('loadPage','getByEncounterId'):kind='write'
        op={**policy(group),'group':group,'route':group+'/'+name,'mode':kind,
            'source':str(source.relative_to(repo)) if source else None,'excluded':excluded(group,name)}
        required,capabilities=source_requirements(parsed,name)
        required=[r or 'Identity.'+(source.stem[:-10] if source else group)+'s.'+(name[:1].upper()+name[1:]).removeprefix('Get') for r in required]
        op.update(native_required_permissions=required,native_required_capabilities=capabilities,
                  read_basis='native_readonly_transaction' if native_read else 'source_pinned_read_review' if pinned_read else 'prepare_required',
                  permission_basis='native_explicit_gates_plus_adapter_restrictions',
                  parameter_variants=[e['parameters'] for e in entries if e['visibility']=='public'],
                  parameter_overload_ambiguous=sum(e['visibility']=='public' for e in entries)>1)
        single=op['parameter_variants'][0] if len(op['parameter_variants'])==1 else []
        if len(single)==1 and single[0]['type'].split('<')[0].split('.')[-1] in ('Iterable','Collection','Set'):
            op['binding_warning']='原生集合泛型／绑定路径尚需专门核实，不能把Swagger登记当作调用验收通过'
        elif op['parameter_overload_ambiguous']:
            op['binding_warning']='原仓库存在同路由方法重载；仅依实时Swagger命名对象，不猜测位置参数签名'
        # Clinical documents remain clinician scoped, independent of template
        # maintenance grants. Native service checks still run afterwards.
        if group=='document':op['permissions']=[];op['roles']=['doctor','nurse']
        operations[group+'.'+name]=op
    return {'version':1,'source':{'path_count':len(document['paths']),'openapi_sha256':hashlib.sha256(json.dumps(document,sort_keys=True).encode()).hexdigest()},'operations':operations}


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--openapi',type=Path,required=True);p.add_argument('--repo',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    result=build(json.loads(a.openapi.read_text()),a.repo);a.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({'catalog_operations':len(result['operations']),'enabled':sum(not x['excluded'] for x in result['operations'].values()),'excluded':sum(bool(x['excluded']) for x in result['operations'].values())}))
