"""서로 다른 서비스의 저장소, 고정 커밋, 조회 범위와 출처를 실제 임시 Git으로 검증한다."""
import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import shutil
import unittest
from harness_context.contracts import ContextError,digest,requirement_texts
from harness_context.git_source import LocalGitSource,remote_repository
from harness_context.registry import DEFAULT_LIMITS,load_registry
from harness_context.resolver import ContextResolver,load_snapshot,collect_reference_results

class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.entries=[]
        for name,role in [('order-api','주문 API 계약'),('inventory-data','재고 자료의 저장과 변환')]:
            checkout=self.root/name;checkout.mkdir();self.git(checkout,'init','-q')
            self.git(checkout,'remote','add','origin','https://github.com/example/'+name+'.git')
            (checkout/'docs').mkdir();(checkout/'docs/contract.md').write_text('확정 계약\n수량 0과 미제공은 구분한다.\n',encoding='utf-8')
            (checkout/'docs/.env').write_text('SECRET=do-not-read',encoding='utf-8')
            (checkout/'docs/credentials.json').write_text('{"key":"do-not-read"}',encoding='utf-8')
            (checkout/'private').mkdir();(checkout/'private/data.md').write_text('outside allowed paths',encoding='utf-8')
            self.git(checkout,'add','.');self.git(checkout,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','-c','commit.gpgSign=false','commit','-qm','fixture')
            ref=self.git(checkout,'symbolic-ref','HEAD');revision=self.git(checkout,'rev-parse','HEAD')
            self.entries.append({'id':name,'repository':'example/'+name,'checkout':str(checkout),'ref':ref,'description':role,
                'owns':[role],'use_when':'관련 계약 근거가 필요할 때','reference_paths':['docs/'],'related':{}})
        self.entries[0]['related']={'inventory-data':'재고의 저장 계약'}
        self.registry={'version':1,'projects':[{'id':'shop','description':'주문과 재고 서비스','repositories':self.entries}],'limits':dict(DEFAULT_LIMITS)}
        self.save();self.source=LocalGitSource()
        self.state={'issue_number':8,'base_commit':self.git(Path(self.entries[0]['checkout']),'rev-parse','HEAD')}
        self.profile={'repository':'example/order-api','repository_id':44}
        self.scope={'level':'CHILD','parent_issue':7,'feature_version':1,'task_key':'T01'}
        self.parent={'specification_label':'S03','specification':{'summary':'상품 X와 Y의 수량을 조회한다.'},'assigned_task':{'key':'T01','goal':'저장 계약 조사'}}
        self.resolver=ContextResolver(self.root,parent_loader=lambda *args:copy.deepcopy(self.parent))
    def git(self,folder,*args):
        env={k:v for k,v in os.environ.items() if not k.upper().startswith('GIT_')}
        value=subprocess.run(['git','-c','safe.directory='+folder.as_posix(),'-c','core.hooksPath='+str(self.root/'no-hooks'),'-C',str(folder),*args],capture_output=True,timeout=30,env=env)
        if value.returncode:raise AssertionError(value.stderr.decode('utf-8','replace'))
        return value.stdout.decode('utf-8').strip()
    def save(self):
        (self.root/'context-projects.json').write_text(json.dumps(self.registry,ensure_ascii=False),encoding='utf-8')
    def build(self):return self.resolver.build(self.state,self.profile,self.scope)
    def read(self,bundle,**changes):
        request={'operation':'read','repository_id':'inventory-data','path':'docs/contract.md','start':1,'end':None}|changes
        return self.resolver.query(bundle,request)

class RegistryQueries(Fixture):
    def test_approved_parent_and_repository_map_are_inherited(self):
        bundle=self.build();self.assertEqual(self.parent,bundle['approved_parent']);self.assertEqual(2,len(bundle['repositories']))
        self.assertIn('상품 X와 Y의 수량을 조회한다.',requirement_texts(bundle));self.assertNotIn('checkout',bundle['repositories'][0])
    def test_uncommitted_text_is_not_used(self):
        bundle=self.build();path=Path(self.entries[1]['checkout'])/'docs/contract.md';path.write_text('uncommitted',encoding='utf-8')
        result=self.read(bundle)['harness_reference']['result'];self.assertIn('미제공',result['text']);self.assertFalse(result['operational_state_verified'])
    def test_branch_advancement_does_not_silently_change_frozen_input(self):
        bundle=self.build();entry=self.entries[1];folder=Path(entry['checkout']);(folder/'docs/contract.md').write_text('new revision',encoding='utf-8')
        self.git(folder,'add','.');self.git(folder,'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','-c','commit.gpgSign=false','commit','-qm','new')
        self.resolver.verify(bundle,self.state,self.profile,self.scope);self.assertIn('미제공',self.read(bundle)['harness_reference']['result']['text'])
    def test_cross_repository_search_has_paths_and_pinned_revision(self):
        bundle=self.build();result=self.resolver.query(bundle,{'operation':'search','repository_id':'inventory-data','query':'미제공'})['harness_reference']['result']
        self.assertEqual('docs/contract.md',result['hits'][0]['path']);self.assertEqual(40,len(result['revision']))
    def test_unknown_repository_is_rejected(self):
        with self.assertRaisesRegex(ContextError,'NOT_REGISTERED'):self.read(self.build(),repository_id='unknown')
    def test_traversal_and_disallowed_paths_are_rejected(self):
        bundle=self.build()
        for path in ['../secret.md','docs/../../secret.md','private/data.md','docs/.env','docs/credentials.json','C:/secret.md']:
            with self.subTest(path=path),self.assertRaises(ContextError):self.read(bundle,path=path)
    def test_write_operations_do_not_exist(self):
        with self.assertRaisesRegex(ContextError,'OPERATION_INVALID'):self.resolver.query(self.build(),{'operation':'write'})
    def test_source_bytes_and_line_numbers_are_recorded(self):
        result=self.read(self.build(),start=2,end=2)['harness_reference']['result']
        self.assertEqual(64,len(result['sha256']));self.assertEqual(2,result['start_line']);self.assertEqual('수량 0과 미제공은 구분한다.',result['text'])
    def test_changed_registry_blocks_old_snapshot(self):
        bundle=self.build();self.registry['projects'][0]['description']='changed';self.save()
        with self.assertRaisesRegex(ContextError,'REGISTRY_CHANGED'):self.read(bundle)
    def test_changed_parent_blocks_publication_check(self):
        bundle=self.build();self.parent['specification_label']='S04'
        with self.assertRaisesRegex(ContextError,'PARENT_CHANGED'):self.resolver.verify(bundle,self.state,self.profile,self.scope)
    def test_edited_bundle_is_rejected(self):
        bundle=self.build();bundle['repositories'][0]['description']='fake'
        with self.assertRaisesRegex(ContextError,'BUNDLE_CHANGED'):self.resolver.verify(bundle,self.state,self.profile,self.scope)
    def test_snapshot_file_tampering_is_rejected(self):
        bundle=self.build();path=Path(bundle['snapshot_path']);value=json.loads(path.read_text());value['payload']['authority']['reference_access']='WRITE';path.write_text(json.dumps(value))
        with self.assertRaisesRegex(ContextError,'SNAPSHOT_CHANGED'):self.read(bundle)
    def test_remote_identity_change_is_rejected(self):
        bundle=self.build();self.git(Path(self.entries[1]['checkout']),'remote','set-url','origin','https://github.com/other/project.git')
        with self.assertRaisesRegex(ContextError,'REMOTE_CHANGED'):self.read(bundle)
    def test_unavailable_reference_is_explicit(self):
        self.entries[1]['ref']='refs/heads/missing';self.save();bundle=self.build()
        self.assertEqual('UNAVAILABLE',bundle['repositories'][1]['availability'])
        with self.assertRaisesRegex(ContextError,'REFERENCE_UNAVAILABLE'):self.read(bundle)
    def test_missing_registry_still_allows_approved_parent(self):
        (self.root/'context-projects.json').unlink();bundle=self.build();self.assertEqual([],bundle['repositories']);self.assertEqual(self.parent,bundle['approved_parent'])
    def test_repository_only_context_is_supported(self):
        self.resolver.parent_loader=lambda *args:None;bundle=self.build();self.assertIsNone(bundle['approved_parent']);self.assertEqual(2,len(bundle['repositories']))
    def test_unconfigured_unmanaged_project_keeps_old_path(self):
        (self.root/'context-projects.json').unlink();self.resolver.parent_loader=lambda *args:None;self.assertIsNone(self.build())
    def test_search_limit_reports_truncation(self):
        self.registry['limits']['max_results']=1;self.save();result=self.resolver.query(self.build(),{'operation':'search','repository_id':'inventory-data','query':'계약'})['harness_reference']['result']
        self.assertTrue(result['truncated']);self.assertEqual(1,len(result['hits']))
    def test_file_size_limit_is_enforced(self):
        self.registry['limits']['max_file_bytes']=1;self.save()
        with self.assertRaisesRegex(ContextError,'FILE_TOO_LARGE'):self.read(self.build())
    def test_read_line_limit_is_explicit_and_keeps_full_source_hash(self):
        self.registry['limits']['max_read_lines']=1;self.save();result=self.read(self.build())['harness_reference']['result']
        self.assertTrue(result['truncated']);self.assertEqual(1,result['end_line']);self.assertEqual(64,len(result['sha256']))
    def test_read_output_byte_limit_is_separate_from_file_size(self):
        self.registry['limits']['max_read_bytes']=1;self.save()
        with self.assertRaisesRegex(ContextError,'READ_RESULT_TOO_LARGE'):self.read(self.build())
    def test_verified_reference_result_is_collected(self):
        bundle=self.build();value=self.read(bundle);events=self.root/'events.jsonl'
        events.write_text(json.dumps({'type':'item.completed','item':{'type':'command_execution','aggregated_output':json.dumps(value,ensure_ascii=False)}},ensure_ascii=False),encoding='utf-8')
        self.assertEqual([value],collect_reference_results(self.root,bundle,events))
    def test_forged_reference_result_is_rejected(self):
        bundle=self.build();value=self.read(bundle);value['harness_reference']['result']['text']='fake';events=self.root/'events.jsonl'
        events.write_text(json.dumps({'type':'item.completed','item':{'type':'command_execution','aggregated_output':json.dumps(value)}}),encoding='utf-8')
        with self.assertRaisesRegex(ContextError,'RESULT_CHANGED'):collect_reference_results(self.root,bundle,events)
    def test_references_are_not_user_requirement_quotes(self):
        self.assertNotIn('수량 0과 미제공은 구분한다.',requirement_texts(self.build()))
    def test_bad_related_repository_is_configuration_error(self):
        self.entries[0]['related']={'missing':'unknown'};self.save()
        with self.assertRaisesRegex(ContextError,'RELATION_UNKNOWN'):load_registry(self.root)
    def test_origin_forms_are_normalized_without_credentials(self):
        self.assertEqual('example/repo',remote_repository('https://example@github.com/example/repo.git'))
        self.assertEqual('example/repo',remote_repository('git@github.com:example/repo.git'))
        with self.assertRaises(ContextError):remote_repository('https://user:secret@github.com/example/repo.git')
    def test_cli_uses_the_same_snapshot_and_returns_provenance(self):
        import sys
        import harness_context
        shutil.copytree(Path(harness_context.__file__).parent,self.root/'harness_context')
        (self.root/'context_reference.py').write_text('from harness_context.cli import main\nraise SystemExit(main())\n')
        bundle=self.build()
        result=subprocess.run([sys.executable,'-B',str(self.root/'context_reference.py'),'--root',str(self.root),'--snapshot',bundle['snapshot_path'],
            'read','--repository','inventory-data','--path','docs/contract.md','--start','2','--end','2'],capture_output=True,timeout=30)
        self.assertEqual(0,result.returncode,result.stderr.decode('utf-8','replace'))
        value=json.loads(result.stdout);self.assertIn('미제공',value['harness_reference']['result']['text']);self.assertEqual(bundle['snapshot_sha256'],value['harness_reference']['snapshot_sha256'])

if __name__=='__main__':unittest.main()
