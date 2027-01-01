"""같은 F의 진행 요약 댓글 하나를 갱신하고, 각 본문의 이력은 DB에 보존한다."""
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
    def valid(comment,body):
        identity=comment.get('id')
        if (type(identity) is not int or identity<1 or comment.get('body')!=body
            or comment.get('html_url')!=f'https://github.com/{api.repo}/issues/{parent}#issuecomment-{identity}'
            or comment.get('issue_url')!=f'https://api.github.com/repos/{api.repo}/issues/{parent}'
            or comment.get('minimized') is True):
            raise FeatureError('FEATURE_REPORT_COMMENT_CHANGED')
    def confirm(comment,change):
        valid(comment,expected)
        store.call('finish_report',repo_id,parent,record['version'],record['report_number'],'PUBLISHED',comment)
        return {'status':'PUBLISHED','comment_url':comment['html_url'],'report_number':record['report_number'],'change':change}
    if record['status']=='PUBLISHED':return confirm(api.get_comment(record['comment']['id']),'UNCHANGED')
    if 'previous_report' not in record:raise FeatureError('FEATURE_REPORT_MIGRATION_REQUIRED')
    previous=record['previous_report']
    if previous is not None:
        # DB가 고정한 직전 게시 기록만 갱신 대상으로 삼는다. 이슈의 임의 댓글을 고르지 않는다.
        if (previous.get('repository_id')!=repo_id or previous.get('parent_issue')!=parent
            or previous.get('version')!=record['version'] or previous.get('status')!='PUBLISHED'
            or not isinstance(previous.get('comment'),dict)):
            raise FeatureError('FEATURE_REPORT_TARGET_INVALID')
        identity=previous['comment'].get('id')
        if type(identity) is not int or identity<1:raise FeatureError('FEATURE_REPORT_TARGET_INVALID')
        current=api.get_comment(identity)
        if current.get('id')!=identity:raise FeatureError('FEATURE_REPORT_COMMENT_CHANGED')
        if current.get('body')==expected:
            return confirm(current,'RECONCILED')
        if not record.get('new_reservation'):
            raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY')
        valid(current,previous['body']+'\n\n'+marker(previous))
        # 사람이 수정했거나 게시자가 달라진 댓글은 덮어쓰지 않는다.
        for key in ['id','body','html_url','issue_url','created_at','updated_at']:
            if current.get(key)!=previous['comment'].get(key):raise FeatureError('FEATURE_REPORT_COMMENT_CHANGED')
        if any((current.get('user') or {}).get(key)!=(previous['comment'].get('user') or {}).get(key)
               for key in ['id','type','login']):
            raise FeatureError('FEATURE_REPORT_COMMENT_CHANGED')
        try:
            api.update_comment(identity,expected)
            return confirm(api.get_comment(identity),'UPDATED')
        except Exception:
            store.call('finish_report',repo_id,parent,record['version'],record['report_number'],'UNKNOWN',None)
            raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY') from None
    matches=[comment for comment in api.comments(parent) if marker(record) in (comment.get('body') or '')]
    if len(matches)>1:raise FeatureError('FEATURE_REPORT_DUPLICATE')
    if matches:return confirm(api.get_comment(matches[0]['id']),'RECONCILED')
    if not record.get('new_reservation'):raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY')
    try:
        posted=api.comment(parent,expected)
        return confirm(api.get_comment(posted['id']),'CREATED')
    except Exception:
        store.call('finish_report',repo_id,parent,record['version'],record['report_number'],'UNKNOWN',None)
        raise FeatureError('FEATURE_REPORT_UNKNOWN_NO_AUTO_RETRY') from None

def publish_all(store,api,repo_id):
    return [publish(store,api,repo_id,parent) for parent in store.call('parents',repo_id)]
