"""외부 GitHub, DB, 모델 없이 분해 계약과 완료 집계, 댓글 중복 방지를 검증한다."""
import copy
import unittest
from unittest.mock import Mock
from feature_manager.model import validate,aggregate,render_summary,FeatureError,children_signature
from feature_manager.api import API
from feature_manager.report import publish,marker

def task(key='T01',deps=None,criteria=None):
    return {'key':key,'title':key+' 작업','goal':'사용자 흐름을 완성한다','scope':['해당 기능'],
        'success_checks':['정상 반환'],'failure_checks':['실패 시 기존 자료 유지'],
        'criteria':criteria or ['AC01'],'depends_on':deps or []}

def snapshot():
    return {'repository_id':4400,'repository':'example/project','parent_issue':10,'version':1,
        'summary':'상위 목표','tasks':[{'key':'T01','definition':task(),'issue_number':11,'issue_state':'open',
        'phase':'PR_REVIEW','phase_sequence':1,'proof':{},'run_id':'run-a','stale':False}], 'parent_state':'open','integration':None}

class Contracts(unittest.TestCase):
    def plan(self,*tasks):return {'summary':'하위 작업으로 나눈다','tasks':list(tasks or [task()])}
    def test_valid_dag(self):
        plan=self.plan(task(),task('T02',[{'task':'T01','requires':'MERGED'}]))
        self.assertEqual(plan,validate(plan,['AC01']))
    def test_missing_parent_criterion(self):
        with self.assertRaisesRegex(FeatureError,'NOT_COVERED'):validate(self.plan(),['AC01','AC02'])
    def test_unknown_criterion(self):
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):validate(self.plan(task(criteria=['OTHER'])),['AC01'])
    def test_cycle(self):
        with self.assertRaisesRegex(FeatureError,'CYCLE'):
            validate(self.plan(task(deps=[{'task':'T02','requires':'MERGED'}]),task('T02',[{'task':'T01','requires':'MERGED'}])),['AC01'])
    def test_self_dependency(self):
        with self.assertRaisesRegex(FeatureError,'DEPENDENCY_INVALID'):validate(self.plan(task(deps=[{'task':'T01','requires':'MERGED'}])),['AC01'])
    def test_unknown_dependency(self):
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):validate(self.plan(task(deps=[{'task':'T02','requires':'MERGED'}])),['AC01'])
    def test_approval_text_is_not_a_supported_dependency(self):
        with self.assertRaisesRegex(FeatureError,'INVALID'):validate(self.plan(task(deps=[{'task':'T02','requires':'APPROVED'}])),['AC01'])
    def test_duplicate_keys(self):
        with self.assertRaisesRegex(FeatureError,'DUPLICATE'):validate(self.plan(task(),task()),['AC01'])
    def test_nonstring_scope(self):
        value=task();value['scope']=[{}]
        with self.assertRaises(FeatureError):validate(self.plan(value),['AC01'])
    def test_model_cannot_add_approval(self):
        value=self.plan();value['approved']=True
        with self.assertRaises(FeatureError):validate(value,['AC01'])

class Progress(unittest.TestCase):
    def setUp(self):self.value=snapshot();self.row=self.value['tasks'][0]
    def test_updates_before_close(self):
        self.assertIn('PR 검토',render_summary(self.value));self.assertEqual(0,aggregate(self.value)['complete'])
    def test_closed_without_verification_is_incomplete(self):
        self.row['issue_state']='closed'
        self.assertIn('종료됨, 검증 미완료',render_summary(self.value));self.assertEqual(0,aggregate(self.value)['complete'])
    def test_checkbox_in_title_cannot_complete_task(self):
        self.row['definition']['title']='[x] 완료';self.row['issue_state']='closed'
        self.assertEqual(0,aggregate(self.value)['complete'])
    def test_verified_open_waits_developer(self):
        self.row['phase']='RETROSPECTIVE_COMPLETED'
        result=aggregate(self.value);self.assertEqual(1,result['verified']);self.assertEqual(0,result['complete'])
        self.assertIn('개발자 종료 대기',result['rows'][0]['status'])
    def test_merged_is_not_complete(self):
        self.row['phase']='MERGED';self.row['issue_state']='closed'
        self.assertEqual(1,aggregate(self.value)['merged']);self.assertEqual(0,aggregate(self.value)['complete'])
    def test_deleted_is_not_verified(self):
        self.row.update(phase='RETROSPECTIVE_COMPLETED',issue_state='deleted')
        result=aggregate(self.value);self.assertEqual(0,result['verified']);self.assertEqual(0,result['merged'])
    def test_reopened_child_invalidates_integration(self):
        self.row.update(phase='RETROSPECTIVE_COMPLETED',issue_state='closed')
        self.value['integration']={'children_sha256':children_signature(self.value)}
        self.assertTrue(aggregate(self.value)['ready_to_close'])
        self.row['issue_state']='open';self.assertFalse(aggregate(self.value)['ready_to_close'])
        self.assertFalse(aggregate(self.value)['integration_verified'])
    def test_changed_pr_invalidates_complete(self):
        self.row.update(phase='RETROSPECTIVE_COMPLETED',issue_state='closed',stale=True)
        self.assertEqual(0,aggregate(self.value)['complete'])
    def test_parent_closed_early_warns(self):
        self.value['parent_state']='closed';self.assertIn('상위 이슈 종료됨, 검증 미완료',render_summary(self.value))
    def test_behavior_dependency_is_stricter_than_merge(self):
        self.row['phase']='MERGED'
        self.value['tasks'].append({'key':'T02','definition':task('T02',[{'task':'T01','requires':'BEHAVIOR_VERIFIED'}]),'issue_number':12,'issue_state':'open'})
        self.assertTrue(aggregate(self.value)['rows'][1]['blocked_by'])
        self.row['phase']='BEHAVIOR_VERIFIED';self.assertFalse(aggregate(self.value)['rows'][1]['blocked_by'])
    def test_deleted_predecessor_blocks(self):
        self.row.update(phase='MERGED',issue_state='deleted')
        self.value['tasks'].append({'key':'T02','definition':task('T02',[{'task':'T01','requires':'MERGED'}]),'issue_number':12,'issue_state':'open'})
        self.assertTrue(aggregate(self.value)['rows'][1]['blocked_by'])

class Reports(unittest.TestCase):
    def setUp(self):
        self.value=snapshot();self.record={'repository_id':4400,'parent_issue':10,'version':1,'report_number':1,'body':'요약','body_sha256':'a'*64,'status':'RESERVED','new_reservation':True,'previous_report':None}
        self.store=Mock();self.api=Mock();self.api.repo='example/project';self.api.comments.return_value=[]
        self.store.call.side_effect=lambda name,*args:copy.deepcopy(self.value if name=='snapshot' else self.record if name=='reserve_report' else None)
        def comment(number,body):return {'id':5,'body':body,'html_url':'https://github.com/example/project/issues/10#issuecomment-5','issue_url':'https://api.github.com/repos/example/project/issues/10'}
        self.api.comment.side_effect=comment
        self.api.get_comment.side_effect=lambda identity:comment(10,'요약\n\n'+marker(self.record))
    def test_new_reservation_posts_once(self):
        self.assertEqual('PUBLISHED',publish(self.store,self.api,4400,10)['status']);self.api.comment.assert_called_once()
    def test_unknown_reservation_does_not_repost(self):
        self.record.update(new_reservation=False,status='UNKNOWN')
        with self.assertRaisesRegex(FeatureError,'NO_AUTO_RETRY'):publish(self.store,self.api,4400,10)
        self.api.comment.assert_not_called()
    def test_transport_failure_preserves_unknown(self):
        self.api.comment.side_effect=TimeoutError()
        with self.assertRaisesRegex(FeatureError,'UNKNOWN'):publish(self.store,self.api,4400,10)
        self.assertIn('UNKNOWN',self.store.call.call_args.args)
    def test_existing_comment_is_reconciled_without_post(self):
        from feature_manager.report import marker
        self.record.update(status='UNKNOWN',new_reservation=False)
        item={'id':5,'body':'요약\n\n'+marker(self.record),'html_url':'https://github.com/example/project/issues/10#issuecomment-5','issue_url':'https://api.github.com/repos/example/project/issues/10'}
        self.api.comments.return_value=[item];self.api.get_comment.side_effect=None;self.api.get_comment.return_value=item
        self.assertEqual('PUBLISHED',publish(self.store,self.api,4400,10)['status']);self.api.comment.assert_not_called()
    def test_edited_report_is_rejected(self):
        self.record.update(status='PUBLISHED',comment={'id':5});self.api.get_comment.side_effect=None;self.api.get_comment.return_value={'id':5,'body':'변경됨'}
        with self.assertRaisesRegex(FeatureError,'CHANGED'):publish(self.store,self.api,4400,10)

class APIBoundary(unittest.TestCase):
    def test_no_close_or_merge(self):
        api=API('example/project','unused')
        for method,path in [('PATCH','/issues/10'),('PUT','/pulls/2/merge'),('POST','/actions/workflows/code/dispatches')]:
            with self.assertRaises(FeatureError):api.request(method,'/repos/example/project'+path,{})
    def test_other_repo_prefix_is_rejected(self):
        with self.assertRaises(FeatureError):API('example/project','unused').request('GET','/repos/example/project-evil/issues')

if __name__=='__main__':unittest.main()
