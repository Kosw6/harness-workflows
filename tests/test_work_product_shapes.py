"""로컬 실행기 없이 공통 CI에서 산출물 종류와 구 명세 호환성을 확인한다."""
import copy
import unittest
from requirement_intake.contracts import schema, validate, digest, SpecificationError
from work_products.registration import output_path
from work_products.report import schema as report_schema
from test_spec_contracts import document


class WorkProductShapes(unittest.TestCase):
    def test_new_schema_uses_explicit_product_kind(self):
        kinds=schema(work_products=True)['properties']['registration_candidates']['properties']['kind']['enum']
        self.assertEqual(['IMPLEMENTATION','RESEARCH'],kinds)
    def test_legacy_document_bytes_and_digest_are_not_rewritten(self):
        value=document();before=copy.deepcopy(value);signature=digest(value)
        validate(value,['목표']);self.assertEqual(before,value);self.assertEqual(signature,digest(value))
    def test_research_can_have_many_readonly_candidates_and_no_service_tests(self):
        value=document();value['registration_candidates']={'kind':'RESEARCH','files':[f'src/f{i}.py' for i in range(17)],'tests':[]}
        self.assertIs(value,validate(value,['목표']))
    def test_unknown_product_kind_rejected(self):
        value=document();value['registration_candidates']['kind']='ADMIN'
        with self.assertRaisesRegex(SpecificationError,'WORK_PRODUCT_KIND_INVALID'):validate(value,['목표'])
    def test_output_filename_is_server_owned(self):
        self.assertEqual('docs/harness-research/issue-8.md',output_path(8))
        with self.assertRaises(ValueError):output_path(True)
    def test_report_schema_cannot_claim_approval_or_test_execution(self):
        fields=report_schema(['AC01'])['properties']
        self.assertEqual({'summary','findings','unknowns'},set(fields))
        self.assertNotIn('approval',fields);self.assertNotIn('tests_passed',fields)


if __name__=='__main__':unittest.main()
