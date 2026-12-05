import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'skills/deepseen-bailian/scripts/capture_trial.py'
definition = importlib.util.spec_from_file_location('capture_trial', SCRIPT)
capture_trial = importlib.util.module_from_spec(definition)
definition.loader.exec_module(capture_trial)


class CaptureTests(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).parent / '.test-work'
        parent.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ('input', 'skill', 'trace', 'result'):
            (self.root / name).write_text(name, encoding='utf-8')
        self.spec = {
            'schemaVersion': 'bailian-trial-v1', 'caseId': 'unit-fixture',
            'comparisonKind': 'previous_version', 'variant': 'candidate',
            'environment': {'host': 'WorkBuddy', 'hostVersion': '5.12.1', 'model': 'fixture'},
            'execution': {'mode': 'HOST_UI', 'status': 'COMPLETED'},
            'inputFiles': ['input'], 'skillFiles': ['skill'],
            'evidenceFiles': ['trace'], 'artifacts': ['result'],
            'checks': [{'criterion': 'fixture criterion', 'passed': True}],
        }
        self.path = self.root / 'spec.json'

    def capture(self):
        self.path.write_text(json.dumps(self.spec), encoding='utf-8')
        return capture_trial.capture(self.path)

    def test_fingerprints_change_with_artifact(self):
        first = self.capture()
        (self.root / 'result').write_text('changed', encoding='utf-8')
        second = self.capture()
        self.assertNotEqual(first['files']['artifacts'][0]['sha256'], second['files']['artifacts'][0]['sha256'])
        self.assertFalse(first['hostExecutionVerified'])
        self.assertFalse(first['releaseAuthorized'])

    def test_missing_artifact_retains_other_evidence(self):
        self.spec['artifacts'] = ['missing']
        result = self.capture()
        self.assertEqual(result['captureStatus'], 'HAS_GAPS')
        self.assertEqual(result['files']['inputFiles'][0]['status'], 'PRESENT')

    def test_timeout_never_captured_as_success(self):
        self.spec['execution']['status'] = 'TIMEOUT'
        self.assertEqual(self.capture()['captureStatus'], 'HAS_GAPS')

    def test_pending_check_and_unknown_model_are_gaps(self):
        self.spec['checks'][0]['passed'] = None
        self.spec['environment']['model'] = 'unknown'
        self.assertGreaterEqual(len(self.capture()['gaps']), 2)

    def test_no_skill_baseline_may_have_no_skill_files(self):
        self.spec.update(comparisonKind='without_skill', variant='baseline', skillFiles=[])
        self.assertEqual(self.capture()['captureStatus'], 'CAPTURED')
        self.spec['variant'] = 'candidate'
        self.assertEqual(self.capture()['captureStatus'], 'HAS_GAPS')

    def test_non_boolean_checks_rejected(self):
        self.spec['checks'][0]['passed'] = 'true'
        with self.assertRaises(ValueError):
            self.capture()

    def test_cli_refuses_overwriting_receipt(self):
        self.capture()
        output = self.root / 'receipt.json'
        output.write_text('preserve', encoding='utf-8')
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', str(SCRIPT), '--spec', str(self.path), '--output', str(output)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(output.read_text(encoding='utf-8'), 'preserve')


if __name__ == '__main__':
    unittest.main()
