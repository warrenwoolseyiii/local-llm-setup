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
ROLES = SETUP / 'roles.json'


def load_manifest():
    return json.loads(REFERENCE.read_text(encoding='utf-8'))


def load_roles():
    return json.loads(ROLES.read_text(encoding='utf-8'))


class ModelReference(unittest.TestCase):
    def test_profiles_cover_all_roles_plus_default(self):
        data = load_manifest()
        roles = load_roles()
        expected = {'default', *roles}
        self.assertEqual(set(data['profiles']), expected)

    def test_bindings_match_zoo_model_mapping(self):
        data = load_manifest()
        b = data['bindings']
        self.assertEqual(b['thinking']['model'], 'claude-opus-5.5')
        self.assertEqual(b['thinking']['provider'], 'copilot')
        self.assertEqual(b['thinking']['service'], 'GitHub Copilot')
        self.assertEqual(b['thinking']['api_mode'], 'chat_completions')
        self.assertEqual(b['coding']['model'], 'claude-sonnet-5.5')
        self.assertEqual(b['coding']['provider'], 'copilot')
        self.assertEqual(b['coding']['service'], 'GitHub Copilot')
        self.assertEqual(b['coding']['api_mode'], 'chat_completions')
        self.assertEqual(b['simple']['model'], 'claude-haiku-5.5')
        self.assertEqual(b['simple']['provider'], 'copilot')
        self.assertEqual(b['simple']['service'], 'GitHub Copilot')
        self.assertEqual(b['simple']['api_mode'], 'chat_completions')
        self.assertEqual(b['local']['model'], 'qwen3.8-27B:163k')
        self.assertEqual(b['local']['provider'], 'custom')
        self.assertEqual(b['local']['service'], 'Ollama gateway')
        self.assertEqual(b['local']['api_mode'], 'chat_completions')

    def test_profile_to_binding_mapping(self):
        data = load_manifest()
        p = data['profiles']
        self.assertEqual(p['default'], 'thinking')
        self.assertEqual(p['architect'], 'thinking')
        self.assertEqual(p['ask'], 'simple')
        self.assertEqual(p['debug'], 'coding')
        self.assertEqual(p['code-supervisor'], 'coding')
        self.assertEqual(p['qwen-worker'], 'local')
        self.assertEqual(p['cloud-worker'], 'simple')

    def test_local_binding_has_no_host_or_url(self):
        data = load_manifest()
        local = data['bindings']['local']
        for value in local.values():
            self.assertNotIn('http://', value)
            self.assertNotIn('https://', value)
            self.assertNotIn('100.119', value)
            self.assertNotIn('127.0.0.1', value)
            self.assertNotIn('localhost', value)

    def test_worker_profile_settings(self):
        data = load_manifest()
        settings = data.get('profile_settings', {})
        self.assertIn('qwen-worker', settings)
        self.assertEqual(settings['qwen-worker']['agent.api_max_retries'], 1)
        self.assertEqual(settings['qwen-worker']['agent.auto_recovery_cycles'], 0)
        self.assertIn('cloud-worker', settings)
        self.assertEqual(settings['cloud-worker']['agent.api_max_retries'], 1)
        self.assertEqual(settings['cloud-worker']['agent.auto_recovery_cycles'], 0)

    def test_bindings_contain_only_portable_fields(self):
        data = load_manifest()
        for key, binding in data['bindings'].items():
            self.assertEqual(set(binding), {'service', 'provider', 'model', 'api_mode'},
                            f'binding {key!r} has unexpected fields')
            self.assertTrue(all(isinstance(v, str) and v.strip() for v in binding.values()),
                            f'binding {key!r} has empty or non-string values')

    def test_bad_profile_settings_rejected(self):
        sys.path.insert(0, str(SETUP))
        self.addCleanup(sys.path.remove, str(SETUP))
        from importlib import import_module
        profile_models = import_module('profile_models')

        # Unknown profile in profile_settings
        bad = json.loads(REFERENCE.read_text(encoding='utf-8'))
        bad['profile_settings']['nonexistent-profile'] = {'agent.api_max_retries': 1}
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / 'bad.json'
            manifest.write_text(json.dumps(bad), encoding='utf-8')
            with self.assertRaises(ValueError) as ctx:
                profile_models.load_profile_settings(manifest)
            self.assertIn('nonexistent-profile', str(ctx.exception))

        # Non-scalar value
        bad2 = json.loads(REFERENCE.read_text(encoding='utf-8'))
        bad2['profile_settings']['qwen-worker']['agent.api_max_retries'] = {'nested': 'obj'}
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / 'bad2.json'
            manifest.write_text(json.dumps(bad2), encoding='utf-8')
            with self.assertRaises(ValueError) as ctx:
                profile_models.load_profile_settings(manifest)
            self.assertIn('scalar', str(ctx.exception))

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
        self.assertEqual(calls, [['-p', 'code-supervisor', 'config', 'get', key, '--json']
                                  for key in ('model.provider', 'model.default', 'model.api_mode',
                                              'delegation.inherit_mcp_toolsets')])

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
