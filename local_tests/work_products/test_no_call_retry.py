"""실제 Git 작업 폴더와 가짜 모델로 CLI 미호출 실패의 일회성 조사 복구를 확인한다."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import work_products_fixture as fixture
ROOT=fixture.ROOT
import harness
harness.__path__.append(str(ROOT/'trader-ai-q93/harness'))
from approval_bridge.implementation_recovery import ImplementationRecoveryMixin
from harness.runner import Harness
from harness.state import HarnessError,write_json
import test_work_products as products


class NoCallRetry(unittest.TestCase):
    def setUp(self):
        products.ResearchGitCycle.setUp(self)
        class ResearchHarness(ImplementationRecoveryMixin,Harness):pass
        self.h=ResearchHarness(self.worktree,github=self.github,codex_factory=self.h.codex_factory)
        self.h._progress_implementation_ready=lambda *_:None
        self.h.approval_policy=SimpleNamespace(approver_login='developer')
        state=self.h.analyze();self.h.approve(expected_hash=state['plan_sha256'],actor='developer')
        state=self.h.status();state['approval']['consumed']=True
        state.update(status='IMPLEMENTATION_FAILED',implementation_attempts=1,last_error='CODEX_CLI_NOT_FOUND',approved_files=state.get('approved_files',[]))
        self.h.store.save(state,'FIXTURE_PROVIDER_NOT_FOUND_BEFORE_EXECUTE')
        self.old_approval=json.loads(json.dumps(state['approval']))
        self.failed_bytes=self.h.store.path.read_bytes()
        factory=self.h.codex_factory
        def provider(*args):
            instance=factory(*args);instance.auth=Mock(return_value='CHATGPT')
            instance.preflight=Mock(side_effect=AssertionError('쓰기 점검 금지'))
            return instance
        self.h.codex_factory=provider
    git=products.ResearchGitCycle.git
    read_source=products.ResearchGitCycle.read_source
    def prepare(self):return self.h.prepare_implementation_retry(actor='developer',reason='현재 실행 요청의 CLI 준비 실패, 모델 미호출과 원본 미변경 확인 후 1회 복구')
    def test_prepare_preserves_consumed_approval_and_failure_without_model_call(self):
        state,result=self.prepare()
        self.assertEqual(self.failed_bytes,self.h.store.path.read_bytes())
        self.assertEqual(self.old_approval,state['approval']);self.assertFalse(result['implementation_started'])
        self.assertEqual(1,len(self.calls))
        self.assertEqual('read-only',json.loads(self.h.retry_path.read_text())['preflight']['sandbox'])
    def test_no_model_start_proof_is_required(self):
        (self.h.store.directory/'implementation-1-invocation.json').write_text('{}')
        with self.assertRaisesRegex(HarnessError,'MODEL_START_UNCONFIRMED'):self.prepare()
        self.assertFalse(self.h.retry_path.exists());self.assertEqual(1,len(self.calls))
    def test_unknown_model_failure_is_not_retried(self):
        state=self.h.status();state['last_error']='CODEX_PROCESS_FAILED';write_json(self.h.store.path,state)
        with self.assertRaisesRegex(HarnessError,'REQUIRES_NEW_PLAN'):self.prepare()
        self.assertFalse(self.h.retry_path.exists())
    def test_no_ticket_does_not_execute_model(self):
        with self.assertRaisesRegex(HarnessError,'RETRY_NOT_READY'):self.h.implement()
        self.assertEqual(1,len(self.calls))
    def test_changed_report_source_blocks_retry_preparation(self):
        (self.worktree/'docs/harness-research/issue-91.md').write_text('다른 변경',encoding='utf-8')
        with self.assertRaisesRegex(HarnessError,'SOURCE_CHANGED'):self.prepare()
        self.assertFalse(self.h.retry_path.exists())
    def test_one_retry_stays_readonly_and_does_not_run_service_tests(self):
        self.prepare();original_run=__import__('subprocess').run
        def safe_run(command,*args,**kwargs):
            if 'pytest' in command:raise AssertionError('빈 pytest 실행 금지')
            return original_run(command,*args,**kwargs)
        with patch('subprocess.run',side_effect=safe_run):state=self.h.implement()
        self.assertEqual('REVIEW_READY',state['status']);self.assertEqual(2,state['implementation_attempts'])
        self.assertEqual(self.old_approval,state['approval']);self.assertEqual(2,len(self.calls))
        self.assertFalse(self.calls[-1]['writable']);self.assertEqual('implementation-2',self.calls[-1]['phase'])
        archive=self.h.store.directory/'implementation-history/attempt-1/state.json'
        self.assertEqual(self.failed_bytes,archive.read_bytes())
        self.assertTrue((self.h.store.directory/'verification-2.xml').exists())
        self.assertEqual('CONSUMED',json.loads(self.h.retry_path.read_text())['status'])


class DispatchRetry(unittest.TestCase):
    def fixture(self,root):
        from command_queue.operations import Operations
        operation=object.__new__(Operations);operation.root=root
        operation.binding=lambda issue:{'role':'CHILD','worktree':'task-fixture'}
        operation.analysis_label=lambda binding:'A01'
        operation.state=lambda binding:{'status':'IMPLEMENTATION_FAILED','approval':{'consumed':True}}
        operation.task_action=Mock(return_value={'status':'REVIEW_READY'})
        return operation
    def test_failed_execution_without_ticket_is_not_dispatched(self):
        from tempfile import TemporaryDirectory
        from command_queue.contracts import CommandError
        with TemporaryDirectory() as temp:
            op=self.fixture(Path(temp))
            with self.assertRaisesRegex(CommandError,'APPROVAL_REQUIRED'):
                op.apply({'action':'IMPLEMENT_START','issue_number':8,'target':'A01','source':{}},None)
            op.task_action.assert_not_called()
    def test_prepared_retry_uses_existing_supervised_action(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as temp:
            root=Path(temp);p=root/'.harness-runs/task-fixture/implementation-retry.json'
            p.parent.mkdir(parents=True);p.write_text('{"status":"READY"}',encoding='utf-8')
            op=self.fixture(root)
            result=op.apply({'action':'IMPLEMENT_START','issue_number':8,'target':'A01','source':{}},None)
            op.task_action.assert_called_once_with({'role':'CHILD','worktree':'task-fixture'},'implement')
            self.assertEqual('PR_PREPARE',result['next'][0]['action'])


if __name__=='__main__':unittest.main()
