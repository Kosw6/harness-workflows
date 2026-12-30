import os
os.environ["HARNESS_EXPECTED_REPOSITORY"]="example/project"
os.environ["HARNESS_EXPECTED_REPOSITORY_ID"]="4400"
os.environ["HARNESS_EXPECTED_OWNER_ID"]="7"
"""PR 수집은 실행 승인이 아니며 잘못된 저장소, 역순 이벤트, 중복을 차단해야 한다."""
import copy
import unittest
from datetime import datetime, timezone
import ingest_pr as pr
from test_ingest import FakeConnection, FakeCursor


def fixture(kind='pull_request_target',action='opened'):
    p=dict(id=40,number=4,title='연습 PR',body='#하네스승인 A02, 실행하지 않을 자료',state='open',draft=True,merged=False,
        user={'login':'Kosw6'},head={'ref':'fix/q93','sha':'a'*40},base={'ref':'practice/base','sha':'b'*40,'repo':{'id':pr.REPOSITORY_ID}},
        created_at='2026-12-28T01:00:00Z',updated_at='2026-12-28T01:00:00Z',merged_at=None,closed_at=None)
    payload=dict(action=action,repository={'id':pr.REPOSITORY_ID,'full_name':pr.REPOSITORY,'owner':{'id':pr.OWNER_ID}},pull_request=p)
    env=dict(GITHUB_EVENT_NAME=kind,GITHUB_REPOSITORY=pr.REPOSITORY,GITHUB_REPOSITORY_ID=str(pr.REPOSITORY_ID),GITHUB_RUN_ID='123',GITHUB_RUN_ATTEMPT='1')
    snapshot=dict(pr=p,reviews=[],comments=[],observed_at=datetime.now(timezone.utc))
    return payload,env,snapshot


class PRIngestTest(unittest.TestCase):
    def test_draft(self):
        e=pr.normalize(*fixture());self.assertTrue(e['pr']['draft']);self.assertFalse(e['pr']['merged'])
    def test_merged(self):
        p,e,s=fixture(action='closed');s['pr'].update(state='closed',merged=True,merged_at='2026-12-28T02:00:00Z')
        self.assertTrue(pr.normalize(p,e,s)['pr']['merged'])
    def test_invalid_merge(self):
        p,e,s=fixture();s['pr']['merged']=True
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_closed_without_merge(self):
        p,e,s=fixture(action='closed');s['pr']['state']='closed'
        self.assertFalse(pr.normalize(p,e,s)['pr']['merged'])
    def test_reopened(self):
        p,e,s=fixture(action='reopened');self.assertEqual('open',pr.normalize(p,e,s)['pr']['pr_state'])
    def test_repository_isolation(self):
        p,e,s=fixture();p['repository']['id']=8
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_owner_isolation(self):
        p,e,s=fixture();p['repository']['owner']['id']=8
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_context_isolation(self):
        p,e,s=fixture();e['GITHUB_REPOSITORY']='other/repo'
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_pr_identity(self):
        p,e,s=fixture();s=copy.deepcopy(s);s['pr']['number']=8
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_base_repository(self):
        p,e,s=fixture();s['pr']['base']['repo']['id']=8
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_invalid_sha(self):
        p,e,s=fixture();s['pr']['head']['sha']='$(command)'
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_body_remains_data(self):
        event=pr.normalize(*fixture());self.assertIn('#하네스승인',event['pr']['body']);self.assertNotIn('approval',event)
    def test_duplicate(self):
        c=FakeConnection(True);self.assertEqual('DUPLICATE',pr.ingest(c,pr.normalize(*fixture())));self.assertEqual(2,len(c.c.calls))
    def test_rerun_key(self):
        p,e,s=fixture();a=pr.normalize(p,e,s);e['GITHUB_RUN_ATTEMPT']='2';self.assertEqual(a['delivery_key'],pr.normalize(p,e,s)['delivery_key'])
    def test_review_approved_is_only_metadata(self):
        p,e,s=fixture('pull_request_review','submitted');s['reviews']=[dict(id=45,user={'login':'reviewer'},state='APPROVED',body='검토',commit_id='a'*40,submitted_at='2026-12-28T02:00:00Z')]
        result=pr.normalize(p,e,s);self.assertEqual('APPROVED',result['reviews'][0]['review_state']);self.assertNotIn('run_id',result)
    def test_review_dismissed(self):
        p,e,s=fixture('pull_request_review','dismissed');s['reviews']=[dict(id=45,user={'login':'reviewer'},state='DISMISSED',body='',commit_id='a'*40,submitted_at='2026-12-28T02:00:00Z')]
        self.assertEqual('DISMISSED',pr.normalize(p,e,s)['reviews'][0]['review_state'])
    def test_invalid_review(self):
        p,e,s=fixture();s['reviews']=[dict(state='EXECUTE')]
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_discussion_deleted(self):
        p,e,s=fixture('issue_comment','deleted');p['issue']={'number':4,'pull_request':{}};p['comment']=dict(id=500,user={'login':'Kosw6'},body='삭제',created_at='2026-12-28T01:00:00Z',updated_at='2026-12-28T01:00:00Z')
        c=pr.normalize(p,e,s)['comments'][0];self.assertIsNotNone(c['deleted_at']);self.assertEqual('discussion',c['comment_kind'])
    def test_plain_issue_comment_not_pr(self):
        p,e,s=fixture('issue_comment','created');p['issue']={'number':1};self.assertIsNone(pr.event_number(p,e))
    def test_unexpected_event(self):
        p,e,s=fixture();e['GITHUB_EVENT_NAME']='push'
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_dispatch_number_is_integer(self):
        p,e,s=fixture('workflow_dispatch','snapshot');p['inputs']={'pr_number':'4; echo x'}
        with self.assertRaises(ValueError):pr.normalize(p,e,s)
    def test_snapshot_pagination(self):
        p,_,_=fixture();calls=[]
        def get(path):
            calls.append(path)
            if '?per_page' not in path:return p['pull_request']
            return [dict(id=x) for x in range(100)] if '/reviews?' in path and path.endswith('&page=1') else []
        result=pr.collect(get,4);self.assertEqual(100,len(result['reviews']));self.assertEqual(6,len(calls))
    def test_snapshot_change_rejected(self):
        p,_,_=fixture();count=0
        def get(path):
            nonlocal count
            if '?' in path:return []
            count+=1;r=copy.deepcopy(p['pull_request']);r['head']['sha']=('a' if count==1 else 'c')*40;return r
        with self.assertRaises(ValueError):pr.collect(get,4)
    def test_ordering_and_terminal_guards(self):
        event=pr.normalize(*fixture());c=FakeCursor();pr.upsert(c,'github_pull_request',event['pr'],['repository_id','pr_number'])
        q,args=c.calls[0];q=q.as_string();self.assertIn('excluded.observed_at',q);self.assertIn('NOT current.merged OR excluded.merged',q);self.assertNotIn(event['pr']['body'],q)
    def test_deleted_comment_is_terminal(self):
        c=FakeCursor();pr.upsert(c,'github_pr_comment',dict(repository_id=1,github_comment_id=2,deleted_at=None,observed_at='now',source_event_run_id=4),['repository_id','github_comment_id'])
        self.assertIn('current.deleted_at IS NULL',c.calls[0][0].as_string())
    def test_no_snapshot_secrets(self):
        p,e,s=fixture();e['SECRET']='secret-should-not-copy';self.assertNotIn('secret-should-not-copy',str(pr.normalize(p,e,s)))
    def test_review_edit_audit_keeps_content_not_credentials(self):
        p,e,s=fixture('pull_request_review','edited');p['review']={'id':45,'state':'commented','body':'검토 수정','user':{'login':'reviewer'},'token':'never-copy'}
        audit=pr.normalize(p,e,s)['payload'];self.assertEqual('검토 수정',audit['review']['body']);self.assertNotIn('never-copy',str(audit))
    def test_pr_content_audit_survives_projection_edit(self):
        p,e,s=fixture();event=pr.normalize(p,e,s);original=event['payload']['body'];s['pr']['body']='바뀐 본문'
        self.assertEqual(original,event['payload']['body']);self.assertNotEqual(original,pr.normalize(p,e,s)['payload']['body'])


if __name__=='__main__':unittest.main()
