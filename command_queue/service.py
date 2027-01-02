"""원문 접수, 중복 방지, 실행권과 후속 작업을 연결한다. 기존 Q93은 자동 접수하지 않는다."""
import hashlib
import json
import re
import threading
import uuid
from datetime import datetime,timezone
from pathlib import Path
from .contracts import Command,CommandError,Waiting,parse,instant,load_policy,validate_live_source,ACTIONS
from .store import Store
from .operations import Operations

def identity(*values):return str(uuid.uuid5(uuid.NAMESPACE_URL,'revest-harness-command:'+':'.join(map(str,values))))
def safe_error(error):
    value=str(error)
    return value if re.fullmatch('(?:COMMAND|SPEC|FEATURE|QUEUE|PR|APPROVAL|REVISION|ANALYSIS|IMPLEMENTATION|POST_MERGE|RESULT|REGISTRATION|SOURCE|TASK|GITHUB|REPORT|CODEX)_[A-Z0-9_]{1,100}',value) else 'COMMAND_OUTCOME_UNCONFIRMED_NO_AUTO_RETRY'

class Service:
    def __init__(self,root,*,store=None,api_factory=None,operations_factory=None,policy=None):
        self.root=Path(root);self.store=store or Store(root);self.policy=policy or load_policy(root)
        if api_factory is None:
            from feature_manager.runtime import api_for
            api_factory=lambda profile:api_for(self.root,profile)
        self.api_factory=api_factory;self.operations_factory=operations_factory or Operations
    def profiles(self):
        from task_registration.catalog import load_profile
        return [load_profile(self.root,name) for name in self.policy['profiles']]
    def scan(self,profile):
        repo=profile['repository_id'];events=self.store.call('events',repo,self.policy['activated_at'],100);counts={'observed':0,'enqueued':0,'ignored':0,'invalid':0}
        for event in events:
            counts['observed']+=1;kind=event['event_type'];payload=event['payload'];value=payload.get('issue' if kind=='issues' else 'comment')
            if kind not in {'issues','issue_comment'} or not isinstance(value,dict):counts['ignored']+=1
            elif event['event_action'] not in {'opened','created'}:counts['ignored']+=1
            elif value.get('user',{}).get('id')!=profile['approver']['id']:counts['ignored']+=1
            else:
                pending=None
                try:
                    if instant(value['created_at'])<instant(self.policy['activated_at']):counts['ignored']+=1
                    else:
                        command=parse(value.get('body'),issue=kind=='issues')
                        if command:
                            source_kind='ISSUE' if kind=='issues' else 'COMMENT';source_id=str(value['id']);number=event['issue_number']
                            source={'body':value.get('body'),'created_at':value['created_at'],'updated_at':value['updated_at'],'profile_id':profile['id']}
                            ident=identity(repo,source_kind,source_id)
                            pending=(repo,number,ident,source_kind,source_id,command.action,command.target,source,value['created_at'])
                        else:counts['ignored']+=1
                except (CommandError,KeyError,TypeError):counts['invalid']+=1
                # 저장 실패 시 원문 커서를 넘기지 않는다. 다음 조회에서 같은 원문을 다시 접수한다.
                if pending is not None:
                    self.store.call('enqueue',*pending);counts['enqueued']+=1
            self.store.call('ack',repo,event['event_id'])
        return counts
    def ancestry(self,request,profile,api):
        current=request;seen=set()
        for _ in range(24):
            key=current['command_id']
            if key in seen:raise CommandError('COMMAND_ANCESTRY_CYCLE')
            seen.add(key)
            validate_live_source(current,profile,api,self.policy['activated_at'])
            if current['source_kind']!='INTERNAL':return
            parent=self.store.call('get',profile['repository_id'],current['source'].get('parent_command'))
            permitted={'DONE','NEEDS_REVIEW','REJECTED'} if current['action']=='NOTICE' else {'DONE'}
            if not parent or parent['status'] not in permitted:raise Waiting('COMMAND_PARENT_NOT_COMPLETED')
            current=parent
        raise CommandError('COMMAND_ANCESTRY_LIMIT')
    def followups(self,request,next_steps):
        result=[]
        for index,value in enumerate(next_steps):
            action=value['action']
            if action not in ACTIONS:raise CommandError('COMMAND_FOLLOWUP_INVALID')
            number=value.get('issue_number') or request['issue_number'];source_id=f'{request["command_id"]}:{action}:{number}:{index}'
            result.append({'command_id':identity(request['repository_id'],'INTERNAL',source_id),'issue_number':number,
                'source_id':source_id,'action':action,'target':value.get('target',''),'parameters':value.get('parameters',{})})
        return result
    def process(self,profile):
        repo=profile['repository_id'];token=str(uuid.uuid4());owner=str(uuid.uuid4());request=self.store.call('claim',repo,token,owner,120)
        if request is None:return {'status':'IDLE'}
        lost=threading.Event();ended=threading.Event()
        def guard():
            if lost.is_set():raise CommandError('COMMAND_LEASE_LOST')
            self.store.call('assert',repo,request['command_id'],token)
            if not load_policy(self.root)['enabled']:raise CommandError('COMMAND_DISABLED_DURING_EXECUTION')
            self.ancestry(request,profile,api)
        def heartbeat():
            while not ended.wait(10):
                try:self.store.call('heartbeat',repo,request['command_id'],token,120)
                except Exception:lost.set();return
        thread=threading.Thread(target=heartbeat,daemon=True);thread.start();verified=False
        try:
            api=self.api_factory(profile)
            guard()
            if request['source_kind']!='INTERNAL':
                managed=self.store.call('issue',repo,request['issue_number'])
                if request['action'] not in {'PARENT_START','HELP'} and not managed:raise CommandError('COMMAND_ISSUE_NOT_MANAGED')
                if request['action']=='PARENT_START' and not managed:
                    from task_registration.service import list_jobs
                    if any(row.get('repository')==profile['repository'] and row.get('issue_number')==request['issue_number'] for row in list_jobs(self.root)):
                        raise CommandError('COMMAND_LEGACY_ISSUE_NOT_ADOPTED')
            verified=True
            if request['source_kind']=='INTERNAL':command=Command(request['action'],request['target'])
            else:command=parse(request['source']['body'],issue=request['source_kind']=='ISSUE')
            if request['action']=='HELP':result={'status':'HELP_READY','details':{'topic':request['target']},'next':[]}
            elif request['action']=='NOTICE':result=self.notice(request,api,guard)
            else:
                operation=self.operations_factory(self.root,self.store,profile,api,guard)
                result=operation.apply(request,command)
            guard();next_steps=result.pop('next',[])
            if request['action']!='NOTICE':next_steps.append({'action':'NOTICE','parameters':{'result':json.loads(json.dumps(result,ensure_ascii=False,default=str)),'command_action':request['action'],'target':request['target']}})
            result['followups']=self.followups(request,next_steps)
            self.store.call('finish',repo,request['command_id'],token,'DONE',result,None)
            return {'status':'DONE','command_id':request['command_id'],'action':request['action']}
        except Waiting as error:
            self.store.call('defer',repo,request['command_id'],token,str(error),30)
            return {'status':'WAITING','command_id':request['command_id'],'reason':str(error)}
        except Exception as error:
            code=safe_error(error)
            # 모델 또는 외부 쓰기를 시작한 뒤의 실패는 자동 재실행하지 않는다.
            status='NEEDS_REVIEW' if verified else 'REJECTED'
            failed={}
            if verified and request['action']!='NOTICE':
                details={'reason':code}
                from requirement_intake.contracts import SpecificationError
                if isinstance(error,SpecificationError) and error.context:details['validation']=error.context
                failed['followups']=self.followups(request,[{'action':'NOTICE','parameters':{'result':{'status':status,'details':details},'command_action':request['action'],'target':request['target']}}])
            try:self.store.call('finish',repo,request['command_id'],token,status,failed,code)
            except Exception:pass
            return {'status':status,'command_id':request['command_id'],'reason':code}
        finally:ended.set();thread.join(timeout=2)
    def notice(self,request,api,guard):
        from task_registration.service import write
        p=request['source']['parameters'];result=p['result'];action=p['command_action'];number=request['issue_number']
        marker='<!-- harness-command:'+request['source']['parent_command']+' -->'
        lines=['# 하네스 댓글 명령 처리 결과','',f'요청: `{action}`',f'결과: **{result["status"]}**','']
        details=result.get('details',{});target=p.get('target','')
        if result['status'] in {'NEEDS_REVIEW','REJECTED'}:
            lines+=['처리를 보류했습니다. 자동으로 모델이나 외부 쓰기를 다시 실행하지 않습니다.','사유: `'+details.get('reason','COMMAND_REVIEW_REQUIRED')+'`','관리자에서 실행 이력과 현재 원문을 확인해 복구해주세요.']
            if details.get('validation'):lines+=['검증 위치와 조건: `'+json.dumps(details['validation'],ensure_ascii=False,sort_keys=True)+'`']
        elif result['status']=='ALREADY_MANAGED':lines+=['이미 접수된 이슈입니다. 기존 제안과 현재 단계를 확인해주세요. 새 모델 호출은 하지 않았습니다.']
        elif action=='HELP':
            from .help import render_help
            lines=render_help(target,interval_seconds=self.policy['interval_seconds']).splitlines()
        elif action=='PARENT_START':lines+=['상위 작업으로 접수했습니다. 다음 요구사항 제안을 준비합니다.']
        elif action=='SPEC_PUBLISH':
            label=f'S{details.get("proposal_number",result.get("proposal_number")):02d}';lines+=[f'명세를 읽고 동의하면 `#하네스명세승인 {label}`을 새 댓글로 남겨주세요.',f'수정은 첫 줄에 `#하네스명세수정 {label}`, 다음 줄에 내용을 적어주세요.']
        elif action=='FEATURE_PROPOSE':lines+=['작업 범위와 의존 관계를 검토하고 `'+details.get('approval_command','화면에 표시된 F 승인 표식')+'`을 새 댓글로 남겨주세요.']
        elif action=='FEATURE_MATERIALIZE':lines+=['하위 이슈를 생성하고 연결했습니다. 선행 조건에 맞춰 각 하위의 요구사항 제안을 준비합니다.']
        elif action=='ANALYSIS_PUBLISH':lines+=['위 구현 분석안의 A 번호로 승인 또는 수정 댓글을 남겨주세요. 승인은 구현 시작과 별도입니다.']
        elif action=='ANALYSIS_ACCEPT':lines+=[f'구현을 시작하려면 `#하네스구현시작 {target}`을 새 댓글로 남겨주세요. 승인 범위 구현, 고정 테스트와 Draft PR 게시를 진행합니다.']
        elif action=='PR_PUBLISH':lines+=['Draft PR의 변경과 검증 결과를 검토한 뒤 GitHub에서 직접 머지해주세요.']
        elif action=='REPORT_REGENERATE':
            lines+=['보고서 검토 양식 '+details.get('revision_label','')+'을 검증하고 기존 Draft PR에 후속 커밋을 반영했습니다.',details.get('pr_url',''),'원 조사·승인·검증 이력은 보존했고 기존 구현 승인을 재사용하지 않았습니다.']
        elif action=='BEHAVIOR_GUIDE':
            binding=self.store.call('issue',request['repository_id'],number);folder=self.root/'.harness-runs'/binding['worktree']/'post-merge'
            guide=json.loads((folder/'guide.json').read_text());payload={'environment':'직접 확인한 환경','tested_revision':guide['source']['merge_sha'],
                'results':[{'case_id':c['id'],'outcome':'SKIP','evidence':'실제 확인 후 PASS, FAIL 또는 SKIP과 근거 작성'} for c in guide['guide']['checks']]}
            lines+=['실제로 확인한 뒤 다음 형식으로 새 댓글을 작성하세요. SKIP은 통과가 아닙니다.','```text','#하네스동작확인 V01',json.dumps(payload,ensure_ascii=False,indent=2),'```']
        elif action=='BEHAVIOR_RECORD':lines+=['모든 확인이 PASS라면 회고를 직접 작성하세요.','```text','#하네스회고 V01',json.dumps({'reflection':{'what_changed':'변경 결과와 판단','what_was_missed':'놓친 점','next_improvement':'다음 개선'}},ensure_ascii=False,indent=2),'```']
        elif action=='RETROSPECTIVE_RECORD':lines+=['실제 확인과 회고를 기록했습니다. 하위 이슈 종료는 GitHub에서 직접 진행해주세요.']
        elif action=='INTEGRATION_RECORD':lines+=['전체 통합 확인을 기록했습니다. 상위 이슈 종료는 GitHub에서 직접 진행해주세요.']
        lines+=['','관리자 화면은 상태 조회와 복구에 사용할 수 있습니다. 이슈 종료와 PR 머지는 개발자가 합니다.','',marker]
        body='\n'.join(lines);folder=self.root/'.harness-runs/command-notices';folder.mkdir(parents=True,exist_ok=True);path=folder/(request['command_id']+'.json')
        matches=[item for item in api.comments(number) if marker in (item.get('body') or '')]
        if len(matches)>1:raise CommandError('COMMAND_NOTICE_DUPLICATE')
        if matches:value=api.get_comment(matches[0]['id'])
        else:
            if path.exists():raise CommandError('COMMAND_NOTICE_UNKNOWN_NO_AUTO_RETRY')
            guard();write(path,{'status':'POSTING','body_sha256':hashlib.sha256(body.encode()).hexdigest()});value=api.comment(number,body)
        # 게시 응답만 믿지 않고 원문을 다시 읽는다. 같은 표식을 복제한 댓글도 성공으로 세지 않는다.
        value=api.get_comment(value['id']);user=value.get('user') or {};owner=api.repository().get('owner') or {}
        if (value.get('body')!=body or value.get('issue_url')!=f'https://api.github.com/repos/{api.repo}/issues/{number}'
            or value.get('html_url')!=f'https://github.com/{api.repo}/issues/{number}#issuecomment-{value["id"]}'
            or user.get('id')!=owner.get('id') or user.get('type')!='User' or value.get('minimized') is True
            or instant(value.get('created_at'))!=instant(value.get('updated_at'))):raise CommandError('COMMAND_NOTICE_CHANGED')
        write(path,{'status':'PUBLISHED','comment_id':value['id'],'comment_url':value['html_url']})
        return {'status':'NOTICE_PUBLISHED','comment_url':value['html_url'],'next':[]}
    def sweep(self,profile):
        """실제 머지를 관측한 뒤에만 다음 검토 단계로 연결한다. 머지 API는 없다."""
        repo=profile['repository_id'];api=self.api_factory(profile)
        for row in self.store.call('managed',repo):
            binding=row['binding'];issue=row['issue_number']
            if binding['role']!='CHILD' or not binding.get('worktree'):continue
            folder=self.root/'.harness-runs'/binding['worktree'];path=folder/'delivery/published.json'
            if not path.exists():continue
            published=json.loads(path.read_text());pr=api.pull(published['number'])
            if pr.get('merged') is not True or pr.get('head',{}).get('sha')!=published['head_sha']:continue
            parent_command=binding.get('pr_publish_command')
            if not parent_command:continue
            source_id=f'merged:{binding["worktree"]}:{published["head_sha"]}'
            source={'parent_command':parent_command,'parameters':{'pr_number':published['number']}}
            self.store.call('enqueue',repo,issue,identity(repo,'INTERNAL',source_id),'INTERNAL',source_id,'MERGE_SYNC','',source,None)
    def tick(self):
        if not self.policy['enabled']:return {'status':'DISABLED','profiles':[]}
        rows=[]
        for profile in self.profiles():
            scanned=self.scan(profile)
            sweep_error=None
            try:self.sweep(profile)
            except Exception as error:sweep_error=safe_error(error)
            rows.append({'profile_id':profile['id'],'scan':scanned,'merge_observation_error':sweep_error,'execution':self.process(profile)})
        return {'status':'TICK_FINISHED','profiles':rows,'checked_at':datetime.now(timezone.utc).isoformat()}
    def status(self):
        return {'policy':self.policy,'profiles':[{'profile_id':p['id'],'repository':p['repository'],'commands':self.store.call('list',p['repository_id'])} for p in self.profiles()]}
