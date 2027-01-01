"""시간 설정이 기존 프로필을 수정하지 않고 읽기 전용 명세 호출에만 적용되는지 확인한다."""
import json
from pathlib import Path
import tempfile
import unittest
from requirement_intake.execution_policy import model_timeout
from requirement_intake.contracts import SpecificationError

class ExecutionPolicy(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
    def save(self,value):
        (self.root/'requirements-execution-policy.json').write_text(json.dumps(value),encoding='utf-8')
    def test_missing_file_keeps_profile_timeout(self):self.assertEqual(180,model_timeout(self.root,180))
    def test_null_keeps_profile_timeout(self):
        self.save({'version':1,'model_timeout_seconds':None});self.assertEqual(180,model_timeout(self.root,180))
    def test_finite_override(self):
        self.save({'version':1,'model_timeout_seconds':600});self.assertEqual(600,model_timeout(self.root,180))
    def test_invalid_override_is_not_coerced(self):
        for value in [True,0,29,1801,'600']:
            with self.subTest(value=value):
                self.save({'version':1,'model_timeout_seconds':value})
                with self.assertRaisesRegex(SpecificationError,'POLICY_INVALID'):model_timeout(self.root,180)
    def test_unknown_settings_cannot_expand_authority(self):
        self.save({'version':1,'model_timeout_seconds':600,'writable':True})
        with self.assertRaisesRegex(SpecificationError,'POLICY_INVALID'):model_timeout(self.root,180)
