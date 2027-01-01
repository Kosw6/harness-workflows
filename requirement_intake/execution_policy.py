"""승인 프로필과 별도로 명세 생성의 대기 시간만 조절한다. 실행 권한은 확장하지 않는다."""
import json
from pathlib import Path
from .contracts import SpecificationError

def model_timeout(root,profile_timeout):
    path=Path(root)/'requirements-execution-policy.json'
    if not path.exists():return profile_timeout
    try:
        if path.is_symlink() or path.stat().st_size>8192:raise ValueError()
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        if set(value)!={'version','model_timeout_seconds'} or type(value['version']) is not int or value['version']!=1:raise ValueError()
        timeout=value['model_timeout_seconds']
        if timeout is None:return profile_timeout
        if type(timeout) is not int or not 30<=timeout<=1800:raise ValueError()
        return timeout
    except (OSError,ValueError,TypeError):raise SpecificationError('SPEC_EXECUTION_POLICY_INVALID') from None
