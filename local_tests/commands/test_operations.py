import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock
from command_queue.operations import Operations
from command_queue.contracts import Command,CommandError
from fakes import Database,GitHub
from test_contracts import P

class OperationsTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.db=Database();self.op=Operations(self.root,self.db,P|{'id':'sample'},GitHub(),Mock())
        self.binding={'role':'CHILD','intake_id':'intake-test','worktree':'task-child'};self.db.managed[6]=self.binding.copy()
        self.request={'command_id':str(uuid.uuid4()),'issue_number':6,'action':'ANALYSIS_ACCEPT','target':'A01','source_id':'123','source':{}}
        self.op.task_action=Mock(return_value={'status':'APPROVED'});self.op.analysis_label=Mock(return_value='A01')
    def apply(self,action,target='',data=None):
        self.request.update(action=action,target=target);return self.op.apply(self.request,Command(action,target,data=data))
    def test_parent_cannot_start_implementation(self):
        self.db.managed[6]['role']='PARENT'
        with self.assertRaisesRegex(CommandError,'CHILD_REQUIRED'):self.apply('IMPLEMENT_START','A01')
        self.op.task_action.assert_not_called()
    def test_stale_a_does_not_invoke_task(self):
        self.op.analysis_label.return_value='A02'
        with self.assertRaisesRegex(CommandError,'SUPERSEDED'):self.apply('ANALYSIS_ACCEPT','A01')
        self.op.task_action.assert_not_called()
    def test_approval_routes_only_to_sync_with_exact_comment(self):
        value=self.apply('ANALYSIS_ACCEPT','A01');self.op.task_action.assert_called_once_with(self.binding,'sync-approval',['--comment-id','123']);self.assertEqual([],value['next'])
    def test_missing_or_consumed_approval_blocks_start(self):
        for state in [{'status':'AWAITING_APPROVAL'},{'status':'APPROVED','approval':{'consumed':True}}]:
            self.op.state=Mock(return_value=state)
            with self.assertRaisesRegex(CommandError,'APPROVAL_REQUIRED'):self.apply('IMPLEMENT_START','A01')
        self.op.task_action.assert_not_called()
    def test_implementation_schedules_pr_without_merging(self):
        self.op.state=Mock(return_value={'status':'APPROVED','approval':{'consumed':False}})
        value=self.apply('IMPLEMENT_START','A01');self.assertEqual('PR_PREPARE',value['next'][0]['action']);self.op.task_action.assert_called_once_with(self.binding,'implement')
    def test_a_revision_uses_existing_revision_contract(self):
        value=self.apply('ANALYSIS_REVISE','A01');self.assertEqual(['sync-requests','revise'],[c.args[1] for c in self.op.task_action.call_args_list]);self.assertEqual('ANALYSIS_PUBLISH',value['next'][0]['action'])
    def test_s_approval_does_not_approve_a(self):
        self.db.managed[6]['role']='PARENT';service=Mock();service.show.return_value={'proposal_number':1};service.sync.return_value={'status':'SPEC_ACCEPTED','proposal_number':1}
        self.op.intake=lambda:(service,[None]);value=self.apply('SPEC_ACCEPT','S01');self.assertEqual('FEATURE_PROPOSE',value['next'][0]['action']);self.op.task_action.assert_not_called()
    def test_s_revision_does_not_advance_and_stale_s_rejected(self):
        service=Mock();service.show.return_value={'proposal_number':2};self.op.intake=lambda:(service,[None])
        with self.assertRaisesRegex(CommandError,'SUPERSEDED'):self.apply('SPEC_ACCEPT','S01')
        service.sync.assert_not_called()
    def test_failed_spec_decision_does_not_generate_next_stage(self):
        service=Mock();service.show.return_value={'proposal_number':1};service.sync.return_value={'status':'SPEC_REVISION_REQUESTED'};self.op.intake=lambda:(service,[None])
        with self.assertRaisesRegex(CommandError,'NOT_APPLIED'):self.apply('SPEC_ACCEPT','S01')
    def test_f_requires_parent_and_current_version(self):
        with self.assertRaisesRegex(CommandError,'PARENT_REQUIRED'):self.apply('FEATURE_ACCEPT','F01')
        self.db.managed[6]['role']='PARENT';service=Mock();service.show.return_value={'proposal':{'version':2}};self.op.features=lambda:(service,[None])
        with self.assertRaisesRegex(CommandError,'SUPERSEDED'):self.apply('FEATURE_ACCEPT','F01')
        service.sync.assert_not_called()
    def test_f_acceptance_materializes_but_does_not_implement(self):
        self.db.managed[6]['role']='PARENT';service=Mock();service.show.return_value={'proposal':{'version':1}};service.sync.return_value={'status':'FEATURE_APPROVED'};self.op.features=lambda:(service,[None])
        value=self.apply('FEATURE_ACCEPT','F01');self.assertEqual('FEATURE_MATERIALIZE',value['next'][0]['action']);self.op.task_action.assert_not_called()
    def test_behavior_injects_only_server_ids(self):
        folder=self.root/'.harness-runs/task-child/post-merge';folder.mkdir(parents=True)
        (folder/'guide.json').write_text(json.dumps({'label':'V01','guide_sha256':'a'*64}))
        data={'environment':'test','tested_revision':'b'*40,'results':[{'case_id':'V01','outcome':'PASS','evidence':'직접 확인'}]}
        self.apply('BEHAVIOR_RECORD','V01',data)
        payload=json.loads(self.op.task_action.call_args.args[2][1]);self.assertEqual('a'*64,payload['guide_sha256']);self.assertEqual(uuid.UUID(self.request['command_id']).hex,payload['request_id'])
    def test_old_behavior_version_rejected(self):
        folder=self.root/'.harness-runs/task-child/post-merge';folder.mkdir(parents=True);(folder/'guide.json').write_text(json.dumps({'label':'V02','guide_sha256':'a'*64}))
        with self.assertRaisesRegex(CommandError,'GUIDE_CHANGED'):self.apply('BEHAVIOR_RECORD','V01',{})
        self.op.task_action.assert_not_called()
    def test_integration_requires_parent(self):
        with self.assertRaisesRegex(CommandError,'PARENT_REQUIRED'):self.apply('INTEGRATION_RECORD','F01',{})
    def test_shell_or_unknown_action_not_supported(self):
        with self.assertRaisesRegex(CommandError,'NOT_IMPLEMENTED'):self.apply('shell')

if __name__=='__main__':unittest.main()
