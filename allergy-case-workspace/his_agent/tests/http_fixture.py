"""Real HTTP transport over an isolated in-memory native-service fixture."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from his_agent.contracts import READS, WRITES
from his_agent.tasks import READ as TASK_READ
from his_agent.errors import AgentError
from .fakes import CONTRACTS, NativeFixture


class HttpFixture:
    def __init__(self, native_fixture=None):
        self.native = native_fixture or NativeFixture()
        native = self.native
        schemas, paths = {}, {}
        for route, contract in CONTRACTS.items():
            schemas.update(contract['components'])
            paths['/api/app/' + route] = {'post': {'requestBody': {'content': {'application/json': {'schema': contract['request_schema']}}}}}
        document = {'openapi': '3.0.1', 'paths': paths, 'components': {'schemas': schemas}}
        reads = {op.route for op in (*READS.values(), *TASK_READ.values())}
        from his_agent.hospital_catalog import Catalog
        reads.update(o['route'] for o in Catalog().operations.values() if o['mode']=='read' and not o['excluded'])

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, data, status=200):
                raw = json.dumps(data, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers(); self.wfile.write(raw)

            def do_GET(self):
                self.handle_request()

            def do_POST(self):
                self.handle_request()

            def handle_request(self):
                body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'{}')
                token = self.headers.get('Authorization', '').removeprefix('Bearer ')
                path = self.path
                try:
                    if path == '/api/app/auth/login':
                        result = {'accessToken': body['userName']}
                    elif path.startswith('/api/app/auth/'):
                        if token not in native.roles:
                            return self.send({'error': 'unauthorized'}, 401)
                        result = {}
                    elif token not in native.roles:
                        return self.send({'error': 'unauthorized'}, 401)
                    elif path == '/v3/api-docs':
                        return self.send(document)
                    elif path == '/api/hospital/agent-session':
                        return self.send(native.identity(token))
                    elif path.startswith('/api/hospital/agent-context/'):
                        return self.send(native.context(token, path.split('/')[-1]))
                    elif path.startswith('/api/hospital/'):
                        return self.send(native.hospital(token, path[len('/api/hospital/'):], body if self.command == 'POST' else None, self.command == 'POST'))
                    elif path.startswith('/api/app/'):
                        route = path[len('/api/app/'):]
                        result = native.native(token, route, body, write=route not in reads)
                    else:
                        return self.send({'error': 'not found'}, 404)
                    self.send({'code': 200, 'success': True, 'data': result})
                except AgentError:
                    self.send({'error': 'isolated native fixture rejected'}, 409)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = 'http://127.0.0.1:' + str(self.server.server_port)

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=3)
