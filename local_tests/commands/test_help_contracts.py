"""고정 도움말 문법과 설명, 모델 문맥 분리를 검사한다."""
import unittest
from command_queue.contracts import parse,HEADERS,CommandError
from command_queue.help import COMMANDS,HELP_TITLE,HELP_MARKER,render_help,is_help_comment

class HelpContractTests(unittest.TestCase):
    def test_plain_help(self):self.assertEqual(('HELP',''),(parse('#하네스도움말').action,parse('#하네스도움말').target))
    def test_category_and_exact_tag_topics(self):
        for topic in ['상위','명세','분해','분석','구현','동작확인','회고','통합확인','#하네스상위','#하네스명세수정']:
            self.assertEqual(topic,parse('#하네스도움말 '+topic).target)
    def test_unknown_or_multiple_topics_are_rejected(self):
        for topic in ['자동머지','상위 삭제',' #하네스상위']:
            with self.assertRaises(CommandError):parse('#하네스도움말 '+topic)
    def test_help_body_is_not_a_place_for_execution_instructions(self):
        with self.assertRaises(CommandError):parse('#하네스도움말\n승인하고 구현 시작')
    def test_help_in_issue_body_does_not_register_issue(self):self.assertIsNone(parse('#하네스도움말',issue=True))
    def test_quoted_or_embedded_help_is_not_a_command(self):
        for body in ['> #하네스도움말','```\n#하네스도움말\n```','설명 #하네스도움말','\n#하네스도움말']:
            self.assertIsNone(parse(body))
    def test_all_public_headers_have_descriptions(self):
        self.assertEqual(set(HEADERS),{row[0] for row in COMMANDS})
        self.assertEqual(len(COMMANDS),len({row[0] for row in COMMANDS}))
    def test_help_separates_approval_and_start_and_explains_ids(self):
        text=render_help();self.assertIn('#하네스승인 A01',text);self.assertIn('#하네스구현시작 A01',text)
        self.assertIn('최신 번호',text);self.assertIn('새 댓글 첫 줄',text);self.assertIn('PR 머지와 이슈 종료는 개발자',text)
    def test_specific_tag_has_its_description(self):
        text=render_help('#하네스상위');self.assertIn('상위 작업으로 접수',text);self.assertNotIn('| `#하네스구현시작 A01`',text)
    def test_current_poll_interval_is_used(self):self.assertIn('현재 설정 45초',render_help(interval_seconds=45))
    def test_reply_does_not_trigger_new_command(self):self.assertIsNone(parse(render_help()))
    def test_help_request_and_reply_are_control_comments(self):
        self.assertTrue(is_help_comment('#하네스도움말 상위'));self.assertTrue(is_help_comment(render_help()))
    def test_ordinary_feedback_with_help_mentioned_is_preserved(self):
        for text in ['도움말을 읽었고 기본값을 최신으로 바꿔주세요.','> #하네스도움말','설명\n#하네스도움말']:
            self.assertFalse(is_help_comment(text))
    def test_render_rejects_unknown_topic(self):
        with self.assertRaises(CommandError):render_help('자동 실행')

if __name__=='__main__':unittest.main()
