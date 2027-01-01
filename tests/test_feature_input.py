"""F 입력 선택과 한도 설정을 외부 API 없이 검증한다."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from feature_manager.feedback import select_feedback,verify_feedback
from feature_manager.input_policy import DEFAULTS,load_input_policy,input_metrics,enforce_input_policy
from feature_manager.model import FeatureError
from command_queue.help import render_help

PROFILE={'repository':'example/project','approver':{'id':7,'login':'example'}}
APPROVAL={'id':100,'created_at':'2027-01-01T01:00:00Z'}
def comment(identity,body,*,stamp='2027-01-01T01:00:01Z'):
    return {'id':identity,'body':body,'html_url':f'https://github.com/example/project/issues/10#issuecomment-{identity}',
        'issue_url':'https://api.github.com/repos/example/project/issues/10','created_at':stamp,'updated_at':stamp,
        'user':{'id':7,'login':'example','type':'User'}}

class FeedbackTests(unittest.TestCase):
    def select(self,rows,**kw):return select_feedback(rows,PROFILE,10,APPROVAL,**kw)
    def test_past_ai_and_auto_status_are_excluded(self):
        rows=[comment(101,'# 요구사항 제안\n'+'과거'*30000+'\n<!-- revest-harness-spec:aaa -->'),
              comment(102,'# 하네스 댓글 명령 처리 결과\n<!-- harness-command:aaa -->'),comment(103,'현재 필요한 개발자 의견')]
        result=self.select(rows);self.assertEqual(['현재 필요한 개발자 의견'],result['feedback']);self.assertEqual([103],result['selection']['included_ids'])
    def test_pre_approval_business_opinions_are_already_in_approved_spec(self):
        self.assertEqual([],self.select([comment(90,'이전 의견',stamp='2027-01-01T00:00:00Z')])['feedback'])
    def test_help_and_approval_commands_are_excluded(self):
        self.assertEqual([],self.select([comment(101,'#하네스도움말'),comment(102,render_help()),comment(103,'#하네스명세승인 S03')])['feedback'])
    def test_current_feature_revision_uses_text_only(self):
        result=self.select([comment(101,'#하네스분해수정 F02\n조회와 문맥을 나눠주세요.')],feature_version=2)
        self.assertEqual(['조회와 문맥을 나눠주세요.'],result['feedback'])
    def test_stale_feature_revision_is_not_reapplied(self):
        self.assertEqual([],self.select([comment(101,'#하네스분해수정 F01\n옛 수정')],feature_version=2)['feedback'])
    def test_more_than_twenty_comments_are_not_silently_truncated(self):
        result=self.select([comment(n,f'의견 {n}') for n in range(101,132)])
        self.assertEqual(31,len(result['feedback']));self.assertIn('의견 101',result['feedback'])
    def test_other_author_bot_edited_and_wrong_issue_are_excluded(self):
        rows=[comment(n,'의견') for n in range(101,105)]
        rows[0]['user']['id']=8;rows[1]['user']['type']='Bot';rows[2]['updated_at']='2027-01-01T01:00:02Z';rows[3]['issue_url']='https://api.github.com/repos/example/project/issues/11'
        self.assertEqual([],self.select(rows)['feedback'])
    def test_same_second_uses_comment_id_to_order_after_approval(self):
        rows=[comment(99,'전',stamp=APPROVAL['created_at']),comment(101,'후',stamp=APPROVAL['created_at'])]
        self.assertEqual(['후'],self.select(rows)['feedback'])
    def test_generated_comment_id_remains_excluded_after_body_change(self):
        self.assertEqual([],self.select([comment(101,'수정된 자동 댓글')],generated_ids=[101])['feedback'])
    def test_duplicate_comment_is_only_included_once(self):
        value=comment(101,'의견');self.assertEqual(['의견'],self.select([value,copy.deepcopy(value)])['feedback'])
    def test_conflicting_duplicate_or_post_selection_edit_is_rejected(self):
        one=comment(101,'의견');two=one|{'body':'변경'}
        with self.assertRaisesRegex(FeatureError,'FEEDBACK_CHANGED'):self.select([one,two])
        api=Mock();api.get_comment.return_value=two
        with self.assertRaisesRegex(FeatureError,'FEEDBACK_CHANGED'):verify_feedback(self.select([one])['evidence'],api)
    def test_quoted_marker_inside_business_feedback_is_preserved(self):
        self.assertEqual(['이 표시를 참고: <!-- harness-command:aaa -->'],self.select([comment(101,'이 표시를 참고: <!-- harness-command:aaa -->')])['feedback'])
    def test_missing_approval_anchor_is_rejected(self):
        with self.assertRaisesRegex(FeatureError,'APPROVAL_ANCHOR_REQUIRED'):select_feedback([],PROFILE,10,{})

class InputPolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def write(self,value):self.root.joinpath('feature-input-policy.json').write_text(json.dumps(value),encoding='utf-8')
    def test_defaults_and_live_reload_without_restart(self):
        self.assertEqual(DEFAULTS,load_input_policy(self.root));self.write(DEFAULTS|{'max_feedback_bytes':80000})
        self.assertEqual(80000,load_input_policy(self.root)['max_feedback_bytes']);self.write(DEFAULTS|{'max_feedback_bytes':None})
        self.assertIsNone(load_input_policy(self.root)['max_feedback_bytes'])
    def test_null_disables_checks(self):
        self.write(DEFAULTS|{'max_feedback_bytes':None,'max_input_bytes':None});policy=load_input_policy(self.root)
        enforce_input_policy({'feedback_bytes':10**9,'input_bytes':10**9,'policy':policy})
    def test_invalid_types_zero_negative_and_unknown_fields_fail(self):
        for value in [True,0,-1,'100']:
            self.write(DEFAULTS|{'max_input_bytes':value})
            with self.assertRaisesRegex(FeatureError,'INPUT_POLICY_INVALID'):load_input_policy(self.root)
        self.write(DEFAULTS|{'unknown':1})
        with self.assertRaises(FeatureError):load_input_policy(self.root)
    def test_prompt_plus_schema_utf8_size_is_measured(self):
        value=input_metrics(['의견'],'한글',{'description':'값'},DEFAULTS)
        self.assertGreater(value['prompt_bytes'],len('한글'));self.assertEqual(value['prompt_bytes']+value['schema_bytes'],value['input_bytes'])
    def test_exact_limit_passes_and_one_byte_over_fails(self):
        metrics={'feedback_bytes':10,'input_bytes':20,'policy':DEFAULTS|{'max_feedback_bytes':10,'max_input_bytes':20}}
        enforce_input_policy(metrics)
        with self.assertRaisesRegex(FeatureError,'FEEDBACK_TOO_LARGE'):enforce_input_policy(metrics|{'feedback_bytes':11})
        with self.assertRaisesRegex(FeatureError,'INPUT_TOO_LARGE'):enforce_input_policy(metrics|{'input_bytes':21})
    def test_disabling_feedback_limit_does_not_disable_total_limit(self):
        with self.assertRaisesRegex(FeatureError,'INPUT_TOO_LARGE'):
            enforce_input_policy({'feedback_bytes':100,'input_bytes':100,'policy':DEFAULTS|{'max_feedback_bytes':None,'max_input_bytes':1}})

if __name__=='__main__':unittest.main()
