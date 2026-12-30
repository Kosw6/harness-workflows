"""수동 Issue 대사. 실행 권한과 완료 단계를 해석하지 않는다."""
import json
import os
from feature_manager.api import API

def snapshot_issue(payload,env):
    import psycopg
    from . import ingest_github as old
    number=old.positive(payload['inputs']['issue_number'])
    api=API(old.REPOSITORY,env['GITHUB_TOKEN']);repo=api.repository();issue=api.issue(number)
    if 'pull_request' in issue:raise ValueError('ISSUE_SNAPSHOT_REQUIRES_ISSUE')
    frames=[(None,issue)]+[(comment,issue) for comment in api.comments(number)]
    dsn=old.validate_connection(env['HARNESS_NEON_INGEST_URL'])
    with psycopg.connect(dsn,connect_timeout=10) as connection:
        for comment,current in frames:
            kind='issue_comment' if comment else 'issues'
            source={'action':'created' if comment else 'edited','repository':repo,'issue':current}
            if comment:source['comment']=comment
            event=old.normalize(source,dict(env,GITHUB_EVENT_NAME=kind))
            event['delivery_key']+=':snapshot:'+('comment:'+str(comment['id']) if comment else 'issue:'+str(number))
            event['payload']['snapshot']=True
            old.ingest(connection,event)
    print(json.dumps({'result':'ISSUE_SNAPSHOT_STORED','number':number,'comments':len(frames)-1,'approvals_interpreted':False}))
    return 0
