import unittest
from command_queue.contracts import parse,CommandError
from feature_manager.api import API
from feature_manager.model import FeatureError
from work_products.report import schema
from unittest.mock import patch,MagicMock

class ReportViewShapes(unittest.TestCase):
    def test_legacy_shape_is_preserved(self):self.assertEqual({'summary','findings','unknowns'},set(schema(['AC01'])['properties']))
    def test_v2_has_explicit_version_and_review(self):
        s=schema(['AC01'],format_version=2);self.assertEqual(2,s['properties']['format_version']['const'])
        self.assertIn('scenarios',s['properties']['review']['properties'])
    def test_explicit_developer_command_requires_instructions(self):
        self.assertEqual('REPORT_REGENERATE',parse('#하네스보고서재생성 A01\n표를 추가').action)
        with self.assertRaises(CommandError):parse('#하네스보고서재생성 A01')
    def test_PR_metadata_patch_does_not_allow_merge_or_state_changes(self):
        api=API('example/repo','dummy')
        for path,payload in [('/pulls/16',{'state':'closed'}),('/pulls/16/merge',{'title':'a','body':'b'}),('/issues/9',{'title':'a','body':'b'})]:
            with self.subTest(path=path):
                with self.assertRaises(FeatureError):api.request('PATCH','/repos/example/repo'+path,payload)
    def test_title_and_body_only_patch_is_supported(self):
        context=MagicMock();context.__enter__.return_value.read.return_value=b'{}'
        with patch('feature_manager.api.build_opener') as opener:
            opener.return_value.open.return_value=context
            self.assertEqual({},API('example/repo','dummy').request('PATCH','/repos/example/repo/pulls/16',{'title':'제목','body':'본문'}))

if __name__=='__main__':unittest.main()
