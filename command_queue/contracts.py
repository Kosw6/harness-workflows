"""첫 줄 전체를 고정 명령과 비교한다. 모델로 승인 의도를 추측하지 않는다."""
from dataclasses import dataclass
from datetime import datetime
import json
import re

class CommandError(RuntimeError):pass
class Waiting(CommandError):pass

HEADERS={
 '#하네스도움말':('HELP',''),
 '#하네스상위':('PARENT_START',''),
 '#하네스명세제안':('SPEC_PROPOSE',''),
 '#하네스명세승인':('SPEC_ACCEPT','S'), '#하네스명세수정':('SPEC_REVISE','S'),
 '#하네스분해승인':('FEATURE_ACCEPT','F'), '#하네스분해수정':('FEATURE_REVISE','F'),
 '#하네스승인':('ANALYSIS_ACCEPT','A'), '#하네스수정':('ANALYSIS_REVISE','A'),
 '#하네스구현시작':('IMPLEMENT_START','A'),
 '#하네스보고서재생성':('REPORT_REGENERATE','A'),
 '#하네스동작확인계획':('BEHAVIOR_GUIDE',''),
 '#하네스동작확인':('BEHAVIOR_RECORD','V'), '#하네스회고':('RETROSPECTIVE_RECORD','V'),
 '#하네스통합확인':('INTEGRATION_RECORD','F'),
}
TEXT_ACTIONS={'SPEC_REVISE','FEATURE_REVISE','ANALYSIS_REVISE','REPORT_REGENERATE'}
JSON_ACTIONS={'BEHAVIOR_RECORD','RETROSPECTIVE_RECORD','INTEGRATION_RECORD'}
INTERNAL_ACTIONS={'SPEC_PUBLISH','FEATURE_PROPOSE','FEATURE_MATERIALIZE','CHILD_START',
 'TASK_REGISTER','ANALYSIS_GENERATE','ANALYSIS_PUBLISH','PR_PREPARE','PR_PUBLISH','MERGE_SYNC','NOTICE'}
ACTIONS={v[0] for v in HEADERS.values()}|INTERNAL_ACTIONS
HELP_TOPICS={'전체','상위','명세','분해','분석','구현','동작확인','회고','통합확인','보고서'}

@dataclass(frozen=True)
class Command:
    action:str
    target:str=''
    text:str=''
    data:dict|None=None

def parse(body,*,issue=False):
    if not isinstance(body,str) or len(body.encode())>60000:return None
    first,_,rest=body.partition('\n');first=first.rstrip('\r').strip()
    if not first.startswith('#하네스'):return None
    if first=='#하네스도움말' or first.startswith('#하네스도움말 '):
        if issue:return None
        parts=first.split(' ')
        if len(parts)>2 or (len(parts)==2 and parts[1] not in HELP_TOPICS and parts[1] not in HEADERS):
            raise CommandError('COMMAND_HELP_TOPIC_INVALID')
        if rest.strip():raise CommandError('COMMAND_EXTRA_TEXT')
        return Command('HELP',parts[1] if len(parts)==2 else '')
    for header,(action,prefix) in HEADERS.items():
        if not prefix:
            if first!=header:continue
            if issue:
                return Command(action) if action=='PARENT_START' else None
            if rest.strip():raise CommandError('COMMAND_EXTRA_TEXT')
            return Command(action)
        match=re.fullmatch(re.escape(header)+r' ('+prefix+r'[0-9]{2,6})',first)
        if not match:continue
        if issue:return None
        target=match[1];number=int(target[1:])
        if number<1 or target!=f'{prefix}{number:02d}':raise CommandError('COMMAND_TARGET_INVALID')
        if action in TEXT_ACTIONS:
            if not rest.strip() or len(rest.encode())>20000:raise CommandError('COMMAND_REVISION_TEXT_REQUIRED')
            return Command(action,target,rest.strip())
        if action in JSON_ACTIONS:
            if len(rest.encode())>16000:raise CommandError('COMMAND_INPUT_TOO_LARGE')
            try:data=json.loads(rest)
            except (ValueError,TypeError):raise CommandError('COMMAND_JSON_REQUIRED') from None
            if not isinstance(data,dict):raise CommandError('COMMAND_JSON_REQUIRED')
            return Command(action,target,data=data)
        if rest.strip():raise CommandError('COMMAND_APPROVAL_EXTRA_TEXT')
        return Command(action,target)
    raise CommandError('COMMAND_HEADER_INVALID')

def instant(value):
    try:
        result=datetime.fromisoformat(value.replace('Z','+00:00'))
        if result.tzinfo is None:raise ValueError()
        return result
    except (ValueError,TypeError,AttributeError):raise CommandError('COMMAND_SOURCE_TIME_INVALID') from None

def load_policy(root):
    from pathlib import Path
    path=Path(root)/'command-policy.json'
    if not path.exists():return {'version':1,'enabled':False,'interval_seconds':30,'profiles':[],'activated_at':'2099-01-01T00:00:00Z'}
    if path.is_symlink() or path.stat().st_size>8192:raise CommandError('COMMAND_POLICY_INVALID')
    value=json.loads(path.read_text(encoding='utf-8'))
    if (set(value)!={'version','enabled','interval_seconds','profiles','activated_at'} or value['version']!=1
        or type(value['enabled']) is not bool or type(value['interval_seconds']) is not int or not 10<=value['interval_seconds']<=3600
        or not isinstance(value['profiles'],list) or len(value['profiles'])>20
        or any(not isinstance(p,str) or not re.fullmatch('[a-z][a-z0-9-]{0,39}',p) for p in value['profiles'])
        or len(set(value['profiles']))!=len(value['profiles'])):raise CommandError('COMMAND_POLICY_INVALID')
    instant(value['activated_at']);return value

def validate_live_source(request,profile,api,activated_at):
    """실제 GitHub 작성자·원문·대상·시각을 확인한다. 내부 작업은 별도 하네스 검증을 거친다."""
    source=request['source'];issue=api.issue(request['issue_number']);repo=api.repository()
    if (repo.get('id')!=profile['repository_id'] or repo.get('full_name')!=profile['repository']
        or repo.get('owner',{}).get('id')!=profile['approver']['id'] or repo.get('private') is not profile['private_repository']
        or issue.get('number')!=request['issue_number'] or 'pull_request' in issue or issue.get('state')!='open'
        or issue.get('html_url')!=f'https://github.com/{profile["repository"]}/issues/{request["issue_number"]}'):
        raise CommandError('COMMAND_REPOSITORY_OR_ISSUE_CHANGED')
    if request['source_kind']=='INTERNAL':return issue
    if request['source_kind']=='ISSUE':
        original=issue
    else:
        original=api.get_comment(int(request['source_id']))
        if (original.get('issue_url')!=f'https://api.github.com/repos/{profile["repository"]}/issues/{request["issue_number"]}'
            or original.get('minimized') is True):raise CommandError('COMMAND_WRONG_COMMENT')
    user=original.get('user') or {}
    if user.get('id')!=profile['approver']['id'] or user.get('login')!=profile['approver']['login'] or user.get('type')!='User':
        raise CommandError('COMMAND_OWNER_REQUIRED')
    if str(original.get('id'))!=request['source_id'] or original.get('body')!=source['body']:raise CommandError('COMMAND_SOURCE_CHANGED')
    # 이슈 updated_at은 댓글 추가만으로도 바뀐다. 최초 opened 원문의 본문·ID·생성 시각을 대조한다.
    # 기존 이슈의 edited 이벤트는 scan에서 명령으로 접수하지 않는다.
    if request['source_kind']=='ISSUE':
        if instant(original['created_at'])!=instant(source['created_at']):raise CommandError('COMMAND_SOURCE_CHANGED')
    elif instant(original['created_at'])!=instant(original['updated_at']):raise CommandError('COMMAND_EDITED_COMMENT_REJECTED')
    if instant(original['created_at'])<instant(activated_at):raise CommandError('COMMAND_BEFORE_ACTIVATION')
    parsed=parse(original.get('body'),issue=request['source_kind']=='ISSUE')
    if not parsed or (parsed.action,parsed.target)!=(request['action'],request['target']):raise CommandError('COMMAND_SOURCE_CHANGED')
    return issue
