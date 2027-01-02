"""재시도는 승인된 명세의 정확한 버전에만 연결한다."""
import unittest
from unittest.mock import Mock
from command_queue.operations import Operations
from command_queue.contracts import Command,CommandError

class RetryTests(unittest.TestCase):
    def setUp(self):
        self.store=Mock();self.store.call.return_value={'role':'PARENT','intake_id':'intake-sample'}
        self.service=Mock();self.source={'specification_label':'S03','parent_specification':{'spec_sha256':'a'*64}}
        self.service._parent.return_value=({}, {},self.source,None);self.service.propose.return_value={'status':'AWAITING_FEATURE_APPROVAL'}
        self.operation=Operations('/unused',self.store,{'repository_id':44},Mock(),Mock());self.operation.features=lambda:(self.service,[None])
        self.request={'action':'FEATURE_PROPOSE','issue_number':7,'source':{'parameters':{'expected_specification':{'label':'S03','spec_sha256':'a'*64}}}}
    def test_expected_current_spec_can_propose(self):
        self.operation.apply(self.request,Command('FEATURE_PROPOSE'));self.service.propose.assert_called_once_with('intake-sample')
    def test_changed_spec_prevents_model(self):
        self.request['source']['parameters']['expected_specification']['label']='S02'
        with self.assertRaisesRegex(CommandError,'SPECIFICATION_CHANGED_BEFORE_RETRY'):self.operation.apply(self.request,Command('FEATURE_PROPOSE'))
        self.service.propose.assert_not_called()

if __name__=='__main__':unittest.main()
