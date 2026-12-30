"""상위 요약은 서버 템플릿으로 작성한다. 이슈 종료와 코드 실행은 제공하지 않는다."""
import hashlib
from .model import FeatureError,render_summary,label

def marker(record):
    return f"<!-- harness-feature:{record['repository_id']}:{record['parent_issue']}:{label(record['version'])}:R{record['report_number']}:{record['body_sha256']} -->"

def publish(store,api,repo_id,parent):
    snapshot=store.call('snapshot',repo_id,parent)
    if snapshot is None:return {'status':'NO_APPROVED_FEATURE'}
    body=render_summary(snapshot);hashed=hashlib.sha256(body.encode()).hexdigest()
    record=store.call('reserve_report',repo_id,parent,snapshot,body,hashed)
    expected=record['body']+'\n\n'+marker(record)
    def confirm(comment):
        identity=comment.get('id')
        if (type(identity) is not int or identity<1 or comment.get('body')!=expected
            or comment.get('html_url')!=f'https://github.com/{api.repo}/issues/{parent}#issuecomment-{identity}'
            or comment.get('issue_url')!=f'https://api.github.com/repos/{api.repo}/issues/{parent}'):
            raise FeatureError('FEATURE_REPORT_COMMENT_CHANGED')
        store.call('finish_report',repo_id,parent,record['version'],record['report_number'],'PUBLISHED',comment)
        return {'status':'PUBLISHED','comment_url':comment['html_url'],'report_number':record['report_number']}
    if record['status']=='PUBLISHED':return confirm(api.get_comment(record['comment']['id']))
    matches=[comment for comment in api.comments(parent) if marker(record) in (comment.get('body') or '')]
    if len(matches)>1:raise FeatureError('FEATURE_REPORT_DUPLICATE')
    if matches:return confirm(api.get_comment(matches[0]['id']))
    if not record.get('new_reservation'):raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY')
    try:return confirm(api.comment(parent,expected))
    except Exception:
        store.call('finish_report',repo_id,parent,record['version'],record['report_number'],'UNKNOWN',None)
        raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY') from None

def publish_all(store,api,repo_id):
    return [publish(store,api,repo_id,parent) for parent in store.call('parents',repo_id)]
