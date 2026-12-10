"""The setup reference must be portable and usable without running inference."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
CLI = SETUP / 'profile_models.py'
REFERENCE = SETUP / 'model-manifest.json'


class ModelReference(unittest.TestCase):
    def test_reference_supervisor_provider_matches_verified_live_alias(self):
        data = json.loads(REFERENCE.read_text(encoding='utf-8'))
        binding = data['bindings'][data['profiles']['code-supervisor']]
        self.assertEqual(binding['provider'], 'github-copilot')

    def test_reference_covers_all_roles_and_contains_only_portable_fields(self):
        data = json.loads(REFERENCE.read_text(encoding='utf-8'))
        roles = json.loads((SETUP / 'roles.json').read_text(encoding='utf-8'))
        self.assertEqual(set(data['profiles']), {'default', *roles})
        self.assertEqual(set(data['profiles'].values()), set(data['bindings']))
        for binding in data['bindings'].values():
            self.assertEqual(set(binding), {'service', 'provider', 'model', 'api_mode'})
            self.assertTrue(all(isinstance(v, str) and v.strip() for v in binding.values()))

    def test_check_reports_all_mismatched_fields_without_inference_or_writes(self):
        import contextlib
        import io
        from unittest.mock import patch
        sys.path.insert(0, str(SETUP))
        self.addCleanup(sys.path.remove, str(SETUP))
        from importlib import import_module
        profile_models = import_module('profile_models')
        calls = []

        def get(args, **kwargs):
            calls.append(args[1:])
            return subprocess.CompletedProcess(args, 0, json.dumps('different'), '')

        output = io.StringIO()
        with patch('subprocess.run', side_effect=get), patch('shutil.which', return_value='hermes'), \
                contextlib.redirect_stdout(output):
            self.assertEqual(profile_models.main(['--check', 'code-supervisor']), 1)
        for key in ('provider', 'default', 'api_mode'):
            self.assertIn('model.' + key, output.getvalue())
        self.assertEqual(calls, [['-p', 'code-supervisor', 'config', 'get', 'model.' + key, '--json']
                                 for key in ('provider', 'default', 'api_mode')])

    def test_looking_up_profile_uses_selected_manifest_and_does_not_need_hermes(self):
        self.assertTrue(CLI.is_file(), 'missing read-only manifest lookup')
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / 'alternate.json'
            data = json.loads(REFERENCE.read_text(encoding='utf-8'))
            row = data['bindings'][data['profiles']['code-supervisor']]
            row.update(service='Example service', provider='example', model='team/reviewer-v2')
            manifest.write_text(json.dumps(data), encoding='utf-8')
            result = subprocess.run([sys.executable, str(CLI), '--manifest', str(manifest),
                                     'code-supervisor'], cwd=tmp, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            for field in ('code-supervisor', *row.values()):
                self.assertIn(field, result.stdout)
            self.assertNotIn('local-coding-worker', result.stdout)
