"""Ephemeral operator-only login and scenario authorization page."""
import json
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .errors import AgentError
from .transport import clean


class Portal:
    def __init__(self, engine):
        self.engine = engine
        self.secret = secrets.token_urlsafe(32)
        self.cookie = secrets.token_urlsafe(32)
        self.csrf = secrets.token_urlsafe(32)
        self.failures = []
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                # Neither login bodies nor the capability URL enter access logs.
                pass

            def send(self, status, body, content_type='application/json; charset=utf-8', headers=None):
                if not isinstance(body, bytes):
                    body = json.dumps(clean(body), ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def allowed_host(self):
                return self.headers.get('Host') == '127.0.0.1:' + str(portal.server.server_port)

            def authenticated(self):
                cookie = SimpleCookie()
                try:
                    cookie.load(self.headers.get('Cookie', ''))
                    value = cookie.get('his_agent_operator')
                    return bool(value and secrets.compare_digest(value.value, portal.cookie))
                except Exception:
                    return False

            def do_GET(self):
                if not self.allowed_host():
                    return self.send(403, {'error': '拒绝非本机Host'})
                if secrets.compare_digest(self.path, '/connect/' + portal.secret):
                    return self.send(303, b'', headers={'Location': '/', 'Set-Cookie': 'his_agent_operator=' + portal.cookie + '; HttpOnly; SameSite=Strict; Path=/'})
                if not self.authenticated():
                    return self.send(403, {'error': '请从DSH的connection工具获取本机连接链接。'})
                if self.path in ('/', '/app.js', '/style.css'):
                    name, kind = {'/': ('portal.html', 'text/html; charset=utf-8'), '/app.js': ('portal.js', 'text/javascript; charset=utf-8'), '/style.css': ('portal.css', 'text/css; charset=utf-8')}[self.path]
                    return self.send(200, (Path(__file__).parent / 'web' / name).read_bytes(), kind)
                if self.path == '/api/state':
                    with engine.lock:
                        scenarios = []
                        for row in engine.store.db.execute('SELECT id FROM scenario WHERE generation=? ORDER BY created DESC', (engine.generation,)).fetchall():
                            s = engine.store.scenario(row['id'])
                            operations = [dict(r) for r in engine.store.db.execute('SELECT id,operation,state,reason FROM operation WHERE scenario_id=? ORDER BY created DESC', (s['id'],))]
                            scenarios.append({'id': s['id'], 'data': s['data'], 'mode': s['mode'], 'operations': operations})
                    return self.send(200, {'csrf': portal.csrf, 'status': engine.status(), 'scenarios': scenarios})
                return self.send(404, {'error': '页面不存在'})

            def do_POST(self):
                try:
                    origin = 'http://127.0.0.1:' + str(portal.server.server_port)
                    if not self.allowed_host() or not self.authenticated() or self.headers.get('Origin') != origin or not secrets.compare_digest(self.headers.get('X-CSRF-Token', ''), portal.csrf):
                        return self.send(403, {'error': '本机操作验证失败，请重新打开连接页。'})
                    length = int(self.headers.get('Content-Length', '0'))
                    if length <= 0 or length > 16384 or self.headers.get('Content-Type') != 'application/json':
                        return self.send(400, {'error': '请求格式无效'})
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError()
                    if self.path == '/api/login':
                        portal.failures = [x for x in portal.failures if x > time.time() - 60]
                        if len(portal.failures) >= 8:
                            return self.send(429, {'error': '登录尝试过多，请一分钟后重试。'})
                        try:
                            result = engine.connect(body.get('username'), body.get('password'), body.get('department_override') or body.get('department', ''))
                        except Exception:
                            portal.failures.append(time.time())
                            return self.send(400, {'error': '连接失败：请核对账号、密码、科室，以及8081和8765服务。'})
                    elif self.path == '/api/authorize':
                        if body.get('confirmed') is not True:
                            raise AgentError('CONFIRM_REQUIRED', '请勾选模拟场景授权确认')
                        result = engine.authorize(body.get('scenario_id'), body.get('mode'))
                    elif self.path == '/api/reconcile':
                        if body.get('confirmed') is not True:
                            raise AgentError('CONFIRM_REQUIRED', '请先在原生系统核对结果')
                        result = engine.reconcile(body.get('operation_id'), body.get('outcome'), body.get('note', ''))
                    elif self.path == '/api/inspect':
                        result = engine.view(body.get('scenario_id'))
                    elif self.path == '/api/report':
                        sid=body.get('task_id')
                        result = engine.hospital.report(sid) if engine.store.scenario(sid)['data'].get('kind')=='hospital' else engine.tasks.report(sid)
                    elif self.path == '/api/generated-credential':
                        oid=body.get('operation_id');engine.hospital.operation(oid)
                        result=engine.hospital.generated_credentials.get(oid)
                        if not result:raise AgentError('CREDENTIAL_UNAVAILABLE','此进程没有该新建测试账号的临时密码，请用原生账号页处理')
                    elif self.path == '/api/disconnect':
                        result = engine.disconnect(body.get('connection_id'))
                    else:
                        return self.send(404, {'error': '接口不存在'})
                    self.send(200, {'ok': True, 'data': result})
                except AgentError as error:
                    self.send(400, {'error': str(error), 'code': error.code})
                except (TypeError, ValueError, KeyError):
                    self.send(400, {'error': '请求内容无效'})
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception:
                    self.send(500, {'error': '操作未完成，请回DSH查看状态。'})

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        engine.portal_url = 'http://127.0.0.1:%s/connect/%s' % (self.server.server_port, self.secret)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
