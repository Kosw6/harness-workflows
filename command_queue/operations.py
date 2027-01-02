"""댓글을 기존 S/F/A 서비스의 고정 동작으로 매핑한다. 댓글의 셸 명령은 실행하지 않는다."""
import json
import uuid
from pathlib import Path
from .contracts import CommandError,Waiting

def step(action,*,issue=None,target='',**parameters):return {'action':action,'issue_number':issue,'target':target,'parameters':parameters}

class Guarded:
    def __init__(self,value,guard):self.value=value;self.guard=guard
    def __getattr__(self,name):
        value=getattr(self.value,name)
        if not callable(value) or name not in {'execute','preflight','comment','create_issue','link_child','link_dependency','call','execute'}:return value
        def call(*args,**kwargs):
            self.guard();result=value(*args,**kwargs);self.guard();return result
        return call

class Operations:
    def __init__(self,root,store,profile,api,guard):
        self.root=Path(root);self.store=store;self.profile=profile;self.api=Guarded(api,guard);self.guard=guard
    def binding(self,issue):
        value=self.store.call('issue',self.profile['repository_id'],issue)
        if not value:raise CommandError('COMMAND_ISSUE_NOT_MANAGED')
        return value
    def bind(self,issue,binding):self.guard();self.store.call('bind',self.profile['repository_id'],issue,binding)
    def intake(self):
        from requirement_intake.service import IntakeService,provider_factory
        outer=self
        class Provider:
            def execute(self,*args,**kwargs):
                state,_,folder=service._load(current_intake[0]);return Guarded(provider_factory(outer.root,Path(state['workspace']),folder),outer.guard).execute(*args,**kwargs)
        current_intake=[None];service=IntakeService(self.root,github=self.api,provider=Provider())
        # Provider는 각 생성 단계에서 고정한 intake만 사용한다.
        return service,current_intake
    def features(self):
        from feature_manager.service import Service
        from requirement_intake.service import provider_factory
        outer=self
        class Provider:
            def execute(self,*args,**kwargs):
                if kwargs.get('writable') is not False:raise CommandError('COMMAND_READ_ONLY_REQUIRED')
                state,_,_,_=service._parent(current_intake[0])
                folder=outer.root/'.harness-runs/command-models'/str(uuid.uuid4());folder.mkdir(parents=True)
                return Guarded(provider_factory(outer.root,Path(state['workspace']),folder),outer.guard).execute(*args,**kwargs)
        current_intake=[None];service=Service(self.root,api=self.api,provider=Provider())
        return service,current_intake
    def state(self,binding):
        if not binding.get('worktree'):raise CommandError('COMMAND_REGISTERED_TASK_REQUIRED')
        from task_registration.service import verify_worktree
        verify_worktree(self.root,binding['worktree'])
        return json.loads((self.root/'.harness-runs'/binding['worktree']/'state.json').read_text(encoding='utf-8'))
    def analysis_label(self,binding):
        from requirement_intake.service import trusted_imports
        trusted_imports(self.root)
        from approval_bridge.proposals import ProposalRegistry
        state=self.state(binding);folder=self.root/'.harness-runs'/binding['worktree']
        plan=json.loads((folder/'plan.json').read_text(encoding='utf-8'));raw=(folder/'plan.md').read_bytes()
        return ProposalRegistry(self.root).resolve(self.profile['repository'],state,plan,raw)['label']
    def task_action(self,binding,action,arguments=None):
        from task_queue.supervisor import Supervisor
        self.guard();args=['--worktree',str(self.root/binding['worktree']),action,*list(arguments or [])]
        code,result=Supervisor(self.root,max_seconds=1200).run(binding['worktree'],action,args)
        self.guard()
        if code:raise CommandError(result.get('reason') or 'COMMAND_TASK_ACTION_FAILED')
        return result
    def eligible(self,issue):
        from feature_manager.store import Store as FeaturesStore
        from feature_manager.runtime import new_context
        from feature_manager.model import FeatureError,LEVELS
        snapshot=FeaturesStore(self.root).call('child',self.profile['repository_id'],issue)
        if not snapshot:raise CommandError('COMMAND_APPROVED_CHILD_REQUIRED')
        row=next(r for r in snapshot['tasks'] if r['issue_number']==issue)
        # 첫 버전은 한 저장소의 구현 단위를 순서대로 시작해 기준 커밋 이동을 줄인다.
        if any(r['key']<row['key'] and LEVELS.get(r['phase'],0)<6 for r in snapshot['tasks']):raise Waiting('COMMAND_PREVIOUS_TASK_NOT_MERGED')
        try:new_context(self.root,self.profile,issue)
        except FeatureError as error:
            if str(error)=='FEATURE_DEPENDENCY_BLOCKED':raise Waiting('COMMAND_DEPENDENCY_WAITING') from None
            raise
        return snapshot,row
    def apply(self,request,command):
        action=request['action'];issue=request['issue_number'];params=request['source'].get('parameters',{})
        next_steps=[];result={}
        if action in {'PARENT_START','CHILD_START'}:
            old=self.store.call('issue',self.profile['repository_id'],issue)
            if old:return {'status':'ALREADY_MANAGED','next':[]}
            binding={'role':'PARENT','parent_issue':None,'feature_version':None,'profile_id':self.profile['id']}
            if action=='CHILD_START':
                snapshot,row=self.eligible(issue)
                if snapshot['parent_issue']!=params['parent_issue'] or snapshot['version']!=params['feature_version']:raise CommandError('COMMAND_FEATURE_CONTEXT_CHANGED')
                binding.update(role='CHILD',parent_issue=snapshot['parent_issue'],feature_version=snapshot['version'],task_key=row['key'])
            service,_=self.intake();self.guard()
            created=service.create({'profile_id':self.profile['id'],'issue_number':issue,'request_id':uuid.UUID(request['command_id']).hex})
            binding['intake_id']=created['intake_id'];self.bind(issue,binding)
            result={'status':'SPEC_READY','intake_id':created['intake_id']};next_steps=[step('SPEC_PROPOSE')]
        elif action in {'SPEC_PROPOSE','SPEC_REVISE','SPEC_ACCEPT','SPEC_PUBLISH'}:
            binding=self.binding(issue);service,current=self.intake();current[0]=binding['intake_id'];state=service.show(current[0])
            if action in {'SPEC_ACCEPT','SPEC_REVISE'}:
                if request['target']!=f'S{state["proposal_number"]:02d}':raise CommandError('COMMAND_SPEC_SUPERSEDED')
                self.guard();state=service.sync(current[0]);expected='SPEC_ACCEPTED' if action=='SPEC_ACCEPT' else 'SPEC_REVISION_REQUESTED'
                if state['status']!=expected:raise CommandError('COMMAND_SPEC_DECISION_NOT_APPLIED')
                if action=='SPEC_ACCEPT':next_steps=[step('FEATURE_PROPOSE' if binding['role']=='PARENT' else 'TASK_REGISTER',intake_id=current[0])]
                else:
                    if binding.get('worktree'):raise CommandError('COMMAND_SPEC_HAS_REGISTERED_TASK_REVIEW_REQUIRED')
                    next_steps=[step('SPEC_PROPOSE')]
            elif action=='SPEC_PUBLISH':
                self.guard();state=service.publish(current[0])
            else:
                if state['status'] not in {'SPEC_READY','SPEC_REVISION_REQUESTED'}:raise CommandError('COMMAND_SPEC_NOT_READY_FOR_NEW_PROPOSAL')
                state=service.propose(current[0]);next_steps=[step('SPEC_PUBLISH')]
            result={'status':state['status'],'intake_id':current[0],'proposal_number':state.get('proposal_number')}
        elif action in {'FEATURE_PROPOSE','FEATURE_REVISE','FEATURE_ACCEPT','FEATURE_MATERIALIZE'}:
            binding=self.binding(issue)
            if binding['role']!='PARENT':raise CommandError('COMMAND_PARENT_REQUIRED')
            service,current=self.features();current[0]=binding['intake_id']
            if action in {'FEATURE_ACCEPT','FEATURE_REVISE'}:
                value=service.show(self.profile['id'],issue)['proposal']
                if not value or request['target']!=f'F{value["version"]:02d}':raise CommandError('COMMAND_FEATURE_SUPERSEDED')
                if action=='FEATURE_REVISE':next_steps=[step('FEATURE_PROPOSE')];result={'status':'FEATURE_REVISION_REQUESTED'}
                else:
                    state=service.sync(self.profile['id'],issue)
                    if state['status']!='FEATURE_APPROVED':raise CommandError('COMMAND_FEATURE_APPROVAL_NOT_APPLIED')
                    next_steps=[step('FEATURE_MATERIALIZE',version=value['version'])];result=state
            elif action=='FEATURE_PROPOSE':
                expected=params.get('expected_specification')
                if expected is not None:
                    source=service._parent(current[0])[2]
                    actual={'label':source['specification_label'],'spec_sha256':source['parent_specification']['spec_sha256']}
                    if actual!=expected:raise CommandError('COMMAND_SPECIFICATION_CHANGED_BEFORE_RETRY')
                result=service.propose(current[0])
            else:
                self.guard();value=service.show(self.profile['id'],issue)['proposal']
                if value['version']!=params['version']:raise CommandError('COMMAND_FEATURE_SUPERSEDED')
                result=service.materialize(self.profile['id'],issue)
                snapshot=service.show(self.profile['id'],issue)['snapshot']
                next_steps=[step('CHILD_START',issue=row['issue_number'],parent_issue=issue,feature_version=snapshot['version']) for row in snapshot['tasks']]
        elif action=='TASK_REGISTER':
            binding=self.binding(issue);self.eligible(issue)
            if binding.get('worktree'):raise CommandError('COMMAND_TASK_ALREADY_REGISTERED')
            service,_=self.intake();registration=service.registration(binding['intake_id']);registration['request_id']=uuid.UUID(request['command_id']).hex
            from task_registration.service import Registrar
            self.guard();registered=Registrar(self.root).register(registration)
            binding['worktree']=registered['worktree'];self.bind(issue,binding)
            result={'status':'ISSUE_LINKED','worktree':registered['worktree']};next_steps=[step('ANALYSIS_GENERATE')]
        elif action in {'ANALYSIS_GENERATE','ANALYSIS_PUBLISH','ANALYSIS_ACCEPT','ANALYSIS_REVISE','IMPLEMENT_START','PR_PREPARE','PR_PUBLISH','MERGE_SYNC','BEHAVIOR_GUIDE','BEHAVIOR_RECORD','RETROSPECTIVE_RECORD'}:
            binding=self.binding(issue)
            if binding['role']!='CHILD':raise CommandError('COMMAND_CHILD_REQUIRED')
            if action in {'ANALYSIS_ACCEPT','ANALYSIS_REVISE','IMPLEMENT_START'} and self.analysis_label(binding)!=request['target']:raise CommandError('COMMAND_ANALYSIS_SUPERSEDED')
            if action=='ANALYSIS_GENERATE':result=self.task_action(binding,'analyze');next_steps=[step('ANALYSIS_PUBLISH')]
            elif action=='ANALYSIS_PUBLISH':result=self.task_action(binding,'publish-analysis')
            elif action=='ANALYSIS_ACCEPT':
                result=self.task_action(binding,'sync-approval',['--comment-id',request['source_id']])
                if result['status']!='APPROVED':raise CommandError('COMMAND_ANALYSIS_APPROVAL_NOT_APPLIED')
            elif action=='ANALYSIS_REVISE':
                self.task_action(binding,'sync-requests',['--comment-id',request['source_id']]);result=self.task_action(binding,'revise');next_steps=[step('ANALYSIS_PUBLISH')]
            elif action=='IMPLEMENT_START':
                state=self.state(binding)
                retry=self.root/'.harness-runs'/binding['worktree']/'implementation-retry.json'
                retry_ready=state['status']=='IMPLEMENTATION_FAILED' and retry.is_file() and json.loads(retry.read_text(encoding='utf-8')).get('status')=='READY'
                approved=state['status']=='APPROVED' and state.get('approval') and not state['approval'].get('consumed')
                if not approved and not retry_ready:raise CommandError('COMMAND_IMPLEMENTATION_APPROVAL_REQUIRED')
                result=self.task_action(binding,'implement');next_steps=[step('PR_PREPARE')]
            elif action=='PR_PREPARE':result=self.task_action(binding,'prepare-pr');next_steps=[step('PR_PUBLISH')]
            elif action=='PR_PUBLISH':
                result=self.task_action(binding,'publish-pr')
                published=json.loads((self.root/'.harness-runs'/binding['worktree']/'delivery/published.json').read_text())
                binding.update(pr_publish_command=request['command_id'],pr_number=published['number'],pr_head_sha=published['head_sha'],merge_observed=False);self.bind(issue,binding)
            elif action=='MERGE_SYNC':
                result=self.task_action(binding,'review-feedback');binding['merge_observed']=True;self.bind(issue,binding);next_steps=[step('BEHAVIOR_GUIDE')]
            elif action=='BEHAVIOR_GUIDE':result=self.task_action(binding,'post-merge-guide')
            else:
                folder=self.root/'.harness-runs'/binding['worktree']/'post-merge';guide=json.loads((folder/'guide.json').read_text(encoding='utf-8'))
                if request['target']!=guide['label']:raise CommandError('COMMAND_BEHAVIOR_GUIDE_CHANGED')
                payload=dict(command.data);payload.update(request_id=uuid.UUID(request['command_id']).hex,guide_sha256=guide['guide_sha256'])
                if action=='RETROSPECTIVE_RECORD':
                    pointer=json.loads((folder/'latest-behavior.json').read_text());payload['behavior_sha256']=pointer['sha256']
                result=self.task_action(binding,'record-behavior' if action=='BEHAVIOR_RECORD' else 'record-retrospective',['--payload-json',json.dumps(payload,ensure_ascii=False)])
        elif action=='REPORT_REGENERATE':
            binding=self.binding(issue)
            if binding['role']!='CHILD' or self.analysis_label(binding)!=request['target']:
                raise CommandError('REPORT_REVISION_CURRENT_CHILD_ANALYSIS_REQUIRED')
            from work_products.revision import Service as ReportRevision
            result=ReportRevision(self.root,self.profile,self.api,self.guard).run(request,binding,command)
            binding.update(pr_head_sha=result['head_sha'],report_revision=result['revision_label'],merge_observed=False)
            self.bind(issue,binding)
            result.pop('status',None)
            next_steps=[]
        elif action=='INTEGRATION_RECORD':
            binding=self.binding(issue)
            if binding['role']!='PARENT':raise CommandError('COMMAND_PARENT_REQUIRED')
            service,_=self.features();value=service.show(self.profile['id'],issue)['proposal']
            if request['target']!=f'F{value["version"]:02d}':raise CommandError('COMMAND_FEATURE_SUPERSEDED')
            result=service.integration(self.profile['id'],issue,command.data)
        else:raise CommandError('COMMAND_ACTION_NOT_IMPLEMENTED')
        return {'status':'COMPLETED','details':result,'next':next_steps}
