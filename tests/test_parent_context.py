"""부모의 승인된 문서와 배정된 작업만 하위 문맥으로 전달하는지 확인한다."""
import copy
import unittest
from unittest.mock import Mock,patch
from harness_context.resolver import approved_parent
from harness_context.contracts import ContextError

class ParentContext(unittest.TestCase):
    def setUp(self):
        self.scope={'level':'CHILD','parent_issue':7,'feature_version':1,'task_key':'T01'}
        self.state={'issue_number':8};self.profile={'repository':'example/order-api','repository_id':44}
        self.task={'key':'T01','criteria':['AC01'],'goal':'저장 계약 확인'}
        self.snapshot={'parent_issue':7,'version':1,'tasks':[{'key':'T01','issue_number':8,'definition':self.task}]}
        self.record={'plan_sha256':'a'*64,'source':{'specification':{'summary':'X와 Y','acceptance_criteria':[{'id':'AC01','description':'수량 조회'}]},
            'specification_label':'S03','parent_specification':{'spec_number':3},'specification_approval_url':'https://github.com/example/order-api/issues/7#issuecomment-1'},
            'approval':{'html_url':'https://github.com/example/order-api/issues/7#issuecomment-2'}}
        self.store=Mock();self.store.call.return_value=self.snapshot
    def run_loader(self):
        with patch('feature_manager.store.Store',return_value=self.store),patch('feature_manager.runtime.api_for'),patch('feature_manager.runtime.verify_project',return_value=self.record) as verify:
            result=approved_parent('/unused',self.state,self.profile,self.scope)
            return result,verify
    def test_exact_approved_parent_and_assigned_criteria_are_loaded(self):
        value,verify=self.run_loader();verify.assert_called_once();self.assertEqual('S03',value['specification_label'])
        self.assertEqual(self.task,value['assigned_task']);self.assertEqual(['AC01'],[c['id'] for c in value['assigned_criteria']])
    def test_wrong_feature_version_is_not_silently_replaced(self):
        self.snapshot['version']=2
        with self.assertRaisesRegex(ContextError,'PARENT_BINDING_CHANGED'):self.run_loader()
    def test_wrong_task_binding_is_rejected(self):
        self.snapshot['tasks'][0]['issue_number']=99
        with self.assertRaisesRegex(ContextError,'TASK_BINDING_CHANGED'):self.run_loader()
    def test_unknown_criterion_is_rejected(self):
        self.task['criteria']=['AC99']
        with self.assertRaisesRegex(ContextError,'CRITERIA_CHANGED'):self.run_loader()
    def test_ordinary_task_does_not_query_feature_store(self):
        with patch('feature_manager.store.Store') as store:
            self.assertIsNone(approved_parent('/unused',{},self.profile,{'level':'TASK'}));store.assert_not_called()
