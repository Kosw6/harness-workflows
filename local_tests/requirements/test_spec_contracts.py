"""개수 제한을 제거해도 형식·원문·용량 검증은 유지되는지 무과금으로 확인한다."""
import copy
import json
import unittest
from requirement_intake.contracts import SpecificationError,validate,schema,MAX_DOCUMENT_BYTES,MAX_TEXT_CHARACTERS
from requirement_intake.prompts import prompt


def document(count=1):
    return {'summary':'목표의 사용자 흐름을 제안한다.',
        'stated_requirements':[{'text':f'요구 {n}','quote':'목표'} for n in range(count)],
        'proposed_user_flow':[f'단계 {n}' for n in range(count)],
        'success_cases':[{'id':f'SC{n+1:02d}','input':f'입력 {n}','expected':'결과'} for n in range(count)],
        'failure_cases':[{'id':f'FC{n+1:02d}','condition':f'실패 {n}','expected':'중단'} for n in range(count)],
        'non_goals':[f'제외 {n}' for n in range(count)],'assumptions':[f'가정 {n}' for n in range(count)],
        'open_questions':[{'id':f'Q{n+1:02d}','question':f'질문 {n}','blocking':False} for n in range(count)],
        'acceptance_criteria':[{'id':f'AC{n+1:02d}','description':f'기준 {n}','verification_hint':'검증'} for n in range(count)],
        'registration_candidates':{'files':[f'src/file{n}.py' for n in range(count)],'tests':[f'tests/test_file{n}.py' for n in range(count)]}}


class ContractTests(unittest.TestCase):
    def test_every_list_can_have_more_than_twelve_items(self):
        value=document(20);before=copy.deepcopy(value)
        self.assertIs(value,validate(value,['목표']));self.assertEqual(before,value)
    def test_original_failure_counts_fifteen_and_fourteen_are_accepted(self):
        value=document();value['stated_requirements']=[{'text':f'요구 {n}','quote':'목표'} for n in range(15)]
        value['registration_candidates']['files']=[f'src/file{n}.py' for n in range(14)]
        self.assertEqual(value,validate(value,['목표']))
    def test_no_hidden_twelve_or_new_array_cap_in_schema(self):
        def walk(shape):
            if isinstance(shape,dict):
                if shape.get('type')=='array':self.assertNotIn('maxItems',shape)
                for item in shape.values():walk(item)
            elif isinstance(shape,list):
                for item in shape:walk(item)
        walk(schema())
    def test_prompt_states_unlimited_response_lists_and_remaining_size_constraints(self):
        text=prompt({},[],[]);data=json.loads(text.split('<untrusted_intake>\n')[1].split('\n</untrusted_intake>')[0])
        self.assertIn('응답 목록 항목 개수에는 상한이 없다',text)
        self.assertIsNone(data['response_constraints']['array_item_limit'])
        self.assertEqual(MAX_DOCUMENT_BYTES,data['response_constraints']['max_document_utf8_bytes'])
    def test_wrong_array_type_reports_path_without_original_content(self):
        value=document();value['stated_requirements']={'secret':'sensitive example'}
        with self.assertRaises(SpecificationError) as caught:validate(value,['목표'])
        self.assertEqual('SPEC_LIST_INVALID',str(caught.exception));self.assertEqual('$.stated_requirements',caught.exception.context['path'])
        self.assertEqual('object',caught.exception.context['actual']);self.assertNotIn('sensitive',json.dumps(caught.exception.context))
    def test_nested_boolean_type_reports_index(self):
        value=document(20);value['open_questions'][17]['blocking']='false'
        with self.assertRaises(SpecificationError) as caught:validate(value,['목표'])
        self.assertEqual('$.open_questions[17].blocking',caught.exception.context['path'])
    def test_duplicate_ids_still_rejected_in_long_list(self):
        value=document(20);value['success_cases'][19]['id']='SC01'
        with self.assertRaisesRegex(SpecificationError,'CASE_ID_INVALID'):validate(value,['목표'])
    def test_missing_quote_still_rejected_after_twelfth_item(self):
        value=document(20);value['stated_requirements'][14]['quote']='원문에 없는 내용'
        with self.assertRaises(SpecificationError) as caught:validate(value,['목표'])
        self.assertEqual('$.stated_requirements[14].quote',caught.exception.context['path'])
    def test_required_success_and_failure_lists_still_nonempty(self):
        value=document();value['failure_cases']=[]
        with self.assertRaisesRegex(SpecificationError,'REQUIRED_CASES_MISSING'):validate(value,['목표'])
    def test_model_cannot_add_approval_fields(self):
        value=document();value['approved']=True
        with self.assertRaisesRegex(SpecificationError,'SHAPE_INVALID'):validate(value,['목표'])
    def test_text_length_guard_still_active(self):
        value=document();value['summary']='가'*(MAX_TEXT_CHARACTERS+1)
        with self.assertRaises(SpecificationError) as caught:validate(value,['목표'])
        self.assertEqual('$.summary',caught.exception.context['path']);self.assertEqual(MAX_TEXT_CHARACTERS,caught.exception.context['limit'])
    def test_whole_document_guard_is_separate_from_list_count(self):
        value=document();value['non_goals']=['가'*100]*200
        with self.assertRaises(SpecificationError) as caught:validate(value,['목표'])
        self.assertEqual('SPEC_DOCUMENT_TOO_LARGE',str(caught.exception));self.assertEqual(MAX_DOCUMENT_BYTES,caught.exception.context['limit'])
    def test_plain_exception_code_compatibility(self):
        error=SpecificationError('SPEC_BUSY_OR_INTERRUPTED');self.assertEqual('SPEC_BUSY_OR_INTERRUPTED',str(error));self.assertEqual({},error.context)

if __name__=='__main__':unittest.main()
