"""Local-only, backed-up simulation workflow configuration. Dry-run by default."""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from .identity import DOCKER
from .deploy_allergy_catalog import sql, published_hashes, CLINICAL

ROOT = Path(__file__).resolve().parents[2]

def protected():
    parts = [f"SELECT '{table}' name, count(*) count, md5(COALESCE(string_agg(md5(to_jsonb(t)::text),'' ORDER BY md5(to_jsonb(t)::text)),'')) digest FROM {table} t"
             for table in CLINICAL if table not in ('adm_pr_assign','whale_roles','whale_users')]
    return sql("SELECT json_object_agg(name,json_build_object('count',count,'digest',digest)) FROM ("+' UNION ALL '.join(parts)+") s;")

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    if not args.apply:
        print('模拟TECH科室1个、检查室2个；现有账号医技/收费窄范围岗位；14个模拟目录执行路由；结果修订表。无临床订单改写。');return
    backup=Path(tempfile.mkdtemp(prefix='before-allergy-workflow-20261010-',dir=ROOT/'archive'))
    with (backup/'whale.dump').open('wb') as stream:
        subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],stdout=stream,check=True,timeout=60)
    before={'clinical':protected(),'published':published_hashes()}
    (backup/'before.json').write_text(json.dumps(before,ensure_ascii=False,indent=2))
    for source in ('clinic_app','review_app/server.py'):
        target=backup/'source'/source;target.parent.mkdir(parents=True,exist_ok=True)
        path=ROOT/'allergy-case-workspace'/source
        if path.is_dir(): shutil.copytree(path,target,ignore=shutil.ignore_patterns('__pycache__'))
        else: shutil.copy2(path,target)
    sql(Path(__file__).with_suffix('.sql').read_text())
    result={'backup':str(backup),'clinical_unchanged':before['clinical']==protected(),'published_unchanged':before['published']==published_hashes()}
    (backup/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(json.dumps(result,ensure_ascii=False))
    if not result['clinical_unchanged'] or not result['published_unchanged']: raise RuntimeError('发现并发变化，请核查备份；配置脚本未修改临床订单')
if __name__=='__main__': main()
