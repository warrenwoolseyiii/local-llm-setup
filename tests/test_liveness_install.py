import contextlib
from copy import deepcopy
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import Any
import unittest
from unittest.mock import patch

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
SPEC = importlib.util.spec_from_file_location('install_liveness', SETUP / 'install_liveness.py')
assert SPEC is not None and SPEC.loader is not None
installer = importlib.util.module_from_spec(SPEC)
LOADER = SPEC.loader
SECRET = 'SYNTHETIC_AUTH_SECRET_DO_NOT_LOG'
LEGACY = ('You supervise, delegate and review. You may have write privileges so your worker can '
          'inherit them; possession is not authorization. Inspect before planning. Default to no '
          'edits or state-changing commands by you. Use them personally only when absolutely '
          'necessary within approved scope, not because Qwen is slow. Record the specific blocker, '
          'why a smaller worker brief cannot resolve it, what you changed and evidence. Never take '
          'over silently or bypass a safety gate.')
REQUIRED = {'plugin.yaml', '__init__.py', 'probe_http.py', 'route_snapshot.py'}
DOCTOR_OK = '  OK: runtime discovery, manifest parsing, import, and registration passed'


class SimulatedProcessLoss(BaseException):
    pass


class InstallerTests(unittest.TestCase):
    def setUp(self):
        LOADER.exec_module(installer)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / 'Another User' / 'homes' / 'code-supervisor'
        self.home.mkdir(parents=True)
        self.config = self.home / 'config.yaml'
        self.config.write_bytes(SECRET.encode())  # intentionally not YAML; only mock CLI may interpret it
        self.soul = self.home / 'SOUL.md'
        self.before = ('\ufeff# code-supervisor\r\n\r\n' + LEGACY + '\r\n\r\nCustom π policy.').encode()
        self.soul.write_bytes(self.before)
        self.dest = self.home / 'plugins' / 'local-worker-liveness'
        self.receipt = self.home / '.local-worker-liveness.json'
        self.package = self.root / 'Moved checkout' / 'plugins' / self.dest.name
        self.package.mkdir(parents=True)
        self.files = {name: ('package: ' + name).encode() for name in REQUIRED}
        self.files['plugin.yaml'] = (SETUP / 'plugins' / self.dest.name / 'plugin.yaml').read_bytes()
        for name, data in self.files.items():
            (self.package / name).write_bytes(data)
        self.unrelated = self.root / 'local-coding-worker' / 'config.yaml'
        self.unrelated.parent.mkdir()
        self.unrelated.write_bytes(b'model: exact-trial-tag\n')
        self.state: dict[str, Any] = {
            'delegation.backend': 'profile_routes', 'plugins.isolation': 'in_process',
            'plugins.enabled': ['advanced-delegation', 'unrelated'],
            'delegation.backends.profile_routes': {'default': 'local-coding-worker',
                                                   'profiles': [{'name': 'local-coding-worker'}]},
            'credential': SECRET,
        }
        self.calls = []
        self.fail_command = None
        self.fail_after = False
        self.fail_post_switch_read = False
        self.during_failure = None
        self.base_available = True
        self.runtime_writes_cache = False
        self.doctor_output = DOCTOR_OK
        self.plugin_status = None
        self.on_status = None
        self.output = ''
        # Never spawn a real CLI. The runner is exercised with subprocess.run patched.
        for p in (patch.dict(os.environ, {'HERMES_CONFIG_BACKEND': '', 'HERMES_MANAGED': '',
                                        'HERMES_MANAGED_DIR': '', 'HERMES_IGNORE_USER_CONFIG': ''}),
                  patch.object(installer, 'PACKAGE', self.package),
                  patch.object(installer.shutil, 'which', return_value='mock-hermes'),
                  patch.object(installer.subprocess, 'run', side_effect=self.cli)):
            p.start()
            self.addCleanup(p.stop)

    def cli(self, cmd, **kwargs):
        self.assertEqual(cmd[:3], ['mock-hermes', '-p', 'code-supervisor'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertTrue(kwargs['capture_output'])
        self.assertEqual(kwargs['env']['HERMES_DISABLE_LAZY_INSTALLS'], '1')
        self.assertEqual(kwargs['env']['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertEqual(kwargs['env']['UV_OFFLINE'], '1')
        args = tuple(cmd[3:])
        self.calls.append(args)
        if args == self.fail_command and not self.fail_after:
            self.fail_command = None
            return subprocess.CompletedProcess(cmd, 2, '', SECRET)
        out, rc = '', 0
        if args == ('config', 'path'):
            out = str(self.config)
        elif args == ('config', 'check'):
            out = 'Configuration Status'
        elif args[:2] == ('config', 'get'):
            self.assertEqual(args[3:], ('--json',))
            self.assertNotEqual(args[2], 'credential')
            if args[2] == 'delegation.backend' and self.fail_post_switch_read and self.state[args[2]] != 'profile_routes':
                self.fail_post_switch_read = False
                return subprocess.CompletedProcess(cmd, 5, SECRET, SECRET)
            if args[2] in self.state:
                out = json.dumps(self.state[args[2]])
            else:
                return subprocess.CompletedProcess(cmd, 1, '', f'Config key not set: {args[2]}\n')
        elif args[:2] == ('config', 'set'):
            self.assertIn(args[2], {'delegation.backend', 'plugins.enabled'})
            self.state[args[2]] = json.loads(args[3]) if args[2] == 'plugins.enabled' else args[3]
        elif args == ('delegation', 'config', '--show'):
            if not self.base_available:
                rc = 1
            else:
                backend = self.state['delegation.backend']
                out = (f'Delegation mode: Profile routes (delegation.backend: {backend})\n'
                       '  Profile routes (1), default: local-coding-worker:')
        elif args[:2] == ('plugins', 'show'):
            name = args[2]
            if name == self.dest.name and self.on_status is not None:
                self.on_status()
            if name == self.dest.name and not self.dest.exists():
                rc, out = 1, f"Plugin '{name}' not found."
            else:
                status = 'enabled' if name in self.state['plugins.enabled'] else 'not enabled'
                if name == self.dest.name and self.plugin_status is not None:
                    status = self.plugin_status
                source = 'git' if name == 'advanced-delegation' else 'user'
                out = f'{name} v0.1.0\nStatus: {status}\nSource: {source}\nKey: {name}\nRuns in: Hermes process — audit'
        elif args == ('plugins', 'enable', self.dest.name):
            self.assertEqual(self.state['delegation.backend'], 'profile_routes')
            self.assert_owned_sources()
            self.state['plugins.enabled'].append(self.dest.name)
            if self.runtime_writes_cache:
                # Model a gateway load notified by PM. Its bytecode setting is
                # independent of -B and the installer's CLI environment.
                self.write_runtime_cache()
        elif args == ('plugins', 'doctor', str(self.dest), '--ci'):
            self.assertEqual(self.state['delegation.backend'], 'profile_routes')
            self.assertIn(self.dest.name, self.state['plugins.enabled'])
            self.assert_owned_sources()
            out = self.doctor_output
        else:
            self.fail_test(args)
        if args == self.fail_command:
            self.fail_command = None
            if self.during_failure:
                self.during_failure()
            return subprocess.CompletedProcess(cmd, 2, SECRET, SECRET)
        return subprocess.CompletedProcess(cmd, rc, out + '\n', SECRET if rc != 0 else '')

    def fail_test(self, args):
        self.fail(f'unexpected mock Hermes arguments: {args!r}')

    def run_installer(self, *args, status=0):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = installer.main(args)
        self.output = stdout.getvalue() + stderr.getvalue()
        self.assertNotIn(SECRET, self.output)
        self.assertEqual(result, status, self.output)
        self.assertEqual(self.unrelated.read_bytes(), b'model: exact-trial-tag\n')
        self.assertEqual(self.config.read_bytes(), SECRET.encode())

    def assert_clean(self):
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertNotIn(self.dest.name, self.state['plugins.enabled'])
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.receipt.exists())
        self.assertFalse((self.home / '.local-worker-liveness.lock').exists())
        self.assertEqual(self.soul.read_bytes(), self.before)

    def tree(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob('*')}

    def assert_owned_sources(self):
        self.assertEqual({p.name: p.read_bytes() for p in self.dest.iterdir()
                          if p.name != '__pycache__'}, self.files)

    def use_real_sources(self):
        for name in REQUIRED:
            self.files[name] = (SETUP / 'plugins' / self.dest.name / name).read_bytes()
            (self.package / name).write_bytes(self.files[name])

    def write_runtime_cache(self):
        # Use the normal non-B loader's cache writer on the synthetic paths.
        # get_code compiles or reads cache but does not execute plugin code.
        with patch.object(sys, 'dont_write_bytecode', False), patch.object(sys, 'pycache_prefix', None):
            for name in REQUIRED - {'plugin.yaml'}:
                importlib.machinery.SourceFileLoader(name, str(self.dest / name)).get_code(name)
        cache = self.dest / '__pycache__'
        self.assertTrue(cache.is_dir(), 'synthetic non-B load did not write bytecode')
        return cache

    def seed_staging(self, *, cache=True):
        shutil.copytree(self.package, self.dest)
        self.receipt.write_bytes(installer.encode_receipt({
            'version': 1, 'owned': True, 'prior_enabled': False, 'prior_selector': 'profile_routes',
            'phase': 'staging', 'files': {name: installer.digest(data) for name, data in self.files.items()},
            'persona': {'prior': LEGACY, 'eol': '\r\n'},
        }))
        if cache:
            return self.write_runtime_cache()

    def assert_verified_activation(self):
        enable = self.calls.index(('plugins', 'enable', self.dest.name))
        switch = self.calls.index(('config', 'set', 'delegation.backend', 'local_worker_liveness'))
        doctor = ('plugins', 'doctor', str(self.dest), '--ci')
        self.assertEqual(self.calls.count(doctor), 1)
        self.assertIn(doctor, self.calls[enable+1:switch])
        self.assertIn(('plugins', 'show', self.dest.name), self.calls[enable+1:switch])
        self.assertIn(('plugins', 'show', self.dest.name), self.calls[switch+1:])
        self.assertIn(('delegation', 'config', '--show'), self.calls[switch+1:])
        self.assertEqual([c for c in self.calls if c[:2] == ('config', 'set')], [self.calls[switch]])
        self.assertEqual(self.state['plugins.enabled'], ['advanced-delegation', 'unrelated', self.dest.name])
        self.assertEqual(self.state['plugins.disabled'], ['user-disabled'])
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        self.assertIn(b'Custom \xcf\x80 policy.', self.soul.read_bytes())
        self.assertIn(installer.BEGIN.encode(), self.soul.read_bytes())
        receipt = json.loads(self.receipt.read_bytes())
        self.assertEqual(receipt['phase'], 'active')
        self.assertEqual(receipt['files'], {name: installer.digest(data) for name, data in self.files.items()})
        self.assertIs(receipt['owned'], True)
        self.assertIs(receipt['prior_enabled'], False)
        self.assertEqual(receipt['prior_selector'], 'profile_routes')
        self.assert_owned_sources()

    def test_apply_accepts_cache_created_by_runtime_on_enable(self):
        self.use_real_sources()
        self.runtime_writes_cache = True
        self.state['plugins.disabled'] = ['user-disabled']
        self.run_installer('--apply')
        self.assert_verified_activation()
        cache = self.dest / '__pycache__'
        self.assertEqual({p.name for p in cache.iterdir()},
                         {f'{Path(name).stem}.{sys.implementation.cache_tag}.pyc'
                          for name in REQUIRED - {'plugin.yaml'}})
        self.assertTrue(all(path.read_bytes().startswith(importlib.util.MAGIC_NUMBER)
                            for path in cache.iterdir()))
        before = self.tree()
        self.calls.clear()
        self.run_installer('--apply')
        self.assertEqual(self.tree(), before)
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))

    def test_apply_resumes_exact_legacy_staging_receipt_with_runtime_cache(self):
        self.use_real_sources()
        cache = self.seed_staging()
        before = {p.name: p.read_bytes() for p in cache.iterdir()}
        self.state['plugins.disabled'] = ['user-disabled']
        self.run_installer('--apply')
        self.assert_verified_activation()
        self.assertEqual({p.name: p.read_bytes() for p in cache.iterdir()}, before)

    def test_resume_refuses_package_persona_and_receipt_drift(self):
        self.use_real_sources()
        self.seed_staging()
        recorded = self.receipt.read_bytes()
        cases = (
            (self.dest / 'unrelated.data', b'unowned', 'managed file list'),
            (self.dest / 'probe_http.py', b'operator edit', 'installed plugin file has drifted'),
            (self.package / 'probe_http.py', b'changed checkout', 'does not match the source hashes'),
            (self.soul, self.before.replace(b'Qwen is slow', b'the GPU is slow'), 'Unrecognized supervisor persona'),
            (self.soul, self.before.replace(b'\r\n', b'\n'), 'differs from the staging receipt'),
            (self.soul, self.before + b'\n' + installer.BEGIN.encode(), 'persona markers'),
            (self.receipt, recorded.replace(b'"phase": "staging"', b'"phase": "prepared"'), 'incomplete transaction'),
            (self.receipt, recorded.replace(b'"owned": true', b'"owned": 1'), 'Unrecognized installer receipt'),
            (self.receipt, recorded.replace(b'"owned": true', b'"owned": false, "owned": true'),
             'Unrecognized installer receipt'),
        )
        for path, replacement, diagnostic in cases:
            with self.subTest(path=path.name, diagnostic=diagnostic):
                old = path.read_bytes() if path.exists() else None
                path.write_bytes(replacement)
                self.assert_refused_resume(diagnostic)
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
        missing = self.dest / 'probe_http.py'
        missing.unlink()
        self.assert_refused_resume('managed file list')

    def test_resume_refuses_symlink_like_runtime_cache(self):
        self.use_real_sources()
        cache = self.seed_staging()
        original_lstat = Path.lstat
        for metadata in (SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0),
                         SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            with self.subTest(metadata=metadata), patch.object(
                    Path, 'lstat', lambda path: metadata if path == cache else original_lstat(path)):
                self.assert_refused_resume('linked or has an unexpected type')

    def test_resume_refuses_unknown_selector_and_nonpristine_selection(self):
        self.seed_staging(cache=False)
        for key, value, diagnostic in (
            ('delegation.backend', 'local_worker_liveness', 'must be exactly profile_routes'),
            ('delegation.backend', 'third_party', 'must be exactly profile_routes'),
            ('delegation.backend', None, 'must be exactly profile_routes'),
            ('plugins.enabled', ['advanced-delegation', self.dest.name], 'plugin status did not verify'),
            ('plugins.disabled', [self.dest.name], 'plugin selection differs'),
            ('plugins.disabled', None, 'Unexpected Hermes plugin-selection list'),
            (f'plugins.disabled_by_update.{self.dest.name}', {}, 'pre-existing update record'),
            (f'plugins.disabled_by_update.{self.dest.name}', None, 'pre-existing update record'),
        ):
            with self.subTest(key=key, value=value), patch.dict(self.state, {key: value}):
                self.assert_refused_resume(diagnostic)
        self.plugin_status = 'unknown'
        self.assert_refused_resume('plugin status did not verify')

    def assert_refused_resume(self, diagnostic):
        before, state = self.tree(), deepcopy(self.state)
        self.calls.clear()
        self.run_installer('--apply', status=1)
        self.assertIn(diagnostic, self.output)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.state, state)
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('plugins', 'doctor'), ('config', 'set')}
                             for c in self.calls))

    def test_resume_refuses_receipt_changed_during_preflight(self):
        self.seed_staging(cache=False)
        changed = self.receipt.read_bytes() + b'\n'
        self.on_status = lambda: self.receipt.write_bytes(changed)
        expected = self.tree()
        expected[self.receipt.relative_to(self.root)] = changed
        self.run_installer('--apply', status=1)
        self.assertIn('receipt has drifted', self.output)
        self.assertEqual(self.tree(), expected)
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))

    def test_resume_requires_enabled_status_even_after_successful_enable(self):
        self.seed_staging(cache=False)
        before = self.tree()
        self.plugin_status = 'not enabled'  # successful command, but status never advances
        self.run_installer('--apply', status=1)
        self.assertIn('plugin status did not verify', self.output)
        self.assertIn(('plugins', 'enable', self.dest.name), self.calls)
        self.assertNotIn(('plugins', 'doctor', str(self.dest), '--ci'), self.calls)
        self.assertFalse(any(c[:3] == ('config', 'set', 'delegation.backend') for c in self.calls))
        self.assert_staged()
        self.assertEqual(self.tree(), before)

    def test_resume_does_not_overwrite_selector_changed_at_prepared_write(self):
        self.seed_staging(cache=False)
        before = self.tree()
        original = installer.write_atomic

        def concurrent_selector(path, data, expected):
            original(path, data, expected)
            if path == self.receipt and json.loads(data)['phase'] == 'prepared':
                self.state['delegation.backend'] = 'third_party'

        with patch.object(installer, 'write_atomic', side_effect=concurrent_selector):
            self.run_installer('--apply', status=1)
        self.assertIn('Delegation selector changed during setup', self.output)
        self.assertEqual(self.state['delegation.backend'], 'third_party')
        self.assertFalse(any(c[:3] == ('config', 'set', 'delegation.backend') for c in self.calls))
        self.assertNotIn(self.dest.name, self.state['plugins.enabled'])
        self.assertEqual(self.tree(), before)

    def test_interruption_after_publish_keeps_package_and_receipt(self):
        original = installer.publish_package

        def interrupt_after_rename(stage, dest):
            original(stage, dest)
            raise KeyboardInterrupt()

        with patch.object(installer, 'publish_package', side_effect=interrupt_after_rename):
            self.run_installer('--apply', status=1)
        self.assertIn('staging receipt retained', self.output)
        self.assert_staged()
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))
        self.run_installer('--apply')

    def test_runtime_cache_retained_across_two_failures_and_resume(self):
        self.use_real_sources()
        self.runtime_writes_cache = True
        self.state['plugins.disabled'] = ['user-disabled']
        # A zero exit without the required Doctor marker is not a pass.
        self.doctor_output = 'not a successful isolated load'
        self.run_installer('--apply', status=1)
        self.assertIn('doctor did not confirm an isolated runtime load', self.output)
        self.assertNotIn('Cleanup could not safely finish', self.output)
        self.assert_staged()
        expected = self.tree()
        self.doctor_output = DOCTOR_OK
        self.fail_post_switch_read = True
        self.run_installer('--apply', status=1)
        self.assertIn('Hermes config get failed', self.output)
        self.assert_staged()
        self.assertEqual(self.tree(), expected)
        self.calls.clear()
        self.run_installer('--apply')
        self.assert_verified_activation()

    def test_first_error_is_not_masked_by_cleanup_refusal(self):
        self.use_real_sources()
        self.runtime_writes_cache = True
        self.fail_command = ('plugins', 'doctor', str(self.dest), '--ci')
        self.fail_after = True
        self.during_failure = lambda: self.state.update({'plugins.disabled': [self.dest.name]})
        self.run_installer('--apply', status=1)
        self.assertIn('Apply failed: Hermes plugins doctor failed', self.output)
        self.assertIn('Cleanup could not safely finish: Plugin enable state has drifted', self.output)
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertEqual(self.state['plugins.disabled'], [self.dest.name])
        self.assertIn(self.dest.name, self.state['plugins.enabled'])
        self.assertEqual(json.loads(self.receipt.read_bytes())['phase'], 'staging')
        self.assertTrue((self.dest / '__pycache__').is_dir())
        self.assert_refused_resume('plugin status did not verify')

    def assert_staged(self):
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertNotIn(self.dest.name, self.state['plugins.enabled'])
        self.assertEqual(self.soul.read_bytes(), self.before)
        self.assertEqual(json.loads(self.receipt.read_bytes())['phase'], 'staging')
        self.assertFalse((self.home / '.local-worker-liveness.lock').exists())
        self.assert_owned_sources()

    def test_preview_makes_no_writes_or_hermes_calls(self):
        before = self.tree()
        self.run_installer()
        self.assertIn('Preview', self.output)
        self.assertEqual(before, self.tree())
        self.assertEqual(self.calls, [])

    def test_source_bytecode_directory_is_ignored_in_preview_and_apply(self):
        cache = self.package / '__pycache__'
        cache.mkdir()
        bytecode = cache / 'unmanaged.pyc'
        bytecode.write_bytes(b'synthetic bytecode')
        before = self.tree()
        self.run_installer()
        listed = self.output.split(': stage ', 1)[1].split(';', 1)[0].split(', ')
        self.assertEqual(listed, sorted(REQUIRED))
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.calls, [])

        extra = self.package / 'requirements.txt'
        extra.write_bytes(b'unexpected')
        with_extra = self.tree()
        self.run_installer(status=1)
        self.run_installer('--apply', status=1)
        self.assertIn('explicit installer allowlist', self.output)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.tree(), with_extra)
        extra.unlink()

        self.run_installer('--apply')
        self.assertEqual({p.name: p.read_bytes() for p in self.dest.iterdir()}, self.files)
        self.assertEqual(list(cache.iterdir()), [bytecode])
        self.assertEqual(bytecode.read_bytes(), b'synthetic bytecode')

    def test_source_bytecode_path_must_be_an_unlinked_directory(self):
        cache = self.package / '__pycache__'
        cache.write_bytes(b'not a directory')
        self.run_installer(status=1)
        self.assertIn('linked or has an unexpected type', self.output)
        cache.unlink()
        cache.mkdir()
        original_lstat = Path.lstat

        def lstat(path, *args, **kwargs):
            info = original_lstat(path, *args, **kwargs)
            if path == cache:
                # Exercise link refusal even on Windows hosts without symlink privileges.
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return info

        with patch.object(Path, 'lstat', lstat):
            self.run_installer('--apply', status=1)
        self.assertIn('linked or has an unexpected type', self.output)
        self.assertEqual(self.calls, [])
        self.assert_clean()

    def test_apply_stages_exact_package_and_reads_back(self):
        routes = self.state['delegation.backends.profile_routes'].copy()
        self.run_installer('--apply')
        enable = self.calls.index(('plugins', 'enable', self.dest.name))
        switch = self.calls.index(('config', 'set', 'delegation.backend', 'local_worker_liveness'))
        self.assertIn(('config', 'check'), self.calls[:enable])
        self.assertIn(('delegation', 'config', '--show'), self.calls[:enable])
        self.assertIn(('plugins', 'show', self.dest.name), self.calls[enable+1:switch])
        doctor = ('plugins', 'doctor', str(self.dest), '--ci')
        self.assertIn(doctor, self.calls[enable+1:switch])
        self.assertEqual(self.calls.count(doctor), 1)
        self.assertIn(('config', 'get', 'delegation.backend', '--json'), self.calls[switch+1:])
        self.assertIn(('plugins', 'show', self.dest.name), self.calls[switch+1:])
        self.assertIn(('delegation', 'config', '--show'), self.calls[switch+1:])
        self.assertIn('Release gate', self.output)
        self.assertEqual({p.name for p in self.dest.parent.iterdir()}, {self.dest.name})
        self.assertEqual({p.name for p in self.dest.iterdir()}, REQUIRED)
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        self.assertEqual(self.state['delegation.backends.profile_routes'], routes)
        self.assertIn('unrelated', self.state['plugins.enabled'])
        self.assertNotIn(SECRET, self.receipt.read_text(encoding='utf-8'))

    def test_reapply_is_idempotent_and_drift_stops(self):
        self.run_installer('--apply')
        before = self.tree()
        self.calls.clear()
        self.run_installer('--apply')
        self.assertEqual(before, self.tree())
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))
        (self.dest / 'probe_http.py').write_bytes(b'changed by user')
        self.run_installer('--apply', status=1)
        self.run_installer('--rollback', status=1)
        self.assertEqual((self.dest / 'probe_http.py').read_bytes(), b'changed by user')

    def test_identical_unmanaged_collision_is_not_adopted(self):
        shutil.copytree(self.package, self.dest)
        before = self.tree()
        self.run_installer('--apply', status=1)
        self.assertEqual(before, self.tree())

    def test_preflight_refuses_isolation_route_backend_and_existing_enable(self):
        for key, value in [('plugins.isolation', 'host'), ('delegation.backend', 'model_map'),
                           ('delegation.backend', 'local_worker_liveness'),
                           ('delegation.backends.profile_routes', {}),
                           ('plugins.enabled', ['advanced-delegation', self.dest.name]),
                           ('plugins.disabled', [self.dest.name]),
                           ('plugins.disabled_by_update.local-worker-liveness', {'enabled': True})]:
            with self.subTest(key=key, value=value), patch.dict(self.state, {key: value}):
                before = self.tree()
                self.run_installer('--apply', status=1)
                self.assertEqual(before, self.tree())
        self.base_available = False
        self.run_installer('--apply', status=1)
        self.assert_clean()

    def test_stage_failure_recovers_after_first_file(self):
        original = installer.write_atomic
        staged = []
        def fail_second_plugin(path, data, expected):
            if path.name in REQUIRED:
                self.assertFalse(self.dest.exists(), 'public path exposed during staging')
                staged.append(path)
                if len(staged) == 2:
                    raise OSError(SECRET)
            return original(path, data, expected)
        before = self.tree()
        with patch.object(installer, 'write_atomic', side_effect=fail_second_plugin):
            self.run_installer('--apply', status=1)
        self.assertEqual(len(staged), 2)
        self.assertEqual(self.tree(), before)
        self.assert_clean()

    def test_publication_refuses_late_unmanaged_directory_even_if_empty(self):
        original = installer.write_atomic
        def create_collision(path, data, expected):
            if path.name == 'route_snapshot.py':
                self.dest.mkdir()
            return original(path, data, expected)
        with patch.object(installer, 'write_atomic', side_effect=create_collision):
            self.run_installer('--apply', status=1)
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.soul.read_bytes(), self.before)
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))

    def test_doctor_import_failure_never_switches_and_undoes_only_owned_changes(self):
        self.dest.parent.mkdir()
        sibling = self.dest.parent / 'unrelated.data'
        sibling.write_bytes(b'foreign')
        before = self.tree()
        self.fail_command = ('plugins', 'doctor', str(self.dest), '--ci')
        self.fail_after = True
        def concurrent_edit():
            self.state['plugins.enabled'].append('user-added')
            self.soul.write_bytes(self.before + b'\r\nLater unrelated policy.')
        self.during_failure = concurrent_edit
        self.run_installer('--apply', status=1)
        self.assertIn('plugins doctor failed', self.output)
        self.assertEqual(self.calls.count(('plugins', 'doctor', str(self.dest), '--ci')), 1)
        self.assertFalse(any(c[:3] == ('config', 'set', 'delegation.backend') for c in self.calls))
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertEqual(self.state['plugins.enabled'], ['advanced-delegation', 'unrelated', 'user-added'])
        before[self.soul.relative_to(self.root)] += b'\r\nLater unrelated policy.'
        after = self.tree()
        added = set(after) - set(before)
        self.assertEqual(added, {self.receipt.relative_to(self.root), self.dest.relative_to(self.root)}
                         | {(self.dest / name).relative_to(self.root) for name in REQUIRED})
        self.assertEqual({key: value for key, value in after.items() if key not in added}, before)
        self.assertEqual(json.loads(self.receipt.read_bytes())['phase'], 'staging')
        self.assert_owned_sources()

    def test_enable_or_selector_failure_before_or_after_cli_commit(self):
        for cmd in [('plugins', 'enable', self.dest.name),
                    ('config', 'set', 'delegation.backend', 'local_worker_liveness')]:
            for after in (False, True):
                with self.subTest(cmd=cmd, after=after):
                    self.fail_command, self.fail_after = cmd, after
                    self.run_installer('--apply', status=1)
                    self.assert_staged()

    def test_readback_failure_restores_state(self):
        self.fail_post_switch_read = True
        self.run_installer('--apply', status=1)
        self.assert_staged()

    def test_final_receipt_write_failure_restores_selector_and_owned_changes(self):
        original = installer.write_atomic
        def fail_final(path, data, expected):
            if path == self.receipt and self.state['delegation.backend'] == 'local_worker_liveness':
                raise OSError(SECRET)
            return original(path, data, expected)
        with patch.object(installer, 'write_atomic', side_effect=fail_final):
            self.run_installer('--apply', status=1)
        self.assert_staged()

    def test_failure_does_not_remove_other_new_plugin_enable(self):
        self.fail_command = ('plugins', 'enable', self.dest.name)
        self.fail_after = True
        self.during_failure = lambda: self.state['plugins.enabled'].append('user-added')
        self.run_installer('--apply', status=1)
        self.assert_staged()
        self.assertIn('user-added', self.state['plugins.enabled'])

    def test_rollback_restores_selector_first_and_keeps_plugin_until_drain(self):
        self.run_installer('--apply')
        self.run_installer('--rollback', '--finalize-after-drain', status=1)
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        self.run_installer('--rollback')
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertIn(self.dest.name, self.state['plugins.enabled'])
        self.assertTrue(self.dest.is_dir())
        self.assertTrue(self.receipt.is_file())
        self.state['plugins.enabled'].append('user-added')
        # The rollback must not depend on retaining a checkout of the original package.
        shutil.rmtree(self.package)
        self.run_installer('--rollback', '--finalize-after-drain')
        self.assert_clean()
        self.assertIn('user-added', self.state['plugins.enabled'])

    def test_phase_one_restores_selector_despite_package_or_managed_persona_drift(self):
        for kind in ('package', 'persona'):
            with self.subTest(kind=kind):
                self.run_installer('--apply')
                path = self.dest / 'probe_http.py' if kind == 'package' else self.soul
                original = path.read_bytes()
                path.write_bytes(b'operator made changes')
                before = self.tree()
                self.calls.clear()
                self.run_installer('--rollback', status=1)
                self.assertEqual(self.state['delegation.backend'], 'profile_routes')
                self.assertEqual(self.calls.count(('config', 'set', 'delegation.backend', 'profile_routes')), 1)
                self.assertEqual(self.tree(), before)
                self.assertIn(self.dest.name, self.state['plugins.enabled'])
                self.run_installer('--rollback', '--finalize-after-drain', status=1)
                self.assertEqual(self.tree(), before)
                path.write_bytes(original)
                self.run_installer('--rollback')
                self.run_installer('--rollback', '--finalize-after-drain')
                self.assert_clean()

    def test_prepared_crash_recovery_is_selector_only_and_idempotent(self):
        original = installer.write_atomic
        def lose_process(path, data, expected):
            if path == self.receipt and json.loads(data)['phase'] == 'active':
                raise SimulatedProcessLoss()
            return original(path, data, expected)
        with patch.object(installer, 'write_atomic', side_effect=lose_process):
            with self.assertRaises(SimulatedProcessLoss):
                self.run_installer('--apply')
        self.assertEqual(json.loads(self.receipt.read_bytes())['phase'], 'prepared')
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        (self.dest / 'unowned').write_bytes(b'do not remove')
        (self.dest / 'probe_http.py').write_bytes(b'drifted')
        self.soul.write_bytes(b'drifted managed persona')
        self.state['plugins.enabled'].append('user-added')
        # A hard kill would bypass exclusive()'s finally. Never reclaim its lock
        # automatically; simulate an operator confirming the process is gone.
        lock = self.home / '.local-worker-liveness.lock'
        lock.mkdir()
        self.run_installer('--rollback', status=1)
        self.assertIn('lock exists', self.output)
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        lock.rename(self.root / 'saved-stale-lock')
        before = self.tree()
        self.calls.clear()
        with patch.dict(self.state, {'delegation.backend': 'third_party'}):
            self.run_installer('--rollback', status=1)
            self.assertIn('selector has drifted', self.output)
            self.assertEqual(self.state['delegation.backend'], 'third_party')
            self.assertEqual(self.tree(), before)
            self.assertFalse(any(c[:2] == ('config', 'set') for c in self.calls))
        self.run_installer('--rollback', status=1)
        self.assertIn('Selector verified as profile_routes', self.output)
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        recovered = dict(json.loads(before[self.receipt.relative_to(self.root)]), phase='review')
        before[self.receipt.relative_to(self.root)] = installer.encode_receipt(recovered)
        self.assertEqual(self.tree(), before)
        self.run_installer('--rollback', status=1)
        self.assertIn('Selector verified as profile_routes', self.output)
        self.assertIn('review', self.output)
        self.assertEqual(self.tree(), before)
        # A later externally selected wrapper is not ours to restore once recovered.
        with patch.dict(self.state, {'delegation.backend': 'local_worker_liveness'}):
            self.run_installer('--rollback', status=1)
            self.assertIn('selector has drifted', self.output)
            self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        self.assertEqual([c for c in self.calls if c[:2] == ('config', 'set')],
                         [('config', 'set', 'delegation.backend', 'profile_routes')])
        self.assertEqual(self.state['plugins.enabled'], ['advanced-delegation', 'unrelated', self.dest.name,
                                                         'user-added'])
        self.run_installer('--rollback', '--finalize-after-drain', status=1)
        self.assertEqual(self.tree(), before)

    def test_staging_crash_does_not_claim_a_selector_it_never_attempted(self):
        original = installer.write_atomic
        def lose_process(path, data, expected):
            if path == self.receipt and json.loads(data)['phase'] == 'prepared':
                raise SimulatedProcessLoss()
            return original(path, data, expected)
        with patch.object(installer, 'write_atomic', side_effect=lose_process):
            with self.assertRaises(SimulatedProcessLoss):
                self.run_installer('--apply')
        self.assertEqual(json.loads(self.receipt.read_bytes())['phase'], 'staging')
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.state['delegation.backend'] = 'local_worker_liveness'
        before = self.tree()
        self.calls.clear()
        self.run_installer('--rollback', status=1)
        self.assertEqual(self.state['delegation.backend'], 'local_worker_liveness')
        self.assertEqual(self.tree(), before)
        self.assertFalse(any(c[:2] == ('config', 'set') for c in self.calls))

    def test_persona_merge_round_trips_preserving_later_custom_edits(self):
        self.run_installer('--apply')
        after = self.soul.read_bytes()
        self.assertIn(b'Custom \xcf\x80 policy.', after)
        self.assertNotIn(b'not because Qwen is slow', after)
        self.assertEqual(after.count(b'<!-- BEGIN local-llm-setup:local-worker-liveness -->'), 1)
        self.soul.write_bytes(after.replace(b'Custom', b'Edited custom') + b'\r\nMore policy.')
        self.run_installer('--rollback')
        self.run_installer('--rollback', '--finalize-after-drain')
        self.assertEqual(self.soul.read_bytes(), self.before.replace(b'Custom', b'Edited custom') + b'\r\nMore policy.')

    def test_seed_persona_marked_without_appending_duplicate(self):
        seed = json.loads((SETUP / 'roles.json').read_text(encoding='utf-8'))['code-supervisor']['soul']
        self.before = (seed + '\nExtra supervisor policy.\n').encode()
        self.soul.write_bytes(self.before)
        self.run_installer('--apply')
        self.assertEqual(self.soul.read_bytes().count(installer.GUIDANCE.encode()), 1)
        self.run_installer('--rollback')
        self.run_installer('--rollback', '--finalize-after-drain')
        self.assert_clean()

    def test_rollback_retains_runtime_cache_until_operator_moves_it(self):
        self.run_installer('--apply')
        cache = self.dest / '__pycache__'
        cache.mkdir()
        (cache / 'not-owned.pyc').write_bytes(b'not owned by the installer')
        self.run_installer('--rollback')
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')
        self.assertIn(self.dest.name, self.state['plugins.enabled'])
        before = self.tree()
        self.run_installer('--rollback', '--finalize-after-drain', status=1)
        self.assertEqual(before, self.tree())
        cache.rename(self.root / 'saved-cache')
        self.run_installer('--rollback', '--finalize-after-drain')
        self.assert_clean()

    def test_unrecognized_or_changed_persona_refuses(self):
        self.soul.write_bytes(self.before.replace(b'Qwen is slow', b'the GPU is slow'))
        before = self.tree()
        self.run_installer('--apply', status=1)
        self.assertEqual(self.tree(), before)
        self.soul.write_bytes(self.before)
        self.run_installer('--apply')
        self.soul.write_bytes(self.soul.read_bytes().replace(b'child_started=false', b'child_started=unknown'))
        self.run_installer('--rollback', status=1)
        self.assertEqual(self.state['delegation.backend'], 'profile_routes')

    def test_moved_checkout_missing_required_helper_refuses_before_writes(self):
        (self.package / 'route_snapshot.py').unlink()
        before = self.tree()
        old = Path.cwd()
        try:
            os.chdir(self.root)
            with self.assertRaises(installer.Refusal):
                installer.source_files()
            self.run_installer('--apply', status=1)
        finally:
            os.chdir(old)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.tree(), before)

    def test_foreign_config_paths_rejected(self):
        for invalid in ('profiles/code-supervisor/config.yaml', self.root / 'config.yaml'):
            with self.subTest(invalid=invalid), patch.object(self, 'config', Path(invalid)):
                with self.assertRaises(installer.Refusal):
                    installer.profile_home(installer.Hermes())

    def test_extra_package_file_rejected(self):
        (self.package / 'requirements.txt').write_text('unexpected', encoding='utf-8')
        self.run_installer(status=1)
        self.assertEqual(self.calls, [])

    def test_absolute_native_path_grammar_for_both_platforms(self):
        for path_type, base in [(PureWindowsPath, 'E:/Arbitrary User/profiles'),
                                (PurePosixPath, '/opt/app-data/Arbitrary User/profiles')]:
            with self.subTest(path_type=path_type):
                path = path_type(base) / 'code-supervisor' / 'config.yaml'
                self.assertEqual(installer.config_path(str(path), path_type), path)
                for bad in (path_type(base) / 'default' / 'config.yaml',
                            path_type(base) / '..' / 'code-supervisor' / 'config.yaml',
                            path_type('code-supervisor') / 'config.yaml',
                            path_type('//server/share/code-supervisor/config.yaml')):
                    with self.assertRaises(installer.Refusal):
                        installer.config_path(str(bad), path_type)

    def test_hardlinked_plugin_file_is_not_copied(self):
        path = self.package / 'probe_http.py'
        os.link(path, self.root / 'foreign-probe.py')
        self.run_installer('--apply', status=1)
        self.assertEqual(self.calls, [])
        self.assert_clean()

    def test_first_receipt_write_failure_leaves_no_managed_changes(self):
        with patch.object(installer, 'write_atomic', side_effect=OSError(SECRET)):
            self.run_installer('--apply', status=1)
        self.assert_clean()
        self.assertFalse(any(c[:2] in {('plugins', 'enable'), ('config', 'set')} for c in self.calls))

    def test_seed_and_operator_guide_explain_the_same_gate(self):
        seed = json.loads((SETUP / 'roles.json').read_text(encoding='utf-8'))['code-supervisor']['soul']
        guide = (SETUP / 'developer-setup.md').read_text(encoding='utf-8')
        for term in ('LOCAL_WORKER_LIVENESS decision=TIMEOUT', 'UNAVAILABLE', 'child_started=false'):
            self.assertIn(term, seed)
            self.assertIn(term, guide)
        for term in ('--finalize-after-drain', 'Tailscale', 'qwen3.5:latest'):
            self.assertIn(term, guide)
