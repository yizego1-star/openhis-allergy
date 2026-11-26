"""Small bounded validator for the JSON Schema subset emitted by SpringDoc.

Unknown schema constructs fail closed for writes; original HIS still performs
the authoritative business validation. int64 IDs accept lossless decimal strings.
"""
import math
import re

from .errors import AgentError


def validate(value, schema, components=None, depth=0):
    components = components or {}
    if depth > 40:
        raise AgentError('INVALID_ARGUMENT', '参数嵌套过深')
    if not isinstance(schema, dict):
        raise AgentError('CONTRACT_UNAVAILABLE', '接口参数协定无效')
    if '$ref' in schema:
        ref = schema['$ref']
        if not ref.startswith('#/components/schemas/') or ref.split('/')[-1] not in components:
            raise AgentError('CONTRACT_UNAVAILABLE', '接口参数引用无法解析')
        return validate(value, components[ref.split('/')[-1]], components, depth + 1)
    if value is None and (schema.get('nullable') or schema.get('type') == 'null'):
        return
    for combined in ('allOf', 'anyOf', 'oneOf'):
        if combined in schema:
            passed = 0
            for child in schema[combined]:
                try:
                    validate(value, child, components, depth + 1)
                    passed += 1
                except AgentError:
                    pass
            if (combined == 'allOf' and passed != len(schema[combined])) or (combined == 'anyOf' and not passed) or (combined == 'oneOf' and passed != 1):
                raise AgentError('INVALID_ARGUMENT', '参数不符合接口联合类型')
    kind = schema.get('type')
    # The running native Swagger sometimes retains Java numeric format while
    # omitting type. int32/int64 still identify a bounded Java integer; do not
    # infer arbitrary text/boolean fields from their names.
    if kind is None and schema.get('format') in ('int32','int64'):
        kind='integer'
    if isinstance(kind, list):
        for t in kind:
            try:
                return validate(value, {**schema, 'type': t}, components, depth + 1)
            except AgentError:
                pass
        raise AgentError('INVALID_ARGUMENT', '参数类型不符合接口协定')
    if value is None:
        if kind:
            raise AgentError('INVALID_ARGUMENT', '参数不能为null')
        return
    if kind == 'object' or 'properties' in schema:
        if not isinstance(value, dict):
            raise AgentError('INVALID_ARGUMENT', '需要JSON对象')
        props = schema.get('properties', {})
        for key in schema.get('required', []):
            if key not in value:
                raise AgentError('INVALID_ARGUMENT', '缺少必需参数：' + key)
        for key, item in value.items():
            if key in props:
                validate(item, props[key], components, depth + 1)
            elif isinstance(schema.get('additionalProperties'), dict):
                validate(item, schema['additionalProperties'], components, depth + 1)
            elif schema.get('additionalProperties') is False or (props and schema.get('additionalProperties') is not True):
                raise AgentError('INVALID_ARGUMENT', '接口不存在参数：' + key)
    elif kind == 'array':
        if not isinstance(value, list) or len(value) > min(schema.get('maxItems', 200), 200) or len(value) < schema.get('minItems', 0):
            raise AgentError('INVALID_ARGUMENT', '列表参数类型或长度无效（最多200项）')
        for item in value:
            validate(item, schema.get('items', {}), components, depth + 1)
    elif kind == 'string':
        if not isinstance(value, str) or len(value) > min(schema.get('maxLength', 300000), 300000) or len(value) < schema.get('minLength', 0):
            raise AgentError('INVALID_ARGUMENT', '文本参数类型或长度无效')
        if schema.get('pattern') and not re.search(schema['pattern'], value):
            raise AgentError('INVALID_ARGUMENT', '文本参数格式无效')
    elif kind in ('integer', 'number'):
        n = value
        if kind == 'integer' and isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,19}', value):
            n = int(value)
        if isinstance(n, bool) or not isinstance(n, (int, float)) or (kind == 'integer' and not isinstance(n, int)):
            raise AgentError('INVALID_ARGUMENT', '需要数字，长整型ID请用十进制字符串')
        if isinstance(n, float) and not math.isfinite(n):
            raise AgentError('INVALID_ARGUMENT', '数字必须为有限值')
        if kind=='integer' and schema.get('format') in ('int32','int64'):
            bits=32 if schema['format']=='int32' else 64
            if not -(2**(bits-1))<=n<2**(bits-1):
                raise AgentError('INVALID_ARGUMENT', '整数超出原生Java '+schema['format']+'范围')
        if n < schema.get('minimum', float('-inf')) or n > schema.get('maximum', float('inf')):
            raise AgentError('INVALID_ARGUMENT', '数字超出接口范围')
        for key, bound_key, below in (('exclusiveMinimum', 'minimum', True), ('exclusiveMaximum', 'maximum', False)):
            exclusive = schema.get(key)
            # OpenAPI 3.0 uses a boolean alongside minimum/maximum; JSON
            # Schema/OpenAPI 3.1 uses the exclusive bound itself as a number.
            bound = schema.get(bound_key) if exclusive is True else exclusive
            if isinstance(bound, (int, float)) and not isinstance(bound, bool):
                if (n <= bound if below else n >= bound):
                    raise AgentError('INVALID_ARGUMENT', '数字超出接口开放边界')
    elif kind == 'boolean' and not isinstance(value, bool):
        raise AgentError('INVALID_ARGUMENT', '需要布尔值')
    elif kind not in (None, 'boolean', 'null'):
        raise AgentError('CONTRACT_UNAVAILABLE', '不支持的接口参数类型')
    if 'enum' in schema and value not in schema['enum']:
        raise AgentError('INVALID_ARGUMENT', '参数不在接口允许值中')


class Contracts:
    def __init__(self, client):
        self.client = client

    def get(self, token, route):
        from .transport import NATIVE
        document = self.client.request(NATIVE, '/v3/api-docs', token)
        if not isinstance(document, dict) or not document.get('openapi'):
            raise AgentError('CONTRACT_UNAVAILABLE', '当前HIS未提供有效OpenAPI协定，不能猜测请求参数。')
        entry = document.get('paths', {}).get('/api/app/' + route, {}).get('post')
        if not entry:
            raise AgentError('CONTRACT_UNAVAILABLE', '当前HIS版本未公开该接口协定：' + route)
        body = entry.get('requestBody', {}).get('content', {}).get('application/json', {}).get('schema')
        if body is None:
            body = {'type': 'object', 'properties': {}, 'additionalProperties': False}
        all_schemas = document.get('components', {}).get('schemas', {})
        needed = {}
        def follow(s):
            if isinstance(s, dict):
                if '$ref' in s:
                    name = s['$ref'].split('/')[-1]
                    if name not in needed and name in all_schemas:
                        needed[name] = all_schemas[name]
                        follow(all_schemas[name])
                for child in s.values():
                    follow(child)
            elif isinstance(s, list):
                for child in s:
                    follow(child)
        follow(body)
        from .contract_repairs import repair,normalize
        needed,notes=repair(route,body,needed)
        from .pagination_contracts import patch_schema
        needed,pagination_notes=patch_schema(route,body,needed)
        notes.extend(pagination_notes)
        from .diagnosis_contracts import patch_schema as diagnosis_schema
        needed,diagnosis_notes=diagnosis_schema(route,body,needed)
        notes.extend(diagnosis_notes)
        from .temporal import annotate
        needed=annotate(needed)
        typed=route in ('outpatientRegistration/payRegisterFee','outpatientCharge/confirmOutpatientChargeSettlement')
        result={'request_schema':normalize(body) if typed else body,
                'components':normalize(needed) if typed else needed,'summary':entry.get('summary','')}
        if notes:result['contract_notes']=notes
        return result
