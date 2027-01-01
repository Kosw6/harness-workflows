"""조회 입력과 출처를 검증한다. 이 모듈은 코드 실행이나 쓰기 권한을 제공하지 않는다."""
import hashlib
import json
from pathlib import PurePosixPath
import re

class ContextError(ValueError):pass

def digest(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,63}',value):raise ContextError('CONTEXT_ID_INVALID')
    return value

def relative_path(value,*,prefix=False):
    if (not isinstance(value,str) or not value or len(value)>400 or value!=value.strip() or '\\' in value or ':' in value
        or any(ord(c)<32 for c in value) or PurePosixPath(value).is_absolute()):raise ContextError('CONTEXT_PATH_INVALID')
    text=value.rstrip('/') if prefix else value
    if any(part in {'','.','..'} for part in text.split('/')):raise ContextError('CONTEXT_PATH_INVALID')
    return value

def permitted(path,prefixes):
    relative_path(path)
    parts=PurePosixPath(path).parts;name=parts[-1].lower()
    if (any(part.startswith('.') for part in parts) or name in {'id_rsa','id_ed25519','credentials','credentials.json','secrets.json'}
        or name.startswith(('secret.','secrets.')) or name.endswith(('.pem','.key','.p12','.pfx','.sqlite','.db'))):return False
    if PurePosixPath(path).suffix.lower() not in {'.md','.rst','.txt','.py','.go','.java','.kt','.sql','.json','.yaml','.yml','.ts','.tsx','.js','.jsx','.toml'}:return False
    return any(path.startswith(prefix) if prefix.endswith('/') else path==prefix for prefix in prefixes)

def check_text(value,limit=2000):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:raise ContextError('CONTEXT_DESCRIPTION_INVALID')
    return value

def requirement_texts(context):
    """승인된 부모 요구의 문자열만 인용 근거로 제공한다. 코드·문서는 사용자 요구로 승격하지 않는다."""
    parent=(context or {}).get('approved_parent')
    if not parent:return []
    result=[]
    def walk(value):
        if isinstance(value,str):result.append(value)
        elif isinstance(value,list):
            for item in value:walk(item)
        elif isinstance(value,dict):
            for item in value.values():walk(item)
    walk(parent['specification']);walk(parent['assigned_task'])
    return result
