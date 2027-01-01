"""문제와 목표만 있는 이슈를 읽기 전용 명세 제안으로 구체화한다."""
import hashlib
import json
import re
import sys
import uuid
from datetime import datetime,timezone
from pathlib import Path

from task_registration.catalog import read_json,load_profile,relative_path
from task_registration.service import git,write
from .contracts import SpecificationError,digest,label,parse_command,validate,render,schema
from .store import RequirementStore,locked,policy
from .prompts import prompt
from .scope import resolve_scope,task_scope
from .workspace import prepare_workspace
from .execution_policy import model_timeout
from harness_context.contracts import ContextError,requirement_texts
from harness_context.resolver import ContextResolver,collect_reference_results

INTAKE=re.compile(r'^intake-[a-z0-9-]{1,70}$')


def profile_hash(profile):
    return hashlib.sha256(json.dumps(profile,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def trusted_imports(root):
    path=str(Path(root)/'engine-template')
    if path not in sys.path:sys.path.insert(1,path)


def github_factory(root,profile):
    trusted_imports(root)
    from approval_bridge.github import CommentGitHub
    return CommentGitHub(Path(profile['local_checkout']),profile['repository'])


def provider_factory(root,workspace,directory):
    trusted_imports(root)
    from approval_bridge.local_codex import IsolatedLocalCodex
    return IsolatedLocalCodex(workspace,directory)


def issue_view(issue):
    return {key:issue.get(key) for key in ['number','title','body','html_url']}


def comment_view(comment):
    return {key:comment.get(key) for key in ['id','body','html_url','issue_url','created_at','updated_at']}|{
        'user':{key:(comment.get('user') or {}).get(key) for key in ['id','login','type']},'minimized':bool(comment.get('minimized',False))}


def check_comment(comment,profile,number,after=None):
    value=comment_view(comment);owner=profile['approver'];repo=profile['repository'];user=value['user'];identity=value['id']
    if (type(identity) is not int or identity<1 or user['id']!=owner['id'] or type(user['id']) is not int
        or user['login']!=owner['login'] or user['type']!='User' or value['minimized']
        or value['issue_url']!=f'https://api.github.com/repos/{repo}/issues/{number}'
        or value['html_url']!=f'https://github.com/{repo}/issues/{number}#issuecomment-{identity}'
        or value['created_at']!=value['updated_at']):raise SpecificationError('SPEC_COMMENT_IDENTITY_INVALID')
    try:
        created=datetime.fromisoformat(value['created_at'].replace('Z','+00:00'))
        if created.tzinfo is None or (after and created<datetime.fromisoformat(after.replace('Z','+00:00'))):raise ValueError()
    except (ValueError,AttributeError):raise SpecificationError('SPEC_COMMENT_TIME_INVALID') from None
    return value


def proposal_body(record):
    body=record['markdown']+f"\n\n명세안 번호: **{label(record['spec_number'])}**\n명세 해시: `{record['spec_sha256']}`\n\n"+(
        f"확정 댓글: `#하네스명세승인 {label(record['spec_number'])}`\n"
        f"수정 댓글은 첫 줄에 `#하네스명세수정 {label(record['spec_number'])}`, 다음 줄부터 내용을 작성해주세요.\n"
        '명세 확정은 코드 수정 승인이 아닙니다. 구현은 A 분석안의 별도 승인 이후에만 가능합니다.\n\n')+f"<!-- revest-harness-spec:{record['spec_sha256']} -->"

    from approval_bridge.progress import for_specification
    progress=for_specification(record)
    return progress+'\n\n'+body if progress else body


def check_repository(github,profile,number):
    repo=github.repository();issue=github.issue(number)
    if (repo.get('id')!=profile['repository_id'] or repo.get('full_name')!=profile['repository']
        or repo.get('private') is not profile['private_repository'] or (repo.get('owner') or {}).get('id')!=profile['approver']['id']
        or (repo.get('owner') or {}).get('type')!='User'):raise SpecificationError('SPEC_REPOSITORY_MISMATCH')
    if (issue.get('number')!=number or 'pull_request' in issue or issue.get('state')!='open'
        or issue.get('html_url')!=f'https://github.com/{profile["repository"]}/issues/{number}'):
        raise SpecificationError('SPEC_OPEN_ISSUE_REQUIRED')
    if not isinstance(issue.get('title'),str) or not issue['title'].strip() or len(json.dumps(issue_view(issue),ensure_ascii=False).encode())>60_000:
        raise SpecificationError('SPEC_ISSUE_INVALID_OR_TOO_LARGE')
    return issue_view(issue)


class IntakeService:
    def __init__(self,root,*,github=None,store=None,provider=None,scope_reader=None,context_resolver=None):
        self.root=Path(root).resolve();self.directory=self.root/'.harness-runs/requirements'
        self.github_override=github;self.store=store or RequirementStore(root);self.provider_override=provider;self.local_only_test=store is not None
        # 기존 대역 테스트는 DB 없이 유지하고, 실서비스는 실행 등록부의 역할을 사용한다.
        self.scope_reader=scope_reader or (lambda state,profile:task_scope() if self.local_only_test else resolve_scope(self.root,state,profile))
        # 대역 테스트는 기존 자료만 사용한다. 실서비스와 명시적으로 주입한 테스트는 공통 문맥을 구성한다.
        self.context_resolver=context_resolver if context_resolver is not None else (None if self.local_only_test else ContextResolver(self.root))

    def _load(self,identity):
        if not isinstance(identity,str) or not INTAKE.fullmatch(identity):raise SpecificationError('SPEC_INTAKE_ID_INVALID')
        folder=self.directory/identity
        if folder.is_symlink() or folder.resolve().parent!=self.directory.resolve():raise SpecificationError('SPEC_INTAKE_PATH_INVALID')
        state=read_json(folder/'state.json');profile=load_profile(self.root,state['profile_id'])
        if state['intake_id']!=identity or state['profile_sha256']!=profile_hash(profile):raise SpecificationError('SPEC_PROFILE_CHANGED')
        return state,profile,folder

    def _github(self,profile):return self.github_override or github_factory(self.root,profile)

    def _context(self,state,profile):
        github=self._github(profile);issue=check_repository(github,profile,state['issue_number'])
        if digest(issue)!=state['issue_sha256']:raise SpecificationError('SPEC_ISSUE_CHANGED_NEW_INTAKE_REQUIRED')
        if git(Path(profile['local_checkout']),'rev-parse','--verify',profile['base_ref']+'^{commit}')!=state['base_commit']:
            raise SpecificationError('SPEC_BASE_CHANGED_NEW_INTAKE_REQUIRED')
        return github,issue

    def create(self,data):
        if (not isinstance(data,dict) or set(data)!={'profile_id','issue_number','request_id'}
            or type(data['issue_number']) is not int or not 1<=data['issue_number']<=2_147_483_647
            or not isinstance(data['request_id'],str) or not re.fullmatch('[a-f0-9]{32}',data['request_id'])):
            raise SpecificationError('SPEC_INTAKE_INPUT_INVALID')
        with locked(self.directory):
            request_path=self.directory/'requests'/f'{data["request_id"]}.json'
            if request_path.exists():
                old=read_json(request_path)
                if old['request']!=data:raise SpecificationError('SPEC_REQUEST_ID_REUSED')
                if old['status']!='CREATED':raise SpecificationError('SPEC_CREATE_INTERRUPTED')
                return self.show(old['intake_id'])
            profile=load_profile(self.root,data['profile_id'])
            if not profile['neon_ready'] and not self.local_only_test:raise SpecificationError('SPEC_REPOSITORY_NEON_REQUIRED')
            github=self._github(profile);issue=check_repository(github,profile,data['issue_number'])
            checkout=Path(profile['local_checkout']);base=git(checkout,'rev-parse','--verify',profile['base_ref']+'^{commit}')
            identity=f'intake-{profile["id"]}-i{data["issue_number"]}-{uuid.uuid4().hex[:10]}'
            workspace=self.root/'requirement-worktrees'/identity;workspace.parent.mkdir(exist_ok=True)
            record={'request':data,'intake_id':identity,'status':'PREPARING','started_at':datetime.now(timezone.utc).isoformat(),
                    'workspace':str(workspace),'base_commit':base,'model_started':False};write(request_path,record)
            stage='WORKTREE_PREPARATION'
            try:
                preparation=prepare_workspace(self.root,checkout,workspace,base)
                stage='STATE_COMMIT'
                state={'version':1,'progress_contract_version':2,'intake_id':identity,'profile_id':profile['id'],'repository':profile['repository'],
                    'repository_id':profile['repository_id'],'issue_number':data['issue_number'],'issue_url':issue['html_url'],
                    'issue_sha256':digest(issue),'issue':issue,'profile_sha256':profile_hash(profile),'base_commit':base,
                    'workspace':str(workspace),'status':'SPEC_READY','attempts':0,'proposal_number':None,'accepted_comment':None,
                    'generated_comments':[],'model_started':False,'model_completed':False,'model_call_status':'NOT_STARTED',
                    'model_started_at':None,'model_completed_at':None,'implementation_started':False}
                write(self.directory/identity/'state.json',state)
                write(request_path,record|{'status':'CREATED','workspace_preparation':preparation,'finished_at':datetime.now(timezone.utc).isoformat()})
            except Exception as error:
                code=str(error) if isinstance(error,SpecificationError) else 'SPEC_WORKSPACE_PREPARATION_UNCONFIRMED'
                write(request_path,record|{'status':'NEEDS_REVIEW','failure_stage':stage,'last_error':code,
                    'finished_at':datetime.now(timezone.utc).isoformat(),'automatic_retry':False})
                raise SpecificationError(code) from None
            return self.show(identity)

    def _workspace_snapshot(self,state):
        workspace=Path(state['workspace']).resolve();expected=(self.root/'requirement-worktrees'/state['intake_id']).resolve()
        if workspace!=expected or workspace.is_symlink() or git(workspace,'rev-parse','HEAD')!=state['base_commit']:
            raise SpecificationError('SPEC_WORKSPACE_CHANGED')
        names=git(workspace,'ls-files').splitlines();hashes={}
        for name in names:
            relative_path(name);target=workspace/name
            if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(workspace):raise SpecificationError('SPEC_WORKSPACE_FILE_INVALID')
            hashes[name]=hashlib.sha256(target.read_bytes()).hexdigest()
        return {'head':state['base_commit'],'status':git(workspace,'status','--porcelain','--untracked-files=all'),'files':hashes}

    def propose(self,identity):
        state,profile,folder=self._load(identity)
        with locked(folder):
            state,profile,folder=self._load(identity)
            if state['status'] not in {'SPEC_READY','SPEC_REVISION_REQUESTED'}:raise SpecificationError('SPEC_GENERATION_STATE_INVALID')
            if state['attempts']>=policy(self.root)['max_proposal_attempts']:raise SpecificationError('SPEC_ATTEMPT_LIMIT')
            specification_scope=self.scope_reader(state,profile)
            github,issue=self._context(state,profile);before=self._workspace_snapshot(state)
            if before['status']:raise SpecificationError('SPEC_WORKSPACE_NOT_CLEAN')
            feedback=[]
            from command_queue.help import is_help_comment
            for comment in github.comments(state['issue_number'],max_pages=10):
                if is_help_comment(comment.get('body')):continue
                if comment.get('id') in state['generated_comments']:continue
                if parse_command(comment.get('body')).action not in {'ignore','revise'}:continue
                try:value=check_comment(comment,profile,state['issue_number'])
                except SpecificationError:continue
                feedback.append(value)
            if len(feedback)>20 or sum(len(item['body'].encode()) for item in feedback)>40_000:raise SpecificationError('SPEC_FEEDBACK_TOO_LARGE')
            source={'issue':issue,'issue_url':state['issue_url'],'base_commit':state['base_commit'],'profile_sha256':state['profile_sha256'],'feedback':feedback}
            source['specification_scope']=specification_scope
            if state.get('progress_contract_version') in (1,2):source['progress_contract_version']=state['progress_contract_version']
            previous=read_json(folder/'draft.json')['document'] if (folder/'draft.json').exists() else None
            state.update(status='SPEC_GENERATING',attempts=state['attempts']+1,model_started=False,model_completed=False,
                         model_call_status='NOT_STARTED',model_started_at=None,model_completed_at=None,
                         last_error=None,last_error_detail=None,failure_stage=None)
            write(folder/'state.json',state)
            phase=folder/'model'/f'attempt-{state["attempts"]}';phase.mkdir(parents=True)
            available=[name for name in before['files'] if any(name.startswith(prefix) for prefix in profile['allowed_source_roots'])]
            failure_stage='PREPARE_CALL'
            try:
                context=None
                if self.context_resolver is not None:
                    failure_stage='CONTEXT_PREPARATION'
                    context=self.context_resolver.build(state,profile,specification_scope)
                    if context is not None:
                        source['context_bundle']=context;write(phase/'context-input.json',context)
                failure_stage='PREPARE_CALL'
                timeout=model_timeout(self.root,profile['analysis_timeout_seconds'])
                provider=self.provider_override or provider_factory(self.root,Path(state['workspace']),phase)
                # 로컬 CLI 호출 시도와 서버의 제안 검증을 구분한다. 유료 API 수신을 뜻하는 표시는 아니다.
                failure_stage='MODEL_CALL'
                state.update(model_started=True,model_call_status='CALLING',model_started_at=datetime.now(timezone.utc).isoformat(),model_timeout_seconds=timeout)
                write(folder/'state.json',state)
                document=provider.execute(prompt(source,available,profile['verification_tests'],previous),schema(work_products=True),
                    phase=f'requirements-{state["attempts"]}',writable=False,timeout=timeout)
                state.update(model_completed=True,model_call_status='RETURNED',model_completed_at=datetime.now(timezone.utc).isoformat())
                write(folder/'state.json',state)
                failure_stage='RESULT_VALIDATION'
                document=validate(document,[issue['title'],issue.get('body') or '',*[item['body'] for item in feedback],*requirement_texts(context)])
                failure_stage='SOURCE_RECHECK'
                if context is not None:
                    self.context_resolver.verify(context,state,profile,specification_scope)
                    # 공통 CLI로 반환한 결과를 원본과 대조한다. CLI 외 직접 파일 조회를 전부 추적한다고 주장하지 않는다.
                    reads=collect_reference_results(self.root,context,folder/f'requirements-{state["attempts"]}-events.jsonl')
                    write(phase/'reference-results.json',{'verified_results':reads,'coverage':'COMMON_REFERENCE_CLI_ONLY'})
                if self._workspace_snapshot(state)!=before:raise SpecificationError('SPEC_READ_ONLY_SOURCE_CHANGED')
                self._context(state,profile)
                if self.scope_reader(state,profile)!=specification_scope:raise SpecificationError('SPEC_SCOPE_CHANGED')
                for item in feedback:
                    if comment_view(github.get_comment(item['id']))!=item:raise SpecificationError('SPEC_FEEDBACK_CHANGED')
                markdown=render(document,source);content_hash=digest({'document':document,'markdown':markdown,'source':source})
                draft={'document':document,'markdown':markdown,'source':source,'spec_sha256':content_hash}
                write(phase/'candidate.json',draft);write(folder/'draft.json',draft)
                state.update(status='SPEC_DRAFT',proposal_number=None,accepted_comment=None,failure_stage=None);write(folder/'state.json',state)
            except Exception as error:
                code=('SPEC_'+str(error)) if isinstance(error,ContextError) else str(error) if isinstance(error,SpecificationError) else 'SPEC_MODEL_RESULT_UNCONFIRMED'
                context=error.context if isinstance(error,SpecificationError) else {}
                if failure_stage=='MODEL_CALL':state['model_call_status']='FAILED'
                state.update(status='SPEC_NEEDS_REVIEW',last_error=code,last_error_detail={'code':code,**context},failure_stage=failure_stage)
                write(folder/'state.json',state)
                raise SpecificationError(code,**context) from None
            return self.show(identity)

    def publish(self,identity):
        state,profile,folder=self._load(identity)
        with locked(folder):
            state,profile,folder=self._load(identity)
            if state['status'] not in {'SPEC_DRAFT','SPEC_PROPOSED','SPEC_NEEDS_CLARIFICATION','SPEC_PUBLICATION_UNCONFIRMED'}:
                raise SpecificationError('SPEC_PUBLICATION_STATE_INVALID')
            github,_=self._context(state,profile);draft=read_json(folder/'draft.json')
            if draft['source'].get('context_bundle') is not None:
                try:self.context_resolver.verify(draft['source']['context_bundle'],state,profile,draft['source']['specification_scope'])
                except ContextError as error:raise SpecificationError('SPEC_'+str(error)) from None
            for item in draft['source']['feedback']:
                if comment_view(github.get_comment(item['id']))!=item:raise SpecificationError('SPEC_FEEDBACK_CHANGED')
            if draft['spec_sha256']!=digest({key:draft[key] for key in ['document','markdown','source']}):raise SpecificationError('SPEC_DRAFT_CHANGED')
            record=self.store.execute('register',profile['repository_id'],state['issue_number'],identity,draft['spec_sha256'],
                draft['document'],draft['markdown'],draft['source'],profile['approver']['id'])
            if self.store.execute('latest',profile['repository_id'],state['issue_number'])!=record['spec_number']:raise SpecificationError('SPEC_SUPERSEDED')
            body=proposal_body(record);number=record['spec_number'];intent=folder/f'publication-{number}.json'
            matches=[c for c in github.comments(state['issue_number'],max_pages=10) if f'<!-- revest-harness-spec:{record["spec_sha256"]} -->' in (c.get('body') or '')]
            if len(matches)>1:raise SpecificationError('SPEC_DUPLICATE_PUBLICATION')
            if matches:comment=check_comment(matches[0],profile,state['issue_number'])
            else:
                if intent.exists():raise SpecificationError('SPEC_PUBLICATION_UNCONFIRMED_NO_AUTO_RETRY')
                write(intent,{'status':'POSTING','spec_sha256':record['spec_sha256'],'body_sha256':digest(body)})
                try:comment=check_comment(github.comment(state['issue_number'],body),profile,state['issue_number'])
                except Exception:
                    state.update(status='SPEC_PUBLICATION_UNCONFIRMED',proposal_number=number);write(folder/'state.json',state)
                    raise SpecificationError('SPEC_PUBLICATION_UNCONFIRMED_NO_AUTO_RETRY') from None
            if comment['body']!=body or comment_view(github.get_comment(comment['id']))!=comment:raise SpecificationError('SPEC_PUBLICATION_CHANGED')
            self.store.execute('publish',profile['repository_id'],state['issue_number'],number,comment,digest(body))
            write(folder/f'proposal-{number}.json',record|{'publication':comment})
            state.update(status='SPEC_NEEDS_CLARIFICATION' if any(q['blocking'] for q in draft['document']['open_questions']) else 'SPEC_PROPOSED',proposal_number=number)
            if comment['id'] not in state['generated_comments']:state['generated_comments'].append(comment['id'])
            write(folder/'state.json',state);write(intent,{'status':'PUBLISHED','comment_id':comment['id']})
            return self.show(identity)

    def sync(self,identity):
        state,profile,folder=self._load(identity)
        with locked(folder):
            state,profile,folder=self._load(identity);github,_=self._context(state,profile);number=state['proposal_number']
            if number is None:raise SpecificationError('SPEC_PUBLISHED_PROPOSAL_REQUIRED')
            record=self.store.execute('get',profile['repository_id'],state['issue_number'],number)
            if self.store.execute('latest',profile['repository_id'],state['issue_number'])!=number:raise SpecificationError('SPEC_SUPERSEDED')
            publication=record.get('publication')
            if not publication or comment_view(github.get_comment(publication['id']))!=publication:raise SpecificationError('SPEC_PUBLICATION_CHANGED')
            results=[]
            seen={item['comment_id'] for item in record.get('decisions',[])}
            revision_requested=any(item['decision']=='REVISE' for item in record.get('decisions',[]))
            for comment in sorted(github.comments(state['issue_number'],max_pages=10),key=lambda c:c['id']):
                command=parse_command(comment.get('body'))
                if command.target!=label(number) or command.action not in {'accept','revise'} or comment['id'] in state['generated_comments']:continue
                if comment['id'] in seen:continue
                try:value=check_comment(comment,profile,state['issue_number'],publication['created_at'])
                except SpecificationError:continue
                if command.action=='accept' and any(q['blocking'] for q in record['document']['open_questions']):
                    results.append({'comment_id':value['id'],'status':'SPEC_BLOCKING_QUESTIONS_REMAIN'});continue
                if command.action=='accept' and revision_requested:
                    results.append({'comment_id':value['id'],'status':'SPEC_REVISION_REQUIRES_NEW_VERSION'});continue
                if comment_view(github.get_comment(value['id']))!=value:raise SpecificationError('SPEC_DECISION_CHANGED')
                self.store.execute('decide',profile['repository_id'],state['issue_number'],number,
                    'ACCEPT' if command.action=='accept' else 'REVISE',value,profile['approver']['id'])
                state.update(status='SPEC_ACCEPTED' if command.action=='accept' else 'SPEC_REVISION_REQUESTED',
                             accepted_comment=value if command.action=='accept' else None)
                if command.action=='revise':revision_requested=True
                results.append({'comment_id':value['id'],'status':state['status']})
            current=self.store.execute('get',profile['repository_id'],state['issue_number'],number)
            recorded=current.get('decisions',[])
            if any(item['decision']=='REVISE' for item in recorded):
                state.update(status='SPEC_REVISION_REQUESTED',accepted_comment=None)
            elif any(item['decision']=='ACCEPT' for item in recorded):
                decision=next(item for item in reversed(recorded) if item['decision']=='ACCEPT')
                accepted=check_comment(github.get_comment(decision['comment_id']),profile,state['issue_number'],publication['created_at'])
                if accepted!=decision['evidence']:raise SpecificationError('SPEC_DECISION_CHANGED')
                state.update(status='SPEC_ACCEPTED',accepted_comment=accepted)
            write(folder/'state.json',state)
            from feature_manager.runtime import record_specification
            record_specification(self.root,state,profile)
            return self.show(identity)|{'decisions_checked':results}

    def show(self,identity):
        state,profile,folder=self._load(identity);draft=read_json(folder/'draft.json') if (folder/'draft.json').exists() else None
        return {key:state[key] for key in ['intake_id','profile_id','repository','issue_number','issue_url','status','attempts','proposal_number','implementation_started']}|{
            'markdown':draft['markdown'] if draft else '', 'spec_sha256':draft['spec_sha256'] if draft else None,
            'approval_command':f'#하네스명세승인 {label(state["proposal_number"])}' if state['proposal_number'] else None,
            'revision_command':f'#하네스명세수정 {label(state["proposal_number"])}' if state['proposal_number'] else None,
            **{key:state.get(key) for key in ['model_started','model_completed','model_call_status','model_started_at','model_completed_at','failure_stage','last_error','last_error_detail']}}

    def overview(self):
        from task_registration.catalog import profiles
        items=[]
        for path in sorted(self.directory.glob('intake-*/state.json')):
            state=read_json(path);items.append({key:state.get(key) for key in ['intake_id','repository','issue_number','status','proposal_number']})
        return {'profiles':profiles(self.root),'intakes':items,'required_for_new_tasks':policy(self.root)['required_for_new_tasks']}

    def registration(self,identity):
        from .binding import local_binding,validate_live
        state,profile,folder=self._load(identity);binding=local_binding(self.root,identity)
        draft=validate_live(self.root,binding,profile,state['issue_number'],self._github(profile),self.store)
        candidates=draft['document']['registration_candidates']
        if draft['source'].get('specification_scope',{}).get('level')=='PARENT':
            raise SpecificationError('SPEC_PARENT_REQUIRES_FEATURE_DECOMPOSITION')
        from work_products.registration import prepare
        scope=prepare(self.root,state,binding,draft)
        result={'profile_id':state['profile_id'],'issue_number':state['issue_number'],
                **scope,'request_id':uuid.uuid4().hex,'specification':binding}
        from task_registration.service import Registrar
        Registrar(self.root).preview(result)
        return result
