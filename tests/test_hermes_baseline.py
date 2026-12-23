"""The supported Hermes baseline is any v1.0.x patch and checked without inference."""
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup' / 'verify_hermes_version.py'
# Reference revision for v1.0.4.
REVISION = '3158e0779add50282a6fa69e16e4eb2a26a9a623'


def load_gate():
    if not SCRIPT.is_file():
        raise AssertionError('missing current Hermes version gate')
    spec = importlib.util.spec_from_file_location('setup_version_gate', SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.__file__ is not None and Path(module.__file__).resolve() == SCRIPT.resolve()
    return module


class HermesBaseline(unittest.TestCase):
    def test_setup_guide_uses_supported_gate_not_legacy_fixture(self):
        guide = SCRIPT.with_name('developer-setup.md').read_text(encoding='utf-8')
        self.assertIn('python verify_hermes_version.py', guide)

    def test_exact_version_and_matching_reported_source_revision(self):
        gate = load_gate()
        report = 'Hermes Agent v1.0.4 (2026.9.24) · stable · local 3158e0779add\n'
        self.assertEqual(gate.assess_version(report), ('matched', '3158e0779add'))

    def test_exact_full_revision_is_accepted(self):
        gate = load_gate()
        report = 'Hermes Agent v1.0.4 · local ' + REVISION
        self.assertEqual(gate.assess_version(report), ('matched', REVISION))

    def test_exact_version_with_unavailable_revision_is_qualified(self):
        gate = load_gate()
        self.assertEqual(gate.assess_version('Hermes Agent v1.0.4\n'), ('version-only', None))

    def test_any_1_0_x_patch_is_accepted(self):
        gate = load_gate()
        for report in ('Hermes Agent v1.0.0\n', 'Hermes Agent v1.0.4\n', 'Hermes Agent v1.0.8\n'):
            with self.subTest(report=report):
                self.assertEqual(gate.assess_version(report), ('version-only', None))

    def test_other_versions_or_malformed_output_are_rejected(self):
        gate = load_gate()
        for report in ('Hermes Agent v0.23.5', 'Hermes Agent v0.9.9', 'Hermes Agent v1.1.0',
                        'Hermes Agent v1.10.0', 'Hermes Agent v2.0.0',
                        'Hermes Agent v1.0.4-rc1', 'Hermes Agent v1.0.4.1',
                        'Hermes Agent v1.0.', 'some text mentioning 1.0.4', '', None):
            with self.subTest(report=report):
                self.assertEqual(gate.assess_version(report)[0], 'rejected')

    def test_reported_mismatching_source_revision_is_unverified(self):
        gate = load_gate()
        for revision in ('deadbeef1234', 'aabbccddeeff'):
            with self.subTest(revision=revision):
                self.assertEqual(gate.assess_version('Hermes Agent v1.0.4 · local ' + revision)[0], 'version-only')

    def test_probe_calls_only_version_and_does_not_run_on_failure(self):
        gate = load_gate()
        from subprocess import CompletedProcess
        with patch.object(gate.shutil, 'which', return_value='hermes'), \
             patch.object(gate.subprocess, 'run', return_value=CompletedProcess(['hermes', '--version'], 0, 'Hermes Agent v1.0.4\n', '')) as run:
            self.assertEqual(gate.main(), 0)
        self.assertEqual(run.call_args.args[0], ['hermes', '--version'])
        from io import StringIO
        from contextlib import redirect_stdout, redirect_stderr
        output, error = StringIO(), StringIO()
        with patch.object(gate.shutil, 'which', return_value='hermes'), \
             patch.object(gate.subprocess, 'run', return_value=CompletedProcess(['hermes', '--version'], 1, '', 'secret endpoint')), \
             redirect_stdout(output), redirect_stderr(error):
            self.assertNotEqual(gate.main(), 0)
        self.assertNotIn('secret endpoint', output.getvalue() + error.getvalue())

    def test_missing_executable_and_timeout_fail_closed(self):
        gate = load_gate()
        from subprocess import TimeoutExpired
        with patch.object(gate.shutil, 'which', return_value=None):
            self.assertNotEqual(gate.main(), 0)
        with patch.object(gate.shutil, 'which', return_value='hermes'), \
             patch.object(gate.subprocess, 'run', side_effect=TimeoutExpired(['hermes', '--version'], 5)):
            self.assertNotEqual(gate.main(), 0)

    def test_probe_rejects_failed_empty_and_mismatched_results(self):
        gate = load_gate()
        from subprocess import CompletedProcess
        from io import StringIO
        from contextlib import redirect_stdout, redirect_stderr
        outcomes = [CompletedProcess([], 3, 'Hermes Agent v1.0.4', 'sensitive diagnostic'),
                    CompletedProcess([], 0, '', ''),
                    CompletedProcess([], 0, 'Hermes Agent v1.1.0 · local deadbeef1234', ''),
                    OSError('sensitive diagnostic')]
        for outcome in outcomes:
            with self.subTest(outcome=type(outcome).__name__), \
                 patch.object(gate.shutil, 'which', return_value='hermes'), \
                 patch.object(gate.subprocess, 'run') as run, \
                 redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                if isinstance(outcome, Exception):
                    run.side_effect = outcome
                else:
                    run.return_value = outcome
                self.assertNotEqual(gate.main(), 0)
                self.assertNotIn('sensitive diagnostic', stdout.getvalue() + stderr.getvalue())

    def test_version_only_success_explicitly_reports_unverified_revision(self):
        gate = load_gate()
        from subprocess import CompletedProcess
        from io import StringIO
        from contextlib import redirect_stdout
        with patch.object(gate.shutil, 'which', return_value='hermes'), \
             patch.object(gate.subprocess, 'run', return_value=CompletedProcess([], 0, 'Hermes Agent v1.0.4', '')), \
             redirect_stdout(StringIO()) as stdout:
            self.assertEqual(gate.main(), 0)
        self.assertIn('source revision is unverified', stdout.getvalue())
