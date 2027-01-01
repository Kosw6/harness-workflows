"""F 입력 한도는 코드 수정 없이 설정 파일로 변경한다. null은 해당 검사 해제다."""
import json
from pathlib import Path
from .model import FeatureError

DEFAULTS={'version':1,'max_feedback_bytes':128*1024,'max_input_bytes':256*1024}

def load_input_policy(root):
    path=Path(root)/'feature-input-policy.json'
    if not path.exists():return dict(DEFAULTS)
    try:
        if path.is_symlink() or path.stat().st_size>8192:raise ValueError()
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        if set(value)!=set(DEFAULTS) or type(value['version']) is not int or value['version']!=1:raise ValueError()
        for key in ['max_feedback_bytes','max_input_bytes']:
            if value[key] is not None and (type(value[key]) is not int or value[key]<1):raise ValueError()
        return value
    except (OSError,ValueError,TypeError):raise FeatureError('FEATURE_INPUT_POLICY_INVALID') from None

def input_metrics(feedback,prompt,schema,policy):
    feedback_bytes=len(json.dumps(feedback,ensure_ascii=False).encode('utf-8'))
    prompt_bytes=len(prompt.encode('utf-8'));schema_bytes=len(json.dumps(schema,ensure_ascii=False).encode('utf-8'))
    return {'feedback_bytes':feedback_bytes,'prompt_bytes':prompt_bytes,'schema_bytes':schema_bytes,
        'input_bytes':prompt_bytes+schema_bytes,'policy':dict(policy)}

def enforce_input_policy(metrics):
    policy=metrics['policy']
    if policy['max_feedback_bytes'] is not None and metrics['feedback_bytes']>policy['max_feedback_bytes']:
        raise FeatureError('FEATURE_FEEDBACK_TOO_LARGE')
    if policy['max_input_bytes'] is not None and metrics['input_bytes']>policy['max_input_bytes']:
        raise FeatureError('FEATURE_INPUT_TOO_LARGE')
