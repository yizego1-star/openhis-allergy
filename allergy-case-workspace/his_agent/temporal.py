"""Source-verified Java temporal types; never infer them from field names."""
import copy
import hashlib
import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import AgentError

ROOT=Path(__file__).resolve().parents[2]/'openhis-itai-pro/openhis-health-opensource'
LOCAL=re.compile(r'^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2})(?::(\d{2})(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})?)?$')
SERIALIZERS={
 'whale-framework/whale-web/src/main/java/com/openhis/whale/web/config/FlexibleLocalDateTimeDeserializer.java':'f9dd131c0a1f6bb3d10002c59e5cffda35d2cac42e7588435add2486c2c5cd30',
 'whale-framework/whale-web/src/main/java/com/openhis/whale/web/config/JacksonConfig.java':'1a54eba1f2fc92a3e6f93a8e0071414ed5cbb9ee465ab33510aa0d254a584a0f'}

@lru_cache(maxsize=1)
def manifest():return json.loads(Path(__file__).with_name('temporal_contracts.json').read_text())

def annotate(schemas):
    schemas=copy.deepcopy(schemas)
    for name,schema in schemas.items():
        spec=manifest().get(name)
        if not spec:continue
        props=schema.get('properties',{})
        fields={k:v for k,v in spec['fields'].items() if k in props}
        if not fields:continue
        try:verified=(hashlib.sha256((ROOT/spec['source']).read_bytes()).hexdigest()==spec['sha256']
                     and all(hashlib.sha256((ROOT/p).read_bytes()).hexdigest()==h for p,h in SERIALIZERS.items()))
        except OSError:verified=False
        if not verified:raise AgentError('CONTRACT_UNAVAILABLE','原生日期字段源码已变化，需重新核对契约：'+name)
        for field,kind in fields.items():
            props[field]['x-openhis-java-temporal']=kind
            if kind=='LocalDateTime':
                props[field]['description']=(props[field].get('description','')+'；Java LocalDateTime：本机上海时间，无时区后缀；prepare将有明确偏移的输入转换为同一时刻的上海本地时间。').lstrip('；')
    return schemas

def local_datetime(value):
    if value is None:return value
    if not isinstance(value,str):raise AgentError('INVALID_ARGUMENT','LocalDateTime须为日期时间文本')
    text=value.strip()
    if not text:return value  # Native deserializer treats optional blanks as null.
    match=LOCAL.fullmatch(text)
    if not match:raise AgentError('INVALID_ARGUMENT','LocalDateTime日期格式无效，须使用本地日期时间或带明确偏移的ISO时间')
    day,hm,seconds,fraction,offset=match.groups()
    try:
        micros='.'+(fraction[1:]+'000000')[:6] if fraction else ''
        moment=datetime.fromisoformat(day+'T'+(hm or '00:00')+':'+(seconds or '00')+micros+(('+00:00' if offset=='Z' else offset) or ''))
        if moment.tzinfo is not None:moment=moment.astimezone(ZoneInfo('Asia/Shanghai')).replace(tzinfo=None)
    except ValueError:raise AgentError('INVALID_ARGUMENT','LocalDateTime不是有效日历日期／时间') from None
    if not offset:return value  # Preserve authorized date-only/local text already accepted by Java.
    # ISO local form retains up to nine fractional digits accepted by Java.
    return moment.strftime('%Y-%m-%d'+('T' if fraction else ' ')+'%H:%M:%S')+(fraction or '')

def normalize_value(value,schema,components=None,depth=0):
    if depth>40:raise AgentError('INVALID_ARGUMENT','日期参数嵌套过深')
    components=components or {}
    if '$ref' in schema:
        target=components.get(schema['$ref'].split('/')[-1])
        return normalize_value(value,target,components,depth+1) if target else copy.deepcopy(value)
    if schema.get('x-openhis-java-temporal')=='LocalDateTime':return local_datetime(value)
    if isinstance(value,dict):
        props=schema.get('properties',{})
        return {k:normalize_value(v,props[k],components,depth+1) if k in props else copy.deepcopy(v) for k,v in value.items()}
    if isinstance(value,list) and isinstance(schema.get('items'),dict):
        return [normalize_value(v,schema['items'],components,depth+1) for v in value]
    return copy.deepcopy(value)
