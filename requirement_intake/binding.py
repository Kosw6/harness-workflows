"""확정 명세를 다음 작업과 분석안에 묶는다. 명세 변경은 기존 승인의 재사용을 막는다."""
import json
from pathlib import Path
from task_registration.catalog import read_json,load_profile
from .contracts import SpecificationError,digest,label,parse_command
from .store import RequirementStore,policy
from .service import INTAKE,profile_hash,comment_view,check_comment,check_repository,proposal_body


def local_binding(root,identity):
    if not isinstance(identity,str) or not INTAKE.fullmatch(identity):raise SpecificationError('SPEC_INTAKE_ID_INVALID')
    folder=Path(root)/'.harness-runs/requirements'/identity
    state=read_json(folder/'state.json')
    if state['intake_id']!=identity or state['status']!='SPEC_ACCEPTED' or not state.get('accepted_comment'):
        raise SpecificationError('SPECIFICATION_APPROVAL_REQUIRED')
    record=read_json(folder/f'proposal-{state["proposal_number"]}.json')
    if (record['intake_id']!=identity or record['spec_sha256']!=digest({key:record[key] for key in ['document','markdown','source']})
        or record['source']['profile_sha256']!=state['profile_sha256'] or record['source']['base_commit']!=state['base_commit']
        or digest(record['source']['issue'])!=state['issue_sha256']):raise SpecificationError('SPEC_LOCAL_DOCUMENT_CHANGED')
    return {'intake_id':identity,'spec_number':state['proposal_number'],'spec_sha256':record['spec_sha256'],
        'acceptance_comment_id':state['accepted_comment']['id'],'acceptance_comment_sha256':digest(state['accepted_comment']),
        'profile_sha256':state['profile_sha256'],'base_commit':state['base_commit'],'issue_sha256':state['issue_sha256']}


def validate_local(root,binding,profile,issue,base):
    if not isinstance(binding,dict) or local_binding(root,binding.get('intake_id'))!=binding:
        raise SpecificationError('SPEC_BINDING_CHANGED')
    state=read_json(Path(root)/'.harness-runs/requirements'/binding['intake_id']/'state.json')
    if (state['profile_id']!=profile['id'] or state['repository_id']!=profile['repository_id'] or state['issue_number']!=issue
        or binding['profile_sha256']!=profile_hash(profile) or binding['base_commit']!=base):raise SpecificationError('SPEC_REGISTRATION_SCOPE_CHANGED')
    return state


def validate_live(root,binding,profile,issue,github,store=None):
    state=validate_local(root,binding,profile,issue,binding['base_commit']);store=store or RequirementStore(root)
    original=check_repository(github,profile,issue)
    if digest(original)!=binding['issue_sha256']:raise SpecificationError('SPEC_ISSUE_CHANGED_NEW_INTAKE_REQUIRED')
    number=binding['spec_number'];record=store.execute('get',profile['repository_id'],issue,number)
    if not record or record['intake_id']!=binding['intake_id'] or record['spec_sha256']!=binding['spec_sha256']:
        raise SpecificationError('SPEC_REGISTRY_BINDING_CHANGED')
    if store.execute('latest',profile['repository_id'],issue)!=number:raise SpecificationError('SPEC_SUPERSEDED')
    local=read_json(Path(root)/'.harness-runs/requirements'/binding['intake_id']/f'proposal-{number}.json')
    if any(record[key]!=local[key] for key in ['document','markdown','source']):raise SpecificationError('SPEC_REGISTRY_DOCUMENT_CHANGED')
    publication=record.get('publication')
    if not publication or publication['body']!=proposal_body(record) or comment_view(github.get_comment(publication['id']))!=publication:
        raise SpecificationError('SPEC_PUBLICATION_CHANGED')
    if any(question['blocking'] for question in record['document']['open_questions']):raise SpecificationError('SPEC_BLOCKING_QUESTIONS_REMAIN')
    accepted=check_comment(github.get_comment(binding['acceptance_comment_id']),profile,issue,publication['created_at'])
    command=parse_command(accepted['body'])
    if (command.action!='accept' or command.target!=label(number) or digest(accepted)!=binding['acceptance_comment_sha256']
        or accepted!=state['accepted_comment']):raise SpecificationError('SPEC_ACCEPTANCE_CHANGED')
    if not any(item['decision']=='ACCEPT' and item['evidence']==accepted for item in record.get('decisions',[])):
        raise SpecificationError('SPEC_ACCEPTANCE_NOT_REGISTERED')
    if any(item['decision']=='REVISE' for item in record.get('decisions',[])):raise SpecificationError('SPEC_REVISION_REQUIRES_NEW_VERSION')
    for comment in github.comments(issue,max_pages=10):
        command=parse_command(comment.get('body'))
        if command.action!='revise' or command.target!=label(number) or comment.get('id')==publication['id']:continue
        try:check_comment(comment,profile,issue,publication['created_at'])
        except SpecificationError:continue
        raise SpecificationError('SPEC_REVISION_PENDING')
    for comment in record['source']['feedback']:
        if comment_view(github.get_comment(comment['id']))!=comment:raise SpecificationError('SPEC_FEEDBACK_CHANGED')
    return record


def required_binding(root,data,profile,base,github=None,store=None):
    binding=data.get('specification')
    if not binding:
        if policy(root)['required_for_new_tasks']:raise SpecificationError('SPECIFICATION_APPROVAL_REQUIRED')
        return None
    validate_local(root,binding,profile,data['issue_number'],base)
    if github is not None:validate_live(root,binding,profile,data['issue_number'],github,store)
    return binding


def context_for_harness(harness):
    if harness.manifest.get('specification_contract_version')!=1:return None
    try:
        binding=harness.manifest['specification'];profile=read_json(harness.store.directory/'profile.json')
        record=validate_live(harness.root.parent,binding,profile,harness.status()['issue']['number'],harness.github,
                             getattr(harness,'specification_store',None))
        result={'label':label(binding['spec_number']),'spec_sha256':binding['spec_sha256'],
                'summary':record['document']['summary'],'document':record['document'],
                'approval_url':f"https://github.com/{profile['repository']}/issues/{harness.status()['issue']['number']}#issuecomment-{binding['acceptance_comment_id']}"}
        reference=record['source'].get('context_bundle')
        if reference is not None:
            from harness_context.resolver import ContextResolver
            from harness_context.contracts import ContextError
            try:
                from .service import IntakeService
                state,_,_=IntakeService(harness.root.parent)._load(binding['intake_id'])
                ContextResolver(harness.root.parent).verify(reference,state,profile,record['source']['specification_scope'])
            except ContextError as error:raise SpecificationError('SPEC_'+str(error)) from None
            result['reference_context']=reference
            result['reference_guidance']=REFERENCE_GUIDANCE
        return result
    except SpecificationError as error:
        from harness.state import HarnessError
        raise HarnessError(str(error)) from None


def add_context(plan,context):
    if context is None:return plan
    if 'specification_context' in plan:raise SpecificationError('SPEC_MODEL_SUPPLIED_CONTEXT')
    return plan|{'specification_context':context}


def prompt_context(context):
    return '\n<accepted_specification>\n'+json.dumps(context,ensure_ascii=False)+'\n</accepted_specification>\n확정 명세의 성공 및 실패 동작과 완료 조건에 맞춰 구현 계획을 작성한다.\n'+(REFERENCE_GUIDANCE if context.get('reference_context') is not None else '')


REFERENCE_GUIDANCE='''서버가 연결한 reference_context의 프로젝트 지도와 고정 커밋을 필요한 경우 참고한다.
reference_command 인자 배열 뒤에 list, files --repository ID, search --repository ID --query 문자열,
read --repository ID --path 상대경로 --start 시작행 --end 마지막행을 붙여 등록된 자료를 로컬 읽기 전용으로 조회할 수 있다.
이는 등록된 공통 조회 CLI를 통한 자료 읽기만 허용한다. 원본 프로젝트로 이동하거나 다른 저장소를 수정·실행하거나 외부 API와 DB를 조회하지 않는다.
참고 저장소 접근은 affected_files와 개발자 승인 범위를 확대하지 않는다. 근거에는 repository, revision, path와 sha256을 남긴다.
'''
