"""도움말은 새 업무를 만들거나 모델을 호출하지 않고 답글만 게시한다."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from command_queue.service import Service
from command_queue.help import HELP_TITLE
from fakes import Database,GitHub,policy
from test_contracts import P

class HelpServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.db=Database();self.api=GitHub();config=policy(self.root)
        def prohibited(*args):raise AssertionError('도움말에서 모델·업무 실행기를 생성하면 안 된다.')
        self.service=Service(self.root,store=self.db,api_factory=lambda p:self.api,operations_factory=prohibited,policy=config)
        self.service.profiles=lambda:[P|{'id':'sample'}]
    def drain(self):
        for _ in range(6):self.service.tick()
    def test_unmanaged_issue_gets_help_without_registration(self):
        self.api.user_comment(self.db,'#하네스도움말');self.drain()
        self.assertEqual({},self.db.managed);self.assertEqual(1,len(self.api.posts));self.assertTrue(self.api.posts[0]['body'].startswith(HELP_TITLE))
        self.assertEqual({'HELP','NOTICE'},{r['action'] for r in self.db.requests.values()})
    def test_existing_business_binding_and_state_file_are_unchanged(self):
        self.db.managed[6]={'role':'PARENT','intake_id':'intake-test','proposal_number':2};binding=copy.deepcopy(self.db.managed)
        state=self.root/'state.json';state.write_text('{"status":"SPEC_PROPOSED"}');before=state.read_bytes()
        self.api.user_comment(self.db,'#하네스도움말 명세');self.drain()
        self.assertEqual(binding,self.db.managed);self.assertEqual(before,state.read_bytes())
    def test_replayed_event_does_not_repeat_reply(self):
        self.api.user_comment(self.db,'#하네스도움말');self.drain();self.db.cursor=0;self.drain();self.assertEqual(1,len(self.api.posts))
    def test_specific_tag_topic_is_preserved(self):
        self.api.user_comment(self.db,'#하네스도움말 #하네스상위');self.drain()
        self.assertIn('상위 작업으로 접수',self.api.posts[0]['body']);self.assertNotIn('| `#하네스수정 A01`',self.api.posts[0]['body'])
    def test_other_author_is_ignored(self):
        self.api.user_comment(self.db,'#하네스도움말',author=8);self.drain();self.assertFalse(self.api.posts);self.assertFalse(self.db.requests)
    def test_edited_request_is_not_executed(self):
        comment=self.api.user_comment(self.db,'#하네스도움말');self.service.scan(self.service.profiles()[0])
        self.api.comments_by_id[comment['id']]['body']='#하네스구현시작 A01';self.drain();self.assertFalse(self.api.posts)
    def test_server_reply_event_does_not_loop(self):
        self.api.user_comment(self.db,'#하네스도움말');self.drain();reply=self.api.posts[0]
        self.db.events.append({'event_id':2,'event_type':'issue_comment','event_action':'created','issue_number':6,'payload':{'comment':reply}})
        self.drain();self.assertEqual(1,len(self.api.posts))
    def test_disabled_loop_does_not_post_help(self):
        self.api.user_comment(self.db,'#하네스도움말');self.service.policy['enabled']=False;self.drain();self.assertFalse(self.api.posts)
    def test_a_approval_parser_does_not_treat_help_as_revision(self):
        from approval_bridge.commands import parse_command
        self.assertEqual('ignore',parse_command('#하네스도움말 #하네스승인').action)

if __name__=='__main__':unittest.main()
