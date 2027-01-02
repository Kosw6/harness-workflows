"""기존 양식 검증은 그대로 두고 앞으로 생성할 범위 표기만 보호한다."""
import copy,hashlib
import unittest
import work_products_fixture
from harness.state import HarnessError
from work_products.review_view import GUIDANCE,inline
from work_products.report import render,check_document,schema
from test_review_view import document,view

class RangeFormat(unittest.TestCase):
    def setUp(self):
        self.doc={**document(),'format_version':2,'review':view()}
        self.context={'label':'S01','spec_sha256':'f'*64}
        self.sources=[{'repository':'example/repo','revision':'a'*40,'sha256':'b'*64}]
    def test_guidance_requests_plain_text_and_natural_ranges(self):
        for token in ['①부터 ③까지','2027-01-05부터 2027-01-06까지','순수 텍스트','물결표(~)','원본 식별자']:
            self.assertIn(token,GUIDANCE)
    def test_existing_unmarked_v2_remains_byte_identical(self):
        raw=render(self.doc,self.context,self.sources)
        self.assertEqual('6818ebbf1a88d777320e95ab27a46e7d52cb8b46a6a1ed6db564593368b95802',hashlib.sha256(raw.encode()).hexdigest())
    def test_new_render_protects_range_text_in_bullets_tables_and_original_appendix(self):
        self.doc['text_render_version']=2
        self.doc['review']['key_points']=['①~③은 자료 부족이다. 기간은 01-05~01-06이다.']
        self.doc['review']['scenarios'][0]['inputs']['rows']=[['01~02','0']]
        self.doc['findings'][0]['statement']='원문 범위 01~02와 03~04'
        raw=render(self.doc,self.context,self.sources)
        self.assertIn('①&#126;③은 자료 부족이다. 기간은 01-05&#126;01-06이다.',raw)
        self.assertIn('| 01&#126;02 | 0 |',raw)
        self.assertIn('원문 범위 01&#126;02와 03&#126;04',raw)
    def test_render_never_mutates_model_values_or_source_records(self):
        self.doc['text_render_version']=2;before=copy.deepcopy((self.doc,self.sources,self.context))
        render(self.doc,self.context,self.sources)
        self.assertEqual(before,(self.doc,self.sources,self.context))
    def test_only_supported_server_format_marker_is_accepted(self):
        for value in [0,1,3,True,'2',2.0,None]:
            with self.subTest(value=value):
                self.doc['text_render_version']=value
                with self.assertRaises(HarnessError):check_document(self.doc,['AC01','AC02'])
        self.doc['text_render_version']=2;self.assertIs(self.doc,check_document(self.doc,['AC01','AC02']))
        self.assertNotIn('text_render_version',schema(['AC01'],format_version=2)['properties'])
    def test_legacy_v1_cannot_smuggle_a_new_render_version(self):
        value={**document(),'text_render_version':2}
        with self.assertRaises(HarnessError):check_document(value,['AC01','AC02'])
    def test_literal_ranges_are_not_activated_by_model_backticks_or_backslashes(self):
        self.assertEqual('&#96;a&#126;b&#96; &#92;&#126; c&#126;d',inline('`a~b` \\~ c~d',literal_ranges=True))
        self.assertEqual('`a~b` \\~ c~d',inline('`a~b` \\~ c~d'))
    def test_server_owned_code_path_with_tilde_is_preserved(self):
        self.doc['text_render_version']=2;self.doc['findings'][0]['references'][0]['path']='src/a~b.py'
        raw=render(self.doc,self.context,self.sources)
        self.assertIn('- 파일: `src/a~b.py`',raw)

if __name__=='__main__':unittest.main()
