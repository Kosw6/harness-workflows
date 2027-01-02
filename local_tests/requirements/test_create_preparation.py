"""준비 실패의 요청 기록과 승인 전 명세 상태를 대역으로 검증한다."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from requirement_intake.service import IntakeService
from requirement_intake.contracts import SpecificationError

class CreatePreparation(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.api=Mock();self.provider=Mock();self.service=IntakeService(self.root,github=self.api,store=Mock(),provider=self.provider)
        self.profile={'id':'sample','repository':'example/private','repository_id':44,'local_checkout':str(self.root/'checkout'),
            'neon_ready':True,'base_ref':'refs/heads/main'}
        self.data={'profile_id':'sample','issue_number':8,'request_id':'a'*32};self.issue={'number':8,'title':'조사','body':'기존 자료 보존','html_url':'https://github.com/example/private/issues/8'}
        for name,value in [('load_profile',self.profile),('check_repository',self.issue),('git','a'*40)]:
            target=patch('requirement_intake.service.'+name,return_value=value);target.start();self.addCleanup(target.stop)
    def request(self):return json.loads((self.root/'.harness-runs/requirements/requests'/('a'*32+'.json')).read_text())
    def test_timeout_is_recorded_without_model_or_approval(self):
        with patch('requirement_intake.service.prepare_workspace',side_effect=SpecificationError('SPEC_WORKSPACE_PREPARATION_TIMEOUT')):
            with self.assertRaisesRegex(SpecificationError,'PREPARATION_TIMEOUT'):self.service.create(self.data)
        record=self.request();self.assertEqual('NEEDS_REVIEW',record['status']);self.assertEqual('WORKTREE_PREPARATION',record['failure_stage'])
        self.assertFalse(record['model_started']);self.assertFalse(record['automatic_retry']);self.provider.execute.assert_not_called()
    def test_unexpected_exception_is_sanitized(self):
        with patch('requirement_intake.service.prepare_workspace',side_effect=RuntimeError('private-secret')):
            with self.assertRaisesRegex(SpecificationError,'PREPARATION_UNCONFIRMED'):self.service.create(self.data)
        self.assertNotIn('private-secret',json.dumps(self.request()))
    def test_repeated_failed_request_preserves_record_and_does_not_retry(self):
        with patch('requirement_intake.service.prepare_workspace',side_effect=SpecificationError('SPEC_WORKSPACE_PREPARATION_TIMEOUT')) as prep:
            with self.assertRaises(SpecificationError):self.service.create(self.data)
            before=self.request()
            with self.assertRaisesRegex(SpecificationError,'CREATE_INTERRUPTED'):self.service.create(self.data)
        prep.assert_called_once();self.assertEqual(before,self.request())
    def test_ready_workspace_creates_unapproved_unstarted_state(self):
        with patch('requirement_intake.service.prepare_workspace',return_value={'status':'READY','timeout_seconds':600}):value=self.service.create(self.data)
        self.assertEqual('SPEC_READY',value['status']);self.assertIsNone(value['proposal_number']);self.assertFalse(value['implementation_started'])
        self.assertEqual('CREATED',self.request()['status']);self.provider.execute.assert_not_called()
    def test_new_request_preserves_previous_failure(self):
        old=self.root/'.harness-runs/requirements/requests/old.json';old.parent.mkdir(parents=True);old.write_text('{"status":"PREPARING"}')
        before=old.read_bytes()
        with patch('requirement_intake.service.prepare_workspace',return_value={'status':'READY','timeout_seconds':600}):self.service.create(self.data)
        self.assertEqual(before,old.read_bytes())

class ExecutionBoundary(unittest.TestCase):
    def test_override_reaches_provider_but_keeps_readonly(self):
        from test_spec_generation import GenerationTests
        case=GenerationTests();case.setUp()
        try:
            (case.root/'requirements-execution-policy.json').write_text(json.dumps({'version':1,'model_timeout_seconds':600}))
            case.service.propose('intake-sample')
            args=case.provider.execute.call_args.kwargs
            self.assertEqual(600,args['timeout']);self.assertFalse(args['writable'])
            self.assertEqual(180,case.profile['analysis_timeout_seconds']);self.assertEqual(600,case.read()['model_timeout_seconds'])
        finally:case.doCleanups()

if __name__=='__main__':unittest.main()
