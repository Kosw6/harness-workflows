"""등록한 상위 기능만 갱신한다. 닫힌 이슈나 댓글 체크박스를 검증 증거로 세지 않는다."""
import json
import os
from feature_manager.api import API
from feature_manager.store import Store
from feature_manager.report import publish_all

def main():
    from .ingest_github import REPOSITORY,REPOSITORY_ID,OWNER_ID
    api=API(REPOSITORY,os.environ['GITHUB_TOKEN']);repo=api.repository()
    if repo['id']!=REPOSITORY_ID or repo['owner']['id']!=OWNER_ID or os.environ['GITHUB_REPOSITORY']!=REPOSITORY:
        raise ValueError('REPOSITORY_NOT_ALLOWED')
    result=publish_all(Store(),api,REPOSITORY_ID)
    print(json.dumps({'result':'FEATURE_REPORTS_CHECKED','projects':len(result),'statuses':[row['status'] for row in result],'code_started':False,'issues_closed':False}))
    return 0
if __name__=='__main__':raise SystemExit(main())
