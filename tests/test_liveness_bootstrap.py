"""Offline child-process tests of the isolated route helper's dependency bootstrap."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import venv
from unittest.mock import patch

PLUGIN = (Path(__file__).resolve().parents[1] / 'coding-env-setup/hermes-setup'
          / 'plugins/local-worker-liveness')
MODEL = 'fixture/model:tag'
ENDPOINT = 'http://127.0.0.1:21434/v1'
PRIVATE = 'synthetic-private-sentinel'
BINDING = dict(model=MODEL, base_url=ENDPOINT, provider='custom',
               api_mode='chat_completions', has_fallbacks=False)


@unittest.skipUnless(sys.platform == 'win32', 'Windows PM interpreter fixture')
class BootstrapTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=os.environ['TMPDIR'])))
        core = root / 'core'
        pm = core / 'pm'
        pm.mkdir(parents=True)
        (core / 'hermes_constants.py').touch()
        (pm / '__init__.py').touch()
        cli = core / 'hermes_cli'
        cli.mkdir()
        (cli / '__init__.py').touch()
        (cli / 'models.py').write_text('def parse_model_input(*args, **kwargs):\n    return (None,)\n',
                                       encoding='ascii')
        (pm / 'environments.py').write_text('''
from pathlib import Path
import os
import sys

def named_install_state_dir():
    return os.environ.get('HERMES_INSTALL_STATE_DIR')

def install_state_dir(core):
    return core.parent / 'state'

def committed_venv(core):
    try:
        value = (install_state_dir(core) / 'committed').read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    return Path(value)

def site_packages(venv):
    return venv / 'Lib/site-packages'

def venv_python_version(venv):
    value = next(line for line in (venv / 'pyvenv.cfg').read_text(encoding='utf-8').splitlines()
                 if line.startswith('version_info = ')).partition('=')[2].strip()
    return tuple(map(int, value.split('.')[:2]))

def activate_dependencies(*args):
    raise SystemExit(94)

selected_venv = activate_dependencies
''', encoding='utf-8')
        self.base = Path(getattr(sys, '_base_executable', sys.executable)).resolve(strict=True)
        self.venv = root / 'state/environments/generation/venv'
        self.selection = root / 'state/committed'
        self.packages = self.venv / 'Lib/site-packages'
        self.packages.mkdir(parents=True)
        self.selection.write_text(str(self.venv), encoding='utf-8')
        (self.venv / 'pyvenv.cfg').write_text(
            f'home = {self.base.parent}\nimplementation = CPython\n'
            f'version_info = {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}\n'
            'relocatable = true\nuv = synthetic\nhermes-pm-built = true\n', encoding='utf-8')
        dependency = self.packages / 'pth-deps'
        dependency.mkdir()
        (self.packages / 'fixture.pth').write_text('pth-deps\n', encoding='ascii')
        (dependency / 'liveness_bootstrap_sdk_fixture.py').write_text(
            f'BINDING = {BINDING!r}\n', encoding='ascii')
        self.core = core
        self.root = root

    @property
    def cfg(self):
        return self.venv / 'pyvenv.cfg'

    def test_isolated_bare_child_resolves_with_only_committed_dependencies(self):
        child = self.run_child()
        self.assertEqual(child.stderr, b'')
        if child.returncode:
            self.assertEqual(child.stdout, b'')  # no route or raw diagnostics on missing import
        self.assertEqual(child.returncode, 0, 'isolated helper did not resolve with the committed SDK')
        self.assertEqual(child.stdout, json.dumps(BINDING).encode('ascii') + b'\n')

    def test_real_pm_source_reads_only_synthetic_committed_facts(self):
        core_source = os.environ.get('LIVENESS_TEST_HERMES_CORE')
        if not core_source or not (Path(core_source) / 'pm/environments.py').is_file():
            self.skipTest('Set LIVENESS_TEST_HERMES_CORE to a Hermes source checkout')
        for name in ('__init__.py', 'environments.py'):
            shutil.copyfile(Path(core_source) / 'pm' / name, self.core / 'pm' / name)
        shutil.copyfile(Path(core_source) / 'hermes_constants.py', self.core / 'hermes_constants.py')
        key = hashlib.sha256(str(self.core.resolve()).encode('utf-8')).hexdigest()[:16]
        state = self.root / 'installs' / key
        state.parent.mkdir()
        self.selection.parent.rename(state)
        facts = state / 'facts.json'
        venv_path = state / self.venv.relative_to(self.selection.parent)
        recorded = json.dumps({'packages': {'venv': {'environment': str(venv_path)}}})
        facts.write_text(recorded, encoding='utf-8')
        child = self.run_child()
        self.assertEqual((child.returncode, child.stdout, child.stderr),
                         (0, json.dumps(BINDING).encode('ascii') + b'\n', b''))
        self.assertEqual(facts.read_text(encoding='utf-8'), recorded)
        facts.write_text('{ malformed synthetic record', encoding='utf-8')
        self.assert_refused(self.run_child('must-not-resolve'))

    def test_generation_disappears_during_resolution(self):
        self.assert_refused(self.run_child('disappear'))
        self.assertFalse(self.selection.exists())

    def test_generation_changes_during_resolution(self):
        next_venv = self.venv.parent.with_name('next') / 'venv'
        shutil.copytree(self.venv, next_venv)
        self.assert_refused(self.run_child('switch'))
        self.assertEqual(Path(self.selection.read_text(encoding='utf-8')), next_venv)

    def test_site_directory_is_replaced_during_resolution(self):
        self.assert_refused(self.run_child('replace-site'))
        self.assertTrue(self.packages.with_name('old-site').is_dir())

    def test_native_venv_does_not_repeat_pth_startup(self):
        config = self.cfg.read_text(encoding='utf-8')
        venv.EnvBuilder(with_pip=False).create(self.venv)
        self.cfg.write_text(config + 'include-system-site-packages = false\n', encoding='utf-8')
        marker = self.root / 'pth-runs'
        (self.packages / 'fixture.pth').write_text(
            f'import pathlib; pathlib.Path({str(marker)!r}).open("ab").write(b"1")\npth-deps\n',
            encoding='ascii')
        python = self.venv / 'Scripts/python.exe'
        baseline = self.run_child('startup-only', executable=python)
        self.assertEqual((baseline.returncode, baseline.stdout, baseline.stderr), (0, b'', b''))
        startup_writes = marker.read_bytes()
        marker.unlink()
        child = self.run_child(executable=python)
        self.assertEqual((child.returncode, child.stdout, child.stderr),
                         (0, json.dumps(BINDING).encode('ascii') + b'\n', b''))
        self.assertEqual(marker.read_bytes(), startup_writes)

    def test_foreign_imported_module_refuses_instead_of_reusing_it(self):
        self.assert_refused(self.run_child('foreign-module'))

    def test_preloaded_legacy_core_venv_module_refuses(self):
        self.assert_refused(self.run_child('legacy-module'))

    def test_competing_site_directory_refuses_instead_of_dropping_it(self):
        self.assert_refused(self.run_child('foreign-site'))

    def test_error_in_pth_refuses_even_if_sdk_is_available(self):
        (self.packages / 'bad.pth').write_text(f'import sys; raise ValueError({PRIVATE!r})\n',
                                              encoding='ascii')
        self.assert_refused(self.run_child('must-not-resolve'))

    def test_pth_system_exit_cannot_report_success(self):
        (self.packages / 'exit.pth').write_text('import sys; sys.exit(0)\n', encoding='ascii')
        self.assert_refused(self.run_child('must-not-resolve'))

    def test_foreign_pm_module_is_not_used_to_select_a_generation(self):
        self.assert_refused(self.run_child('foreign-pm'))

    def test_config_metadata_refusals(self):
        good = self.cfg.read_text(encoding='utf-8')
        lines = good.splitlines(keepends=True)
        for label, bad in (
            ('missing-home', ''.join(lines[1:])),
            ('foreign-home', f'home = {self.root}\n' + ''.join(lines[1:])),
            ('version', good.replace(lines[2], 'version_info = 0.0.0\n')),
            ('implementation', good.replace('CPython', 'PyPy')),
            ('conflicting-version', good + 'version = 0.0.0\n'),
            ('conflicting-base', good + f'base-executable = {self.root / "python.exe"}\n'),
            ('not-pm-built', good.replace('hermes-pm-built = true', 'hermes-pm-built = false')),
            ('duplicate-home', good + lines[0]),
        ):
            with self.subTest(case=label):
                self.cfg.write_text(bad, encoding='utf-8')
                self.assert_refused(self.run_child('must-not-resolve'))

    def test_missing_site_refuses(self):
        self.packages.rename(self.packages.with_name('not-site-packages'))
        self.assert_refused(self.run_child('must-not-resolve'))

    def test_commit_path_refusals(self):
        sealed = self.root / 'payload/venv'
        shutil.copytree(self.venv, sealed)
        for label, path in (('relative', Path('venv')), ('sealed-or-foreign', sealed),
                            ('missing', self.venv.with_name('missing'))):
            with self.subTest(case=label):
                self.selection.write_text(str(path), encoding='utf-8')
                self.assert_refused(self.run_child('must-not-resolve'))

    def test_named_state_refuses_even_with_committed_environment(self):
        self.assert_refused(self.run_child('must-not-resolve', extra_env={
            'HERMES_INSTALL_STATE_DIR': str(self.root / 'named-state'),
        }))

    def test_unsupported_posix_layout_refuses_before_resolution(self):
        self.assert_refused(self.run_child('posix-layout'))

    def test_missing_commit_does_not_use_pythonpath_cwd_or_legacy_environments(self):
        self.selection.unlink()
        sdk = 'liveness_bootstrap_sdk_fixture.py'
        poison = self.root / 'foreign'
        poison.mkdir()
        for where in (poison, self.root):
            (where / sdk).write_text('raise SystemExit(95)\n', encoding='ascii')
        for legacy in (self.core / 'venv', self.core / '.venv', poison / 'env'):
            shutil.copytree(self.venv, legacy)
            (legacy / 'Lib/site-packages' / sdk).write_text('raise SystemExit(95)\n', encoding='ascii')
        env = {'PYTHONPATH': str(poison), 'PATH': str(poison), 'VIRTUAL_ENV': str(poison / 'env')}
        self.assert_refused(self.run_child('must-not-resolve', extra_env=env))
        self.selection.write_text(str(self.venv), encoding='utf-8')
        child = self.run_child(extra_env=env)
        self.assertEqual((child.returncode, child.stdout, child.stderr),
                         (0, json.dumps(BINDING).encode('ascii') + b'\n', b''))

    def assert_refused(self, child):
        self.assertEqual((child.returncode, child.stdout, child.stderr), (1, b'', b''))

    def run_child(self, mode='resolve', *, executable=None, extra_env=None):
        env = {key: os.environ[key] for key in ('SystemRoot',) if key in os.environ}
        env.update({key: str(self.root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                                                   'TMPDIR', 'TMP', 'TEMP', 'HERMES_HOME')})
        env.update(extra_env or {})
        return subprocess.run(
            [str(executable or self.base), '-I', '-B', '-Xutf8', str(Path(__file__).resolve()), '--child',
             str(PLUGIN / 'route_snapshot.py'), str(self.core), mode],
            input=b'{}', capture_output=True, timeout=15, cwd=self.root, env=env, check=False)


def _child(snapshot, core, mode):
    if mode == 'startup-only':
        return

    def resolve(context, http):
        if mode in ('must-not-resolve', 'foreign-module', 'legacy-module', 'foreign-pm',
                    'foreign-site', 'posix-layout'):
            raise SystemExit(93)
        sdk = importlib.import_module('liveness_bootstrap_sdk_fixture')
        print(PRIVATE, flush=True)
        print(PRIVATE, file=sys.stderr, flush=True)
        main.__globals__['binding_target'](sdk.BINDING, http)
        venv = Path(core).parent / 'state/environments/generation/venv'
        selection = venv.parents[2] / 'committed'
        if mode == 'disappear':
            selection.unlink()
        elif mode == 'switch':
            selection.write_text(str(venv.parent.with_name('next') / 'venv'), encoding='utf-8')
        elif mode == 'replace-site':
            packages = venv / 'Lib/site-packages'
            packages.rename(packages.with_name('old-site'))
            packages.mkdir()
        return sdk.BINDING

    assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.utf8_mode
    sys.argv = [snapshot, core]
    main = runpy.run_path(snapshot)['main']
    main.__globals__['_snapshot'] = resolve
    if mode in ('foreign-module', 'foreign-pm', 'legacy-module'):
        from types import ModuleType

        name = 'pm.environments' if mode == 'foreign-pm' else 'liveness_bootstrap_sdk_fixture'
        foreign = ModuleType(name)
        folder = Path(core) / '.venv/Lib/site-packages' if mode == 'legacy-module' else Path(core).parent / 'foreign'
        foreign.__file__ = str(folder / f'{name}.py')
        if mode == 'foreign-pm':
            def unexpected_pm_call(*args):
                raise SystemExit(94)
            vars(foreign)['named_install_state_dir'] = unexpected_pm_call
        sys.modules[foreign.__name__] = foreign
    elif mode == 'foreign-site':
        foreign_site = Path(core).parent / 'foreign/site-packages'
        foreign_site.mkdir(parents=True)
        sys.path.append(str(foreign_site))
    class UnexpectedAction(BaseException):
        pass

    def offline(event, args):
        if event.startswith(('socket.', 'subprocess.', 'os.spawn')) or event == 'os.system':
            raise UnexpectedAction()

    sys.addaudithook(offline)
    with patch.object(sys, 'platform', 'linux' if mode == 'posix-layout' else sys.platform):
        try:
            raise SystemExit(main())
        except UnexpectedAction:
            raise SystemExit(91) from None


if __name__ == '__main__' and sys.argv[1:2] == ['--child']:
    # -I also omits the test directory; the synthetic child needs no test imports.
    _child(*sys.argv[2:])
