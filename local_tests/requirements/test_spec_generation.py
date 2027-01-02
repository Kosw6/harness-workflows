"""실제 Codex/DB/GitHub 없이 모델 호출 전후와 서버 검증 실패를 구분한다."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch
from requirement_intake.service import IntakeService
from requirement_intake.contracts import SpecificationError
from test_spec_contracts import document

class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.folder=self.root/'.harness-runs/requirements/intake-sample';self.folder.mkdir(parents=True)
        self.state={'intake_id':'intake-sample','profile_id':'sample','repository':'example/private','repository_id':44,
            'issue_number':6,'issue_url':'https://github.com/example/private/issues/6','status':'SPEC_READY','attempts':0,
            'proposal_number':None,'accepted_comment':None,'generated_comments':[],'model_started':False,
            'implementation_started':False,'workspace':str(self.root/'workspace'),'base_commit':'a'*40,'profile_sha256':'b'*64}
        self.save(self.state);self.api=Mock();self.api.comments.return_value=[];self.provider=Mock();self.store=Mock()
        self.profile={'allowed_source_roots':['src/'],'verification_tests':['tests/test_app.py'],'analysis_timeout_seconds':180}
        self.service=IntakeService(self.root,github=self.api,store=self.store,provider=self.provider)
        self.service._load=lambda identity:(self.read(),self.profile,self.folder)
        self.service._context=Mock(return_value=(self.api,{'title':'목표','body':'목표'}))
        self.snapshot={'status':'','files':{'src/app.py':'source hash'}}
        self.service._workspace_snapshot=Mock(return_value=copy.deepcopy(self.snapshot))
        self.provider.execute.return_value=document()
    def save(self,value):self.folder.joinpath('state.json').write_text(json.dumps(value),encoding='utf-8')
    def read(self):return json.loads(self.folder.joinpath('state.json').read_text())
    def test_provider_observes_persisted_attempt_before_execution(self):
        def execute(*args,**kwargs):
            value=self.read();self.assertTrue(value['model_started']);self.assertFalse(value['model_completed']);self.assertEqual('CALLING',value['model_call_status'])
            self.assertEqual(False,kwargs['writable']);return document(20)
        self.provider.execute.side_effect=execute;result=self.service.propose('intake-sample')
        self.assertEqual('SPEC_DRAFT',result['status']);self.assertTrue(result['model_completed']);self.assertEqual('RETURNED',result['model_call_status'])
        self.assertEqual(20,len(json.loads((self.folder/'draft.json').read_text())['document']['stated_requirements']))
        self.assertIsNone(result['proposal_number']);self.assertFalse(result['implementation_started'])
    def test_validation_failure_records_completed_call_and_path(self):
        value=document();value['success_cases']={};self.provider.execute.return_value=value
        with self.assertRaises(SpecificationError) as caught:self.service.propose('intake-sample')
        state=self.read();self.assertTrue(state['model_started']);self.assertTrue(state['model_completed'])
        self.assertEqual('RETURNED',state['model_call_status']);self.assertEqual('RESULT_VALIDATION',state['failure_stage'])
        self.assertEqual('$.success_cases',state['last_error_detail']['path']);self.assertEqual(state['last_error_detail']['path'],caught.exception.context['path'])
        self.assertFalse((self.folder/'draft.json').exists());self.api.comment.assert_not_called();self.store.execute.assert_not_called()
    def test_call_failure_does_not_look_like_validation_failure_or_leak_exception(self):
        self.provider.execute.side_effect=TimeoutError('private-secret')
        with self.assertRaisesRegex(SpecificationError,'SPEC_MODEL_RESULT_UNCONFIRMED'):self.service.propose('intake-sample')
        state=self.read();self.assertTrue(state['model_started']);self.assertFalse(state['model_completed'])
        self.assertEqual('FAILED',state['model_call_status']);self.assertEqual('MODEL_CALL',state['failure_stage']);self.assertNotIn('private-secret',json.dumps(state))
    def test_factory_failure_does_not_claim_cli_was_called(self):
        self.service.provider_override=None
        with patch('requirement_intake.service.provider_factory',side_effect=RuntimeError('private-secret')):
            with self.assertRaises(SpecificationError):self.service.propose('intake-sample')
        state=self.read();self.assertFalse(state['model_started']);self.assertEqual('PREPARE_CALL',state['failure_stage'])
    def test_invalid_result_is_not_automatically_retried(self):
        value=document();value['success_cases']={};self.provider.execute.return_value=value
        for _ in range(2):
            with self.assertRaises(SpecificationError):self.service.propose('intake-sample')
        self.provider.execute.assert_called_once();self.assertEqual(1,self.read()['attempts'])
    def test_source_change_after_return_keeps_call_completion(self):
        self.service._workspace_snapshot.side_effect=[copy.deepcopy(self.snapshot),{'status':'changed','files':{}}]
        with self.assertRaisesRegex(SpecificationError,'READ_ONLY_SOURCE_CHANGED'):self.service.propose('intake-sample')
        state=self.read();self.assertTrue(state['model_completed']);self.assertEqual('SOURCE_RECHECK',state['failure_stage'])
    def test_old_state_is_read_without_fabricating_new_call_history(self):
        before=self.folder.joinpath('state.json').read_bytes();result=self.service.show('intake-sample')
        self.assertIsNone(result['model_call_status']);self.assertEqual(before,self.folder.joinpath('state.json').read_bytes())

if __name__=='__main__':unittest.main()
