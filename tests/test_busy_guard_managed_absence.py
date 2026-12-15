import ctypes as C
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from ctypes import wintypes as W
from importlib import import_module
from pathlib import Path, PureWindowsPath, WindowsPath
from types import ModuleType
from unittest.mock import Mock, call, patch

PLUGIN_PARENT = str(Path(__file__).absolute().parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PLUGIN_PARENT, *sys.path]):
    snapshot = import_module('busy_guard.file_snapshot')
    absence = import_module('busy_guard.managed_absence')

NAME = 'hermes_cli.managed_scope'
DEFAULT = r'\etc\hermes'
CWD = r'Q:\synthetic-cwd'
DRIVE = 'Q:\\'
ETC = DRIVE + 'etc'
TARGET = ETC + '\\hermes'
MISSING = ('0xc0000034', '0xc000000f')
CANARY = 'synthetic-private-exception-canary'


class IsolatedTestCase(unittest.TestCase):
    def setUp(self):
        for owner, name in ((socket, 'socket'), (subprocess, 'Popen'), (os, 'system'),
                            (os, 'startfile'), (os, 'chdir')):
            if hasattr(owner, name):
                forbidden = self.enterContext(patch.object(owner, name, side_effect=AssertionError))
                self.addCleanup(forbidden.assert_not_called)


class ManagedAbsenceTests(IsolatedTestCase):
    def setUp(self):
        super().setUp()
        self.module = ModuleType(NAME)
        self.module_attrs = vars(self.module)
        self.modules: dict[str, object] = {NAME: self.module}
        self.cwd = Mock(return_value=CWD)
        self.abspath = Mock(return_value=TARGET)
        self.ops = Mock(spec=['drive', 'open', 'stamp'])
        self.ops.drive.side_effect = lambda drive, budget, lifetime: self.retain(drive, lifetime)
        self.ops.open.side_effect = self.open_directory
        self.ops.stamp.side_effect = self.stamp
        self.backend = Mock(return_value=self.ops)
        self.cancelled = threading.Event()
        self.live = []
        self.closed = []
        self.opens = []
        self.stamps = []
        self.errors = {}
        self.attributes = {}
        if os.name != 'nt':
            # Keep the seam tests portable without accepting PureWindowsPath in production.
            self.enterContext(patch.object(absence, 'WindowsPath', PureWindowsPath))
        self.module_attrs['_DEFAULT_MANAGED_DIR'] = absence.WindowsPath(DEFAULT)
        self.enterContext(patch.object(sys, 'platform', 'win32'))

    def retain(self, path, lifetime):
        self.live.append(path)
        lifetime.callback(self.release, path)
        return path

    def release(self, path):
        self.assertEqual(self.live.pop(), path)
        self.closed.append(path)

    def open_directory(self, parent, component, directory, budget, lifetime):
        self.assertIs(directory, True)
        self.assertEqual(self.live[-1], parent)
        self.assertEqual(self.stamps[-1], parent)
        self.opens.append((parent, component))
        child = parent.rstrip('\\') + '\\' + component
        if child in self.errors:
            raise self.errors[child]
        return self.retain(child, lifetime)

    def stamp(self, path, budget):
        self.stamps.append(path)
        return snapshot._Stamp(path, self.attributes.get(path, 0x10), (1, 2), 1, 0, (0, 0, 0))

    def check(self, selector=True, deadline=None):
        with patch.multiple(absence, _loaded_modules=lambda: self.modules, _getcwd=self.cwd,
                            _abspath=self.abspath, _native=self.backend):
            result = absence.managed_absent(selector_absent=selector,
                                           deadline=time.monotonic() + 10 if deadline is None else deadline,
                                           cancelled=self.cancelled)
        self.assertEqual(self.live, [])
        return result

    def test_exact_name_missing_at_etc(self):
        self.errors[ETC] = snapshot._Unavailable(MISSING[0])
        self.assertIs(self.check(), True)
        self.assertEqual(self.opens, [(DRIVE, 'etc')])
        self.assertEqual(self.stamps, [DRIVE])
        self.assertEqual(self.closed, [DRIVE])
        self.assertEqual(self.cwd.call_args_list, [call(), call()])
        self.assertEqual(self.abspath.call_args_list, [call(DEFAULT), call(DEFAULT)])

    def test_exact_no_such_file_at_hermes(self):
        self.errors[TARGET] = snapshot._Unavailable(MISSING[1])
        self.assertIs(self.check(), True)
        self.assertEqual(self.opens, [(DRIVE, 'etc'), (ETC, 'hermes')])
        self.assertEqual(self.stamps, [DRIVE, ETC])
        self.assertEqual(self.closed, [ETC, DRIVE])

    def test_existing_directory_is_not_absent(self):
        self.assertIs(self.check(), False)
        self.assertEqual(self.stamps, [DRIVE, ETC, TARGET])
        self.assertEqual(self.closed, [TARGET, ETC, DRIVE])

    def test_unexpected_error_is_redacted_and_stops_before_more_io(self):
        for error in (snapshot._Unavailable('0xc0000022'),  # access denied
                      snapshot._Unavailable('0xc0000043'),  # sharing violation
                      snapshot._Unavailable('0xc000003a'),  # path not found
                      snapshot._Unavailable('0xc0000103'),  # not a directory
                      snapshot._Unavailable('0xc000050b'),  # reparse point encountered
                      snapshot._Unavailable('0xc000ffff'),
                      snapshot._Unavailable(MISSING[0], CANARY),
                      snapshot._Unavailable(MISSING[0].upper()),
                      FileNotFoundError(MISSING[0]), RuntimeError(CANARY)):
            with self.subTest(error_type=type(error)):
                self.errors[ETC] = error
                self.opens.clear()
                self.stamps.clear()
                self.assertIs(self.check(), False)
                self.assertEqual(self.opens, [(DRIVE, 'etc')])
                self.assertEqual(self.stamps, [DRIVE])
                self.ops.open.reset_mock()

    def test_no_missing_proof_from_volume_or_metadata(self):
        self.ops.drive.side_effect = snapshot._Unavailable(MISSING[0])
        self.assertIs(self.check(), False)
        self.ops.open.assert_not_called()
        self.ops.stamp.assert_not_called()
        self.ops.drive.side_effect = lambda drive, budget, lifetime: self.retain(drive, lifetime)
        self.ops.stamp.side_effect = snapshot._Unavailable(MISSING[1])
        self.assertIs(self.check(), False)
        self.ops.open.assert_not_called()

    def test_nonfixed_volume(self):
        self.ops.drive.side_effect = snapshot._Unavailable
        self.assertIs(self.check(), False)
        self.ops.stamp.assert_not_called()
        self.ops.open.assert_not_called()

    def test_file_junction_and_symlink_are_not_absence(self):
        for attributes in (0x80, 0x410, 0x480):
            with self.subTest(attributes=attributes):
                self.attributes[ETC] = attributes
                self.opens.clear()
                self.stamps.clear()
                self.assertIs(self.check(), False)
                self.assertEqual(self.opens, [(DRIVE, 'etc')])
                self.assertEqual(self.stamps, [DRIVE, ETC])

    def test_rejects_unexpected_parent_handle_path(self):
        self.ops.stamp.side_effect = lambda path, budget: self.stamp(path, budget)._replace(path=CANARY)
        self.assertIs(self.check(), False)
        self.ops.open.assert_not_called()

    def test_selector_must_be_literal_true(self):
        for selector in (False, None, 1, 'True', object()):
            self.assertIs(self.check(selector), False)
        self.cwd.assert_not_called()
        self.backend.assert_not_called()

    def test_unavailable_or_dynamic_core_default_is_not_used(self):
        original = self.module_attrs.pop('_DEFAULT_MANAGED_DIR')
        lazy = Mock(side_effect=AssertionError(CANARY))
        self.module_attrs['__getattr__'] = lazy
        self.assertIs(self.check(), False)
        lazy.assert_not_called()
        for bad in (DEFAULT, PureWindowsPath('C:' + DEFAULT), type(original)(r'\Etc\hermes'),
                    type(original)(r'\etc\..\hermes'), type(original)(r'\\host\share\etc\hermes')):
            self.module_attrs['_DEFAULT_MANAGED_DIR'] = bad
            self.assertIs(self.check(), False)
        for bad in (None, ModuleType('other'), Mock()):
            self.modules[NAME] = bad
            self.assertIs(self.check(), False)
        self.modules.clear()
        self.assertIs(self.check(), False)
        self.cwd.assert_not_called()
        self.backend.assert_not_called()

    def test_replacing_equal_default_or_module_at_end_fails(self):
        self.errors[ETC] = snapshot._Unavailable(MISSING[0])
        for replace_module in (False, True):
            self.modules[NAME] = self.module
            self.abspath.reset_mock()

            def resolve(default):
                if self.abspath.call_count == 2:
                    default = self.module_attrs['_DEFAULT_MANAGED_DIR']
                    if replace_module:
                        other = ModuleType(NAME)
                        vars(other)['_DEFAULT_MANAGED_DIR'] = default
                        self.modules[NAME] = other
                    else:
                        self.module_attrs['_DEFAULT_MANAGED_DIR'] = type(default)(DEFAULT)
                return TARGET

            self.abspath.side_effect = resolve
            self.assertIs(self.check(), False)
            self.assertEqual(self.abspath.call_count, 2)

    def test_rejects_malformed_cwd_and_resolution_before_native_io(self):
        for bad in ('q:\\cwd', r'\\host\share', r'\rooted', r'Q:relative', r'Q:\a\..\b',
                    r'Q:\a\NUL', r'Q:\a\a.', 42):
            self.cwd.return_value = bad
            self.assertIs(self.check(), False)
        self.cwd.return_value = CWD
        for bad in (r'R:\etc\hermes', r'Q:\extra\etc\hermes', r'Q:\etc\..\hermes',
                    r'\\host\share\etc\hermes', r'Q:etc\hermes', r'Q:/etc/hermes',
                    r'Q:\ETC\hermes', CANARY, None):
            self.abspath.return_value = bad
            self.assertIs(self.check(), False)
        self.backend.assert_not_called()

    def test_changed_cwd_or_resolution_is_not_absence(self):
        self.errors[ETC] = snapshot._Unavailable(MISSING[0])
        self.cwd.side_effect = [CWD, r'Q:\different']
        self.assertIs(self.check(), False)
        self.cwd.side_effect = None
        self.abspath.side_effect = [TARGET, r'R:\etc\hermes']
        self.assertIs(self.check(), False)

    def test_preexpired_and_precancelled_do_not_resolve(self):
        self.assertIs(self.check(deadline=time.monotonic() - 1), False)
        self.cancelled.set()
        self.assertIs(self.check(), False)
        self.cwd.assert_not_called()
        self.backend.assert_not_called()

    def test_cancel_after_getcwd_prevents_abspath(self):
        def cwd():
            self.cancelled.set()
            return CWD

        self.cwd.side_effect = cwd
        self.assertIs(self.check(), False)
        self.abspath.assert_not_called()
        self.backend.assert_not_called()

    def test_timeout_after_abspath_prevents_backend_start(self):
        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: 2 if self.abspath.called else 0):
            self.assertIs(self.check(deadline=1), False)
        self.abspath.assert_called_once_with(DEFAULT)
        self.backend.assert_not_called()

    def test_late_missing_native_result_is_not_absence(self):
        def open_late(*args):
            self.cancelled.set()
            raise snapshot._Unavailable(MISSING[0])

        self.ops.open.side_effect = open_late
        self.assertIs(self.check(), False)
        self.ops.open.assert_called_once()
        self.assertEqual(self.stamps, [DRIVE])
        self.cwd.assert_called_once()
        self.assertEqual(self.closed, [DRIVE])

    def test_timeout_after_successful_open_closes_without_stamping_child(self):
        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: 2 if self.opens else 0):
            self.assertIs(self.check(deadline=1), False)
        self.assertEqual(self.opens, [(DRIVE, 'etc')])
        self.assertEqual(self.stamps, [DRIVE])
        self.assertEqual(self.closed, [ETC, DRIVE])
        self.cwd.assert_called_once()

    def test_late_final_resolution_is_not_absence(self):
        self.errors[ETC] = snapshot._Unavailable(MISSING[0])
        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: 2 if self.abspath.call_count == 2 else 0):
            self.assertIs(self.check(deadline=1), False)
        self.assertEqual(self.abspath.call_count, 2)
        self.assertEqual(self.closed, [DRIVE])


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows handle APIs')
class RealWindowsManagedAbsenceTests(IsolatedTestCase):
    def test_native_abspath_uses_current_drive_without_opening_managed_path(self):
        budget = snapshot._Budget(time.monotonic() + 10, threading.Event())
        with patch.object(absence, '_native') as backend:
            cwd, target = absence._resolve(WindowsPath('/etc/hermes'), budget)
        self.assertEqual(cwd, os.getcwd())
        self.assertEqual(target, str(Path(cwd).drive) + DEFAULT)
        backend.assert_not_called()

    def test_non_admin_scratch_directory_absent_then_present(self):
        is_admin = C.WinDLL('shell32.dll', winmode=0x800).IsUserAnAdmin
        is_admin.argtypes, is_admin.restype = (), W.BOOL
        self.assertFalse(is_admin(), 'scratch test must run without enabled administrator membership')
        module = ModuleType(NAME)
        vars(module)['_DEFAULT_MANAGED_DIR'] = WindowsPath(DEFAULT)
        with ExitStack() as stack:
            scratch = stack.enter_context(tempfile.TemporaryDirectory(prefix='busy-guard-managed-',
                                                                      dir=os.environ['TMPDIR']))
            base = Path(scratch)
            etc = base / 'etc'
            etc.mkdir()
            target = etc / 'hermes'
            stack.enter_context(patch.object(absence, '_loaded_modules', lambda: {NAME: module}))
            resolve = stack.enter_context(patch.object(absence, '_resolve', return_value=(str(base), str(target))))

            def check():
                return absence.managed_absent(selector_absent=True, deadline=time.monotonic() + 10,
                                             cancelled=threading.Event())

            self.assertIs(check(), True)
            target.mkdir()
            self.assertIs(check(), False)
            self.assertEqual(resolve.call_count, 3)  # Existing target needs no end sample.
