"""도움말 요청·답글이 실제 요구사항 제안 문맥에 섞이지 않는지 확인한다."""
import json
import unittest
import test_spec_generation as fixture
from command_queue.help import render_help

class HelpFeedbackTests(unittest.TestCase):
    setUp=fixture.GenerationTests.setUp
    read=fixture.GenerationTests.read
    save=fixture.GenerationTests.save
    def test_help_is_excluded_but_business_feedback_is_kept(self):
        self.profile.update(repository='example/private',approver={'id':7,'login':'example'})
        normal={'id':10,'body':'기본값은 최신으로 해주세요.','issue_url':'https://api.github.com/repos/example/private/issues/6',
            'html_url':'https://github.com/example/private/issues/6#issuecomment-10',
            'user':{'id':7,'login':'example','type':'User'},'created_at':'2026-12-31T10:00:00Z','updated_at':'2026-12-31T10:00:00Z'}
        self.api.comments.return_value=[{'id':11,'body':'#하네스도움말'},normal,{'id':12,'body':render_help()}]
        self.api.get_comment.return_value=normal
        self.service.propose('intake-sample');text=self.provider.execute.call_args.args[0]
        payload=json.loads(text.split('<untrusted_intake>\n')[1].split('\n</untrusted_intake>')[0])
        self.assertEqual([normal['body']],[r['body'] for r in payload['source']['feedback']])

if __name__=='__main__':unittest.main()
