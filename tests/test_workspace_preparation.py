"""실제 모델 없이 작업폴더 제한, 실패 분류와 기존 경로 보존을 확인한다."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock,patch
from requirement_intake.workspace import preparation_timeout,prepare_workspace,_git
from requirement_intake.contracts import SpecificationError

class WorkspacePolicy(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def test_default_is_ten_minutes(self):self.assertEqual(600,preparation_timeout(self.root))
    def test_timeout_is_configurable_without_source_change(self):
        (self.root/'workspace-policy.json').write_text(json.dumps({'version':1,'prepare_timeout_seconds':900}))
        self.assertEqual(900,preparation_timeout(self.root))
    def test_invalid_policies_are_rejected(self):
        for value in [True,0,29,1801,None,'600']:
            with self.subTest(value=value):
                (self.root/'workspace-policy.json').write_text(json.dumps({'version':1,'prepare_timeout_seconds':value}))
                with self.assertRaisesRegex(SpecificationError,'POLICY_INVALID'):preparation_timeout(self.root)
    def test_invalid_json_does_not_start_git(self):
        (self.root/'workspace-policy.json').write_text('{')
        with patch('requirement_intake.workspace._git') as git:
            with self.assertRaisesRegex(SpecificationError,'POLICY_INVALID'):
                prepare_workspace(self.root,self.root,self.root/'requirement-worktrees/intake-sample','a'*40)
        git.assert_not_called()
    def test_existing_workspace_is_not_reset_or_deleted(self):
        folder=self.root/'requirement-worktrees/intake-sample';folder.mkdir(parents=True);(folder/'memo.txt').write_text('preserve')
        with patch('requirement_intake.workspace._git') as git:
            with self.assertRaisesRegex(SpecificationError,'ALREADY_EXISTS'):prepare_workspace(self.root,self.root,folder,'a'*40)
        git.assert_not_called();self.assertEqual('preserve',(folder/'memo.txt').read_text())
    def test_outside_path_is_rejected(self):
        with patch('requirement_intake.workspace._git') as git:
            with self.assertRaisesRegex(SpecificationError,'PATH_INVALID'):prepare_workspace(self.root,self.root,self.root/'outside/intake-sample','a'*40)
        git.assert_not_called()
    def test_fixed_base_commit_is_required(self):
        with self.assertRaisesRegex(SpecificationError,'PATH_INVALID'):
            prepare_workspace(self.root,self.root,self.root/'requirement-worktrees/intake-sample','HEAD')

class GitFailures(unittest.TestCase):
    def process(self,**values):
        process=Mock();process.returncode=0;process.communicate.return_value=(b'',b'');process.configure_mock(**values);return process
    def test_git_timeout_has_explicit_code_and_stops_spawned_tree(self):
        process=self.process();process.communicate.side_effect=subprocess.TimeoutExpired('git',600)
        with patch('requirement_intake.workspace.subprocess.Popen',return_value=process),patch('requirement_intake.workspace._stop') as stop:
            with self.assertRaisesRegex(SpecificationError,'PREPARATION_TIMEOUT'):_git(Path.cwd(),['status'],600,Path.cwd())
        stop.assert_called_once_with(process)
    def test_failed_termination_is_not_reported_as_clean_timeout(self):
        process=self.process();process.communicate.side_effect=subprocess.TimeoutExpired('git',600)
        with patch('requirement_intake.workspace.subprocess.Popen',return_value=process),patch('requirement_intake.workspace._stop',side_effect=TimeoutError('private')):
            with self.assertRaisesRegex(SpecificationError,'TERMINATION_UNCONFIRMED'):_git(Path.cwd(),['status'],600,Path.cwd())
    def test_nonzero_exit_has_no_stderr_secrets(self):
        process=self.process();process.returncode=1;process.communicate.return_value=(b'',b'private-secret')
        with patch('requirement_intake.workspace.subprocess.Popen',return_value=process):
            with self.assertRaises(SpecificationError) as error:_git(Path.cwd(),['status'],600,Path.cwd())
        self.assertEqual('SPEC_WORKSPACE_GIT_FAILED',str(error.exception))
    def test_creation_error_has_no_os_details(self):
        with patch('requirement_intake.workspace.subprocess.Popen',side_effect=OSError('private-secret')):
            with self.assertRaisesRegex(SpecificationError,'GIT_UNAVAILABLE'):_git(Path.cwd(),['status'],600,Path.cwd())
    def test_environment_cannot_redirect_git_to_another_index(self):
        with patch.dict(os.environ,{'GIT_DIR':'outside','GIT_INDEX_FILE':'outside'}),patch('requirement_intake.workspace.subprocess.Popen',return_value=self.process()) as spawn:
            _git(Path.cwd(),['status'],600,Path.cwd())
        env=spawn.call_args.kwargs['env'];self.assertNotIn('GIT_DIR',env);self.assertNotIn('GIT_INDEX_FILE',env)

class WorkspaceVerification(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.folder=self.root/'requirement-worktrees/intake-sample'
    def test_ready_requires_head_and_clean_status(self):
        with patch('requirement_intake.workspace._git',side_effect=['','a'*40,'']) as git:
            result=prepare_workspace(self.root,self.root,self.folder,'a'*40)
        self.assertEqual('READY',result['status']);self.assertEqual(600,git.call_args_list[0].args[2]);self.assertEqual(3,git.call_count)
    def test_wrong_head_never_becomes_ready(self):
        with patch('requirement_intake.workspace._git',side_effect=['','b'*40]):
            with self.assertRaisesRegex(SpecificationError,'WORKSPACE_CHANGED'):prepare_workspace(self.root,self.root,self.folder,'a'*40)
    def test_dirty_checkout_never_becomes_ready(self):
        with patch('requirement_intake.workspace._git',side_effect=['','a'*40,' M source.py']):
            with self.assertRaisesRegex(SpecificationError,'NOT_CLEAN'):prepare_workspace(self.root,self.root,self.folder,'a'*40)
    def test_real_git_creates_separate_detached_clean_workspace(self):
        checkout=self.root/'checkout';checkout.mkdir()
        def git(*args):
            result=subprocess.run(['git','-c','safe.directory='+checkout.as_posix(),'-c','core.hooksPath='+str(self.root/'no-hooks'),'-C',str(checkout),*args],capture_output=True,timeout=30)
            if result.returncode:raise AssertionError(result.stderr.decode('utf-8','replace'))
            return result.stdout.decode().strip()
        git('init','-q');(checkout/'source.py').write_text('print(1)\n');git('add','source.py')
        git('-c','user.name=Harness Test','-c','user.email=harness@example.invalid','-c','commit.gpgSign=false','commit','-qm','fixture')
        base=git('rev-parse','HEAD');result=prepare_workspace(self.root,checkout,self.folder,base)
        self.assertEqual('READY',result['status']);self.assertEqual('print(1)\n',(self.folder/'source.py').read_text())
        self.assertEqual(base,git('rev-parse','HEAD'));self.assertEqual('',git('status','--porcelain'))

if __name__=='__main__':unittest.main()
