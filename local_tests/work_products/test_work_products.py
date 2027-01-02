"""모델·API·DB 없이 등록, 권한, 조사 보고서와 PR 조립 경계를 확인한다."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import work_products_fixture as bootstrap
from work_products.registration import output_path, PLACEHOLDER, prepare, validate_request
from work_products.report import check_document, schema, render, sources_for, verify
from task_registration.catalog import RegistrationError
from task_registration.service import Registrar, verify_worktree
from requirement_intake.contracts import SpecificationError, digest, schema as spec_schema
from harness.state import HarnessError, snapshot, write_json
from harness.runner import Harness


def product_request():
    return {'profile_id': 'sample', 'issue_number': 91, 'request_id': 'a'*32,
        'allowed_files': [output_path(91)], 'verification_tests': [], 'specification': {'spec_sha256': 'f'*64},
        'work_product': {'version': 1, 'kind': 'RESEARCH', 'output_file': output_path(91),
                         'reference_files': ['src/app.py']}}


def report():
    return {'summary': '저장 계약 조사 결과', 'findings': [{'criteria': ['AC01'], 'statement': '저장값은 1이다.',
        'references': [{'repository_id': 'sample', 'path': 'src/app.py', 'start': 1, 'end': 1}]}],
        'unknowns': [{'criteria': ['AC02'], 'question': '운영 적용 여부 미확인',
                      'impact': '운영 완료를 주장할 수 없다.', 'next_action': '후속 작업에서 확인한다.'}]}


class ContractTests(unittest.TestCase):
    def test_schema_kind_is_explicit_and_legacy_shape_is_unchanged(self):
        self.assertNotIn('kind',spec_schema()['properties']['registration_candidates']['properties'])
        self.assertEqual(['IMPLEMENTATION','RESEARCH'],spec_schema(work_products=True)['properties']['registration_candidates']['properties']['kind']['enum'])
    def test_research_request_does_not_require_service_tests(self):
        self.assertEqual('RESEARCH',validate_request(product_request())['kind'])
    def test_sources_are_not_write_scope(self):
        value=product_request();value['allowed_files'].append('src/app.py')
        with self.assertRaisesRegex(RegistrationError,'RESEARCH_SCOPE'):validate_request(value)
    def test_research_cannot_omit_accepted_specification(self):
        value=product_request();value.pop('specification')
        with self.assertRaisesRegex(RegistrationError,'RESEARCH_SCOPE'):validate_request(value)
    def test_research_cannot_set_arbitrary_output(self):
        value=product_request();value['work_product']['output_file']='src/app.py';value['allowed_files']=['src/app.py']
        with self.assertRaisesRegex(RegistrationError,'RESEARCH_SCOPE'):validate_request(value)
    def test_secret_reference_rejected(self):
        value=product_request();value['work_product']['reference_files']=['.env.local']
        with self.assertRaisesRegex(RegistrationError,'REFERENCE_PATH'):validate_request(value)
    def test_reference_traversal_rejected(self):
        value=product_request();value['work_product']['reference_files']=['../src/app.py']
        with self.assertRaisesRegex(RegistrationError,'REPOSITORY_PATH'):validate_request(value)
    def test_17_references_are_not_17_write_permissions(self):
        value=product_request();value['work_product']['reference_files']=[f'src/m{i}.py' for i in range(17)]
        validate_request(value);self.assertEqual(1,len(value['allowed_files']))
    def test_duplicate_reference_rejected(self):
        value=product_request();value['work_product']['reference_files']*=2
        with self.assertRaisesRegex(RegistrationError,'REFERENCE_LIST'):validate_request(value)
    def test_research_cannot_smuggle_tests(self):
        value=product_request();value['verification_tests']=['tests/test_app.py']
        with self.assertRaisesRegex(RegistrationError,'RESEARCH_SCOPE'):validate_request(value)
    def test_normal_registration_still_requires_tests_and_bounded_write_scope(self):
        from task_registration.service import request_data
        value=product_request();value.pop('work_product');value['allowed_files']=['src/app.py']
        with self.assertRaisesRegex(RegistrationError,'REGISTRATION_SCOPE_INVALID'):request_data(value)
        value['verification_tests']=['tests/test_app.py'];self.assertIs(value,request_data(value))
    def test_report_covers_every_criterion_with_fact_or_unknown(self):
        self.assertEqual(report(),check_document(report(),['AC01','AC02']))
    def test_missing_criterion_rejected(self):
        with self.assertRaisesRegex(HarnessError,'CRITERIA_NOT_COVERED'):check_document(report(),['AC01','AC02','AC03'])
    def test_unreferenced_fact_rejected(self):
        value=report();value['findings'][0]['references']=[]
        with self.assertRaisesRegex(HarnessError,'REPORT_INVALID'):check_document(value,['AC01','AC02'])
    def test_unknown_criterion_rejected(self):
        value=report();value['unknowns'][0]['criteria']=['AC99']
        with self.assertRaisesRegex(HarnessError,'REPORT_INVALID'):check_document(value,['AC01','AC02'])
    def test_invalid_source_range_rejected(self):
        value=report();value['findings'][0]['references'][0]['end']=0
        with self.assertRaisesRegex(HarnessError,'REPORT_INVALID'):check_document(value,['AC01','AC02'])
    def test_model_cannot_supply_success_and_approval_fields(self):
        value=report();value['approval']=True
        with self.assertRaisesRegex(HarnessError,'REPORT_INVALID'):check_document(value,['AC01','AC02'])
    def test_reading_source_does_not_prove_semantic_conclusion(self):
        context={'label':'S02','spec_sha256':'f'*64}
        source={'repository':'example/private','revision':'a'*40,'sha256':'b'*64}
        text=render(report(),context,[source])
        self.assertIn('설명과 결론의 타당성이 증명되지는 않습니다',text)
        self.assertIn('운영 DB 조회',text)
    def test_schema_constrains_criteria(self):
        shape=schema(['AC01','AC02'])
        self.assertEqual(['AC01','AC02'],shape['properties']['findings']['items']['properties']['criteria']['items']['enum'])
    def test_truncated_source_read_is_not_complete_evidence(self):
        value=report();value['findings'][0]['references'][0]['end']=256
        h=SimpleNamespace(root=Path.cwd()/'task')
        with patch('harness_context.resolver.ContextResolver.query',return_value={'harness_reference':{'result':{
                'start_line':1,'end_line':200,'truncated':True,'text':'실제로 읽은 일부 원문'}}}):
            with self.assertRaisesRegex(HarnessError,'SOURCE_RANGE_INVALID'):
                sources_for(h,{'reference_context':{'snapshot_sha256':'a'*64}},value)
    def test_legacy_spec_is_not_inferred_from_empty_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            draft={'document':{'registration_candidates':{'files':['src/a.py'],'tests':[]}}}
            value=prepare(temp,{'intake_id':'sample','issue_number':91},{},draft)
            self.assertNotIn('work_product',value)
    def test_modern_spec_research_uses_readonly_context(self):
        with tempfile.TemporaryDirectory() as temp:
            draft={'source':{'context_bundle':{}},'document':{'registration_candidates':{'kind':'RESEARCH','files':['src/a.py'],'tests':[]}}}
            with self.assertRaisesRegex(SpecificationError,'REFERENCE_CONTEXT'):prepare(temp,{'intake_id':'sample','issue_number':91},{},draft)
            draft['source']['context_bundle']={'snapshot_sha256':'f'*64}
            value=prepare(temp,{'intake_id':'sample','issue_number':91},{},draft)
            self.assertEqual([output_path(91)],value['allowed_files'])
    def test_local_kind_receipt_is_bound_to_exact_approved_spec(self):
        with tempfile.TemporaryDirectory() as temp:
            state={'intake_id':'sample','issue_number':91};binding={'spec_sha256':'f'*64}
            candidates={'files':['src/a.py'],'tests':[]}
            draft={'source':{'context_bundle':{'a':1}},'document':{'registration_candidates':candidates}}
            folder=Path(temp)/'.harness-runs/requirements/sample';folder.mkdir(parents=True)
            choice={'version':1,'authority':'LOCAL_DEVELOPER','kind':'RESEARCH','binding':binding,
                    'candidates_sha256':digest(candidates),'reason':'개발자가 조사 문서 산출물로 분리하도록 요청함'}
            (folder/'registration-kind.json').write_text(json.dumps(choice),encoding='utf-8')
            self.assertEqual([],prepare(temp,state,binding,draft)['verification_tests'])
            changed={'spec_sha256':'b'*64}
            with self.assertRaisesRegex(SpecificationError,'KIND_CHANGED'):prepare(temp,state,changed,draft)


class ResearchGitCycle(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='research-cycle-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.source=self.root/'source';self.source.mkdir()
        self.git(self.source,'init','-b','main')
        for relative,body in [('src/app.py','VALUE = 1\n'),('tests/test_app.py','def test_ok(): assert True\n')]:
            path=self.source/relative;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(body,encoding='utf-8')
        self.git(self.source,'add','.');self.git(self.source,'-c','user.name=Fixture','-c','user.email=fixture@localhost','commit','-m','base')
        self.base=self.git(self.source,'rev-parse','HEAD')
        shutil.copytree(bootstrap.ROOT/'engine-template',self.root/'engine-template')
        profile={'version':1,'id':'sample','repository':'example/private','repository_id':44,'private_repository':True,
            'local_checkout':str(self.source),'base_ref':'refs/heads/main','approver':{'login':'example','id':7},
            'allowed_source_roots':['src/'],'verification_tests':['tests/test_app.py'],'protected_files':[],
            'analysis_timeout_seconds':180,'implementation_timeout_seconds':600,'max_analysis_attempts':2,'neon_ready':False}
        (self.root/'profiles').mkdir();(self.root/'profiles/sample.json').write_text(json.dumps(profile),encoding='utf-8')
        self.issue={'number':91,'title':'조사 작업','body':'읽기 전용 조사 후 보고서 작성','state':'open','html_url':'https://github.com/example/private/issues/91'}
        outer=self
        class Reader:
            def repository(self):return {'id':44,'full_name':'example/private','private':True,'owner':{'id':7,'type':'User'}}
            def issue(self,n):return copy.deepcopy(outer.issue)
        self.github=Reader()
        with patch('requirement_intake.binding.required_binding',return_value={'spec_sha256':'f'*64}),\
             patch('work_products.registration.preview_references'),\
             patch('feature_manager.runtime.new_context',return_value=None):
            self.record=Registrar(self.root,reader_factory=lambda *_:self.github).register(product_request())
        self.worktree=self.root/self.record['worktree']
        self.context={'label':'S02','spec_sha256':'f'*64,'summary':'조사', 'approval_url':'https://github.com/example/private/issues/91#issuecomment-1',
            'document':{'acceptance_criteria':[{'id':'AC01','description':'확인된 계약'},{'id':'AC02','description':'미확정 범위'}]},
            'reference_context':{'snapshot_sha256':'c'*64}}
        self.plan={'summary':'조사 결과 문서 작성','root_cause':'조회 계약 확인이 필요함',
            'affected_files':[output_path(91)],'implementation_steps':['근거 확인 후 보고서 작성'],
            'acceptance_criteria':['완료 조건과 출처 연결'],'risks':['운영 상태는 미확인']}
        self.calls=[]
        class Provider:
            def execute(self,prompt,shape,**kwargs):
                outer.calls.append(kwargs)
                if kwargs['phase'].startswith('analysis'):
                    self.assertion = None
                    assert '실행한 고정 테스트에서' not in prompt
                    return copy.deepcopy(outer.plan)
                from test_review_view import view
                return {**report(),'format_version':2,'review':view()}
        self.h=Harness(self.worktree,github=self.github,codex_factory=lambda *_:Provider())
        self.h._progress_implementation_ready=lambda *_:None
        self.patches=[patch('requirement_intake.binding.context_for_harness',return_value=self.context),
                      patch('harness_context.resolver.ContextResolver.query',side_effect=self.read_source)]
        for p in self.patches:p.start();self.addCleanup(p.stop)

    def git(self,root,*args):
        result=subprocess.run(['git','-c',f'safe.directory={root.as_posix()}','-c','core.autocrlf=false','-C',str(root),*args],capture_output=True,check=True)
        return result.stdout.decode().strip()
    def read_source(self,bundle,request):
        if request['repository_id']!='sample' or request['path']!='src/app.py':raise ValueError('unregistered reference')
        raw=subprocess.run(['git','-c',f'safe.directory={self.source.as_posix()}','-C',str(self.source),'show',self.base+':src/app.py'],capture_output=True,check=True).stdout
        return {'harness_reference':{'result':{'repository':'example/private','repository_id':'sample',
            'revision':self.base,'path':'src/app.py','sha256':hashlib.sha256(raw).hexdigest(),
            'start_line':1,'end_line':1,'text':raw.decode().strip(),'truncated':False,
            'basis':'COMMITTED_SOURCE','operational_state_verified':False}}}
    def analyze(self):return self.h.analyze()
    def execute_approved(self):
        state=self.analyze();self.h.approve(expected_hash=state['plan_sha256'],actor='developer');return self.h.implement()
    def test_registration_only_adds_harness_and_report_placeholder(self):
        self.assertEqual(self.base,self.git(self.source,'rev-parse','HEAD'))
        self.assertEqual('',self.git(self.source,'status','--porcelain'))
        self.assertEqual(PLACEHOLDER,(self.worktree/output_path(91)).read_text(encoding='utf-8'))
        self.assertEqual([],self.h.manifest['verification_tests']);self.assertEqual(0,self.h.manifest['review_evidence_version'])
        self.assertEqual('REGISTERED',verify_worktree(self.root,self.worktree.name)['status'])
    def test_analysis_stops_without_code_or_report_change(self):
        state=self.analyze();self.assertEqual('AWAITING_APPROVAL',state['status'])
        self.assertEqual(0,state['implementation_attempts']);self.assertEqual(1,len(self.calls));self.assertFalse(self.calls[0]['writable'])
        self.assertEqual(PLACEHOLDER,(self.worktree/output_path(91)).read_text(encoding='utf-8'))
    def test_without_A_approval_implementation_does_not_call_model(self):
        self.analyze()
        with self.assertRaisesRegex(HarnessError,'DEVELOPER_APPROVAL_REQUIRED'):self.h.implement()
        self.assertEqual(1,len(self.calls))
    def test_approved_research_is_readonly_model_and_no_pytest(self):
        original_run=subprocess.run
        def guarded(command,*args,**kwargs):
            if 'pytest' in command:raise AssertionError('service pytest forbidden')
            return original_run(command,*args,**kwargs)
        with patch('subprocess.run',side_effect=guarded):state=self.execute_approved()
        self.assertEqual('REVIEW_READY',state['status']);self.assertTrue(state['approval']['consumed'])
        self.assertEqual(2,json.loads((self.h.store.directory/'research-report.json').read_text())['document']['text_render_version'])
        self.assertTrue(all(not item['writable'] for item in self.calls))
        self.assertIn('AC02',(self.worktree/output_path(91)).read_text(encoding='utf-8'))
        self.assertEqual('VALUE = 1\n',(self.worktree/'src/app.py').read_text(encoding='utf-8'))
        self.assertIn('서비스 코드 테스트와 의미적 타당성 평가는 미실행',
                      (self.h.store.directory/'verification.log').read_text(encoding='utf-8'))
        self.assertEqual('REGISTERED',verify_worktree(self.root,self.worktree.name)['status'])
    def test_report_tampering_is_rejected(self):
        self.execute_approved();(self.worktree/output_path(91)).write_text('변경된 보고서',encoding='utf-8')
        with self.assertRaisesRegex(HarnessError,'DOCUMENT_CHANGED'):
            verify(self.h,self.worktree,self.h.store.directory/'other.xml',self.h.store.directory/'other.log')
    def test_service_source_change_is_rejected(self):
        self.execute_approved();(self.worktree/'src/app.py').write_text('VALUE = 2\n',encoding='utf-8')
        with self.assertRaisesRegex(HarnessError,'IMPLEMENTATION_SCOPE_VIOLATION'):self.h._check_changes(self.h.status())
    def test_reference_digest_change_is_rejected(self):
        self.execute_approved()
        path=self.h.store.directory/'research-report.json';value=json.loads(path.read_text(encoding='utf-8'))
        value['sources'][0]['sha256']='0'*64;write_json(path,value)
        with self.assertRaisesRegex(HarnessError,'SOURCES_CHANGED'):
            verify(self.h,self.worktree,self.h.store.directory/'other.xml',self.h.store.directory/'other.log')
    def test_pr_copy_can_be_verified_without_harness_or_service_tests_in_pr(self):
        self.execute_approved();assembly=self.root/'assembly'
        self.git(self.source,'worktree','add','-b','review',str(assembly),self.base)
        target=assembly/output_path(91);target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes((self.worktree/output_path(91)).read_bytes());self.git(assembly,'add','-N','--',output_path(91))
        totals=verify(self.h,assembly,self.h.store.directory/'pr.xml',self.h.store.directory/'pr.log')
        self.assertEqual(3,totals['passed']);self.assertFalse((assembly/'harness').exists())
        self.assertEqual([output_path(91)],self.git(assembly,'diff','--name-only').splitlines())
        self.assertEqual('',self.git(assembly,'diff','--cached','--name-only'))
    def test_real_PR_assembly_contains_only_report_and_rechecks_contracts(self):
        self.execute_approved()
        from approval_bridge.delivery import DeliveryMixin, git as delivery_git
        from approval_bridge.result_publication import ResultPublicationMixin
        class ReviewHarness(DeliveryMixin,ResultPublicationMixin,Harness):pass
        h=ReviewHarness(self.worktree,github=self.github)
        # GitHub 승인 재조회만 대역으로 바꾸고 등록 영수증, 변경 범위, 원본·결과 보존과 PR 조립은 실제 실행한다.
        h._result_authority=lambda state:None
        def local_git(root,*args):
            if args[0]=='ls-remote':return self.base+'\trefs/heads/main'
            return delivery_git(root,*args)
        with patch('approval_bridge.delivery.git',side_effect=local_git):
            state,prepared=h.prepare_pr()
            h._verify_prepared(prepared,h._capture_result(state))
        assembly=Path(prepared['assembly'])
        self.assertEqual([output_path(91)],prepared['files'])
        self.assertEqual(3,prepared['totals']['passed'])
        self.assertEqual([output_path(91)],self.git(assembly,'diff','--name-only',self.base,prepared['head_sha']).splitlines())
        self.assertFalse((assembly/'harness').exists());self.assertEqual(self.base,self.git(self.source,'rev-parse','HEAD'))


if __name__=='__main__':unittest.main()
