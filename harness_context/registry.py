"""서비스별 저장소 지도를 읽는다. 등록 설명은 모델 입력이며 실행 명령으로 사용하지 않는다."""
import json
from pathlib import Path
import re
from .contracts import ContextError,identifier,relative_path,check_text

DEFAULT_LIMITS={'max_file_bytes':262144,'max_read_lines':200,'max_read_bytes':32768,'max_bundle_bytes':262144,'max_search_files':500,'max_search_bytes':4194304,'max_results':20}

def load_registry(root):
    path=Path(root)/'context-projects.json'
    if not path.exists():return {'version':1,'projects':[],'limits':dict(DEFAULT_LIMITS)},None
    try:
        if path.is_symlink() or path.stat().st_size>262144:raise ContextError('CONTEXT_REGISTRY_INVALID')
        raw=path.read_bytes();value=json.loads(raw.decode('utf-8-sig'))
        if set(value)!={'version','projects','limits'} or type(value['version']) is not int or value['version']!=1:raise ContextError('CONTEXT_REGISTRY_INVALID')
        if set(value['limits'])!=set(DEFAULT_LIMITS) or any(type(n) is not int or n<1 for n in value['limits'].values()):raise ContextError('CONTEXT_LIMITS_INVALID')
        if not isinstance(value['projects'],list):raise ContextError('CONTEXT_REGISTRY_INVALID')
        projects=set();repositories=set()
        for project in value['projects']:
            if set(project)!={'id','description','repositories'}:raise ContextError('CONTEXT_PROJECT_INVALID')
            pid=identifier(project['id']);check_text(project['description'])
            if pid in projects:raise ContextError('CONTEXT_PROJECT_DUPLICATE')
            projects.add(pid);ids=set()
            if not isinstance(project['repositories'],list) or not project['repositories']:raise ContextError('CONTEXT_REPOSITORIES_REQUIRED')
            for entry in project['repositories']:
                expected={'id','repository','checkout','ref','description','owns','use_when','reference_paths','related'}
                if set(entry)!=expected:raise ContextError('CONTEXT_REPOSITORY_INVALID')
                name=identifier(entry['id'])
                if name in ids or entry['repository'] in repositories:raise ContextError('CONTEXT_REPOSITORY_DUPLICATE')
                ids.add(name);repositories.add(entry['repository'])
                if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',entry['repository']):raise ContextError('CONTEXT_REPOSITORY_INVALID')
                if not Path(entry['checkout']).is_absolute() or Path(entry['checkout']).is_symlink():raise ContextError('CONTEXT_CHECKOUT_INVALID')
                if not re.fullmatch(r'refs/heads/[A-Za-z0-9_./-]+',entry['ref']) or '..' in entry['ref']:raise ContextError('CONTEXT_REF_INVALID')
                for key in ['description','use_when']:check_text(entry[key])
                for key in ['owns','reference_paths']:
                    if not isinstance(entry[key],list) or not entry[key] or len(set(entry[key]))!=len(entry[key]):raise ContextError('CONTEXT_REPOSITORY_INVALID')
                    for item in entry[key]:relative_path(item,prefix=True) if key=='reference_paths' else check_text(item)
                if not isinstance(entry['related'],dict):raise ContextError('CONTEXT_RELATION_INVALID')
                for target,reason in entry['related'].items():identifier(target);check_text(reason)
            if any(target not in ids for entry in project['repositories'] for target in entry['related']):raise ContextError('CONTEXT_RELATION_UNKNOWN')
        import hashlib
        return value,hashlib.sha256(raw).hexdigest()
    except ContextError:raise
    except (OSError,ValueError,TypeError,KeyError):raise ContextError('CONTEXT_REGISTRY_INVALID') from None

def project_for(registry,repository):
    matches=[project for project in registry['projects'] if any(entry['repository']==repository for entry in project['repositories'])]
    if len(matches)>1:raise ContextError('CONTEXT_PROJECT_AMBIGUOUS')
    return matches[0] if matches else None
