"""Fixed loopback upstreams. Credentials never enter tool arguments or results."""
import json
import math
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .errors import AgentError, Uncertain

NATIVE = 'http://127.0.0.1:8081'
REVIEW = 'http://127.0.0.1:8765'
HOSPITAL = '322663105141149696'
SECRET_FIELDS = re.compile(r'password|secret|token|credential|authorization|cookie|api.?key', re.I)


def strict_json(value):
    def finite(number):
        parsed=float(number)
        if not math.isfinite(parsed):raise ValueError('JSON number must be finite')
        return parsed
    return json.loads(value,parse_float=finite,parse_constant=finite)


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items() if not SECRET_FIELDS.search(k)}
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+', '[凭据已隐藏]', value)
        return re.sub(r'\bsk-[A-Za-z0-9_-]{8,}', '[密钥已隐藏]', value)
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    def __init__(self):
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.capture_key=None
        self.capture_receivers={}

    def request(self, base, path, token='', body=None, native=False, write=False):
        if base not in (NATIVE, REVIEW) or not path.startswith('/') or '..' in path or '\\' in path:
            raise AgentError('INVALID_ROUTE', '只允许已登记的本机 HIS 接口')
        headers = {'Content-Type': 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        try:raw = json.dumps(body, ensure_ascii=False,allow_nan=False).encode() if body is not None else None
        except (ValueError,TypeError):raise AgentError('INVALID_ARGUMENT','请求参数须为有限JSON值；未发送请求') from None
        if write and self.capture_key:
            from .capture_protocol import CURRENT,headers as capture_headers
            context=CURRENT.get()
            if not context:raise AgentError('CAPTURE_REQUIRED','写入必须经过有操作快照的commit入口，未提交')
            if not self.capture_receivers.get(base):raise AgentError('CAPTURE_UNAVAILABLE','原生服务尚未启用可恢复快照，未提交业务')
            headers.update(capture_headers(context,'POST' if raw is not None else 'GET',path,raw or b'',self.capture_key))
        try:
            with self.opener.open(Request(base + path, data=raw, headers=headers), timeout=25) as response:
                self.capture_receivers[base]=response.headers.get('X-OpenHIS-Capture-Version')=='1'
                data = response.read(16 * 1024 * 1024 + 1)
            if len(data) > 16 * 1024 * 1024:
                raise ValueError('large response')
            result = strict_json(data)
            if write and self.capture_key and not self.capture_receivers.get(base):
                raise Uncertain({'native_error_code':'CAPTURE_RECEIPT_MISSING','native_message':'服务未返回执行快照版本，请核对业务结果；未自动重试'})
        except HTTPError as error:
            try:rejected=strict_json(error.read(32000))
            except (OSError,ValueError):rejected={}
            evidence={'http_status':error.code}
            if isinstance(rejected,dict):
                evidence.update(native_error_code=str(rejected.get('errorCode') or '')[:100],
                                native_message=str(clean(rejected.get('message') or rejected.get('error') or ''))[:600])
            evidence['upstream_path']=path
            if error.code == 401:
                raise AgentError('AUTH_REQUIRED', 'HIS 登录已失效或当前岗位无权操作，请在连接页重新登录。',evidence) from None
            if error.code == 403:
                raise AgentError('PERMISSION_DENIED','HIS权限检查拒绝请求：'+(evidence.get('native_message') or '当前岗位无此操作权限'),evidence) from None
            if write and error.code >= 500:
                raise Uncertain(evidence) from None
            raise AgentError('UPSTREAM_REJECTED', 'HIS 拒绝请求（HTTP %s）：%s %s' % (error.code,evidence.get('native_error_code',''),evidence.get('native_message','')),evidence) from None
        except (URLError, OSError, ValueError):
            if write:
                raise Uncertain() from None
            raise AgentError('SERVICE_UNAVAILABLE', '本机 HIS 服务不可用或响应无效；读取可以稍后重试。') from None
        if native:
            if not isinstance(result, dict) or result.get('code') != 200 or result.get('success') is not True:
                # Application-level errors can occur after an inner transaction
                # committed. A write is conservatively uncertain, never retried.
                if write:
                    failure=result if isinstance(result,dict) else {}
                    raise Uncertain({'native_error_code':str(failure.get('errorCode') or '')[:100],
                                     'native_message':str(clean(failure.get('message') or '原生业务校验未通过'))[:600]})
                raise AgentError('BUSINESS_REJECTED', str(clean((result or {}).get('message', '原生业务校验未通过')))[:600])
            return result.get('data')
        return result

    def native(self, token, route, body=None, write=False):
        return self.request(NATIVE, '/api/app/' + route, token, {} if body is None else body, True, write)

    def hospital(self, token, route, body=None, write=False):
        return self.request(REVIEW, '/api/hospital/' + route, token, body, write=write)

    def identity(self, token):
        return self.hospital(token, 'agent-session')

    def context(self, token, eid):
        return self.hospital(token, 'agent-context/' + eid)

    def login(self, username, password, department):
        result = self.native('', 'auth/login', {'userName': username, 'password': password})
        token = result.get('accessToken', '') if isinstance(result, dict) else ''
        if not token:
            raise AgentError('AUTH_REQUIRED', '登录失败')
        for route, body in (
            ('auth/selectTenant', {'tenantId': '1'}),
            ('auth/selectHospital', {'hospitalId': HOSPITAL}),
            ('auth/selectOrganizationUnit', {'organizationUnitId': department}) if department else
            ('auth/skipOrganizationUnitSelection', {}),
        ):
            selected = self.native(token, route, body)
            if isinstance(selected, dict) and selected.get('accessToken'):
                token = selected['accessToken']
        return token, self.identity(token)
