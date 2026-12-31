"""범위 메타데이터가 실제 제공자 입력까지 전달되며 기존 결과는 재작성하지 않는지 확인한다."""
import copy
import json
import unittest
from unittest.mock import Mock,patch
import test_spec_generation as fixture
from test_spec_contracts import document
from requirement_intake.contracts import SpecificationError
from requirement_intake.prompts import PARENT_GUIDANCE,TASK_GUIDANCE

class ScopeGenerationTests(unittest.TestCase):
    setUp=fixture.GenerationTests.setUp
    read=fixture.GenerationTests.read
    save=fixture.GenerationTests.save
    def test_parent_scope_reaches_provider_and_new_draft_source(self):
        self.service.scope_reader=lambda state,p:{'level':'PARENT'}
        self.service.propose('intake-sample');text=self.provider.execute.call_args.args[0]
        self.assertIn(PARENT_GUIDANCE,text)
        draft=json.loads((self.folder/'draft.json').read_text());self.assertEqual({'level':'PARENT'},draft['source']['specification_scope'])
        self.assertEqual(1,self.read()['attempts']);self.assertFalse(self.read()['implementation_started'])
    def test_child_scope_reaches_provider(self):
        scope={'level':'CHILD','parent_issue':7,'feature_version':1,'task_key':'T01'}
        self.service.scope_reader=lambda state,p:copy.deepcopy(scope)
        self.service.propose('intake-sample');self.assertIn(TASK_GUIDANCE,self.provider.execute.call_args.args[0])
        self.assertEqual(scope,json.loads((self.folder/'draft.json').read_text())['source']['specification_scope'])
    def test_role_change_during_call_is_held(self):
        self.service.scope_reader=Mock(side_effect=[{'level':'PARENT'},{'level':'CHILD','parent_issue':6}])
        with self.assertRaisesRegex(SpecificationError,'SCOPE_CHANGED'):self.service.propose('intake-sample')
        self.assertEqual('SPEC_NEEDS_REVIEW',self.read()['status']);self.assertTrue(self.read()['model_completed'])
        self.assertFalse((self.folder/'draft.json').exists())
    def test_scope_lookup_failure_prevents_model_and_keeps_state(self):
        before=(self.folder/'state.json').read_bytes();self.service.scope_reader=Mock(side_effect=SpecificationError('SPEC_SCOPE_BINDING_CHANGED'))
        with self.assertRaises(SpecificationError):self.service.propose('intake-sample')
        self.provider.execute.assert_not_called();self.assertEqual(before,(self.folder/'state.json').read_bytes())
    def test_old_draft_is_only_input_and_snapshot_is_preserved(self):
        old={'document':document(),'markdown':'이전 명세','source':{'issue_url':self.state['issue_url']},'spec_sha256':'a'*64}
        (self.folder/'draft.json').write_text(json.dumps(old),encoding='utf-8');archive=self.folder/'proposal-1.json';archive.write_text(json.dumps(old),encoding='utf-8')
        preserved=archive.read_bytes();state=self.read();state['status']='SPEC_REVISION_REQUESTED';state['attempts']=1;self.save(state)
        self.service.scope_reader=lambda state,p:{'level':'PARENT'};self.service.propose('intake-sample')
        self.assertEqual(preserved,archive.read_bytes());self.assertEqual(2,self.read()['attempts']);self.assertFalse(self.read()['implementation_started'])
    def test_approved_parent_routes_to_decomposition_not_direct_registration(self):
        draft={'source':{'specification_scope':{'level':'PARENT'}},'document':{'registration_candidates':{'files':[],'tests':[]}}}
        (self.folder/'draft.json').write_text(json.dumps(draft),encoding='utf-8')
        with patch('requirement_intake.binding.local_binding',return_value={}),patch('requirement_intake.binding.validate_live'),patch('task_registration.service.Registrar.preview') as preview:
            with self.assertRaisesRegex(SpecificationError,'PARENT_REQUIRES_FEATURE_DECOMPOSITION'):self.service.registration('intake-sample')
        preview.assert_not_called()

if __name__=='__main__':unittest.main()
