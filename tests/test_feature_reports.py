"""새 댓글 누적, 불명 결과 중복 전송과 사람의 댓글 덮어쓰기를 방지한다."""
import copy
import hashlib
import unittest
from unittest.mock import patch,Mock
from feature_manager.report import publish,marker
from feature_manager.model import FeatureError
from feature_manager.api import API
from test_features import snapshot,task

class MemoryStore:
    def __init__(self):self.value=snapshot();self.records=[]
    def call(self,name,*args):
        if name=='snapshot':return copy.deepcopy(self.value)
        if name=='reserve_report':
            repo,parent,value,body,hashed=args
            if value!=self.value:raise FeatureError('FEATURE_REPORT_SOURCE_CHANGED')
            prior=next((r for r in reversed(self.records) if r['version']==value['version']),None)
            is_new=not prior or prior['body']!=body
            if is_new:
                if prior and prior['status']!='PUBLISHED':raise FeatureError('FEATURE_REPORT_PENDING_RECONCILIATION')
                prior={'repository_id':repo,'parent_issue':parent,'version':value['version'],
                    'report_number':1+(prior['report_number'] if prior else 0),'body':body,'body_sha256':hashed,
                    'snapshot':copy.deepcopy(value),'status':'RESERVED','comment':None}
                self.records.append(prior)
            previous=next((r for r in reversed(self.records) if r['version']==value['version'] and r['report_number']<prior['report_number'] and r['status']=='PUBLISHED'),None)
            return copy.deepcopy(prior)|{'new_reservation':is_new,'previous_report':copy.deepcopy(previous)}
        if name=='finish_report':
            repo,parent,version,number,status,comment=args
            record=next(r for r in self.records if r['version']==version and r['report_number']==number)
            if record['status']!='PUBLISHED':record.update(status=status,comment=copy.deepcopy(comment))
            return
        raise AssertionError(name)

class MemoryAPI:
    repo='example/project'
    def __init__(self):self.rows={};self.posts=0;self.updates=0;self.fail_before=False;self.fail_after=False
    def comments(self,parent):return copy.deepcopy(list(self.rows.values()))
    def get_comment(self,identity):return copy.deepcopy(self.rows[identity])
    def comment(self,parent,body):
        self.posts+=1;identity=len(self.rows)+100
        item={'id':identity,'body':body,'html_url':f'https://github.com/{self.repo}/issues/{parent}#issuecomment-{identity}',
            'issue_url':f'https://api.github.com/repos/{self.repo}/issues/{parent}','created_at':'2027-01-01T00:00:00Z',
            'updated_at':'2027-01-01T00:00:00Z','user':{'id':1,'type':'Bot','login':'github-actions[bot]'}}
        self.rows[identity]=item
        if self.fail_after:raise TimeoutError()
        return copy.deepcopy(item)
    def update_comment(self,identity,body):
        self.updates+=1
        if self.fail_before:raise TimeoutError()
        self.rows[identity].update(body=body,updated_at='2027-01-01T00:00:01Z')
        if self.fail_after:raise TimeoutError()
        return copy.deepcopy(self.rows[identity])

class ReportUpdates(unittest.TestCase):
    def setUp(self):self.store=MemoryStore();self.api=MemoryAPI()
    def run_report(self):return publish(self.store,self.api,4400,10)
    def changed(self):self.store.value['tasks'][0]['phase']='MERGED'
    def test_repeated_same_source_posts_only_once(self):
        first=self.run_report()
        for _ in range(8):self.assertEqual('UNCHANGED',self.run_report()['change'])
        self.assertEqual((1,0,1),(self.api.posts,self.api.updates,len(self.store.records)))
        self.assertEqual('CREATED',first['change'])
    def test_progress_updates_existing_comment_and_keeps_old_record(self):
        first=self.run_report();old=copy.deepcopy(self.store.records[0]);self.changed();next_result=self.run_report()
        self.assertEqual(first['comment_url'],next_result['comment_url'])
        self.assertEqual('UPDATED',next_result['change']);self.assertEqual((1,1),(self.api.posts,self.api.updates))
        self.assertEqual(old,self.store.records[0]);self.assertEqual(2,len(self.store.records))
    def test_seven_child_links_do_not_add_seven_comments(self):
        self.store.value['tasks']=[{'key':f'T{i:02d}','definition':task(f'T{i:02d}'),'issue_number':None,'issue_state':None} for i in range(1,8)]
        self.run_report()
        for i,row in enumerate(self.store.value['tasks'],11):row.update(issue_number=i,issue_state='open');self.run_report()
        self.assertEqual((1,7,8),(self.api.posts,self.api.updates,len(self.store.records)))
    def test_nonvisible_proof_change_does_not_write(self):
        self.run_report();self.store.value['tasks'][0]['proof']={'note':'new evidence'};self.run_report()
        self.assertEqual((1,0),(self.api.posts,self.api.updates))
    def test_return_to_previous_state_does_not_restore_old_report_number(self):
        self.run_report();old_body=self.store.records[0]['body'];self.changed();self.run_report()
        self.store.value['tasks'][0]['phase']='PR_REVIEW';self.run_report()
        self.assertEqual(old_body,self.store.records[-1]['body']);self.assertEqual(3,self.store.records[-1]['report_number'])
        self.assertEqual((1,2),(self.api.posts,self.api.updates))
    def test_new_feature_version_gets_its_own_summary(self):
        self.run_report();self.store.value['version']=2;self.run_report()
        self.assertEqual((2,0),(self.api.posts,self.api.updates))
    def test_update_delivered_but_response_lost_is_reconciled(self):
        self.run_report();self.changed();self.api.fail_after=True
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):self.run_report()
        self.api.fail_after=False
        self.assertEqual('RECONCILED',self.run_report()['change']);self.assertEqual((1,1),(self.api.posts,self.api.updates))
    def test_unknown_update_not_delivered_is_not_resent(self):
        self.run_report();self.changed();self.api.fail_before=True
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):self.run_report()
        self.api.fail_before=False
        with self.assertRaisesRegex(FeatureError,'NO_AUTO_RETRY'):self.run_report()
        self.assertEqual((1,1),(self.api.posts,self.api.updates))
    def test_unknown_initial_post_is_reconciled(self):
        self.api.fail_after=True
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):self.run_report()
        self.api.fail_after=False
        self.assertEqual('RECONCILED',self.run_report()['change']);self.assertEqual(1,self.api.posts)
    def test_new_progress_cannot_overtake_unknown_update(self):
        self.run_report();self.changed();self.api.fail_before=True
        with self.assertRaises(FeatureError):self.run_report()
        self.api.fail_before=False;self.store.value['tasks'][0]['phase']='BEHAVIOR_VERIFIED'
        with self.assertRaisesRegex(FeatureError,'PENDING_RECONCILIATION'):self.run_report()
        self.assertEqual((1,1,2),(self.api.posts,self.api.updates,len(self.store.records)))
    def test_human_edit_is_not_overwritten(self):
        self.run_report();self.changed();self.api.rows[100]['body']='사람이 고친 내용'
        with self.assertRaisesRegex(FeatureError,'CHANGED'):self.run_report()
        self.assertEqual(0,self.api.updates)
    def test_changed_actor_is_rejected(self):
        self.run_report();self.changed();self.api.rows[100]['user']['id']=999
        with self.assertRaisesRegex(FeatureError,'CHANGED'):self.run_report()
        self.assertEqual(0,self.api.updates)
    def test_wrong_issue_is_not_modified(self):
        self.run_report();self.changed();self.api.rows[100]['issue_url']='https://api.github.com/repos/example/project/issues/999'
        with self.assertRaisesRegex(FeatureError,'CHANGED'):self.run_report()
        self.assertEqual(0,self.api.updates)
    def test_hidden_comment_is_not_modified(self):
        self.run_report();self.changed();self.api.rows[100]['minimized']=True
        with self.assertRaisesRegex(FeatureError,'CHANGED'):self.run_report()
        self.assertEqual(0,self.api.updates)
    def test_missing_migration_does_not_fall_back_to_new_comments(self):
        original=self.store.call
        def call(name,*args):
            result=original(name,*args)
            if name=='reserve_report':result.pop('previous_report')
            return result
        self.store.call=call
        with self.assertRaisesRegex(FeatureError,'MIGRATION_REQUIRED'):self.run_report()
        self.assertEqual(0,self.api.posts)
    def test_no_approved_feature_does_not_post(self):
        self.store.value=None;self.assertEqual('NO_APPROVED_FEATURE',self.run_report()['status']);self.assertEqual(0,self.api.posts)

class APIReportBoundary(unittest.TestCase):
    def test_only_exact_comment_patch_endpoint_is_allowed(self):
        api=API('example/project','unused')
        for path,payload in [('/issues/10',{'body':'x'}),('/issues/comments/5',{'state':'closed'}),('/issues/comments/5',{'body':'x','state':'closed'}),('/pulls/5',{'body':'x'})]:
            with self.subTest(path=path,payload=payload),self.assertRaises(FeatureError):api.request('PATCH','/repos/example/project'+path,payload)
    def test_comment_patch_uses_fixed_repo_and_body(self):
        api=API('example/project','unused');response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False);response.read.return_value=b'{}'
        opener=Mock();opener.open.return_value=response
        with patch('feature_manager.api.build_opener',return_value=opener):api.update_comment(55,'새 진행 요약')
        request=opener.open.call_args.args[0]
        self.assertEqual('PATCH',request.method);self.assertEqual('https://api.github.com/repos/example/project/issues/comments/55',request.full_url)

if __name__=='__main__':unittest.main()
