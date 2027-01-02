"""기존 하네스와 F 분해안 연결을 가짜 GitHub/DB로 검증한다. 실제 Codex는 실행하지 않는다."""
import copy
import json
import sys
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(os.environ['LOCAL_HARNESS_ROOT']).resolve();STAGE=Path(__file__).parent
sys.path[:0]=[str(ROOT),str(STAGE.parents[1]/'tests'),str(ROOT/'trader-ai-q93')]
from feature_manager import runtime
from feature_manager.model import FeatureError,digest,aggregate,children_signature
from feature_manager.service import Service,proposal_body
from test_features import snapshot,task

PROFILE={'id':'sample','repository':'example/project','repository_id':4400,'approver':{'login':'example','id':7},'analysis_timeout_seconds':60}
def comment(identity,body,parent=10):
    return {'id':identity,'body':body,'html_url':f'https://github.com/example/project/issues/{parent}#issuecomment-{identity}',
        'issue_url':f'https://api.github.com/repos/example/project/issues/{parent}',
        'created_at':f'2026-12-01T00:00:{identity:02d}Z','updated_at':f'2026-12-01T00:00:{identity:02d}Z','user':{'id':7,'login':'example','type':'User'},'minimized':False}

class LocalFlow(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source={'intake_id':'intake-sample','profile_id':'sample','parent_specification':{'spec_sha256':'a'*64},'specification_label':'S01',
            'specification':{'summary':'목표','acceptance_criteria':[{'id':'AC01','description':'정상 결과'}]},'specification_approval_url':'https://github.com/example/project/issues/10#issuecomment-1'}
        plan={'summary':'분해안','tasks':[task(),task('T02',[{'task':'T01','requires':'MERGED'}])]}
        self.record={'repository_id':4400,'parent_issue':10,'version':1,'source':self.source,'plan':plan,'plan_sha256':digest({'source':self.source,'plan':plan}),'publication':None,'approval':None}
        self.state=snapshot()|{'source':self.source,'plan_sha256':self.record['plan_sha256'],'tasks':[{'key':t['key'],'definition':t,'issue_number':None,'issue_state':'open','phase':'SPECIFICATION_REVIEW','proof':{}} for t in plan['tasks']]}
        self.comments={};self.issues={};self.links=[];self.deps={};self.posts=[]
        self.api=Mock();self.api.repo='example/project';self.api.comments.side_effect=lambda number:list(self.comments.values())
        self.api.get_comment.side_effect=lambda identity:copy.deepcopy(self.comments[identity])
        self.api.issue.side_effect=lambda number:copy.deepcopy(self.issues[number])
        self.api.all_issues.side_effect=lambda:list(self.issues.values())
        self.api.pages.side_effect=lambda path:copy.deepcopy(self.links if path.endswith('/sub_issues') else self.deps.get(int(path.split('/')[2]),[]))
        def post(number,body):
            identity=len(self.comments)+2;value=comment(identity,body);self.comments[identity]=value;self.posts.append(value);return copy.deepcopy(value)
        self.api.comment.side_effect=post
        def create(title,body):
            number=len(self.issues)+11;value={'id':100+number,'number':number,'title':title,'body':body,'state':'open','html_url':f'https://github.com/example/project/issues/{number}'};self.issues[number]=value;return copy.deepcopy(value)
        self.api.create_issue.side_effect=create
        self.api.link_child.side_effect=lambda parent,identity:self.links.append(next(copy.deepcopy(i) for i in self.issues.values() if i['id']==identity))
        self.api.link_dependency.side_effect=lambda child,identity:self.deps.setdefault(child,[]).append(next(copy.deepcopy(i) for i in self.issues.values() if i['id']==identity))
        self.store=Mock();self.store.call.side_effect=self.db
        self.service=Service(self.root,store=self.store,api=self.api,provider=Mock())
        self.service._parent=lambda intake:({'issue_number':10,'workspace':str(self.root),'accepted_comment':comment(1,'#하네스명세승인 S01')},PROFILE,copy.deepcopy(self.source),self.api)
        self.service._source_snapshot=lambda folder:{'unchanged':True}
        self.profilepatch=patch('task_registration.catalog.load_profile',return_value=PROFILE);self.profilepatch.start();self.addCleanup(self.profilepatch.stop)
    def db(self,name,*args):
        if name=='get':return copy.deepcopy(self.record)
        if name=='propose':return copy.deepcopy(self.record)
        if name=='publish':self.record['publication']=copy.deepcopy(args[3]);return
        if name=='approve':self.record['approval']=copy.deepcopy(args[3]);return
        if name=='snapshot':return copy.deepcopy(self.state) if self.record['approval'] else None
        if name=='link':
            row=next(t for t in self.state['tasks'] if t['key']==args[3]);row['issue_number']=args[4];return
        if name=='child':return copy.deepcopy(self.state)
        if name=='integration':self.state['integration']=args[3];return
        if name=='phase':return
        raise AssertionError(name)
    def prepare(self):
        self.record['publication']=comment(2,proposal_body(self.record));self.comments[2]=copy.deepcopy(self.record['publication'])
        self.record['approval']=comment(3,'#하네스분해승인 F01');self.comments[3]=copy.deepcopy(self.record['approval'])
    def test_proposal_does_not_materialize_or_implement(self):
        self.service.provider.execute.return_value=copy.deepcopy(self.record['plan'])
        result=self.service.propose('intake-sample');self.assertEqual('AWAITING_FEATURE_APPROVAL',result['status'])
        self.assertFalse(result['implementation_started']);self.api.create_issue.assert_not_called()
        self.assertFalse(self.service.provider.execute.call_args.kwargs['writable'])
    def test_no_approval_does_not_materialize(self):
        with self.assertRaisesRegex(FeatureError,'APPROVAL_REQUIRED'):self.service.materialize('sample',10)
        self.api.create_issue.assert_not_called()
    def test_sync_exact_owner_approval_only(self):
        self.prepare();self.record['approval']=None
        self.comments[3]['body']='#하네스분해승인 F01\n즉시 구현'
        self.assertEqual('AWAITING_FEATURE_APPROVAL',self.service.sync('sample',10)['status'])
        self.comments[3]['body']='#하네스분해승인 F01'
        self.assertEqual('FEATURE_APPROVED',self.service.sync('sample',10)['status']);self.api.create_issue.assert_not_called()
    def test_other_author_is_not_approval(self):
        self.prepare();self.record['approval']=None;self.comments[3]['user']['id']=8
        self.assertEqual('AWAITING_FEATURE_APPROVAL',self.service.sync('sample',10)['status'])
    def test_owner_revision_blocks_approval_of_same_feature_version(self):
        self.prepare();self.comments[4]=comment(4,'#하네스분해수정 F01\n작업을 더 작게 나눠주세요')
        self.assertEqual('FEATURE_REVISION_REQUESTED',self.service.sync('sample',10)['status'])
    def test_owner_revision_blocks_running_old_feature_scope(self):
        self.prepare();self.comments[4]=comment(4,'#하네스분해수정 F01\n의존 순서를 변경해주세요')
        with patch('requirement_intake.binding.validate_live',return_value={}):
            with self.assertRaisesRegex(FeatureError,'REVISION_PENDING'):runtime.verify_project(self.root,PROFILE,self.state,self.store,self.api)
    def test_other_author_revision_cannot_block_owner_scope(self):
        self.prepare();self.comments[4]=comment(4,'#하네스분해수정 F01\n범위 변경');self.comments[4]['user']['id']=8
        with patch('requirement_intake.binding.validate_live',return_value={}):
            self.assertEqual(1,runtime.verify_project(self.root,PROFILE,self.state,self.store,self.api)['version'])
    def test_edited_approval_is_rejected(self):
        self.prepare();self.record['approval']=None;self.comments[3]['updated_at']='2026-12-01T00:00:40Z'
        self.assertEqual('AWAITING_FEATURE_APPROVAL',self.service.sync('sample',10)['status'])
    def test_old_label_is_not_approval(self):
        self.prepare();self.record['approval']=None;self.comments[3]['body']='#하네스분해승인 F02'
        self.assertEqual('AWAITING_FEATURE_APPROVAL',self.service.sync('sample',10)['status'])
    def test_materialize_twice_creates_only_two_issues(self):
        self.prepare()
        with patch('feature_manager.runtime.verify_project',return_value=self.record),patch('feature_manager.service.verify_project',return_value=self.record),patch('feature_manager.service.publish',return_value={'status':'PUBLISHED'}):
            self.service.materialize('sample',10);self.service.materialize('sample',10)
        self.assertEqual(2,self.api.create_issue.call_count);self.assertEqual(2,len(self.links));self.assertEqual(1,self.api.link_dependency.call_count)
    def test_unknown_issue_post_is_not_retried(self):
        self.prepare();self.api.create_issue.side_effect=TimeoutError()
        with patch('feature_manager.service.verify_project',return_value=self.record):
            for _ in range(2):
                with self.assertRaisesRegex(FeatureError,'NO_AUTO_RETRY'):self.service.materialize('sample',10)
        self.api.create_issue.assert_called_once()
    def test_dependency_blocks_until_merge_and_native_relation_matches(self):
        self.state['tasks'][0].update(issue_number=11,phase='VERIFIED')
        self.state['tasks'][1]['issue_number']=12
        self.links=[{'number':11},{'number':12}];self.deps={12:[{'number':11}]}
        with self.assertRaisesRegex(FeatureError,'BLOCKED'):runtime.dependencies(self.state,'T02',self.api)
        self.state['tasks'][0].update(phase='MERGED',proof={'pr_number':1,'head_sha':'b'*40})
        self.api.pull.return_value={'merged':True,'head':{'sha':'b'*40}}
        self.assertEqual('T02',runtime.dependencies(self.state,'T02',self.api)['key'])
        self.deps[12]=[]
        with self.assertRaisesRegex(FeatureError,'RELATION_CHANGED'):runtime.dependencies(self.state,'T02',self.api)
    def test_changed_predecessor_head_blocks(self):
        self.state['tasks'][0].update(issue_number=11,phase='MERGED',proof={'pr_number':1,'head_sha':'b'*40});self.state['tasks'][1]['issue_number']=12
        self.links=[{'number':12}];self.deps={12:[{'number':11}]};self.api.pull.return_value={'merged':True,'head':{'sha':'c'*40}}
        with self.assertRaisesRegex(FeatureError,'CHANGED'):runtime.dependencies(self.state,'T02',self.api)
    def test_new_context_only_for_feature_members(self):
        (self.root/'feature-policy.json').write_text('{"enabled":true}')
        self.store.call.side_effect=lambda *args:None
        self.assertIsNone(runtime.new_context(self.root,PROFILE,20,store=self.store,api=self.api));self.api.repository.assert_not_called()
    def test_superseded_plan_blocks_execution(self):
        self.prepare();self.store.call.side_effect=lambda name,*args:copy.deepcopy(self.record|{'version':2} if args[-1] is None else self.record)
        with patch('requirement_intake.binding.validate_live',return_value={}):
            with self.assertRaisesRegex(FeatureError,'SUPERSEDED'):runtime.verify_project(self.root,PROFILE,self.state,self.store,self.api)
    def test_changed_approval_blocks_execution(self):
        self.prepare();self.comments[3]['body']='#하네스분해승인 F02'
        with patch('requirement_intake.binding.validate_live',return_value={}):
            with self.assertRaisesRegex(FeatureError,'CHANGED'):runtime.verify_project(self.root,PROFILE,self.state,self.store,self.api)
    def test_parent_specification_change_blocks(self):
        self.prepare()
        with patch('requirement_intake.binding.validate_live',side_effect=ValueError()):
            with self.assertRaisesRegex(FeatureError,'SPECIFICATION_CHANGED'):runtime.verify_project(self.root,PROFILE,self.state,self.store,self.api)
    def test_integration_requires_children_complete(self):
        self.prepare()
        with self.assertRaisesRegex(FeatureError,'NOT_COMPLETE'):self.service.integration('sample',10,{'results':[],'reflection':'회고'})
    def test_integration_does_not_close_issues(self):
        self.prepare()
        for n,row in enumerate(self.state['tasks'],11):row.update(issue_number=n,phase='RETROSPECTIVE_COMPLETED',issue_state='closed');self.issues[n]={'state':'closed'}
        with patch('feature_manager.service.verify_project'),patch('feature_manager.service.publish',return_value={}):
            result=self.service.integration('sample',10,{'results':[{'criterion':'AC01','outcome':'PASS','evidence':'환경에서 전체 흐름 확인'}],'reflection':'다음 작업 개선 기록'})
        self.assertIn('DEVELOPER_CLOSE',result['status']);self.assertTrue(aggregate(self.state)['ready_to_close']);self.api.create_issue.assert_not_called()
    def test_reopened_live_child_blocks_integration_even_if_db_is_old(self):
        self.prepare()
        for n,row in enumerate(self.state['tasks'],11):row.update(issue_number=n,phase='RETROSPECTIVE_COMPLETED',issue_state='closed');self.issues[n]={'state':'open'}
        with patch('feature_manager.service.verify_project'):
            with self.assertRaisesRegex(FeatureError,'STATE_CHANGED'):self.service.integration('sample',10,{'results':[],'reflection':'회고'})

if __name__=='__main__':unittest.main()
