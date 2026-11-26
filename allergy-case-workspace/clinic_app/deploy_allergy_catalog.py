#!/usr/bin/env python3
"""Additive LOCAL TEST seeding only. Dry-run by default; never a clinical order.

Native catalog read/price/FIFO contracts were inspected. Fake stock is an
explicit simulation fixture, not an audited procurement/stock-opening document.
Never run this against a production hospital or use its zero prices for billing.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from clinic_app.identity import DOCKER
from clinic_app.native import literal, HOSPITAL_ID

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'openhis-itai-pro/openhis-pro-ui/apps/web-ele/src/views/allergy/catalog/manifest.json'
BASE = 331010000000020000
PHARMACY = 322954949549363200
DEPT = 331009000000010000
SUPPLIER = BASE + 901
MANUFACTURER = BASE + 902
CLINICAL = ('adm_patient', 'adm_encounter', 'adm_encounter_diagnosis',
            'emr_document', 'emr_template', 'med_medication_request',
            'med_medication_dispense', 'wkf_service_request', 'wkf_supply_request',
            'allergy_history_binding', 'adm_pr_assign', 'whale_users', 'whale_roles')


def sql(statement):
    output = subprocess.run([DOCKER, 'exec', '-i', 'openhis-postgres', 'psql',
        '-X', '-q', '-U', 'postgres', '-d', 'whale', '-v', 'ON_ERROR_STOP=1', '-At'],
        input=statement, text=True, capture_output=True, check=True, timeout=60).stdout.strip()
    return json.loads(output) if output else None


def load_manifest():
    data = json.loads(MANIFEST.read_text())
    if data['version'] != '20261010.1':
        raise ValueError('目录版本变化：须重新审核部署代码和变更范围')
    keys = [x['key'] for group in ('medications', 'services', 'references') for x in data[group]]
    if len(keys) != len(set(keys)):
        raise ValueError('重复目录key')
    for group in ('medications', 'services', 'references'):
        for item in data[group]:
            for source in item['sources']:
                if source not in data['sources'] or not data['sources'][source]['url'].startswith('https://'):
                    raise ValueError('来源链接缺失')
    for item in data['medications']:
        if item['strength'] <= 0 or item['count'] <= 0 or item['dose_unit'] not in ('mg', 'ug'):
            raise ValueError('无效剂量或包装换算')
    return data


def rows(data):
    result = []
    def add(table, identifier, **fields):
        result.append((table, dict(id=identifier, tenant_id=1, is_deleted=False, **fields)))
    for n, (system, code, display) in enumerate((
        (279125561775755265, 'ALLERGY-SPRAY', '喷'),
        (223, 'ALLERGY-NASAL-SPRAY', '鼻喷雾剂'),
        (225, 'ALLERGY-INTRANASAL', '鼻腔喷雾（仅鼻用）'))):
        add('ter_concept', BASE + 910 + n, code_system_id=system, code=code,
            display=display, definition='本地模拟目录单位/用法，不是医保编码',
            sort_order=900 + n, is_active=True, is_default='N')
    for identifier, kind, name in ((SUPPLIER, '2', '模拟过敏科供货源（非真实企业）'),
                                   (MANUFACTURER, '1', '模拟规格占位（非真实生产厂家）')):
        add('cus_supplier', identifier, bus_no='SIM-ALLERGY-' + kind, name=name,
            type_enum=kind, credit_code='SIM-NOT-A-REAL-ENTERPRISE-' + kind,
            py_str='mn', wb_str='mn', org_id=int(HOSPITAL_ID), status_enum='ACTIVE',
            note='仅本地演练；批准文号、厂家、价格及真实采购批次均未核准')
    for n, item in enumerate(data['medications'], 1):
        identifier = BASE + n
        warning = '【仅模拟】' + item['warnings'] + '；无默认剂量、频次或疗程；药师核准实际产品前不得用于真实诊疗。'
        add('med_medication_definition', identifier,
            bus_no=f'SIM-ALLERGY-M{n:02}', name=item['name'] + '（模拟）',
            name_en=item['aliases'], py_str=item['py'], wb_str='', category_code='2',
            med_version=data['version'], merchandise_name='模拟教学规格',
            purchase_unit_code=item['package'], split_unit_code=item['split'],
            package_unit_code=item['package'], stock_unit_code=item['package'],
            purchase_unit_ratio=item['count'], package_unit_ratio=item['count'],
            stock_unit_ratio=item['count'], dose_unit_code=item['dose_unit'],
            dose_unit_ratio=item['strength'], total_volume=item['spec'],
            dose_form_code=item['form'], method_code=item['method'],
            part_attribute_enum=item['rule'], tho_part_attribute_enum=item['rule'],
            def_encounter_unit_code=item['package'], def_inhospital_unit_code=item['package'],
            manufacturer_id=MANUFACTURER, supply_id=SUPPLIER,
            active_flag=True, children_flag=False, inject_flag=False, skin_test_flag=False,
            yb_match_flag=False, rx_flag=True, antibiotic_flag=False, basic_flag=False,
            restricted_flag=False, self_flag=True, national_monitor_flag=False,
            central_purchase_flag=False, dosage_instruction=warning,
            definition=json.dumps({'simulation': True, 'sources': item['sources'],
                'history': item['history'], 'catalog_version': data['version'],
                'not_china_marketing_authorization': True}, ensure_ascii=False),
            status_enum='ACTIVE', org_id=int(HOSPITAL_ID))
        lot = f'SIM-ALLERGY-20261010-{n:02}'
        for j, kind in enumerate(('PURCHASE', 'SALE', 'LOT_NUMBER_COST', 'LOT_NUMBER_PRICE')):
            add('adm_charge_item_definition', BASE + 1000 + n * 10 + j,
                instance_table='med_medication_definition', instance_id=identifier,
                charge_name=item['name'] + '【模拟零价】', status_enum='ACTIVE',
                org_id=int(HOSPITAL_ID), type_code='1001', price_type_code=kind,
                lot_no=lot if kind.startswith('LOT_') else None, price_value=0, priority=0)
        # Explicit synthetic split-unit quantity, never a real purchase/receipt.
        add('wkf_inventory_item', BASE + 2000 + n, category_code='2',
            item_table='med_medication_definition', item_id=identifier,
            name=item['name'] + '（模拟）', py_str=item['py'], wb_str='',
            inventory_status_enum='ACTIVE', supplier_id=SUPPLIER,
            description_text='【虚构模拟库存】100包装，零价格；不代表实际入库、采购或药品效期',
            unit_code=item['split'], quantity=100 * item['count'], lot_number=lot,
            production_date='2026-10-10T00:00:00+00:00',
            expiration_date='2027-10-10T00:00:00+00:00',
            location_id=PHARMACY, characteristic_json=json.dumps({'simulation':True,
                'fixture':'allergy-catalog-20261010', 'not_real_stock':True}))
    for n, item in enumerate(data['services'], 1):
        identifier = BASE + 100 + n
        add('wkf_activity_definition', identifier,
            bus_no=f'SIM-ALLERGY-S{n:02}', name=item['name'] + '（模拟）',
            py_str=item['py'], wb_str='', package_unit_code='6',
            def_encounter_unit_code='6', def_inhospital_unit_code='6',
            category_code=item['category'], type_enum=item['type'], status_enum='ACTIVE',
            activity_version=data['version'], org_id=DEPT,
            location_id=331009000000010010, pricing_flag=True,
            yb_flag=False, yb_match_flag=False, children_flag=False,
            permitted_gender_enum='BOTH', sort_order=800 + n,
            description_text='【仅模拟申请，非已接入设备/LIS】' + item['warnings'])
        add('adm_charge_item_definition', BASE + 3000 + n,
            instance_table='wkf_activity_definition', instance_id=identifier,
            charge_name=item['name'] + '【模拟零价】', org_id=int(HOSPITAL_ID),
            status_enum='ACTIVE', type_code='1012', price_type_code='SALE',
            price_value=0, priority=0)
    return result


def value_sql(value):
    if value is None: return 'NULL'
    if isinstance(value, bool): return 'true' if value else 'false'
    if isinstance(value, (int, float)): return str(value)
    return literal(value)


def statement(data):
    commands = ["BEGIN ISOLATION LEVEL REPEATABLE READ; SELECT pg_advisory_xact_lock(33101020261010);",
        "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM adm_organization WHERE id=" + HOSPITAL_ID +
        " AND tenant_id=1 AND name='测试医院' AND NOT is_deleted) OR NOT EXISTS "
        "(SELECT 1 FROM adm_location WHERE id=" + str(PHARMACY) + " AND tenant_id=1 "
        "AND name='门诊西药房' AND organization_id=" + HOSPITAL_ID +
        " AND NOT is_deleted) OR NOT EXISTS (SELECT 1 FROM adm_location WHERE "
        "id=331009000000010010 AND organization_id=" + str(DEPT) +
        " AND NOT is_deleted) THEN RAISE EXCEPTION '非配置的本地测试医院或药房/检查室缺失'; END IF; END $$;",
        "CREATE TABLE IF NOT EXISTS allergy_catalog_seed (version text PRIMARY KEY, manifest_sha256 text NOT NULL, "
        "simulation boolean NOT NULL CHECK(simulation), details jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now());"]
    digest = hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    commands.append("DO $$ BEGIN IF EXISTS(SELECT 1 FROM allergy_catalog_seed WHERE version=" +
        literal(data['version']) + " AND manifest_sha256<>" + literal(digest) +
        ") THEN RAISE EXCEPTION '同版本清单已变化，拒绝覆盖'; END IF; END $$;")
    for table, fields in rows(data):
        if not re.fullmatch(r'[a-z_]+', table): raise ValueError('invalid table')
        # Never reset consumed stock. Validate all other managed fields on reruns.
        check = {k:v for k,v in fields.items() if v is not None and k not in ('quantity','production_date','expiration_date')}
        expected = literal(json.dumps(check, ensure_ascii=False))
        matches=f"to_jsonb(t) @> {expected}::jsonb"
        variants=[check]
        if table=='wkf_activity_definition':
            # Accept the exact subsequent workflow migration without resetting
            # it, bypassing unrelated edits, or requiring a mutated manifest.
            migrated=dict(check,org_id=331011000000030010,
                location_id=331011000000030021 if fields['category_code']=='22' else 331011000000030020)
            alternative=literal(json.dumps(migrated,ensure_ascii=False))
            matches+=f" OR to_jsonb(t) @> {alternative}::jsonb"
            variants.append(migrated)
        # Display-only migration keeps the immutable manifest and SIM provenance.
        for variant in variants:
            simplified=dict(variant)
            if table in ('med_medication_definition','wkf_activity_definition','wkf_inventory_item'):
                simplified['name']=str(simplified['name']).removesuffix('（模拟）')
                if table=='med_medication_definition':
                    simplified['merchandise_name']=None
                    simplified['total_volume']=str(simplified['total_volume']).replace('模拟盒','盒')
            elif table=='adm_charge_item_definition':simplified['charge_name']=str(simplified['charge_name']).removesuffix('【模拟零价】')
            elif table=='cus_supplier':simplified['name']='厂家资料待核准' if fields['id']==MANUFACTURER else '供货资料待核准'
            if simplified!=variant:matches+=f" OR to_jsonb(t) @> {literal(json.dumps(simplified,ensure_ascii=False))}::jsonb"
        commands.append(f"DO $$ BEGIN IF EXISTS(SELECT 1 FROM {table} t WHERE id={fields['id']} "
            f"AND NOT ({matches})) THEN RAISE EXCEPTION '目录编号冲突或已被修改：{table}/{fields['id']}'; END IF; END $$;")
        if table == 'ter_concept':
            commands.append(f"DO $$ BEGIN IF EXISTS(SELECT 1 FROM ter_concept WHERE code_system_id={fields['code_system_id']} "
                f"AND code={literal(fields['code'])} AND id<>{fields['id']}) THEN RAISE EXCEPTION '术语编码冲突'; END IF; END $$;")
        if 'bus_no' in fields:
            commands.append(f"DO $$ BEGIN IF EXISTS(SELECT 1 FROM {table} WHERE tenant_id=1 "
                f"AND bus_no={literal(fields['bus_no'])} AND id<>{fields['id']}) THEN RAISE EXCEPTION '目录业务编码冲突'; END IF; END $$;")
        columns = ','.join(fields) + ',created_at,created_by'
        values = ','.join(value_sql(v) + ('::timestamptz' if k in ('production_date','expiration_date') else '')
                          for k,v in fields.items()) + ',now(),1'
        commands.append(f'INSERT INTO {table}({columns}) VALUES({values}) ON CONFLICT(id) DO NOTHING;')
    details = dict(medications=len(data['medications']), services=len(data['services']),
        references=len(data['references']), synthetic_stock=True, price=0,
        maintenance_seed_not_clinical_author=True, owned_ids={})
    for table, fields in rows(data): details['owned_ids'].setdefault(table, []).append(str(fields['id']))
    commands.append("INSERT INTO allergy_catalog_seed(version,manifest_sha256,simulation,details) VALUES(" +
        literal(data['version']) + ',' + literal(digest) + ',true,' +
        literal(json.dumps(details, ensure_ascii=False)) + '::jsonb) ON CONFLICT DO NOTHING;')
    commands.append('COMMIT; SELECT ' + literal(json.dumps(details, ensure_ascii=False)) + '::json;')
    return '\n'.join(commands)


def fingerprint(data):
    owned = {}
    for table, fields in rows(data): owned.setdefault(table, []).append(str(fields['id']))
    parts = []
    for table in (*CLINICAL, *owned):
        condition = ' WHERE id NOT IN (' + ','.join(owned[table]) + ')' if table in owned else ''
        parts.append(f"SELECT '{table}' AS name,count(*) AS count,md5(COALESCE(string_agg(md5(to_jsonb(t)::text),'' ORDER BY md5(to_jsonb(t)::text)),'')) AS digest FROM {table} t{condition}")
    return sql("SELECT json_object_agg(name,json_build_object('count',count,'digest',digest)) FROM (" + ' UNION ALL '.join(parts) + ') s;')


def published_hashes():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (ROOT/'allergy-case-workspace/.review-runtime/published').glob('case-*/version-*.json')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    data = load_manifest()
    plan = dict(medications=len(data['medications']), services=len(data['services']),
        references=len(data['references']), simulation=True, price=0, stock='100模拟包装/药品')
    if not args.apply:
        print(json.dumps(dict(mode='dry-run', **plan), ensure_ascii=False)); return
    # Preserve the PostgreSQL database before any database additions.
    backup = Path(tempfile.mkdtemp(prefix='before-allergy-catalog-20261010-', dir=ROOT/'archive'))
    with (backup/'whale.dump').open('wb') as stream:
        subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],
            stdout=stream, check=True, timeout=60)
    before = fingerprint(data)
    source_before = published_hashes()
    (backup/'before.json').write_text(json.dumps({'protected':before,'published':source_before}, ensure_ascii=False, indent=2))
    result = sql(statement(data))
    after = fingerprint(data)
    source_after = published_hashes()
    report = dict(**plan, backup=str(backup), protected_unchanged=before==after,
        published_unchanged=source_before==source_after, result=result)
    (backup/'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False))
    if not report['protected_unchanged'] or not report['published_unchanged']:
        raise RuntimeError('检测到并发数据变化，须核查备份；脚本没有删除或更改临床记录')


if __name__ == '__main__': main()
