"""기존 하네스에 붙이는 실행 경계. 모델은 의존성이나 완료 여부를 결정하지 않는다."""
import json
from pathlib import Path
from .model import FeatureError,aggregate,digest,LEVELS,label
from .store import Store
from .api import API
from .report import publish

def enabled(root):
    path=Path(root)/'feature-policy.json'
    return path.exists() and json.loads(path.read_text(encoding='utf-8')).get('enabled') is True

def api_for(root,profile):
    from requirement_intake.service import github_factory
    source=github_factory(root,profile)
    return API(profile['repository'],source._credential())

def verify_project(root,profile,snapshot,store,api):
    from requirement_intake.binding import validate_live
    from requirement_intake.service import check_comment,comment_view
    source=snapshot['source'];binding=source['parent_specification']
    try:validate_live(root,binding,profile,snapshot['parent_issue'],api)
    except Exception:raise FeatureError('FEATURE_PARENT_SPECIFICATION_CHANGED') from None
    record=store.call('get',profile['repository_id'],snapshot['parent_issue'],snapshot['version'])
    latest=store.call('get',profile['repository_id'],snapshot['parent_issue'],None)
    if not latest or latest['version']!=snapshot['version']:raise FeatureError('FEATURE_SUPERSEDED_REVIEW_REQUIRED')
    if record['source']!=source or digest({'source':record['source'],'plan':record['plan']})!=snapshot['plan_sha256']:
        raise FeatureError('FEATURE_PLAN_CHANGED')
    from .service import proposal_body
    if record['publication']['body']!=proposal_body(record):raise FeatureError('FEATURE_PUBLICATION_CHANGED')
    for key in ['publication','approval']:
        current=check_comment(api.get_comment(record[key]['id']),profile,snapshot['parent_issue'])
        if current!=record[key]:raise FeatureError('FEATURE_APPROVAL_OR_PUBLICATION_CHANGED')
    if (record['approval']['body'] or '').strip()!='#하네스분해승인 '+label(snapshot['version']):raise FeatureError('FEATURE_EXACT_OWNER_APPROVAL_REQUIRED')
    from .command_revisions import revision_pending
    if revision_pending(profile,snapshot['parent_issue'],record,api):raise FeatureError('FEATURE_REVISION_PENDING')
    return record

def dependencies(snapshot,key,api):
    summary=aggregate(snapshot);row=next((row for row in summary['rows'] if row['key']==key),None)
    if not row or row['blocked_by'] or row.get('stale'):raise FeatureError('FEATURE_DEPENDENCY_BLOCKED')
    children=api.pages(f"/issues/{snapshot['parent_issue']}/sub_issues")
    if not any(item.get('number')==row['issue_number'] for item in children):raise FeatureError('FEATURE_PARENT_RELATION_CHANGED')
    lookup={item['key']:item for item in snapshot['tasks']}
    native=api.pages(f"/issues/{row['issue_number']}/dependencies/blocked_by")
    if {item['number'] for item in native}!={lookup[dep['task']]['issue_number'] for dep in row['definition']['depends_on']}:
        raise FeatureError('FEATURE_DEPENDENCY_RELATION_CHANGED')
    for dep in row['definition']['depends_on']:
        prior=lookup[dep['task']];proof=prior['proof'];number=proof.get('pr_number')
        if type(number) is not int or not proof.get('head_sha'):raise FeatureError('FEATURE_DEPENDENCY_PROOF_REQUIRED')
        current=api.pull(number)
        if current.get('merged') is not True or current.get('head',{}).get('sha')!=proof['head_sha']:
            raise FeatureError('FEATURE_DEPENDENCY_CHANGED')
    return row

def new_context(root,profile,issue,*,store=None,api=None):
    if not enabled(root):return None
    store=store or Store(root);snapshot=store.call('child',profile['repository_id'],issue)
    if snapshot is None:return None
    api=api or api_for(root,profile);verify_project(root,profile,snapshot,store,api)
    row=next(row for row in snapshot['tasks'] if row['issue_number']==issue);dependencies(snapshot,row['key'],api)
    return {'parent_issue':snapshot['parent_issue'],'version':snapshot['version'],'plan_sha256':snapshot['plan_sha256'],
        'task_key':row['key'],'criteria':row['definition']['criteria'],'parent_specification_sha256':snapshot['source']['parent_specification']['spec_sha256']}

def guard(harness,*,store=None,api=None):
    context=harness.manifest.get('feature_context')
    if not context:return
    from task_registration.catalog import read_json
    from harness.state import HarnessError
    root=harness.root.parent;profile=read_json(harness.store.directory/'profile.json')
    try:
        store=store or Store(root)
        current=new_context(root,profile,harness.status()['issue']['number'],store=store,api=api)
        if current!=context:raise FeatureError('FEATURE_CONTEXT_CHANGED')
        snapshot=store.call('child',profile['repository_id'],harness.status()['issue']['number'])
        row=next(row for row in snapshot['tasks'] if row['key']==context['task_key'])
        if row.get('execution_task_id') and row['execution_task_id']!=harness.root.name:raise FeatureError('FEATURE_EXECUTION_SELECTION_REQUIRED')
    except FeatureError as error:raise HarnessError(str(error)) from None

def record(harness,phase,pr=None):
    """검증된 서버 이벤트만 기록한다. 표시 실패는 구현 결과를 덮어쓰지 않는다."""
    if not getattr(harness,'manifest',{}).get('feature_context'):return
    from harness.state import write_json,file_hash
    from task_registration.catalog import read_json
    root=harness.root.parent;state=harness.status();context=harness.manifest['feature_context']
    try:
        if phase not in LEVELS:raise FeatureError('FEATURE_PHASE_INVALID')
        level=LEVELS[phase]
        proof={'phase':phase,'plan_sha256':state['plan_sha256'],'state_sha256':digest(state),'context_plan_sha256':context['plan_sha256'],
            'spec_sha256':(harness.manifest.get('specification') or {}).get('spec_sha256')}
        if level>=2 and not state.get('approval'):raise FeatureError('FEATURE_APPROVAL_PROOF_REQUIRED')
        if level>=4:
            result=harness._capture_result(state)
            if result['totals']['failures'] or result['totals']['errors'] or not result['totals']['passed']:raise FeatureError('FEATURE_VERIFICATION_REQUIRED')
            proof['verification_sha256']=digest(result)
        profile=read_json(harness.store.directory/'profile.json');api=api_for(root,profile)
        if level>=5:
            binding=read_json(harness.store.directory/'delivery/published.json')
            current=api.pull(binding['number'])
            if binding['run_id']!=state['run_id'] or binding['plan_sha256']!=state['plan_sha256'] or current['head']['sha']!=binding['head_sha']:
                raise FeatureError('FEATURE_PR_CHANGED')
            proof.update(pr_number=binding['number'],head_sha=binding['head_sha'])
            if binding.get('report_revision'):
                from work_products.revision import verify_current
                proof['report_review_view']=verify_current(harness)
            if level>=6 and current.get('merged') is not True:raise FeatureError('FEATURE_MERGE_REQUIRED')
        if level>=7:
            if not current.get('merge_commit_sha'):
                from harness_context.merge_proof import complete_merge_proof
                current=complete_merge_proof(profile['repository'],binding['number'],current,api.token)
            behavior=harness._latest_post_merge('behavior')
            if not behavior or not all(item['outcome']=='PASS' for item in behavior['request']['results']):raise FeatureError('FEATURE_BEHAVIOR_REQUIRED')
            if behavior['request']['tested_revision']!=current.get('merge_commit_sha'):raise FeatureError('FEATURE_TESTED_REVISION_CHANGED')
            proof['behavior_sha256']=behavior['sha256']
        if level>=8:
            retrospective=harness._latest_post_merge('retrospective')
            if not retrospective or retrospective['request']['behavior_sha256']!=behavior['sha256']:raise FeatureError('FEATURE_RETROSPECTIVE_REQUIRED')
            proof['retrospective_sha256']=retrospective['sha256']
        store=Store(root);snapshot=store.call('child',profile['repository_id'],state['issue']['number'])
        if not snapshot or snapshot['version']!=context['version'] or snapshot['plan_sha256']!=context['plan_sha256']:raise FeatureError('FEATURE_CONTEXT_CHANGED')
        store.call('phase',profile['repository_id'],state['issue']['number'],harness.root.name,state['run_id'],phase,proof)
        result=publish(store,api,profile['repository_id'],context['parent_issue'])
        write_json(harness.store.directory/'feature-progress-sync.json',result)
    except Exception:
        try:write_json(harness.store.directory/'feature-progress-sync.json',{'status':'NEEDS_REVIEW','phase':phase})
        except OSError:pass

def record_specification(root,state,profile):
    if not enabled(root):return
    from task_registration.service import write
    try:
        store=Store(root);snapshot=store.call('child',profile['repository_id'],state['issue_number'])
        if snapshot is None:return
        phase='SPEC_CONFIRMED' if state['status']=='SPEC_ACCEPTED' else 'SPECIFICATION_REVIEW'
        spec_sha=None
        if phase=='SPEC_CONFIRMED':
            from requirement_intake.binding import local_binding
            spec_sha=local_binding(root,state['intake_id'])['spec_sha256']
            current=next(item for item in snapshot['tasks'] if item['issue_number']==state['issue_number'])
            if LEVELS.get(current['phase'],0)>=1 and current['proof'].get('spec_sha256')==spec_sha:return
        store.call('phase',profile['repository_id'],state['issue_number'],None,None,phase,{'intake_id':state['intake_id'],'status':state['status'],'spec_number':state['proposal_number'],'spec_sha256':spec_sha,'context_plan_sha256':snapshot['plan_sha256']})
        result=publish(store,api_for(root,profile),profile['repository_id'],snapshot['parent_issue'])
        write(Path(root)/'.harness-runs/features/spec-sync'/f'{state["intake_id"]}.json',result)
    except Exception:
        try:write(Path(root)/'.harness-runs/features/spec-sync'/f'{state["intake_id"]}.json',{'status':'NEEDS_REVIEW'})
        except OSError:pass
