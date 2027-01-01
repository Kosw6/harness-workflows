"""공통 문맥이 실제 명세 입력·검증에 연결되고 승인 경계는 유지되는지 대역으로 확인한다."""
import copy
import json
import unittest
from unittest.mock import Mock
import test_spec_generation as fixture
from harness_context.contracts import ContextError
from requirement_intake.contracts import SpecificationError,render

class ContextGeneration(unittest.TestCase):
    setUp=fixture.GenerationTests.setUp
    read=fixture.GenerationTests.read
    save=fixture.GenerationTests.save
    def enable(self):
        parent={'specification':{'summary':'상위에서 확정한 대상은 X와 Y다'},'assigned_task':{'key':'T01','goal':'저장 계약 확인'},
            'specification_label':'S03','parent_issue':7,'feature_version':1}
        self.bundle={'approved_parent':parent,'repositories':[],'snapshot_path':'unused','snapshot_sha256':'a'*64}
        self.resolver=Mock();self.resolver.build.return_value=self.bundle;self.service.context_resolver=self.resolver
    def test_approved_requirement_quote_reaches_provider_and_validation(self):
        self.enable();self.provider.execute.return_value['stated_requirements']=[{'text':'대상은 X와 Y','quote':'상위에서 확정한 대상은 X와 Y다'}]
        result=self.service.propose('intake-sample');self.assertEqual('SPEC_DRAFT',result['status'])
        text=self.provider.execute.call_args.args[0];self.assertIn('상위에서 확정한 대상은 X와 Y다',text)
        draft=json.loads((self.folder/'draft.json').read_text());self.assertEqual(self.bundle,draft['source']['context_bundle'])
        self.resolver.verify.assert_called_once();self.assertFalse(result['implementation_started']);self.assertIsNone(result['proposal_number'])
    def test_reference_fact_is_not_accepted_as_user_quote(self):
        self.enable();self.bundle['repositories']=[{'description':'코드에서 확인한 별도의 사실'}]
        self.provider.execute.return_value['stated_requirements']=[{'text':'잘못된 요구 승격','quote':'코드에서 확인한 별도의 사실'}]
        with self.assertRaisesRegex(SpecificationError,'QUOTE_NOT_FOUND'):self.service.propose('intake-sample')
    def test_context_preparation_failure_does_not_call_model(self):
        self.enable();self.resolver.build.side_effect=ContextError('CONTEXT_REGISTRY_INVALID')
        with self.assertRaisesRegex(SpecificationError,'SPEC_CONTEXT_REGISTRY_INVALID'):self.service.propose('intake-sample')
        self.provider.execute.assert_not_called();self.assertFalse(self.read()['model_started']);self.assertEqual('CONTEXT_PREPARATION',self.read()['failure_stage'])
    def test_parent_change_after_return_blocks_draft(self):
        self.enable();self.resolver.verify.side_effect=ContextError('CONTEXT_PARENT_CHANGED')
        with self.assertRaisesRegex(SpecificationError,'SPEC_CONTEXT_PARENT_CHANGED'):self.service.propose('intake-sample')
        self.assertTrue(self.read()['model_completed']);self.assertFalse((self.folder/'draft.json').exists())
    def test_legacy_context_disabled_keeps_old_input_shape(self):
        self.service.propose('intake-sample');draft=json.loads((self.folder/'draft.json').read_text())
        self.assertNotIn('context_bundle',draft['source'])
    def test_reference_metadata_only_changes_new_render(self):
        self.enable();document=self.provider.execute.return_value
        source={'issue_url':'https://github.com/example/private/issues/6','base_commit':'a'*40}
        old=render(document,source);self.assertNotIn('연결한 상위 결정',old)
        self.assertIn('연결한 상위 결정',render(document,source|{'context_bundle':self.bundle}));self.assertEqual(old,render(document,source))

class AnalysisContext(unittest.TestCase):
    def exercise(self,reference):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from requirement_intake.binding import context_for_harness
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);binding={'intake_id':'intake-sample','spec_number':2,'spec_sha256':'a'*64,'acceptance_comment_id':5}
            harness=SimpleNamespace(manifest={'specification_contract_version':1,'specification':binding},root=root/'task-sample',
                store=SimpleNamespace(directory=root/'run'),status=lambda:{'issue':{'number':8}},github=Mock())
            record={'document':{'summary':'확정된 작업','acceptance_criteria':[]},'source':{'specification_scope':{'level':'CHILD'}}}
            if reference:record['source']['context_bundle']={'reference_access':'READ_ONLY','snapshot_sha256':'b'*64}
            with patch('requirement_intake.binding.read_json',return_value={'repository':'example/order-api'}),patch('requirement_intake.binding.validate_live',return_value=record),\
                patch('requirement_intake.service.IntakeService._load',return_value=({},None,None)),patch('harness_context.resolver.ContextResolver') as resolver:
                result=context_for_harness(harness)
                return result,resolver
    def test_new_approved_spec_passes_references_to_analysis_and_plan(self):
        result,resolver=self.exercise(True);resolver.return_value.verify.assert_called_once()
        self.assertEqual('READ_ONLY',result['reference_context']['reference_access']);self.assertIn('승인 범위를 확대하지 않는다',result['reference_guidance'])
    def test_legacy_approved_plan_context_keeps_exact_old_shape(self):
        result,resolver=self.exercise(False);resolver.assert_not_called()
        self.assertEqual({'label','spec_sha256','summary','document','approval_url'},set(result))
    def test_prompt_exposes_read_only_reference_operations(self):
        from requirement_intake.binding import prompt_context
        result,_=self.exercise(True);text=prompt_context(result)
        self.assertIn('read --repository',text);self.assertIn('다른 저장소를 수정',text)
