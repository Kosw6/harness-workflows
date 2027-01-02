"""고정된 API와 요약 댓글 갱신만 허용한다. 이슈 종료와 PR 머지 API는 제공하지 않는다."""
import json
import re
from urllib.request import Request,build_opener,HTTPRedirectHandler
from urllib.error import HTTPError,URLError
from .model import FeatureError

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class API:
    def __init__(self,repo,token):
        if not re.fullmatch('[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repo):raise FeatureError('FEATURE_REPOSITORY_INVALID')
        self.repo=repo;self.token=token
    def request(self,method,path,payload=None,missing_ok=False):
        if path!='/repos/'+self.repo and not path.startswith('/repos/'+self.repo+'/'):raise FeatureError('FEATURE_API_SCOPE_REJECTED')
        suffix=path[len('/repos/'+self.repo):]
        if method=='POST' and not re.fullmatch(r'/issues|/issues/[1-9][0-9]*/(?:comments|sub_issues|dependencies/blocked_by)',suffix):raise FeatureError('FEATURE_API_WRITE_NOT_ALLOWED')
        if method=='PATCH':
            comment=(re.fullmatch(r'/issues/comments/[1-9][0-9]*',suffix) and isinstance(payload,dict)
                and set(payload)=={'body'} and isinstance(payload['body'],str))
            report_pr=(re.fullmatch(r'/pulls/[1-9][0-9]*',suffix) and isinstance(payload,dict)
                and set(payload)=={'title','body'} and all(isinstance(v,str) for v in payload.values()))
            if not comment and not report_pr:raise FeatureError('FEATURE_API_WRITE_NOT_ALLOWED')
        if method not in {'GET','POST','PATCH'}:raise FeatureError('FEATURE_API_METHOD_NOT_ALLOWED')
        request=Request('https://api.github.com'+path,method=method,data=json.dumps(payload,ensure_ascii=False).encode() if payload is not None else None,
            headers={'Accept':'application/vnd.github+json','Content-Type':'application/json','User-Agent':'harness-workflows',
                'Authorization':'Bearer '+self.token,'X-GitHub-Api-Version':'2026-03-10'})
        try:
            with build_opener(NoRedirect()).open(request,timeout=30) as response:raw=response.read(4_000_001)
            if len(raw)>4_000_000:raise FeatureError('FEATURE_API_RESPONSE_TOO_LARGE')
            return json.loads(raw) if raw else {}
        except HTTPError as error:
            if missing_ok and error.code==404:return None
            raise FeatureError('FEATURE_GITHUB_HTTP_'+str(error.code)) from None
        except (URLError,OSError,TimeoutError):raise FeatureError('FEATURE_GITHUB_UNKNOWN_NO_AUTO_RETRY') from None
    def repository(self):return self.request('GET','/repos/'+self.repo)
    def issue(self,number):return self.request('GET',f'/repos/{self.repo}/issues/{number}')
    def pages(self,path):
        rows=[]
        for page in range(1,11):
            batch=self.request('GET','/repos/'+self.repo+path+('&' if '?' in path else '?')+f'per_page=100&page={page}')
            if not isinstance(batch,list):raise FeatureError('FEATURE_API_LIST_REQUIRED')
            rows.extend(batch)
            if len(batch)<100:return rows
        raise FeatureError('FEATURE_PAGE_LIMIT_REVIEW_REQUIRED')
    def comments(self,number,**kwargs):return self.pages(f'/issues/{number}/comments')
    def get_comment(self,identity):return self.request('GET',f'/repos/{self.repo}/issues/comments/{identity}')
    def comment(self,number,body):return self.request('POST',f'/repos/{self.repo}/issues/{number}/comments',{'body':body})
    def update_comment(self,identity,body):return self.request('PATCH',f'/repos/{self.repo}/issues/comments/{identity}',{'body':body})
    def create_issue(self,title,body):return self.request('POST',f'/repos/{self.repo}/issues',{'title':title,'body':body})
    def all_issues(self):return self.pages('/issues?state=all')
    def link_child(self,parent,identity):return self.request('POST',f'/repos/{self.repo}/issues/{parent}/sub_issues',{'sub_issue_id':identity})
    def link_dependency(self,child,identity):return self.request('POST',f'/repos/{self.repo}/issues/{child}/dependencies/blocked_by',{'issue_id':identity})
    def pull(self,number):return self.request('GET',f'/repos/{self.repo}/pulls/{number}')
