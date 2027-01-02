"""REST에서 생략된 병합 커밋을 같은 PR의 읽기 전용 GraphQL 증거로 보완한다."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


class MergeProofError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


QUERY = '''query($owner:String!,$name:String!,$number:Int!){
  repository(owner:$owner,name:$name){nameWithOwner
    pullRequest(number:$number){number url merged mergedAt headRefOid baseRefName mergeCommit{oid}}
  }
}'''


def read_graphql(token, variables):
    """고정된 읽기 쿼리만 전송한다. 응답·오류에 인증값을 노출하지 않는다."""
    request = Request('https://api.github.com/graphql', method='POST',
        data=json.dumps({'query':QUERY,'variables':variables}).encode(),
        headers={'Authorization':'Bearer '+token,'Content-Type':'application/json',
                 'Accept':'application/vnd.github+json','User-Agent':'revest-harness-merge-proof'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=30) as response:
            raw = response.read(100_001)
        if len(raw)>100_000:
            raise MergeProofError('GITHUB_MERGE_PROOF_TOO_LARGE')
        value=json.loads(raw)
    except HTTPError as error:
        raise MergeProofError('GITHUB_MERGE_PROOF_HTTP_'+str(error.code)) from None
    except (URLError, OSError, TimeoutError):
        raise MergeProofError('GITHUB_MERGE_PROOF_UNAVAILABLE') from None
    except (ValueError, UnicodeError):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID') from None
    if not isinstance(value,dict) or value.get('errors'):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID')
    return value


def complete_merge_proof(repository, number, pr, token, *, fetch=None):
    """동일 저장소·PR·헤드·기준 브랜치·병합 시각이 일치할 때만 커밋을 추가한다.

    인자: repository는 owner/name, number는 PR 번호, pr은 REST 원문,
    token은 기존 인증값, fetch는 테스트용 읽기 조회 대역이다.
    반환: 원래 응답 또는 검증한 merge_commit_sha를 추가한 복사본.
    """
    if (not isinstance(repository,str) or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository)
        or type(number) is not int or number<=0 or not isinstance(pr,dict)):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID')
    if pr.get('merged') is not True:
        return pr
    existing=pr.get('merge_commit_sha')
    if isinstance(existing,str) and re.fullmatch('[a-f0-9]{40}',existing):
        return pr
    if existing not in (None,''):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID')
    head=pr.get('head') or {}; base=pr.get('base') or {}
    if (pr.get('number')!=number or pr.get('state')!='closed'
        or pr.get('html_url')!=f'https://github.com/{repository}/pull/{number}'
        or (head.get('repo') or {}).get('full_name')!=repository
        or (base.get('repo') or {}).get('full_name')!=repository
        or not isinstance(head.get('sha'),str) or not re.fullmatch('[a-f0-9]{40}',head['sha'])
        or not isinstance(base.get('ref'),str) or not base['ref']
        or not isinstance(pr.get('merged_at'),str) or not pr['merged_at']):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID')
    owner,name=repository.split('/')
    data=(fetch or read_graphql)(token,{'owner':owner,'name':name,'number':number})
    try:
        repo=data['data']['repository']; other=repo['pullRequest']; sha=other['mergeCommit']['oid']
        matches=(not data.get('errors') and repo['nameWithOwner']==repository
            and type(other['number']) is int and other['number']==number
            and other['url']==pr['html_url'] and other['merged'] is True
            and other['mergedAt']==pr['merged_at'] and other['headRefOid']==head['sha']
            and other['baseRefName']==base['ref'] and isinstance(sha,str)
            and re.fullmatch('[a-f0-9]{40}',sha))
    except (KeyError,TypeError,AttributeError):
        raise MergeProofError('GITHUB_MERGE_PROOF_INVALID') from None
    if not matches:
        raise MergeProofError('GITHUB_MERGE_PROOF_CHANGED')
    return {**pr,'merge_commit_sha':sha}
