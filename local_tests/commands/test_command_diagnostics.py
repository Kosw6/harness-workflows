"""명세 검증 위치를 GitHub 결과 안내까지 전달하되 원문 값은 노출하지 않는다."""
import json
from pathlib import Path
import tempfile
import unittest
from command_queue.service import Service
from requirement_intake.contracts import SpecificationError
from fakes import Database,GitHub,policy
from test_contracts import P

class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.db=Database();self.api=GitHub();config=policy(self.root)
        self.service=Service(self.root,store=self.db,api_factory=lambda p:self.api,policy=config)
        self.service.profiles=lambda:[P|{'id':'sample'}]
    def run_failure(self,error):
        class InvalidOperation:
            def __init__(self,*args):pass
            def apply(self,*args):raise error
        self.service.operations_factory=InvalidOperation
        self.api.user_comment(self.db,'#하네스상위')
        for _ in range(4):self.service.tick()
        self.assertEqual(1,len(self.api.posts));return self.api.posts[0]['body']
    def test_validation_path_reaches_notice_without_success_text(self):
        body=self.run_failure(SpecificationError('SPEC_LIST_INVALID',path='$.success_cases',expected='array',actual='object'))
        self.assertIn('$.success_cases',body);self.assertIn('SPEC_LIST_INVALID',body)
        self.assertNotIn('상위 작업으로 접수했습니다',body)
    def test_unknown_exception_does_not_leak_details_or_show_success(self):
        body=self.run_failure(RuntimeError('private-secret'))
        self.assertNotIn('private-secret',body);self.assertNotIn('상위 작업으로 접수했습니다',body)
        self.assertIn('NEEDS_REVIEW',body)

if __name__=='__main__':unittest.main()
