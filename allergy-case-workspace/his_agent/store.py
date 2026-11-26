"""Private, durable operation journal. This is not a second clinical database."""
import json
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .errors import AgentError
from .transport import clean


class Store:
    def __init__(self, runtime):
        self.runtime = Path(runtime)
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.runtime.is_symlink():
            raise RuntimeError('Runtime must not be a symlink')
        os.chmod(self.runtime, 0o700)
        path = self.runtime / 'operations.sqlite3'
        if path.is_symlink():
            raise RuntimeError('Journal must not be a symlink')
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=15)
        self.db.row_factory = sqlite3.Row
        os.chmod(path, 0o600)
        self.db.executescript('''
        PRAGMA journal_mode=DELETE;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS scenario (
          id TEXT PRIMARY KEY, generation TEXT NOT NULL, data TEXT NOT NULL,
          mode TEXT NOT NULL DEFAULT 'pending', created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS operation (
          id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL REFERENCES scenario(id),
          request_id TEXT NOT NULL, digest TEXT NOT NULL, operation TEXT NOT NULL,
          connection_id TEXT NOT NULL, body TEXT NOT NULL, reason TEXT NOT NULL,
          guard TEXT NOT NULL, state TEXT NOT NULL, result TEXT, created REAL NOT NULL,
          owner_pid INTEGER, UNIQUE(scenario_id,request_id), UNIQUE(scenario_id,digest));
        CREATE TABLE IF NOT EXISTS audit (
          sequence INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
          event TEXT NOT NULL, object_id TEXT NOT NULL, details TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS tool_call (
          id TEXT PRIMARY KEY, generation TEXT NOT NULL, owner_pid INTEGER NOT NULL,
          tool TEXT NOT NULL, operation TEXT NOT NULL DEFAULT '',
          scenario_id TEXT NOT NULL DEFAULT '', operation_id TEXT NOT NULL DEFAULT '',
          actor TEXT NOT NULL, started REAL NOT NULL, ended REAL,
          state TEXT NOT NULL, error_code TEXT NOT NULL DEFAULT '',
          request_summary TEXT NOT NULL, result_summary TEXT NOT NULL,
          client TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS tool_call_scenario_time ON tool_call(scenario_id,started);
        CREATE INDEX IF NOT EXISTS tool_call_started ON tool_call(started);
        CREATE INDEX IF NOT EXISTS audit_object_time ON audit(object_id,at);
        CREATE TABLE IF NOT EXISTS operation_capture(operation_id TEXT PRIMARY KEY REFERENCES operation(id),epoch INTEGER NOT NULL,completed INTEGER NOT NULL DEFAULT 0);
        ''')
        if 'completed' not in {r[1] for r in self.db.execute('PRAGMA table_info(operation_capture)')}:
            self.db.execute('ALTER TABLE operation_capture ADD COLUMN completed INTEGER NOT NULL DEFAULT 0')
        # Only crashed owners are recovered. A second live MCP process must not
        # mark another process's in-flight request as abandoned.
        for row in self.db.execute("SELECT id,owner_pid FROM operation WHERE state='IN_FLIGHT'").fetchall():
            try:
                if not row['owner_pid'] or row['owner_pid'] < 1:
                    raise ValueError('Missing owner process')
                os.kill(row['owner_pid'], 0)
            except (OSError, ValueError):
                self.db.execute("UPDATE operation SET state='UNKNOWN' WHERE id=?", (row['id'],))

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute('BEGIN IMMEDIATE')
            try:
                yield
                self.db.execute('COMMIT')
            except BaseException:
                self.db.execute('ROLLBACK')
                raise

    def audit(self, event, oid, details=None):
        from .observation_context import CURRENT_RUN
        context=CURRENT_RUN.get()
        details=details or {}
        if context:
            details=dict(details) if isinstance(details,dict) else {'original_details':details}
            details['observation_run']=dict(context)
        self.db.execute('INSERT INTO audit(at,event,object_id,details) VALUES(?,?,?,?)',
                        (time.time(), event, oid, json.dumps(clean(details), ensure_ascii=False)))

    def scenario(self, sid):
        row = self.db.execute('SELECT * FROM scenario WHERE id=?', (sid,)).fetchone()
        if not row:
            raise AgentError('SCENARIO_NOT_FOUND', '场景不存在')
        return {**dict(row), 'data': json.loads(row['data'])}

    def operation(self, oid):
        row = self.db.execute('SELECT * FROM operation WHERE id=?', (oid,)).fetchone()
        if not row:
            raise AgentError('OPERATION_NOT_FOUND', '操作不存在')
        return {**dict(row), 'body': json.loads(row['body']), 'result': json.loads(row['result']) if row['result'] else None}

    @staticmethod
    def new_id():
        return secrets.token_urlsafe(18)

    def close(self):
        self.db.close()
