import copy
import unittest
from command_queue.contracts import parse,CommandError,validate_live_source

P={'repository_id':44,'repository':'example/private','private_repository':True,'approver':{'id':7,'login':'example'}}
START='2026-12-31T00:00:00Z'
class API:
    repo='example/private'
    def __init__(self):
        self.comment={'id':100,'body':'#하네스명세승인 S01','created_at':'2026-12-31T01:00:00Z','updated_at':'2026-12-31T01:00:00Z',
            'user':{'id':7,'login':'example','type':'User'},'issue_url':'https://api.github.com/repos/example/private/issues/6'}
        self.record={'id':60,'number':6,'body':'#하네스상위\n목표','created_at':'2026-12-31T01:00:00Z','updated_at':'2026-12-31T01:00:00Z',
            'state':'open','html_url':'https://github.com/example/private/issues/6','user':{'id':7,'login':'example','type':'User'}}
    def repository(self):return {'id':44,'full_name':self.repo,'private':True,'owner':{'id':7}}
    def issue(self,n):return copy.deepcopy(self.record)
    def get_comment(self,n):return copy.deepcopy(self.comment)

class Parser(unittest.TestCase):
    def test_parent_issue_body(self):self.assertEqual('PARENT_START',parse('#하네스상위\n목표와 기준',issue=True).action)
    def test_parent_comment(self):self.assertEqual('PARENT_START',parse('#하네스상위').action)
    def test_role_comment_extra_is_rejected(self):
        with self.assertRaisesRegex(CommandError,'EXTRA_TEXT'):parse('#하네스상위\n즉시 구현')
    def test_all_stage_commands(self):
        for text,action in [('#하네스명세승인 S01','SPEC_ACCEPT'),('#하네스분해승인 F01','FEATURE_ACCEPT'),
            ('#하네스승인 A01','ANALYSIS_ACCEPT'),('#하네스구현시작 A01','IMPLEMENT_START')]:self.assertEqual(action,parse(text).action)
    def test_approval_extra_text_rejected(self):
        with self.assertRaisesRegex(CommandError,'EXTRA_TEXT'):parse('#하네스승인 A01\n파일도 추가로 삭제')
    def test_revision_requires_content(self):
        with self.assertRaisesRegex(CommandError,'TEXT_REQUIRED'):parse('#하네스분해수정 F01')
        self.assertEqual('순서를 바꿔주세요',parse('#하네스분해수정 F01\n순서를 바꿔주세요').text)
    def test_quoted_fenced_embedded_and_second_line_are_ignored(self):
        for text in ['> #하네스승인 A01','```\n#하네스승인 A01\n```','설명 #하네스상위','안녕\n#하네스상위','\n#하네스상위']:
            self.assertIsNone(parse(text))
    def test_noncanonical_version(self):
        for number in ['A00','A1','A001','a01']:
            with self.assertRaises(CommandError):parse('#하네스승인 '+number)
    def test_header_prefix_or_substring_is_not_command(self):
        for text in ['#하네스승인 A01 설명','#하네스구현시작A01','#하네스상위입니다']:
            with self.assertRaises(CommandError):parse(text)
    def test_json_body(self):self.assertEqual({'results':[]},parse('#하네스동작확인 V01\n{"results":[]}').data)
    def test_json_array_not_allowed(self):
        with self.assertRaises(CommandError):parse('#하네스회고 V01\n[]')
    def test_issue_body_cannot_approve(self):self.assertIsNone(parse('#하네스승인 A01',issue=True))
    def test_unknown_not_executed(self):
        with self.assertRaises(CommandError):parse('#하네스실행 rm -rf')

class Source(unittest.TestCase):
    def setUp(self):
        self.api=API();self.r={'source_kind':'COMMENT','source_id':'100','source':{'body':self.api.comment['body']},'issue_number':6,'action':'SPEC_ACCEPT','target':'S01'}
    def check(self):return validate_live_source(self.r,P,self.api,START)
    def test_live_owner(self):self.assertEqual(6,self.check()['number'])
    def test_other_author(self):
        self.api.comment['user']['id']=8
        with self.assertRaisesRegex(CommandError,'OWNER_REQUIRED'):self.check()
    def test_bot_cannot_approve(self):
        self.api.comment['user']['type']='Bot'
        with self.assertRaises(CommandError):self.check()
    def test_edited_comment(self):
        self.api.comment['updated_at']='2026-12-31T02:00:00Z'
        with self.assertRaisesRegex(CommandError,'EDITED_COMMENT'):self.check()
    def test_wrong_issue(self):
        self.api.comment['issue_url']='https://api.github.com/repos/example/private/issues/7'
        with self.assertRaisesRegex(CommandError,'WRONG_COMMENT'):self.check()
    def test_changed_original(self):
        self.api.comment['body']='#하네스명세승인 S02'
        with self.assertRaisesRegex(CommandError,'SOURCE_CHANGED'):self.check()
    def test_before_activation(self):
        self.api.comment.update(created_at='2026-12-30T00:00:00Z',updated_at='2026-12-30T00:00:00Z')
        with self.assertRaisesRegex(CommandError,'BEFORE_ACTIVATION'):self.check()
    def test_closed_issue_rejects_new_action(self):
        self.api.record['state']='closed'
        with self.assertRaises(CommandError):self.check()
    def test_initial_issue_role_survives_unrelated_metadata_update(self):
        self.r.update(source_kind='ISSUE',source_id='60',source={'body':self.api.record['body'],'created_at':self.api.record['created_at']},action='PARENT_START',target='')
        self.assertEqual(6,self.check()['number']);self.api.record['updated_at']='2026-12-31T02:00:00Z'
        self.assertEqual(6,self.check()['number'])
        self.api.record['body']+='\n승인 범위를 변경합니다'
        with self.assertRaisesRegex(CommandError,'SOURCE_CHANGED'):self.check()
    def test_other_repository_rejected(self):
        self.api.repo='example/other'
        with self.assertRaises(CommandError):self.check()

if __name__=='__main__':unittest.main()
