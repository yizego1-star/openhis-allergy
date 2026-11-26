#!/usr/bin/env python3
"""Back up local OpenHIS evidence and rehearse scoped SIM cleanup."""

import argparse
import hashlib
import json
from contextlib import closing
from datetime import datetime
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


TASKS = Path(__file__).resolve().parent
ROOT = TASKS.parent
CASES = ROOT / 'allergy-case-workspace'
ARCHIVE = ROOT / 'archive' / 'his-task-checkpoints'
LIVE_CONTAINER = 'openhis-postgres'
LIVE_DATABASE = 'whale'
CHECK_DATABASE = 'whale_sandbox'
REVIEW_RUNTIME = CASES / '.review-runtime'
AGENT_RUNTIME = Path.home() / 'Library/Application Support/OpenHIS-Agent'

sys.path.insert(0, str(CASES))
from clinic_app import reset_simulated_outpatients as sim


def docker(*args, **kwargs):
    return subprocess.run(
        [sim.DOCKER, *args], check=True, timeout=120, **kwargs,
    )


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def file_hashes(directory):
    return {
        path.relative_to(directory).as_posix(): sha256(path)
        for path in sorted(directory.rglob('*'))
        if path.is_file() and path != directory / 'manifest.json'
    }


def snapshot_sqlite(source, destination):
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro')) as original:
        with closing(sqlite3.connect(destination)) as snapshot:
            original.backup(snapshot)
            if snapshot.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise RuntimeError(f'SQLite 校验失败：{source.name}')


def backup():
    ARCHIVE.mkdir(mode=0o700, exist_ok=True)
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    with tempfile.TemporaryDirectory(prefix='.pending-', dir=ARCHIVE) as staging:
        directory = Path(staging)
        dump = directory / 'whale.dump'
        with dump.open('xb') as output:
            docker('exec', LIVE_CONTAINER, 'pg_dump', '-U', 'postgres',
                   '-d', LIVE_DATABASE, '-Fc', stdout=output)
        with dump.open('rb') as source:
            docker('exec', '-i', LIVE_CONTAINER, 'pg_restore', '--list',
                   stdin=source, stdout=subprocess.DEVNULL)

        for source in (
            REVIEW_RUNTIME / 'review.sqlite3',
            REVIEW_RUNTIME / 'clinic.sqlite3',
            AGENT_RUNTIME / 'operations.sqlite3',
        ):
            snapshot_sqlite(source, directory / source.name)

        legacy_gui_runs = ROOT / '.openhis-runtime/gui-runs'
        run_archives = [
            (TASKS / '历史测试任务', 'tasks/历史测试任务'),
            (TASKS / '正式评测任务', 'tasks/正式评测任务'),
            (TASKS / '试跑记录', 'tasks/试跑记录'),
            (ROOT / '.openhis-runtime/gui-acceptance/tasks', 'run-evidence/GUI'),
            (ROOT / 'his-agent-workspace/tasks', 'run-evidence/MCP-task-files'),
            (REVIEW_RUNTIME / 'published', 'published'),
        ]
        if legacy_gui_runs.is_dir():
            run_archives.append((legacy_gui_runs, 'run-evidence/历史GUI运行材料'))
        for source, destination in run_archives:
            shutil.copytree(source, directory / destination,
                            ignore=shutil.ignore_patterns('.DS_Store', '__pycache__'))
        log_archive = AGENT_RUNTIME / 'execution-log-view-archive.json'
        if log_archive.exists():
            shutil.copy2(log_archive, directory / log_archive.name)

        manifest = {'created_at': now.isoformat(), 'sha256': file_hashes(directory)}
        (directory / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
        )
        suffix = directory.name.removeprefix('.pending-')
        checkpoint = ARCHIVE / f"checkpoint-{now:%Y%m%d-%H%M%S}-{suffix}"
        directory.rename(checkpoint)

    print(f'备份完成：{checkpoint}', flush=True)
    return checkpoint


def protected_rows(query, ids):
    # Compare the complete rows, including soft-deleted entries and balances.
    tables = (
        'adm_patient', 'allergy_history_binding', 'emr_template',
        'adm_account', 'adm_charge_item', 'fin_payment_reconciliation',
        'fin_payment_rec_detail', 'wkf_inventory_item', 'inventory_lock',
        'med_medication_dispense', 'wkf_supply_delivery',
    )
    expressions = [
        f"{sim.literal(table)}, "
        f"(SELECT md5(COALESCE(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t))::text,'[]')) "
        f"FROM public.{table} t)"
        for table in tables
    ]
    unaffected_encounters = ','.join(ids)
    expressions.append(
        "'other_encounters', "
        "(SELECT md5(COALESCE(jsonb_agg(to_jsonb(t) ORDER BY t.id)::text,'[]')) "
        f"FROM public.adm_encounter t WHERE t.id NOT IN ({unaffected_encounters}))"
    )
    return query('SELECT jsonb_build_object(' + ','.join(expressions) + ');')


def rehearse(checkpoint):
    manifest = json.loads((checkpoint / 'manifest.json').read_text(encoding='utf-8'))
    if file_hashes(checkpoint) != manifest['sha256']:
        raise RuntimeError('备份内容与校验清单不符')

    image = docker('inspect', '-f', '{{.Image}}', LIVE_CONTAINER,
                   capture_output=True, text=True).stdout.strip()
    # Use the exact installed Postgres image, without the live volume or network.
    container = docker(
        'run', '--rm', '-d', '--network', 'none',
        '--tmpfs', '/var/lib/postgresql/data',
        '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', '-e', f'POSTGRES_DB={CHECK_DATABASE}',
        image, capture_output=True, text=True,
    ).stdout.strip()
    try:
        for _ in range(30):
            try:
                docker('exec', container, 'pg_isready', '-h', '127.0.0.1',
                       '-U', 'postgres', '-d', CHECK_DATABASE, stdout=subprocess.DEVNULL)
                break
            except subprocess.CalledProcessError:
                time.sleep(1)
        else:
            raise RuntimeError('演练 PostgreSQL 未就绪')

        with (checkpoint / 'whale.dump').open('rb') as source:
            docker('exec', '-i', container, 'pg_restore', '--exit-on-error',
                   '--no-owner', '--no-privileges', '-U', 'postgres',
                   '-d', CHECK_DATABASE, stdin=source)

        def query(statement):
            result = docker(
                'exec', '-i', container, 'psql', '-X', '-qAt',
                '-U', 'postgres', '-d', CHECK_DATABASE, '-v', 'ON_ERROR_STOP=1',
                input=statement, text=True, stdout=subprocess.PIPE,
            )
            return json.loads(result.stdout) if result.stdout.strip() else None

        rows = sim.inventory(query)
        if not rows:
            print('演练恢复成功。备份中没有待归档的桥接 SIM 门诊。')
            return

        ids = [row['id'] for row in rows]
        tables = sim.schema(query)
        expected = sim.footprints(tables, ids, query)
        protected_before = protected_rows(query, ids)
        result = query(sim.build_archive_sql(rows, tables, expected, str(checkpoint)))

        if result['archived'] != len(rows) or sim.inventory(query):
            raise RuntimeError('演练后的 SIM 门诊范围与预期不符')
        if any(row['count'] for row in sim.footprints(tables, ids, query).values()):
            raise RuntimeError('演练后仍有目标就诊关联的临床记录未归档')
        if protected_before != protected_rows(query, ids):
            raise RuntimeError('演练中的受保护数据发生变化')
        print(f'演练通过：恢复 PostgreSQL 后软归档 {len(rows)} 个 SIM 门诊。'
              '患者档案、模板、历史绑定、费用、支付、库存、配发及非目标就诊校验一致。')
    finally:
        docker('rm', '-f', container, stdout=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('backup', help='备份任务、轨迹和当前数据')
    preview = commands.add_parser('preview', help='只读查看当前可清理的 SIM 门诊')
    preview.add_argument('--ids', nargs='+')
    clean = commands.add_parser('clean', help='先备份，确认后软归档指定的 SIM 门诊')
    clean.add_argument('--ids', nargs='+', required=True)
    check = commands.add_parser('rehearse', help='在一次性 PostgreSQL 容器内验证恢复和清理')
    check.add_argument('checkpoint', type=Path)
    args = parser.parse_args()

    if args.command == 'rehearse':
        rehearse(args.checkpoint.resolve())
        return
    if args.command == 'backup':
        backup()
        return

    command = [sys.executable, str(Path(sim.__file__).resolve())]
    if args.ids:
        command.extend(['--ids', *args.ids])
    if args.command == 'clean':
        eligible = {row['id'] for row in sim.inventory()}
        if not set(args.ids) <= eligible:
            parser.error('含不可清理的就诊 ID，请先执行 preview')
        backup()
        command.append('--apply')
    subprocess.run(command, check=True)


if __name__ == '__main__':
    main()
