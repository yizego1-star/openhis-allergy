"""Local execution evidence authentication; unrelated to model/API credentials."""
import contextvars
import hashlib
import hmac
import re
import secrets
import time
from pathlib import Path

CURRENT=contextvars.ContextVar('openhis_capture',default=None)
ID=re.compile(r'^[A-Za-z0-9_-]{1,100}$')
VERSION='1'


def key_path():return Path.home()/'Library/Application Support/OpenHIS-Agent/capture.key'


def read_key(path=None):
    path=Path(path) if path else key_path()
    if path.is_symlink() or not path.is_file():raise ValueError('执行快照密钥未安装')
    raw=path.read_bytes().strip()
    if not re.fullmatch(rb'[0-9a-f]{64}',raw):raise ValueError('执行快照配置无效')
    return raw


def message(method,path,body_hash,task,operation,epoch,nonce,stamp):
    return '\n'.join((method,path,body_hash,task,operation,str(epoch),nonce,str(stamp))).encode()


def headers(context,method,path,body,key):
    nonce=secrets.token_hex(16);stamp=str(int(time.time()));digest=hashlib.sha256(body).hexdigest()
    signature=hmac.new(key,message(method,path,digest,context['task_id'],context['operation_id'],context['epoch'],nonce,stamp),hashlib.sha256).hexdigest()
    return {'X-OpenHIS-Task':context['task_id'],'X-OpenHIS-Operation':context['operation_id'],
            'X-OpenHIS-Epoch':str(context['epoch']),'X-OpenHIS-Call':nonce,'X-OpenHIS-Time':stamp,
            'X-OpenHIS-Capture':signature}


def verify(request_headers,method,path,body,key=None):
    if not request_headers.get('X-OpenHIS-Capture'):return None
    task=request_headers.get('X-OpenHIS-Task','');operation=request_headers.get('X-OpenHIS-Operation','')
    nonce=request_headers.get('X-OpenHIS-Call','');stamp=request_headers.get('X-OpenHIS-Time','')
    epoch=request_headers.get('X-OpenHIS-Epoch','')
    if not ID.fullmatch(task) or not ID.fullmatch(operation) or not re.fullmatch(r'[0-9a-f]{32}',nonce):raise ValueError('执行快照签名无效')
    if not epoch.isdecimal() or not stamp.isdecimal() or abs(time.time()-int(stamp))>300:raise ValueError('执行快照签名过期或无效')
    digest=hashlib.sha256(body).hexdigest()
    expected=hmac.new(key or read_key(),message(method,path,digest,task,operation,epoch,nonce,stamp),hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,request_headers.get('X-OpenHIS-Capture','')):raise ValueError('执行快照签名无效')
    return {'task_id':task,'operation_id':operation,'epoch':int(epoch),'call_id':nonce,'body_hash':digest,'route':path}


def wrap_sql(sql):
    context=CURRENT.get()
    if not context:return sql
    # Values are authenticated identifiers, nevertheless encode as hex literals.
    def literal(value):return "convert_from(decode('%s','hex'),'UTF8')"%str(value).encode().hex()
    bind="DO $capture$ BEGIN IF openhis_agent_bind(%s,%s,%s,%s)<>1 THEN RAISE EXCEPTION 'AGENT_TASK_ARCHIVED_OR_STALE'; END IF; END $capture$;"%(
        literal(context['task_id']),literal(context['operation_id']),literal(context['call_id']),int(context['epoch']))
    match=re.match(r'\s*BEGIN(?:\s+TRANSACTION)?[^;]*;',sql,re.I)
    if match:return sql[:match.end()]+'\n'+bind+'\n'+sql[match.end():]
    return 'BEGIN;\n'+bind+'\n'+sql.rstrip().rstrip(';')+';\nCOMMIT;'
