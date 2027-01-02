"""원본 보존, 검토용 표현 계약 및 명시적 재생성 경계를 무과금으로 확인한다."""
import copy
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

import work_products_fixture as bootstrap
from harness.state import HarnessError,digest,write_json
from work_products import review_view
from work_products.report import render,check_document
from work_products.revision import Service,verify_current,git,sha
from command_queue.contracts import parse,CommandError

def document():
    return {'summary':'원 조사 요약','findings':[{'criteria':['AC01'],'statement':'값 0도 정상이다.',
      'references':[{'repository_id':'sample','path':'src/a.py','start':1,'end':1}]}],
      'unknowns':[{'criteria':['AC02'],'question':'결측 뒤 문맥 정책 미결정','impact':'재사용 범위가 달라짐','next_action':'개발자가 선택한다.'}]}

def view():
    return {'title':'관측값과 후속 문맥 검증 설계','purpose':'조회 기준과 결측 처리를 검토한다.',
      'key_points':['0을 누락으로 보지 않는다.'],'facts':[{'title':'숫자 처리','points':['0은 유효한 값이다.'],'finding_ids':[0]}],
      'scenarios':[{'title':'0 관측값 조회','kind':'SUCCESS','as_of':'2027-01-06','question':'최신 값 보여줘',
        'previous_context':'없음','inputs':{'columns':['날짜','값'],'rows':[['2027-01-06','0']]},
        'interpreted_conditions':['날짜가 기준일 이하인 정상 값 조회'],'expected_results':['0 반환'],
        'next_context':'확정 조건 저장','reviewer_checks':['0이 유지되는가?'],'finding_ids':[0]}],
      'decisions':[{'question':'결측이면 문맥을 유지할까?','choices':[{'choice':'유지','impact':'이전 확정 조건을 재사용'}],'unknown_ids':[0]}],
      'limitations':[]}

class ViewContracts(unittest.TestCase):
    def test_v2_has_human_sections_and_original_appendix(self):
        d={**document(),'format_version':2,'review':view()};check_document(d,['AC01','AC02'])
        raw=render(d,{'label':'S01','spec_sha256':'f'*64},[{'repository':'example/repo','revision':'a'*40,'sha256':'b'*64}])
        for token in ['## 목적과 현재 상태','## 현재 확인한 사실','## 검증 사례 설계','## 개발자가 결정할 정책','| 날짜 | 값 |','원 조사 요약','<details>']:
            self.assertIn(token,raw)
        self.assertEqual(1,raw.count('b'*64));self.assertNotIn('b'*64,raw.split('## 부록:')[0])
    def test_legacy_render_unchanged(self):
        d=document();ctx={'label':'S01','spec_sha256':'f'*64};sources=[{'repository':'example/repo','revision':'a'*40,'sha256':'b'*64}]
        import importlib.util
        path=Path(__file__).parent/'legacy_report_fixture.py'
        if not path.exists():self.skipTest('원본 렌더러 대조는 설치 사전 검증에서 수행')
        spec=importlib.util.spec_from_file_location('legacy_report_fixture',path);old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
        self.assertEqual(old.render(d,ctx,sources),render(d,ctx,sources))
    def test_source_coverage_is_required(self):
        v=view();v['decisions']=[]
        with self.assertRaisesRegex(HarnessError,'SOURCE_COVERAGE'):review_view.check(v,document())
    def test_invalid_reference_types_are_rejected(self):
        for ids in [[True],[{}],[-1],[1],[0,0]]:
            with self.subTest(ids=ids):
                v=view();v['facts'][0]['finding_ids']=ids
                with self.assertRaises(HarnessError):review_view.check(v,document())
    def test_table_must_be_rectangular(self):
        v=view();v['scenarios'][0]['inputs']['rows']=[['날짜만 있음']]
        with self.assertRaises(HarnessError):review_view.check(v,document())
    def test_model_cannot_claim_approval(self):
        v=view();v['approved']=True
        with self.assertRaises(HarnessError):review_view.check(v,document())
    def test_ac_only_heading_rejected(self):
        v=view();v['facts'][0]['title']='AC01, AC02'
        with self.assertRaises(HarnessError):review_view.check(v,document())
    def test_unreadable_long_bullet_rejected(self):
        v=view();v['key_points']=['가'*241]
        with self.assertRaises(HarnessError):review_view.check(v,document())
    def test_model_html_and_table_pipes_are_escaped(self):
        self.assertEqual('&lt;script&gt;x&lt;/script&gt;&#124;값',review_view.inline('<script>x</script>|값'))
    def test_new_tag_is_not_an_implementation_approval(self):
        c=parse('#하네스보고서재생성 A01\n표를 간결하게 작성')
        self.assertEqual(('REPORT_REGENERATE','A01'),(c.action,c.target))
        self.assertIsNone(parse('#하네스보고서재생성 A01\n표 작성',issue=True))
        with self.assertRaises(CommandError):parse('#하네스보고서재생성 A01')

class RevisionCycle(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name).resolve()
        self.task='task-sample';folder=self.root/'.harness-runs'/self.task;folder.mkdir(parents=True)
        self.output='docs/harness-research/issue-9.md';assembly=self.root/('pr-'+self.task);assembly.mkdir()
        git(assembly,'init','-b','review');(assembly/'README.md').write_text('base\n',encoding='utf-8')
        git(assembly,'add','.');self.commit(assembly,'base');base=git(assembly,'rev-parse','HEAD')
        target=assembly/self.output;target.parent.mkdir(parents=True);target.write_text('old report\n',encoding='utf-8')
        git(assembly,'add','.');self.commit(assembly,'old report');self.head=git(assembly,'rev-parse','HEAD')
        self.context={'label':'S01','spec_sha256':'f'*64,'document':{'acceptance_criteria':[{'id':'AC01'},{'id':'AC02'}]}}
        self.state={'status':'REVIEW_READY','run_id':'run-1','plan_sha256':'b'*64,'approval':{'consumed':True},'issue':{'number':9}}
        self.plan={'specification_context':self.context};self.sources=[{'repository':'example/repo','revision':'a'*40,'sha256':'c'*64}]
        self.old={'number':16,'head':'review','base':'main','head_sha':self.head,'run_id':'run-1','plan_sha256':'b'*64}
        write_json(folder/'state.json',self.state);write_json(folder/'plan.json',self.plan);(folder/'plan.md').write_text('approved',encoding='utf-8')
        write_json(folder/'research-report.json',{'document':document(),'sources':self.sources})
        write_json(folder/'delivery/published.json',self.old);write_json(folder/'delivery/prepared.json',{'assembly':str(assembly),'base_sha':base})
        self.comment={'id':101,'body':'#하네스보고서재생성 A01\n표 중심으로 재작성',
          'created_at':'2027-01-02T01:00:00Z','updated_at':'2027-01-02T01:00:00Z',
          'html_url':'https://github.com/example/repo/issues/9#issuecomment-101',
          'issue_url':'https://api.github.com/repos/example/repo/issues/9','user':{'id':7,'login':'example','type':'User'}}
        self.api=Mock();self.comments={101:copy.deepcopy(self.comment)}
        self.api.get_comment.side_effect=lambda n:copy.deepcopy(self.comment if n==self.comment['id'] else self.comments[n])
        def pull(_):return {'number':16,'html_url':'https://github.com/example/repo/pull/16','draft':True,'state':'open','merged':False,'body':'old PR',
          'head':{'sha':self.head,'ref':'review','repo':{'full_name':'example/repo'}},'base':{'sha':base,'ref':'main','repo':{'full_name':'example/repo'}}}
        self.api.pull.side_effect=pull
        self.h=SimpleNamespace(root=self.root/self.task,store=SimpleNamespace(directory=folder,exclusive=nullcontext),
          status=lambda:copy.deepcopy(self.state),_material=lambda:(self.plan,None),_result_authority=lambda _:None,
          _registered=lambda _:{'label':'A01'},manifest={'allowed_files':[self.output],'work_product':{'kind':'RESEARCH','output_file':self.output},
            'implementation_timeout_seconds':600},snapshotter=lambda *_:{'source':'unchanged'},github=self.api,
          approval_policy=SimpleNamespace(repository='example/repo',approver_id=7,approver_login='example'))
        self.h.root.mkdir();self.provider=Mock();self.provider.execute.return_value={'summary':'표현 변경','review':view()};self.store=Mock()
        def runner(path,*args):
            if args[0]=='ls-remote':return self.head+'\trefs/heads/review'
            if args[0]=='push':self.head=git(assembly,'rev-parse','HEAD');return ''
            return git(path,*args)
        self.service=Service(self.root,{'repository':'example/repo','repository_id':44},self.api,lambda:None,
          harness_factory=lambda _:self.h,provider_factory=lambda *_:self.provider,delivery_store=self.store,git_runner=runner)
        self.request={'command_id':'1'*32,'source_kind':'COMMENT','source_id':'101','source':{'body':self.comment['body']}}
        self.binding={'worktree':self.task,'pr_publish_command':'old-command'};self.command=parse(self.comment['body'])
        self.original={p.relative_to(folder).as_posix():p.read_bytes() for p in folder.rglob('*') if p.is_file()}
        p=patch('work_products.report.sources_for',return_value=self.sources);p.start();self.addCleanup(p.stop)
        p=patch('feature_manager.runtime.record');p.start();self.addCleanup(p.stop)
    def commit(self,path,message):return git(path,'-c','user.name=Fixture','-c','user.email=fixture@localhost','-c','commit.gpgSign=false','commit','-m',message)
    def run_revision(self):return self.service.run(self.request,self.binding,self.command)
    def test_happy_path_updates_same_PR_and_preserves_original_approval(self):
        result=self.run_revision();self.assertEqual('R01',result['revision_label']);self.assertEqual(5,result['verification']['passed'])
        self.assertEqual(2,json.loads(next((self.h.store.directory/'report-revisions').glob('*/document.json')).read_text())['text_render_version'])
        for name,raw in self.original.items():
            if name!='delivery/published.json':self.assertEqual(raw,(self.h.store.directory/name).read_bytes(),name)
        self.assertTrue(self.state['approval']['consumed']);self.assertEqual(1,self.provider.execute.call_count)
        self.assertFalse(self.provider.execute.call_args.kwargs['writable'])
        self.assertEqual('revise_pr',self.store.call.call_args.args[0]);self.assertEqual(13,len(self.store.call.call_args.args))
        self.assertEqual(result['head_sha'],verify_current(self.h)['head_sha'])
        patch_payload=self.api.request.call_args.args[2];self.assertEqual({'title','body'},set(patch_payload))
    def test_edited_request_after_success_is_detected(self):
        self.run_revision();self.comment['body']+='변경'
        with self.assertRaisesRegex(HarnessError,'BINDING_CHANGED'):verify_current(self.h)
    def test_original_record_tampering_is_detected(self):
        self.run_revision();(self.h.store.directory/'plan.md').write_text('changed',encoding='utf-8')
        with self.assertRaisesRegex(HarnessError,'BINDING_CHANGED'):verify_current(self.h)
    def test_same_request_is_never_auto_replayed(self):
        self.run_revision()
        with self.assertRaisesRegex(HarnessError,'NO_AUTOMATIC_RETRY'):self.run_revision()
        self.assertEqual(1,self.provider.execute.call_count)
    def test_legacy_delivery_needs_no_new_revision_proof(self):self.assertIsNone(verify_current(self.h))
    def test_wrong_analysis_stops_before_model(self):
        with self.assertRaisesRegex(HarnessError,'ANALYSIS_CHANGED'):
            self.service.run(self.request,self.binding,parse('#하네스보고서재생성 A02\n다시 작성'))
        self.provider.execute.assert_not_called()
    def test_unconsumed_approval_cannot_format_unfinished_work(self):
        self.state['approval']['consumed']=False
        with self.assertRaisesRegex(HarnessError,'VERIFIED_RESEARCH_REQUIRED'):self.run_revision()
        self.provider.execute.assert_not_called()
    def test_non_research_work_is_rejected(self):
        self.h.manifest['work_product']['kind']='IMPLEMENTATION'
        with self.assertRaisesRegex(HarnessError,'VERIFIED_RESEARCH_REQUIRED'):self.run_revision()
    def test_non_comment_source_is_rejected(self):
        self.request['source_kind']='INTERNAL'
        with self.assertRaisesRegex(HarnessError,'DEVELOPER_COMMENT_REQUIRED'):self.run_revision()
    def test_non_draft_PR_is_rejected_before_model(self):
        value=self.api.pull(16);value['draft']=False;self.api.pull.side_effect=None;self.api.pull.return_value=value
        with self.assertRaisesRegex(HarnessError,'OPEN_DRAFT_REQUIRED'):self.run_revision()
        self.provider.execute.assert_not_called()
    def test_changed_PR_head_stops_before_model(self):
        self.head='a'*40
        with self.assertRaisesRegex(HarnessError,'BINDING_CHANGED'):self.run_revision()
        self.provider.execute.assert_not_called()
    def test_failed_generation_preserves_old_delivery_and_holds_retry(self):
        self.provider.execute.side_effect=RuntimeError('model unavailable')
        with self.assertRaises(RuntimeError):self.run_revision()
        self.assertEqual(self.old,json.loads((self.h.store.directory/'delivery/published.json').read_text()))
        self.request['command_id']='2'*32
        with self.assertRaisesRegex(HarnessError,'PREVIOUS_OUTCOME_UNCONFIRMED'):self.run_revision()
        self.store.call.assert_not_called()
    def test_model_cannot_add_an_unmapped_view(self):
        self.provider.execute.return_value['review']['decisions']=[]
        with self.assertRaisesRegex(HarnessError,'SOURCE_COVERAGE'):self.run_revision()
        self.store.call.assert_not_called()
    def test_source_mutation_in_readonly_phase_is_rejected(self):
        calls=iter([{'source':'unchanged'},{'source':'changed'}]);self.h.snapshotter=lambda *_:next(calls)
        with self.assertRaisesRegex(HarnessError,'READ_ONLY_CHANGED_SOURCE'):self.run_revision()
        self.store.call.assert_not_called()
    def test_DB_unknown_after_push_does_not_claim_publication(self):
        self.store.call.side_effect=RuntimeError('DB unavailable')
        with self.assertRaises(RuntimeError):self.run_revision()
        self.assertEqual(self.old,json.loads((self.h.store.directory/'delivery/published.json').read_text()))
        states=list((self.h.store.directory/'report-revisions').glob('*/state.json'))
        self.assertEqual('NEEDS_REVIEW',json.loads(states[0].read_text())['status'])
        self.assertFalse(states[0].with_name('publication.json').exists())
    def prepare_cached_output(self):
        self.provider.execute.side_effect=RuntimeError('CODEX_OUTPUT_INVALID')
        with self.assertRaises(RuntimeError):self.run_revision()
        old=self.h.store.directory/'report-revisions'/('1'*32)
        write_json(old/'review-view-output.json',view())
        write_json(old/'review-view-invocation.json',{'auth':'CHATGPT','sandbox':'read-only','separatePaidApi':False})
        self.old_failed=(old/'state.json').read_bytes()
        self.comment=copy.deepcopy(self.comment);self.comment.update(id=102,body='#하네스보고서재생성 A01\n기존출력 재사용 R01\n동일한 양식으로 반영',
            html_url='https://github.com/example/repo/issues/9#issuecomment-102')
        self.request.update(command_id='2'*32,source_id='102',source={'body':self.comment['body']})
        self.command=parse(self.comment['body']);return old
    def test_explicit_recovery_reuses_valid_output_without_new_model_call(self):
        old=self.prepare_cached_output();self.provider.execute.reset_mock()
        result=self.run_revision();self.assertEqual('R02',result['revision_label']);self.provider.execute.assert_not_called()
        self.assertEqual(self.old_failed,(old/'state.json').read_bytes());self.assertTrue((old/'reconciled.json').exists())
        self.assertEqual('R02',verify_current(self.h)['label'])
    def test_recovery_requires_readonly_subscription_receipt(self):
        old=self.prepare_cached_output();write_json(old/'review-view-invocation.json',{'auth':'API','sandbox':'workspace-write','separatePaidApi':True})
        with self.assertRaisesRegex(HarnessError,'READ_ONLY_REQUIRED'):self.run_revision()
    def test_recovery_refuses_any_already_prepared_write(self):
        old=self.prepare_cached_output();write_json(old/'verified.json',{'would_write':True})
        with self.assertRaisesRegex(HarnessError,'BEFORE_WRITE_REQUIRED'):self.run_revision()
    def test_prompt_schema_respects_shared_execution_summary_contract(self):
        self.run_revision();shape=self.provider.execute.call_args.args[1]
        self.assertEqual({'summary','review'},set(shape['required']))

if __name__=='__main__':unittest.main()
