"""Backed-up LOCAL TEST migration: patient trash and catalog display names only."""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from .identity import DOCKER
from .native import literal, HOSPITAL_ID
from .deploy_allergy_catalog import sql, load_manifest, BASE
from .deploy_workflow import protected

ROOT=Path(__file__).resolve().parents[2]

def statement():
    data=load_manifest()
    commands=[f"""BEGIN;
    SELECT pg_advisory_xact_lock(hashtext('patient-tools-20261012'));
    DO $$ BEGIN IF NOT EXISTS(SELECT 1 FROM adm_organization WHERE id={HOSPITAL_ID} AND tenant_id=1 AND name='测试医院' AND NOT is_deleted) THEN RAISE EXCEPTION '非配置的测试医院'; END IF; END $$;
    CREATE TABLE IF NOT EXISTS allergy_patient_trash(tenant_id bigint NOT NULL,patient_id bigint NOT NULL REFERENCES adm_patient(id),archived boolean NOT NULL,snapshot jsonb NOT NULL,reason text NOT NULL,user_id bigint NOT NULL,updated_at timestamptz NOT NULL DEFAULT now(),PRIMARY KEY(tenant_id,patient_id));
    CREATE TABLE IF NOT EXISTS allergy_catalog_display_migration(version text PRIMARY KEY,before_names jsonb NOT NULL,applied_at timestamptz NOT NULL DEFAULT now());
    UPDATE whale_menus SET display_name='过敏专科资料' WHERE id=331009000000010200 AND code='AllergyDepartment';
    INSERT INTO allergy_catalog_display_migration(version,before_names)
    SELECT '20261012.1',jsonb_build_object('medications',(SELECT jsonb_agg(to_jsonb(t)) FROM med_medication_definition t WHERE id BETWEEN {BASE+1} AND {BASE+8}),
     'services',(SELECT jsonb_agg(to_jsonb(t)) FROM wkf_activity_definition t WHERE id BETWEEN {BASE+101} AND {BASE+114}),
     'suppliers',(SELECT jsonb_agg(to_jsonb(t)) FROM cus_supplier t WHERE id IN ({BASE+901},{BASE+902})),
     'charges',(SELECT jsonb_agg(to_jsonb(t)) FROM adm_charge_item_definition t WHERE id BETWEEN {BASE+1010} AND {BASE+1083} OR id BETWEEN {BASE+3001} AND {BASE+3014}),
     'stock',(SELECT jsonb_agg(to_jsonb(t)) FROM wkf_inventory_item t WHERE id BETWEEN {BASE+2001} AND {BASE+2008})) ON CONFLICT DO NOTHING;
    """]
    for n,item in enumerate(data['medications'],1):
        name=literal(item['name']);old=literal(item['name']+'（模拟）')
        commands.append(f"UPDATE med_medication_definition SET name={name},merchandise_name=NULL,total_volume={literal(item['spec'].replace('模拟盒','盒'))} WHERE id={BASE+n} AND tenant_id=1 AND bus_no='SIM-ALLERGY-M{n:02}' AND name IN ({old},{name});")
        commands.append(f"UPDATE wkf_inventory_item SET name={name} WHERE id={BASE+2000+n} AND tenant_id=1 AND item_id={BASE+n} AND lot_number='SIM-ALLERGY-20261010-{n:02}' AND name IN ({old},{name});")
        commands.append(f"UPDATE adm_charge_item_definition SET charge_name={name} WHERE id BETWEEN {BASE+1000+n*10} AND {BASE+1000+n*10+3} AND tenant_id=1 AND instance_id={BASE+n} AND instance_table='med_medication_definition' AND charge_name IN ({literal(item['name']+'【模拟零价】')},{name});")
    for n,item in enumerate(data['services'],1):
        name=literal(item['name'])
        commands.append(f"UPDATE wkf_activity_definition SET name={name} WHERE id={BASE+100+n} AND tenant_id=1 AND bus_no='SIM-ALLERGY-S{n:02}' AND name IN ({literal(item['name']+'（模拟）')},{name});")
        commands.append(f"UPDATE adm_charge_item_definition SET charge_name={name} WHERE id={BASE+3000+n} AND tenant_id=1 AND instance_id={BASE+100+n} AND instance_table='wkf_activity_definition' AND charge_name IN ({literal(item['name']+'【模拟零价】')},{name});")
    commands.extend([f"UPDATE cus_supplier SET name='供货资料待核准' WHERE id={BASE+901} AND bus_no='SIM-ALLERGY-2' AND tenant_id=1 AND name IN ('模拟过敏科供货源（非真实企业）','供货资料待核准');",
        f"UPDATE cus_supplier SET name='厂家资料待核准' WHERE id={BASE+902} AND bus_no='SIM-ALLERGY-1' AND tenant_id=1 AND name IN ('模拟规格占位（非真实生产厂家）','厂家资料待核准');",
        "COMMIT; SELECT json_build_object('trash_ready',true,'medications',8,'services',14); "])
    return '\n'.join(commands)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');args=p.parse_args()
    if not args.apply:print('增加可恢复患者回收站；仅简化8项药品、14项检查及相关展示名称；不修改库存、价格、处方、执行或历史数据。');return
    backup=Path(tempfile.mkdtemp(prefix='before-patient-tools-migration-20261012-',dir=ROOT/'archive'))
    with (backup/'whale.dump').open('wb') as stream:subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],stdout=stream,check=True,timeout=60)
    before=protected();(backup/'before.json').write_text(json.dumps(before,ensure_ascii=False,indent=2))
    result=sql(statement());result.update(backup=str(backup),clinical_unchanged=before==protected())
    (backup/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2));print(json.dumps(result,ensure_ascii=False))
    if not result['clinical_unchanged']:raise RuntimeError('受保护数据发生并发变化，请核查备份，不自动回滚')

if __name__=='__main__':main()
