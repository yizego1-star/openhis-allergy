#!/usr/bin/env python3
"""Local maintenance only: back up and soft-archive proven SIM outpatient visits.

No patient/master/history/template deletion, financial change, refund or stock
operation. Default is read-only. Never use against another database or hospital.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

if __package__:
    from .identity import DOCKER
    from .native import HOSPITAL_ID, literal
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from clinic_app.identity import DOCKER
    from clinic_app.native import HOSPITAL_ID, literal

ROOT = Path(__file__).resolve().parents[2]
# Explicit allowlist; do NOT discover arbitrary tables and update them.
# Financial accounts, charge/payment/invoice rows, stock movements and executed
# dispensing/supply records are deliberately retained for audit.
TABLES = (
    'adm_encounter', 'adm_encounter_participant', 'adm_encounter_location',
    'adm_encounter_reason', 'adm_encounter_diagnosis',
    'adm_episode_of_care_encounter', 'cln_allergy_intolerance', 'cln_condition',
    'cln_diagnostic_report', 'cln_diagnostic_report_catalog', 'cln_observation',
    'cln_procedure', 'dia_vital_sign', 'emr_document',
    'emr_document_edit_application', 'med_medication_request',
    'wkf_device_request', 'wkf_service_request', 'wkf_appointment_queue',
    'cus_encounter_history', 'pacs_diagnostic_report', 'pacs_work_item',
)


def sql(statement):
    result = subprocess.run(
        [DOCKER, 'exec', '-i', 'openhis-postgres', 'psql', '-X', '-q',
         '-U', 'postgres', '-d', 'whale', '-v', 'ON_ERROR_STOP=1', '-At'],
        input=statement, text=True, capture_output=True, check=True, timeout=40,
    )
    return json.loads(result.stdout.strip()) if result.stdout.strip() else None


def target_predicate(alias='e'):
    return f"""{alias}.tenant_id=1 AND NOT {alias}.is_deleted
      AND {alias}.class_enum='AMB' AND {alias}.bus_no='SIM-'||{alias}.id
      AND {alias}.class_json::jsonb->>'simulation'='true'
      AND {alias}.class_json::jsonb->>'source'='local-simulation-bridge'
      AND EXISTS(SELECT 1 FROM allergy_simulation_registration r
        WHERE r.encounter_id={alias}.id AND r.tenant_id={alias}.tenant_id)
      AND EXISTS(SELECT 1 FROM adm_organization o
        WHERE o.id={alias}.organization_id AND o.tenant_id=1
          AND o.parent_id={HOSPITAL_ID} AND o.class_enum='CLINIC')"""


def inventory(query=sql):
    return query(f"""SELECT COALESCE(json_agg(t ORDER BY t.id),'[]'::json)
      FROM (SELECT e.id::text,e.version,e.patient_id::text,e.organization_id::text,
        e.bus_no,p.name,e.status_enum,o.name AS department
        FROM adm_encounter e JOIN adm_patient p ON p.id=e.patient_id AND p.tenant_id=1
        JOIN adm_organization o ON o.id=e.organization_id AND o.tenant_id=1
        WHERE {target_predicate()}) t;""")


def schema(query=sql):
    values = ','.join(literal(table) for table in TABLES)
    return query(f"""SELECT COALESCE(json_object_agg(table_name,columns),'{{}}'::json)
      FROM (SELECT table_name,json_agg(column_name) AS columns
        FROM information_schema.columns WHERE table_schema='public'
          AND table_name IN ({values}) GROUP BY table_name) t;""")


def scope(table, ids):
    if table not in TABLES:
        raise ValueError('不允许清理此表')
    if not ids or any(not re.fullmatch(r'[1-9][0-9]{0,18}', eid) for eid in ids):
        raise ValueError('必须提供已核对的明确就诊 ID')
    key = 'id' if table == 'adm_encounter' else 'encounter_id'
    # emr encounter_id is text; keep native bigint IDs exact everywhere else.
    values = ','.join(literal(eid) if table.startswith('emr_') else eid for eid in ids)
    return f't.tenant_id=1 AND NOT t.is_deleted AND t.{key} IN ({values})'


def footprint_expression(table, ids):
    return f"""(SELECT jsonb_build_object('count',count(*),'hash',
      md5(COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.id)::text,'[]')))
      FROM public.{table} t WHERE {scope(table, ids)})"""


def footprints(tables, ids, query=sql):
    expressions = ','.join(
        f'{literal(table)},{footprint_expression(table, ids)}' for table in tables
    )
    return query(f'SELECT jsonb_build_object({expressions});')


def build_archive_sql(rows, tables, expected, backup_path):
    ids = [row['id'] for row in rows]
    statements = ['BEGIN;', "SET LOCAL lock_timeout='5s';"]
    # Briefly block writes to only the explicit clinical allowlist while checking
    # the preview and archiving. Late user changes cause rollback, not overwrite.
    statements.append('LOCK TABLE ' + ','.join('public.'+t for t in tables) +
                      ' IN SHARE ROW EXCLUSIVE MODE;')
    for row in rows:
        statements.append(f"""DO $guard$ BEGIN
          IF NOT EXISTS(SELECT 1 FROM adm_encounter e WHERE e.id={row['id']}
            AND e.version={int(row['version'])} AND {target_predicate()})
          THEN RAISE EXCEPTION 'SIM visit changed; refresh and retry'; END IF;
          END; $guard$;""")
    for table in tables:
        expected_json = literal(json.dumps(expected[table]))
        statements.append(f"""DO $guard$ BEGIN
          IF {footprint_expression(table, ids)} <> {expected_json}::jsonb
          THEN RAISE EXCEPTION 'Clinical rows changed; refresh and retry'; END IF;
          END; $guard$;""")
    # Dedicated maintenance ledger. No impersonation of a logged-in clinician.
    statements.append("""CREATE TABLE IF NOT EXISTS allergy_simulation_cleanup (
      id bigserial PRIMARY KEY,created_at timestamptz NOT NULL DEFAULT now(),
      operator text NOT NULL,backup_path text NOT NULL,encounters jsonb NOT NULL,
      footprint jsonb NOT NULL);""")
    statements.append(f"""INSERT INTO allergy_simulation_cleanup
      (operator,backup_path,encounters,footprint) VALUES
      ('user-requested local maintenance',{literal(backup_path)},
       {literal(json.dumps(rows,ensure_ascii=False))}::jsonb,
       {literal(json.dumps(expected))}::jsonb);""")
    for table, columns in tables.items():
        assignments = ['is_deleted=true']
        if 'deleted_at' in columns:
            assignments.append('deleted_at=now()')
        if 'updated_at' in columns:
            assignments.append('updated_at=now()')
        if 'version' in columns:
            assignments.append('version=version+1')
        # Preserve document contents, original author, status and EMR version.
        statements.append(f"UPDATE public.{table} t SET {','.join(assignments)} WHERE {scope(table, ids)};")
    statements.append("COMMIT; SELECT json_build_object('archived',"+str(len(rows))+
                      ",'backup',"+literal(backup_path)+");")
    return '\n'.join(statements)


def main():
    parser = argparse.ArgumentParser(description='本地 SIM 门诊清理；默认仅查看，不改数据。')
    parser.add_argument('--apply', action='store_true', help='确认后备份并软归档当前列表')
    parser.add_argument('--confirm', help='非交互用；必须与显示的确认文字完全一致')
    parser.add_argument('--ids', nargs='+', help='只清理指定已核对 ID；省略则当前全部 SIM 门诊')
    args = parser.parse_args()
    rows = inventory()
    if args.ids:
        requested = set(args.ids)
        eligible = {row['id'] for row in rows}
        if not requested <= eligible:
            raise ValueError('指定 ID 包含已归档或非本院 SIM 门诊，拒绝执行')
        rows = [row for row in rows if row['id'] in requested]
    print(f'已核对 {len(rows)} 个本院原生 SIM 门诊（包括已完诊/已取消）。')
    for row in rows:
        print(f"{row['id']}  {row['name']}  {row['department']}  {row['status_enum']}")
    if not rows:
        return
    tables = schema()
    for table, columns in tables.items():
        required = {'id', 'tenant_id', 'is_deleted', 'id' if table=='adm_encounter' else 'encounter_id'}
        if not required <= set(columns):
            raise RuntimeError(f'{table} 结构不匹配，拒绝清理')
    if 'adm_encounter' not in tables:
        raise RuntimeError('未确认原生就诊表，拒绝清理')
    expected = footprints(tables, [row['id'] for row in rows])
    print('将软归档的相关行：'+json.dumps({t:v['count'] for t,v in expected.items() if v['count']},ensure_ascii=False))
    print('保留：患者档案、原件/已发布历史、模板、财务流水、配发/库存执行痕迹；不退款、不改库存。')
    if not args.apply:
        print('只读预览；执行请加 --apply。')
        return
    phrase = f'清理{len(rows)}个模拟门诊'
    confirmation = args.confirm if args.confirm is not None else input(f'输入「{phrase}」确认，其他输入取消：')
    if confirmation != phrase:
        raise ValueError('确认不匹配，未清理')
    archive = ROOT / 'archive'
    archive.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='simulation-cleanup-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-',dir=archive))
    backup.chmod(0o700)
    (backup/'manifest.json').write_text(json.dumps({'encounters':rows,'footprints':expected,
        'preserved':'patient/history/template/finance/dispense/inventory'},ensure_ascii=False,indent=2),encoding='utf8')
    with (backup/'whale.dump').open('xb') as destination:
        subprocess.run([DOCKER,'exec','openhis-postgres','pg_dump','-U','postgres','-d','whale','-Fc'],
                       stdout=destination,stderr=subprocess.PIPE,check=True,timeout=90)
    if (backup/'whale.dump').stat().st_size < 1000:
        raise RuntimeError('备份无效，拒绝清理')
    result = sql(build_archive_sql(rows, tables, expected, str(backup)))
    (backup/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    print(json.dumps(result,ensure_ascii=False))
    print('软归档完成。刷新或重新进入门诊医生站；不要恢复整个旧 dump 覆盖后续新工作。')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print('未完成清理：'+str(error),file=sys.stderr)
        sys.exit(1)
