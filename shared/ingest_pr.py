"""신뢰하는 기본 브랜치 코드로 PR 메타데이터를 수집한다. PR 코드와 댓글을 실행하지 않는다."""
import json
import re
from datetime import datetime, timezone
from urllib.request import Request, build_opener, HTTPRedirectHandler

from ingest_github import REPOSITORY, REPOSITORY_ID, OWNER_ID, positive, text, timestamp

ACTIONS = {
    'pull_request_target': {'opened','edited','closed','reopened','synchronize','ready_for_review','converted_to_draft','review_requested','review_request_removed'},
    'pull_request_review': {'submitted','edited','dismissed'},
    'pull_request_review_comment': {'created','edited','deleted'},
    'issue_comment': {'created','edited','deleted'},
    'workflow_dispatch': {'snapshot'}, 'local_snapshot': {'snapshot'},
}


def validate_repository(repo, env):
    """GitHub 실행 문맥과 저장소의 고정 ID가 모두 일치하는지 확인한다."""
    if (positive(repo['id']) != REPOSITORY_ID or positive(repo['owner']['id']) != OWNER_ID
        or repo['full_name'] != REPOSITORY or env['GITHUB_REPOSITORY'] != REPOSITORY
        or positive(env['GITHUB_REPOSITORY_ID']) != REPOSITORY_ID):
        raise ValueError('REPOSITORY_NOT_ALLOWED')


def event_number(payload, env):
    """허용 이벤트에서 PR 번호만 추출한다. 일반 Issue 댓글은 기존 수집기로 넘긴다."""
    kind = env['GITHUB_EVENT_NAME']
    if kind == 'issue_comment' and 'pull_request' not in payload.get('issue', {}):
        return None
    if kind not in ACTIONS or payload.get('action', 'snapshot') not in ACTIONS[kind]:
        raise ValueError('UNSUPPORTED_PR_EVENT')
    validate_repository(payload['repository'], env)
    if kind in {'workflow_dispatch','local_snapshot'}:
        return positive(payload['inputs']['pr_number'])
    if kind == 'issue_comment':
        return positive(payload['issue']['number'])
    return positive(payload['pull_request']['number'])


def sha(value):
    if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{40}', value):
        raise ValueError('INVALID_COMMIT_SHA')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api_getter(token):
    """인증값을 고정 GitHub API에만 보내는 읽기 전용 GET 함수를 만든다."""
    def get(path):
        if not path.startswith('/repos/' + REPOSITORY + '/'):
            raise ValueError('API_PATH_NOT_ALLOWED')
        request = Request('https://api.github.com' + path, headers={
            'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'harness-pr-metadata'})
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ValueError('GITHUB_RESPONSE_TOO_LARGE')
        return json.loads(raw)
    return get


def collect(get, number):
    """PR, 공개된 리뷰, 일반 댓글, 줄별 댓글을 페이지 끝까지 읽는다. 일부 수집은 성공 처리하지 않는다."""
    base = '/repos/' + REPOSITORY
    observed = datetime.now(timezone.utc)
    first = get(f'{base}/pulls/{number}')
    def pages(path):
        result = []
        for page in range(1, 21):
            rows = get(f'{base}/{path}?per_page=100&page={page}')
            if not isinstance(rows, list):
                raise ValueError('GITHUB_LIST_REQUIRED')
            result.extend(rows)
            if len(rows) < 100:
                return result
        raise ValueError('PR_PAGE_LIMIT_REVIEW_REQUIRED')
    reviews = pages(f'pulls/{number}/reviews')
    comments = [('discussion', c) for c in pages(f'issues/{number}/comments')]
    comments += [('review', c) for c in pages(f'pulls/{number}/comments')]
    last = get(f'{base}/pulls/{number}')
    identity = lambda p: (p['id'],p['updated_at'],p['head']['sha'],p['base']['sha'],p['state'],p['merged'],p['draft'])
    if identity(first) != identity(last):
        raise ValueError('PR_CHANGED_DURING_SNAPSHOT_RETRY')
    return dict(pr=last, reviews=reviews, comments=comments, observed_at=observed)


def normalize(payload, env, snapshot):
    """허용된 문맥을 확인하고 SQL용 자료를 만든다. 승인이나 실행 상태는 생성하지 않는다."""
    number = event_number(payload, env)
    if number is None:
        return None
    p, observed = snapshot['pr'], snapshot['observed_at']
    if positive(p['number']) != number or positive(p['base']['repo']['id']) != REPOSITORY_ID:
        raise ValueError('PR_IDENTITY_MISMATCH')
    kind, action = env['GITHUB_EVENT_NAME'], payload.get('action','snapshot')
    local = kind == 'local_snapshot'
    run = 0 if local else positive(env['GITHUB_RUN_ID'])
    if p['state'] not in {'open','closed'} or type(p['draft']) is not bool or type(p['merged']) is not bool:
        raise ValueError('PR_STATE_INVALID')
    if p['merged'] and (p['state'] != 'closed' or not p.get('merged_at')):
        raise ValueError('PR_MERGE_INVALID')
    common = dict(repository_id=REPOSITORY_ID, pr_number=number, observed_at=observed, source_event_run_id=run)
    row = dict(common, github_pr_id=positive(p['id']), title=text(p['title'],4096), body=text(p.get('body'),1_000_000),
        pr_state=p['state'], draft=p['draft'], merged=p['merged'],
        head_ref=text(p['head']['ref'],1024), head_sha=sha(p['head']['sha']),
        base_ref=text(p['base']['ref'],1024), base_sha=sha(p['base']['sha']),
        author_login=text(p['user']['login'],256), merged_by=text((p.get('merged_by') or {}).get('login'),256) or None,
        merged_at=timestamp(p['merged_at']) if p.get('merged_at') else None,
        closed_at=timestamp(p['closed_at']) if p.get('closed_at') else None,
        source_created_at=timestamp(p['created_at']),source_updated_at=timestamp(p['updated_at']))
    reviews = []
    for r in snapshot['reviews']:
        state = r['state'].upper()
        if state not in {'APPROVED','CHANGES_REQUESTED','COMMENTED','DISMISSED','PENDING'}:
            raise ValueError('REVIEW_STATE_INVALID')
        reviews.append(dict(common, github_review_id=positive(r['id']), author_login=text(r['user']['login'],256),
            body=text(r.get('body'),1_000_000),review_state=state,commit_sha=sha(r['commit_id']),
            submitted_at=timestamp(r['submitted_at']) if r.get('submitted_at') else None))
    comments = list(snapshot['comments'])
    # 삭제된 댓글은 현재 목록에서 사라지므로 이벤트의 삭제 표식도 함께 보관한다.
    if action == 'deleted' and kind in {'issue_comment','pull_request_review_comment'}:
        comments.append(('discussion' if kind=='issue_comment' else 'review',payload['comment']))
    normalized_comments = []
    for comment_kind,c in comments:
        if comment_kind not in {'discussion','review'}:
            raise ValueError('COMMENT_KIND_INVALID')
        deleted = (action=='deleted' and c['id']==payload.get('comment',{}).get('id')
            and comment_kind==('discussion' if kind=='issue_comment' else 'review'))
        normalized_comments.append(dict(common,comment_kind=comment_kind,github_comment_id=positive(c['id']),
            author_login=text(c['user']['login'],256),body=text(c.get('body'),1_000_000),
            source_created_at=timestamp(c['created_at']), source_updated_at=timestamp(c['updated_at']),
            deleted_at=observed if deleted else None))
    key = f'pr-local:{REPOSITORY_ID}:{number}:{observed.isoformat()}' if local else f'pr-actions:{REPOSITORY_ID}:{run}'
    audit=dict(action=action,number=number,sender=text(payload.get('sender',{}).get('login'),256),
        head_sha=row['head_sha'],state=row['pr_state'],draft=row['draft'],merged=row['merged'],
        title=row['title'],body=row['body'],
        review_states=[dict(id=r['github_review_id'],author=r['author_login'],state=r['review_state'],commit=r['commit_sha']) for r in reviews],
        comments=len(normalized_comments))
    # 편집 전후를 대조할 수 있도록 이벤트 대상의 본문도 감사 기록에 남긴다.
    # 인증값, 실행 환경, 임의 API URL이나 전체 원본 객체는 복사하지 않는다.
    for field in ('review','comment'):
        source=payload.get(field)
        if source:
            audit[field]=dict(id=positive(source['id']),body=text(source.get('body'),1_000_000),
                author=text((source.get('user') or {}).get('login'),256))
            if field=='review':audit[field]['state']=text(source.get('state'),64)
    return dict(pr=row,reviews=reviews,comments=normalized_comments,delivery_key=key,
        event_type=kind,event_action=action,workflow_run_id=None if local else run,
        workflow_run_attempt=None if local else positive(env['GITHUB_RUN_ATTEMPT']),
        payload=audit)


def upsert(cursor, table, row, keys):
    """수집 시작 시각으로 역순 도착을 차단한다. 확정 머지와 삭제 표식은 되돌리지 않는다."""
    from psycopg import sql
    columns = list(row)
    guard = ''
    if table == 'github_pull_request':
        guard = ' AND (NOT current.merged OR excluded.merged)'
    if table == 'github_pr_comment':
        guard = ' AND current.deleted_at IS NULL'
    query = sql.SQL('''INSERT INTO harness.{table} AS current ({columns}) VALUES ({values})
        ON CONFLICT ({keys}) DO UPDATE SET {updates},recorded_at=now()
        WHERE (excluded.observed_at,excluded.source_event_run_id) >= (current.observed_at,current.source_event_run_id)'''+guard).format(
        table=sql.Identifier(table),columns=sql.SQL(',').join(map(sql.Identifier,columns)),
        values=sql.SQL(',').join(sql.Placeholder() for _ in columns),keys=sql.SQL(',').join(map(sql.Identifier,keys)),
        updates=sql.SQL(',').join(sql.SQL('{}=excluded.{}').format(sql.Identifier(c),sql.Identifier(c)) for c in columns if c not in keys))
    cursor.execute(query,[row[c] for c in columns])


def ingest(connection, event):
    """감사 이벤트와 PR 표시 상태를 한 트랜잭션에 저장한다. 동일 Actions 재실행은 중복으로 처리한다."""
    from psycopg.types.json import Jsonb
    with connection.transaction():
        with connection.cursor() as c:
            c.execute('INSERT INTO harness.repository(github_repository_id,full_name) VALUES(%s,%s) ON CONFLICT DO NOTHING',(REPOSITORY_ID,REPOSITORY))
            c.execute('''INSERT INTO harness.github_pr_event(repository_id,pr_number,delivery_key,event_type,event_action,
                workflow_run_id,workflow_run_attempt,payload) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(delivery_key) DO NOTHING RETURNING event_id''',
                (REPOSITORY_ID,event['pr']['pr_number'],event['delivery_key'],event['event_type'],event['event_action'],
                 event['workflow_run_id'],event['workflow_run_attempt'],Jsonb(event['payload'])))
            if c.fetchone() is None:
                return 'DUPLICATE'
            upsert(c,'github_pull_request',event['pr'],['repository_id','pr_number'])
            for r in event['reviews']:
                upsert(c,'github_pr_review',r,['repository_id','github_review_id'])
            for r in event['comments']:
                upsert(c,'github_pr_comment',r,['repository_id','comment_kind','github_comment_id'])
    return 'STORED'
