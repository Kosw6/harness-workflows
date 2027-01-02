import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from command_queue.service import Service
from command_queue.contracts import CommandError
from fakes import Database,GitHub,FakeOperations,policy
from test_contracts import P

class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.db=Database();self.api=GitHub();self.policy=policy(self.root)
        FakeOperations.calls=[];FakeOperations.model_calls=0;FakeOperations.implementations=0;FakeOperations.approved=False;FakeOperations.fail_action=None
        self.s=Service(self.root,store=self.db,api_factory=lambda p:self.api,operations_factory=FakeOperations,policy=self.policy)
        self.s.profiles=lambda:[P|{'id':'sample'}]
    def tick(self):return self.s.tick()
    def drain(self,limit=30):
        for _ in range(limit):
            result=self.tick()
            if result['profiles'][0]['execution']['status']=='IDLE':return
        self.fail('queue did not drain')
    def test_pc_off_raw_events_wait_until_tick(self):
        self.api.user_comment(self.db,'#하네스상위');self.assertFalse(self.db.requests);self.assertEqual(0,FakeOperations.model_calls)
        self.drain();self.assertEqual(1,FakeOperations.model_calls)
    def test_same_comment_and_duplicate_scan_do_not_rerun(self):
        self.api.user_comment(self.db,'#하네스상위');self.drain();self.db.cursor=0;self.drain()
        self.assertEqual(1,FakeOperations.calls.count('PARENT_START'));self.assertEqual(1,FakeOperations.model_calls)
    def test_spec_and_feature_require_separate_owner_commands(self):
        self.api.user_comment(self.db,'#하네스상위');self.drain();self.assertNotIn('FEATURE_PROPOSE',FakeOperations.calls)
        self.api.user_comment(self.db,'#하네스명세승인 S01');self.drain();self.assertIn('FEATURE_PROPOSE',FakeOperations.calls);self.assertNotIn('FEATURE_MATERIALIZE',FakeOperations.calls)
        self.api.user_comment(self.db,'#하네스분해승인 F01');self.drain();self.assertIn('CHILD_START',FakeOperations.calls)
    def test_approval_does_not_start_implementation(self):
        self.db.managed[6]={'role':'CHILD'}
        self.api.user_comment(self.db,'#하네스승인 A01');self.drain();self.assertTrue(FakeOperations.approved);self.assertEqual(0,FakeOperations.implementations)
        self.api.user_comment(self.db,'#하네스구현시작 A01');self.drain();self.assertEqual(1,FakeOperations.implementations);self.assertIn('PR_PUBLISH',FakeOperations.calls)
    def test_start_without_approval_is_held(self):
        self.db.managed[6]={'role':'CHILD'};self.api.user_comment(self.db,'#하네스구현시작 A01');self.drain()
        self.assertEqual(0,FakeOperations.implementations);self.assertTrue(any(r['status']=='NEEDS_REVIEW' for r in self.db.requests.values()))
    def test_other_author_ignored(self):
        self.api.user_comment(self.db,'#하네스상위',author=8);self.drain();self.assertFalse(self.db.requests)
    def test_comment_edited_after_receiving_never_executes(self):
        c=self.api.user_comment(self.db,'#하네스상위');self.s.scan(self.s.profiles()[0]);self.api.comments_by_id[c['id']]['body']='#하네스구현시작 A01'
        self.drain();self.assertEqual([],FakeOperations.calls)
    def test_new_issue_body_tag_survives_notice_and_metadata_changes(self):
        issue=self.api.issue(6);self.api.record['body']='#하네스상위\n새 목표와 제약';issue['body']=self.api.record['body']
        self.db.events.append({'event_id':1,'event_type':'issues','event_action':'opened','issue_number':6,'payload':{'issue':issue}})
        self.api.record['updated_at']='2026-12-31T02:00:00Z';self.drain();self.assertEqual(1,FakeOperations.model_calls)
    def test_editing_existing_issue_body_does_not_trigger_role_command(self):
        issue=self.api.issue(6);issue['body']='#하네스상위'
        self.db.events.append({'event_id':1,'event_type':'issues','event_action':'edited','issue_number':6,'payload':{'issue':issue}})
        self.drain();self.assertFalse(self.db.requests)
    def test_deleted_comment_never_executes(self):
        c=self.api.user_comment(self.db,'#하네스상위');self.s.scan(self.s.profiles()[0]);del self.api.comments_by_id[c['id']]
        self.drain();self.assertEqual([],FakeOperations.calls)
    def test_legacy_issue_not_automatically_managed(self):
        self.api.user_comment(self.db,'#하네스승인 A01');self.drain();self.assertEqual([],FakeOperations.calls);self.assertFalse(self.api.posts)
    def test_explicit_parent_tag_does_not_adopt_existing_registered_task(self):
        self.api.user_comment(self.db,'#하네스상위')
        with patch('task_registration.service.list_jobs',return_value=[{'repository':'example/private','issue_number':6}]):self.drain()
        self.assertEqual([],FakeOperations.calls);self.assertFalse(self.api.posts)
    def test_model_failure_is_not_retried_and_secret_is_not_reported(self):
        FakeOperations.fail_action='SPEC_PROPOSE';self.api.user_comment(self.db,'#하네스상위');self.drain();self.drain()
        self.assertEqual(1,FakeOperations.calls.count('SPEC_PROPOSE'));self.assertNotIn('secret-private',json.dumps(list(self.db.requests.values())))
        self.assertTrue(any('자동으로 모델' in p['body'] for p in self.api.posts))
    def test_expired_running_request_is_not_reclaimed(self):
        self.api.user_comment(self.db,'#하네스상위');self.s.scan(self.s.profiles()[0]);self.db.call('claim',44,'token','owner',30);self.db.now+=31
        self.drain();self.assertEqual([],FakeOperations.calls);self.assertEqual('NEEDS_REVIEW',next(iter(self.db.requests.values()))['status'])
    def test_disabled_policy_does_not_scan_or_execute(self):
        self.api.user_comment(self.db,'#하네스상위');self.s.policy['enabled']=False;self.assertEqual('DISABLED',self.tick()['status']);self.assertEqual([],self.db.calls)
    def test_database_enqueue_failure_does_not_ack_raw_event(self):
        self.api.user_comment(self.db,'#하네스상위');original=self.db.call
        def unavailable(name,*args):
            if name=='enqueue':raise CommandError('COMMAND_DATABASE_UNAVAILABLE')
            return original(name,*args)
        self.db.call=unavailable
        with self.assertRaises(CommandError):self.s.scan(self.s.profiles()[0])
        self.assertEqual(0,self.db.cursor);self.db.call=original;self.drain();self.assertEqual(1,FakeOperations.model_calls)
    def test_missing_github_credential_is_recorded_without_model(self):
        self.api.user_comment(self.db,'#하네스상위');self.s.api_factory=lambda p:(_ for _ in ()).throw(RuntimeError('secret-private'))
        self.tick();row=next(iter(self.db.requests.values()));self.assertEqual('REJECTED',row['status']);self.assertEqual(0,FakeOperations.model_calls)
    def test_edited_notice_is_not_reported_as_published(self):
        self.api.user_comment(self.db,'#하네스상위');self.tick();original=self.api.get_comment
        def changed(ident):
            value=original(ident)
            if 'harness-command:' in value['body']:value['updated_at']='2026-12-31T02:00:00Z'
            return value
        self.api.get_comment=changed;self.drain()
        notices=[r for r in self.db.requests.values() if r['action']=='NOTICE'];self.assertTrue(notices);self.assertTrue(all(r['status']=='NEEDS_REVIEW' for r in notices))
    def test_offline_command_batch_keeps_both_request_ids(self):
        self.api.user_comment(self.db,'#하네스상위');self.api.user_comment(self.db,'#하네스명세승인 S01');self.s.scan(self.s.profiles()[0]);self.assertEqual(2,len(self.db.requests))
    def test_notice_timeout_does_not_repeat_post(self):
        class NoFollow(FakeOperations):
            def apply(self,r,c):
                value=super().apply(r,c);value['next']=[];return value
        self.s.operations_factory=NoFollow
        self.api.user_comment(self.db,'#하네스상위');self.tick()
        original=self.api.comment
        def unknown(*args):original(*args);raise TimeoutError()
        self.api.comment=unknown;self.tick();attempts=len(self.api.posts);self.drain();self.assertEqual(attempts,len(self.api.posts))
    def test_notice_uses_real_operation_nested_spec_result(self):
        self.s.notice({'command_id':'notice-1','issue_number':6,'repository_id':44,'source':{'parent_command':'parent-1','parameters':{
            'command_action':'SPEC_PUBLISH','target':'','result':{'status':'COMPLETED','details':{'status':'SPEC_PROPOSED','proposal_number':2}}}}},self.api,lambda:None)
        self.assertIn('#하네스명세승인 S02',self.api.posts[-1]['body'])
    def test_notice_from_different_author_is_not_reconciled(self):
        req={'command_id':'notice-1','issue_number':6,'repository_id':44,'source':{'parent_command':'parent-1','parameters':{
            'command_action':'PARENT_START','result':{'status':'COMPLETED'}}}}
        self.s.notice(req,self.api,lambda:None);self.api.comments_by_id[self.api.posts[-1]['id']]['user']['id']=8
        with self.assertRaisesRegex(CommandError,'NOTICE_CHANGED'):self.s.notice(req,self.api,lambda:None)

if __name__=='__main__':unittest.main()
