"""확정된 상위 S를 분해하고, 개발자 승인 뒤 하위 이슈를 연결한다."""
import json
import re
from datetime import datetime,timezone
from pathlib import Path
from .model import FeatureError,digest,label,schema,validate,aggregate,children_signature,text
from .store import Store
from .runtime import api_for,verify_project
from .report import publish
from .prompts import decomposition_prompt
from .feedback import select_feedback,verify_feedback
from .input_policy import load_input_policy,input_metrics,enforce_input_policy

def proposal_body(record):
    source=record['source'];plan=record['plan'];lines=['# 상위 기능 작업 분해 제안, '+label(record['version']),'',plan['summary'],'',
        '확정한 상위 명세: '+source['specification_label'],'상위 명세 확정 댓글: '+source['specification_approval_url'],'',
        '| 작업 | 목표 | 선행 조건 | 담당 완료 조건 |','| --- | --- | --- | --- |']
    from .model import escape
    for task in plan['tasks']:
        lines.append('| '+task['key']+', '+escape(task['title'])+' | '+escape(task['goal'])+' | '+
            (', '.join(dep['task']+' '+dep['requires'] for dep in task['depends_on']) or '없음')+' | '+', '.join(task['criteria'])+' |')
    for task in plan['tasks']:
        lines += ['', '## '+task['key']+', '+task['title'],'', '범위:',*[f'- {item}' for item in task['scope']],
            '', '성공 확인:',*[f'- {item}' for item in task['success_checks']], '', '실패 확인:',*[f'- {item}' for item in task['failure_checks']]]
    lines += ['', '분해안 승인 댓글: `#하네스분해승인 '+label(record['version'])+'`',
        '분해안 승인은 하위 이슈 생성과 연결을 허용합니다. 코드 구현은 각 하위 S와 A의 별도 승인 이후에만 진행합니다.',
        '수정 의견은 일반 댓글로 남긴 뒤 새 분해안을 요청합니다. 이전 버전의 승인은 새 버전에 적용되지 않습니다.',
        '분해안 SHA-256: `'+record['plan_sha256']+'`','', '<!-- harness-feature-plan:'+record['plan_sha256']+' -->']
    return '\n'.join(lines)

class Service:
    def __init__(self,root,*,store=None,api=None,provider=None):
        self.root=Path(root);self.store=store or Store(root);self.api_override=api;self.provider=provider
    def _parent(self,intake_id):
        from requirement_intake.binding import local_binding,validate_live
        from requirement_intake.service import IntakeService,profile_hash
        state,profile,folder=IntakeService(self.root)._load(intake_id)
        binding=local_binding(self.root,intake_id);api=self.api_override or api_for(self.root,profile)
        spec=validate_live(self.root,binding,profile,state['issue_number'],api)
        source={'intake_id':intake_id,'profile_id':profile['id'],'parent_specification':binding,
            'specification_label':f'S{binding["spec_number"]:02d}','specification':spec['document'],
            'specification_approval_url':state['accepted_comment']['html_url']}
        return state,profile,source,api
    def propose(self,intake_id):
        from requirement_intake.store import locked
        from requirement_intake.service import provider_factory
        from task_registration.service import write
        state,profile,source,api=self._parent(intake_id);directory=self.root/'.harness-runs/features'/f'{profile["repository_id"]}-{state["issue_number"]}'
        with locked(directory):
            count_path=directory/'generation.json';count=json.loads(count_path.read_text())['attempts'] if count_path.exists() else 0
            phase=directory/f'proposal-{count+1}';phase.mkdir()
            if count_path.exists():write(phase/'previous-generation-index.json',json.loads(count_path.read_text()))
            generation={'attempts':count+1,'status':'PREPARING','model_started':False,'model_completed':False,
                        'failure_stage':None,'last_error':None,'started_at':datetime.now(timezone.utc).isoformat()}
            def save():write(phase/'state.json',generation);write(count_path,generation)
            save();stage='INPUT_PREPARATION'
            try:
                policy=load_input_policy(self.root);parent_folder=Path(state['workspace']);before=self._source_snapshot(parent_folder)
                criteria=[item['id'] for item in source['specification']['acceptance_criteria']]
                latest=self.store.call('get',profile['repository_id'],state['issue_number'],None)
                same_spec=bool(latest and latest.get('source',{}).get('parent_specification')==source['parent_specification'])
                version=latest['version'] if same_spec else None
                selected=select_feedback(api.comments(state['issue_number']),profile,state['issue_number'],state.get('accepted_comment'),
                    generated_ids=state.get('generated_comments',[]),feature_version=version)
                verify_feedback(selected['evidence'],api)
                previous={'version':version,'plan':latest['plan']} if version is not None and selected['feedback'] else None
                output_schema=schema(criteria);prompt=decomposition_prompt(source['specification'],selected['feedback'],previous_plan=previous)
                metrics=input_metrics(selected['feedback'],prompt,output_schema,policy)
                write(phase/'input.json',{'requirements':source,'feedback_evidence':selected['evidence'],'selection':selected['selection'],'previous_feature_plan':previous})
                write(phase/'input-metrics.json',metrics)
                stage='INPUT_LIMIT_CHECK';enforce_input_policy(metrics)
                provider=self.provider or provider_factory(self.root,parent_folder,phase)
                stage='MODEL_CALL';generation.update(status='GENERATING',model_started=True);save()
                value=provider.execute(prompt,output_schema,phase='feature-plan-'+str(count+1),writable=False,timeout=profile['analysis_timeout_seconds'])
                generation.update(model_completed=True,status='VALIDATING');save();stage='RESULT_VALIDATION'
                plan=validate(value,criteria)
                stage='SOURCE_RECHECK';verify_feedback(selected['evidence'],api)
                if before!=self._source_snapshot(parent_folder):raise FeatureError('FEATURE_READ_ONLY_SOURCE_CHANGED')
                if self._parent(intake_id)[2]!=source:raise FeatureError('FEATURE_REQUIREMENTS_CHANGED')
                stage='REGISTER'
                hashed=digest({'source':source,'plan':plan});record=self.store.call('propose',profile['repository_id'],state['issue_number'],hashed,source,plan)
                write(phase/'proposal.json',record);generation.update(status='PROPOSED',version=record['version']);save()
                stage='PUBLISH';result=self._publish(profile,state['issue_number'],record,api,directory)
                generation.update(status='PUBLISHED',finished_at=datetime.now(timezone.utc).isoformat());save();return result
            except Exception as error:
                code=str(error) if isinstance(error,FeatureError) else 'FEATURE_GENERATION_UNCONFIRMED_NO_AUTO_RETRY'
                generation.update(status='NEEDS_REVIEW',last_error=code,failure_stage=stage,finished_at=datetime.now(timezone.utc).isoformat());save();raise
    def _source_snapshot(self,folder):
        from task_registration.service import git
        import hashlib
        names=git(folder,'ls-files').splitlines()
        if any((folder/name).is_symlink() or not (folder/name).is_file() or not (folder/name).resolve().is_relative_to(folder.resolve()) for name in names):
            raise FeatureError('FEATURE_SOURCE_SCOPE_CHANGED')
        return {'head':git(folder,'rev-parse','HEAD'),'status':git(folder,'status','--porcelain','--untracked-files=all'),
            'files':{name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in names}}
    def _publish(self,profile,parent,record,api,directory):
        from task_registration.service import write
        from requirement_intake.service import check_comment
        body=proposal_body(record);marker='<!-- harness-feature-plan:'+record['plan_sha256']+' -->';path=directory/f'publication-{record["version"]}.json'
        matches=[item for item in api.comments(parent) if marker in (item.get('body') or '')]
        if len(matches)>1:raise FeatureError('FEATURE_PUBLICATION_DUPLICATE')
        if matches:comment=matches[0]
        else:
            if path.exists():raise FeatureError('FEATURE_PUBLICATION_UNKNOWN_NO_AUTO_RETRY')
            write(path,{'status':'POSTING','sha256':digest(body)})
            try:comment=api.comment(parent,body)
            except Exception:raise FeatureError('FEATURE_PUBLICATION_UNKNOWN_NO_AUTO_RETRY') from None
        checked=check_comment(comment,profile,parent)
        if checked['body']!=body or check_comment(api.get_comment(checked['id']),profile,parent)!=checked:raise FeatureError('FEATURE_PUBLICATION_CHANGED')
        self.store.call('publish',profile['repository_id'],parent,record['version'],checked);write(path,{'status':'PUBLISHED','comment_id':checked['id']})
        return {'repository':profile['repository'],'profile_id':profile['id'],'parent_issue':parent,'version':record['version'],'approval_command':'#하네스분해승인 '+label(record['version']),
            'comment_url':checked['html_url'],'status':'AWAITING_FEATURE_APPROVAL','implementation_started':False}
    def sync(self,profile_id,parent):
        from task_registration.catalog import load_profile
        from requirement_intake.service import check_comment
        profile=load_profile(self.root,profile_id);record=self.store.call('get',profile['repository_id'],parent,None)
        if not record or not record['publication']:raise FeatureError('FEATURE_PROPOSAL_PUBLICATION_REQUIRED')
        if self._parent(record['source']['intake_id'])[2]!=record['source']:raise FeatureError('FEATURE_REQUIREMENTS_CHANGED')
        api=self.api_override or api_for(self.root,profile)
        if check_comment(api.get_comment(record['publication']['id']),profile,parent)!=record['publication']:raise FeatureError('FEATURE_PUBLICATION_CHANGED')
        from .command_revisions import revision_pending
        if revision_pending(profile,parent,record,api):return {'status':'FEATURE_REVISION_REQUESTED','version':record['version'],'implementation_started':False}
        command='#하네스분해승인 '+label(record['version'])
        for comment in api.comments(parent):
            if (comment.get('body') or '').strip()!=command:continue
            try:current=check_comment(comment,profile,parent,record['publication']['created_at'])
            except Exception:continue
            if current['id']==record['publication']['id']:continue
            if check_comment(api.get_comment(current['id']),profile,parent)!=current:raise FeatureError('FEATURE_APPROVAL_CHANGED')
            self.store.call('approve',profile['repository_id'],parent,record['version'],current)
            return {'status':'FEATURE_APPROVED','version':record['version'],'implementation_started':False}
        return {'status':'AWAITING_FEATURE_APPROVAL','version':record['version'],'implementation_started':False}
    def materialize(self,profile_id,parent):
        from task_registration.catalog import load_profile
        from requirement_intake.store import locked
        profile=load_profile(self.root,profile_id)
        with locked(self.root/'.harness-runs/features'/f'{profile["repository_id"]}-{parent}'):
            return self._materialize(profile_id,parent)
    def _materialize(self,profile_id,parent):
        from task_registration.catalog import load_profile
        from task_registration.service import write
        profile=load_profile(self.root,profile_id);snapshot=self.store.call('snapshot',profile['repository_id'],parent)
        if snapshot is None:raise FeatureError('FEATURE_APPROVAL_REQUIRED')
        api=self.api_override or api_for(self.root,profile);verify_project(self.root,profile,snapshot,self.store,api)
        directory=self.root/'.harness-runs/features'/f'{profile["repository_id"]}-{parent}'
        for member in snapshot['tasks']:
            task=member['definition'];marker=f"<!-- harness-feature-child:{parent}:{snapshot['plan_sha256']}:{task['key']} -->"
            path=directory/f'child-{snapshot["version"]}-{task["key"]}.json';child=None
            if member['issue_number']:child=api.issue(member['issue_number'])
            else:
                matches=[item for item in api.all_issues() if 'pull_request' not in item and marker in (item.get('body') or '')]
                if len(matches)>1:raise FeatureError('FEATURE_CHILD_DUPLICATE')
                if matches:child=matches[0]
                else:
                    if path.exists():raise FeatureError('FEATURE_CHILD_UNKNOWN_NO_AUTO_RETRY')
                    body='상위 기능: #'+str(parent)+'\n\n'+task['goal']+'\n\n범위:\n'+'\n'.join('- '+item for item in task['scope'])
                    body+='\n\n성공 확인:\n'+'\n'.join('- '+item for item in task['success_checks'])+'\n\n실패 확인:\n'+'\n'.join('- '+item for item in task['failure_checks'])
                    body+='\n\n담당 상위 완료 조건: '+', '.join(task['criteria'])+'\n선행 조건: '+(json.dumps(task['depends_on'],ensure_ascii=False) if task['depends_on'] else '없음')
                    body+='\n\n하위 S와 A를 별도로 승인하기 전에는 구현을 시작하지 않습니다. 이슈 종료는 개발자가 합니다.\n\n'+marker
                    write(path,{'status':'POSTING','body_sha256':digest(body)})
                    try:child=api.create_issue(task['title'],body)
                    except Exception:raise FeatureError('FEATURE_CHILD_UNKNOWN_NO_AUTO_RETRY') from None
            if (marker not in (child.get('body') or '') or child.get('html_url')!=f'https://github.com/{profile["repository"]}/issues/{child.get("number")}'):
                raise FeatureError('FEATURE_CHILD_BINDING_CHANGED')
            # 관계 연결은 동일 요청의 재확인으로 처리한다. 이슈 생성은 자동 재전송하지 않는다.
            existing=api.pages(f'/issues/{parent}/sub_issues')
            if not any(item['id']==child['id'] for item in existing):api.link_child(parent,child['id'])
            self.store.call('link',profile['repository_id'],parent,snapshot['version'],task['key'],child['number'],child['id'])
            write(path,{'status':'LINKED','issue_number':child['number'],'id':child['id']})
        linked=self.store.call('snapshot',profile['repository_id'],parent);lookup={row['key']:row for row in linked['tasks']}
        for member in linked['tasks']:
            native=api.pages(f"/issues/{member['issue_number']}/dependencies/blocked_by")
            for dependency in member['definition']['depends_on']:
                prior=lookup[dependency['task']];identity=api.issue(prior['issue_number'])['id']
                if not any(item['id']==identity for item in native):api.link_dependency(member['issue_number'],identity)
        return {'status':'CHILD_ISSUES_LINKED','summary':publish(self.store,api,profile['repository_id'],parent),'implementation_started':False}
    def show(self,profile_id,parent):
        from task_registration.catalog import load_profile
        profile=load_profile(self.root,profile_id);snapshot=self.store.call('snapshot',profile['repository_id'],parent)
        record=self.store.call('get',profile['repository_id'],parent,None)
        return {'proposal':record,'snapshot':snapshot,'progress':aggregate(snapshot) if snapshot else None}
    def report(self,profile_id,parent):
        from task_registration.catalog import load_profile
        profile=load_profile(self.root,profile_id)
        return publish(self.store,self.api_override or api_for(self.root,profile),profile['repository_id'],parent)
    def integration(self,profile_id,parent,payload):
        from task_registration.catalog import load_profile
        profile=load_profile(self.root,profile_id);snapshot=self.store.call('snapshot',profile['repository_id'],parent)
        if not snapshot or aggregate(snapshot)['complete']!=len(snapshot['tasks']):raise FeatureError('FEATURE_CHILDREN_NOT_COMPLETE')
        api=self.api_override or api_for(self.root,profile);verify_project(self.root,profile,snapshot,self.store,api)
        for child in snapshot['tasks']:
            if api.issue(child['issue_number']).get('state')!='closed':raise FeatureError('FEATURE_CHILD_STATE_CHANGED')
        expected={item['id'] for item in snapshot['source']['specification']['acceptance_criteria']}
        if not isinstance(payload,dict) or set(payload)!={'results','reflection'} or not isinstance(payload['results'],list):raise FeatureError('FEATURE_INTEGRATION_INPUT_INVALID')
        if {item.get('criterion') for item in payload['results']}!=expected or len(payload['results'])!=len(expected):raise FeatureError('FEATURE_INTEGRATION_CRITERIA_REQUIRED')
        for item in payload['results']:
            if set(item)!={'criterion','outcome','evidence'} or item['outcome']!='PASS':raise FeatureError('FEATURE_INTEGRATION_PASS_REQUIRED')
            text(item['evidence'])
        text(payload['reflection']);record={'results':payload['results'],'reflection':payload['reflection'],
            'actor_id':profile['approver']['id'],'children_sha256':children_signature(snapshot),'automated_execution':False}
        self.store.call('integration',profile['repository_id'],parent,snapshot['version'],record)
        return {'status':'INTEGRATION_CONFIRMED_READY_FOR_DEVELOPER_CLOSE','summary':publish(self.store,api,profile['repository_id'],parent)}
