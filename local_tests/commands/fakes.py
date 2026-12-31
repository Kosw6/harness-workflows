import copy
import json
from pathlib import Path
from command_queue.contracts import CommandError,Waiting
from command_queue.service import identity
from test_contracts import API,P,START

class Database:
    def __init__(self):self.requests={};self.managed={};self.events=[];self.cursor=0;self.calls=[];self.now=100
    def call(self,name,*args):
        self.calls.append((name,args))
        if name=='events':return [copy.deepcopy(e) for e in self.events if e['event_id']>self.cursor][:args[2]]
        if name=='ack':self.cursor=max(self.cursor,args[1]);return
        if name=='issue':return copy.deepcopy(self.managed.get(args[1]))
        if name=='bind':self.managed[args[1]]=copy.deepcopy(args[2]);return
        if name=='managed':return [{'issue_number':i,'binding':copy.deepcopy(v)} for i,v in self.managed.items()]
        if name=='get':return copy.deepcopy(self.requests.get(args[1]))
        if name=='list':return list(copy.deepcopy(self.requests).values())
        if name=='enqueue':
            repo,issue,ident,kind,source_id,action,target,source,created=args
            old=next((r for r in self.requests.values() if r['source_kind']==kind and r['source_id']==source_id),None)
            if old:
                if (old['action'],old['target'],old['source'])!=(action,target,source):raise CommandError('COMMAND_SOURCE_CHANGED')
                return copy.deepcopy(old)
            r={'command_id':ident,'repository_id':repo,'issue_number':issue,'source_kind':kind,'source_id':source_id,'action':action,'target':target,'source':copy.deepcopy(source),'status':'RECEIVED','available_at':0}
            self.requests[ident]=r;return copy.deepcopy(r)
        if name=='claim':
            repo,token,owner,ttl=args
            for r in self.requests.values():
                if r['status']=='RUNNING' and r['lease_until']<=self.now:r['status']='NEEDS_REVIEW'
            if any(r['status']=='RUNNING' for r in self.requests.values()):return None
            row=next((r for r in self.requests.values() if r['status'] in {'RECEIVED','WAITING'} and r['available_at']<=self.now),None)
            if not row:return None
            row.update(status='RUNNING',lease_token=token,lease_until=self.now+ttl);return copy.deepcopy(row)
        if name in {'assert','heartbeat','finish','defer'}:
            repo,ident,token,*rest=args;r=self.requests[ident]
            if r['status']!='RUNNING' or r['lease_token']!=token or r['lease_until']<=self.now:raise CommandError('COMMAND_LEASE_LOST')
            if name=='heartbeat':r['lease_until']=self.now+rest[0]
            elif name=='defer':r.update(status='WAITING',error_code=rest[0],available_at=self.now+rest[1])
            elif name=='finish':
                status,result,error=rest;r.update(status=status,result=copy.deepcopy(result),error_code=error)
                for f in result.get('followups',[]):self.call('enqueue',repo,f['issue_number'],f['command_id'],'INTERNAL',f['source_id'],f['action'],f['target'],{'parent_command':ident,'parameters':f['parameters']},None)
            return
        raise AssertionError(name)

class GitHub(API):
    def __init__(self):
        super().__init__();del self.comment
        self.comments_by_id={};self.posts=[];self.next=100
    def issue(self,n):
        value=copy.deepcopy(self.record);value.update(number=n,id=60+n,html_url=f'https://github.com/{self.repo}/issues/{n}');return value
    def get_comment(self,n):
        if n not in self.comments_by_id:raise CommandError('COMMAND_DELETED_COMMENT')
        return copy.deepcopy(self.comments_by_id[n])
    def comments(self,n):return [copy.deepcopy(c) for c in self.comments_by_id.values() if c['issue_url'].endswith('/'+str(n))]
    def comment(self,n,body):
        self.next+=1;c={'id':self.next,'body':body,'issue_url':f'https://api.github.com/repos/{self.repo}/issues/{n}',
            'html_url':f'https://github.com/{self.repo}/issues/{n}#issuecomment-{self.next}','created_at':'2026-12-31T01:00:00Z','updated_at':'2026-12-31T01:00:00Z','user':{'id':7,'login':'example','type':'User'}}
        self.comments_by_id[self.next]=c;self.posts.append(c);return copy.deepcopy(c)
    def user_comment(self,db,body,issue=6,author=7):
        c=self.comment(issue,body);self.posts.pop();self.comments_by_id[c['id']]['user']['id']=author;c['user']['id']=author
        db.events.append({'event_id':len(db.events)+1,'event_type':'issue_comment','event_action':'created','issue_number':issue,'payload':{'comment':c}})
        return c

def policy(root):
    value={'version':1,'enabled':True,'interval_seconds':30,'profiles':['sample'],'activated_at':START}
    Path(root,'command-policy.json').write_text(json.dumps(value),encoding='utf-8');return value

class FakeOperations:
    calls=[];model_calls=0;implementations=0;approved=False;fail_action=None
    def __init__(self,root,store,profile,api,guard):self.store=store;self.guard=guard
    def apply(self,r,c):
        self.guard();a=r['action'];type(self).calls.append(a)
        if a==self.fail_action:raise RuntimeError('postgres://secret-private-must-not-log')
        next=[];details={}
        if a=='PARENT_START':self.store.call('bind',44,r['issue_number'],{'role':'PARENT','intake_id':'intake-test'});next=[{'action':'SPEC_PROPOSE'}]
        elif a=='SPEC_PROPOSE':type(self).model_calls+=1;next=[{'action':'SPEC_PUBLISH'}]
        elif a=='SPEC_PUBLISH':return {'status':'SPEC_PROPOSED','proposal_number':1,'next':[]}
        elif a=='SPEC_ACCEPT':next=[{'action':'FEATURE_PROPOSE'}]
        elif a=='FEATURE_PROPOSE':type(self).model_calls+=1;details={'approval_command':'#하네스분해승인 F01'}
        elif a=='FEATURE_ACCEPT':next=[{'action':'FEATURE_MATERIALIZE'}]
        elif a=='FEATURE_MATERIALIZE':next=[{'action':'CHILD_START','issue_number':7,'parameters':{}}]
        elif a=='CHILD_START':self.store.call('bind',44,r['issue_number'],{'role':'CHILD','worktree':'task-example'});next=[]
        elif a=='ANALYSIS_ACCEPT':type(self).approved=True
        elif a=='IMPLEMENT_START':
            if not self.approved:raise CommandError('COMMAND_IMPLEMENTATION_APPROVAL_REQUIRED')
            type(self).implementations+=1;next=[{'action':'PR_PREPARE'}]
        elif a=='PR_PREPARE':next=[{'action':'PR_PUBLISH'}]
        return {'status':'COMPLETED','details':details,'next':next}
