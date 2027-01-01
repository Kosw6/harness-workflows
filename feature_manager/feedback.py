"""확정 S 이후의 개발자 의견만 선택한다. AI 제안과 제어 댓글은 입력에 재복제하지 않는다."""
from datetime import datetime
import re
from .model import FeatureError,label
from command_queue.contracts import parse,CommandError
from command_queue.help import is_help_comment

AUTOMATED_MARKERS={
    'revest-harness-spec':('## 하네스 전체 진행도','# 요구사항 제안'),
    'harness-command':('# 하네스 댓글 명령 처리 결과',),
    'harness-feature-plan':('# 상위 기능 작업 분해 제안',),
    'harness-feature':('# 상위 기능 진행 요약',),
    'revest-harness-progress':('## 하네스 전체 진행도',),
    'revest-harness':('## 하네스 전체 진행도','# 하네스','# 구현','## 구현'),
}

def instant(value):
    try:
        value=datetime.fromisoformat(value.replace('Z','+00:00'))
        if value.tzinfo is None:raise ValueError()
        return value
    except (TypeError,ValueError,AttributeError):raise FeatureError('FEATURE_FEEDBACK_TIME_INVALID') from None

def snapshot(comment):
    return {key:comment.get(key) for key in ['id','body','html_url','issue_url','created_at','updated_at']}|{
        'user':{key:(comment.get('user') or {}).get(key) for key in ['id','login','type']},'minimized':bool(comment.get('minimized',False))}

def automated(body):
    if is_help_comment(body):return True
    first=body.split('\n',1)[0].rstrip('\r')
    return any(first.startswith(headings) and re.search(r'<!-- '+re.escape(marker)+r':[^>]*-->\s*$',body)
               for marker,headings in AUTOMATED_MARKERS.items())

def select_feedback(comments,profile,parent,approval,*,generated_ids=(),feature_version=None):
    if not isinstance(approval,dict) or type(approval.get('id')) is not int:raise FeatureError('FEATURE_APPROVAL_ANCHOR_REQUIRED')
    after=instant(approval.get('created_at'));anchor_id=approval['id'];owner=profile['approver'];repo=profile['repository']
    included=[];excluded=[];seen={}
    def skip(comment,reason):excluded.append({'id':comment.get('id'),'reason':reason})
    for item in comments:
        if not isinstance(item,dict):raise FeatureError('FEATURE_FEEDBACK_SHAPE_INVALID')
        user=item.get('user') or {};body=item.get('body')
        if user.get('id')!=owner['id']:skip(item,'OTHER_AUTHOR');continue
        if not isinstance(body,str) or not body.strip():skip(item,'EMPTY_BODY');continue
        if item.get('id') in generated_ids or automated(body):skip(item,'AUTOMATED');continue
        try:command=parse(body)
        except CommandError:skip(item,'INVALID_CONTROL_COMMAND');continue
        if command is not None:
            if command.action!='FEATURE_REVISE':skip(item,'CONTROL_COMMAND');continue
            if feature_version is None or command.target!=label(feature_version):skip(item,'STALE_FEATURE_REVISION');continue
        try:created=instant(item.get('created_at'));updated=instant(item.get('updated_at'))
        except FeatureError:skip(item,'INVALID_TIME');continue
        identity=item.get('id')
        if type(identity) is not int or identity<1:skip(item,'INVALID_ID');continue
        if created<after or (created==after and identity<=anchor_id):skip(item,'BEFORE_SPEC_APPROVAL');continue
        if (user.get('login')!=owner['login'] or user.get('type')!='User' or item.get('minimized') is True
            or created!=updated or item.get('issue_url')!=f'https://api.github.com/repos/{repo}/issues/{parent}'
            or item.get('html_url')!=f'https://github.com/{repo}/issues/{parent}#issuecomment-{identity}'):
            skip(item,'INVALID_COMMENT_IDENTITY');continue
        value=snapshot(item)
        if identity in seen:
            if seen[identity]!=value:raise FeatureError('FEATURE_FEEDBACK_CHANGED')
            skip(item,'DUPLICATE');continue
        seen[identity]=value
        included.append({'evidence':value,'text':command.text if command else body,'kind':'FEATURE_REVISION' if command else 'DEVELOPER_FEEDBACK'})
    included.sort(key=lambda row:(instant(row['evidence']['created_at']),row['evidence']['id']))
    return {'feedback':[row['text'] for row in included],'evidence':[row['evidence'] for row in included],
        'selection':{'approval_comment_id':anchor_id,'after':approval['created_at'],'included_ids':[row['evidence']['id'] for row in included],
                     'excluded':excluded,'included_count':len(included),'excluded_count':len(excluded)}}

def verify_feedback(evidence,api):
    for item in evidence:
        if snapshot(api.get_comment(item['id']))!=item:raise FeatureError('FEATURE_FEEDBACK_CHANGED')
