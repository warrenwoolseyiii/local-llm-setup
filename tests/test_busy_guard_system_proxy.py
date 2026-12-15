import contextlib
import io
import logging
import sys
import unittest
from importlib import import_module
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Callable
from unittest.mock import Mock, patch


# Audit only the operations under test. Record event names, never arguments.
_forbidden = None


def _audit(event, args):
    if _forbidden is not None and (
            event.startswith(('winreg.', 'socket.', 'subprocess.', 'os.exec', 'os.spawn'))
            or event in {'os.system', 'os.startfile', '_winapi.CreateProcess'}
            or (event == 'import' and args[0] == 'winreg')):
        _forbidden.append(event)
        raise AssertionError('unexpected real registry, network or process operation')


sys.addaudithook(_audit)
PLUGIN_PARENT = str(Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PLUGIN_PARENT, *sys.path]):
    _forbidden = []
    try:
        proxy = import_module('busy_guard.system_proxy')
    finally:
        import_operations, _forbidden = _forbidden, None

snapshot = import_module('busy_guard.file_snapshot')
KEY = r'Software\Microsoft\Windows\CurrentVersion\Internet Settings'
CANARY = 'synthetic-credential-canary'


class FakeRegistry:
    HKEY_CURRENT_USER = 0x80000001
    KEY_QUERY_VALUE = 1
    REG_DWORD = 4

    def __init__(self):
        self.handle = object()
        self.calls = []
        self.OpenKey = Mock(side_effect=self._open)
        self.QueryValueEx = Mock(side_effect=self._query)
        self.CloseKey = Mock(side_effect=self._close)
        self.after: Callable[[str], None] = lambda stage: None
        self.errors = {}
        self.answer: object = (0, self.REG_DWORD)
        self.closed = False

    def _record(self, stage, args):
        self.calls.append((stage, args))
        self.after(stage)
        if stage in self.errors:
            raise self.errors[stage]

    def _open(self, *args):
        self._record('open', args)
        return self.handle

    def _query(self, *args):
        self._record('query', args)
        return self.answer

    def _close(self, *args):
        self.closed = True
        self._record('close', args)


class SystemProxyTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.deadline = 20
        self.cancelled = Event()
        self.registry = FakeRegistry()
        self.importer = Mock()
        self.importer.create_module.return_value = self.registry
        for target, attr, value in (
                (proxy.sys, 'platform', 'win32'),
                (proxy, 'BuiltinImporter', self.importer),
                (snapshot, 'time', SimpleNamespace(monotonic=lambda: self.now))):
            change = patch.object(target, attr, value)
            change.start()
            self.addCleanup(change.stop)

    def check(self, expected, stages, *, args=None):
        global _forbidden
        output = io.StringIO()
        logs = Mock()
        self.registry.calls.clear()
        self.registry.closed = False
        self.importer.reset_mock()
        _forbidden = []
        try:
            with (contextlib.redirect_stdout(output), contextlib.redirect_stderr(output),
                  patch.object(logging.Logger, '_log', logs)):
                actual = proxy.system_proxy_absent(*(args if args is not None else
                                                    (self.deadline, self.cancelled)))
        finally:
            operations, _forbidden = _forbidden, None
        self.assertEqual(import_operations + operations, [])
        self.assertIs(actual, expected)
        self.assertEqual(output.getvalue(), '')
        logs.assert_not_called()
        for forbidden in ('ProxyServer', 'ProxyOverride', 'AutoConfigURL', 'ProxyEnable',
                          KEY, CANARY):
            self.assertNotIn(forbidden, repr(actual))
        calls = {
            'open': ('open', (FakeRegistry.HKEY_CURRENT_USER, KEY, 0, 1)),
            'query': ('query', (self.registry.handle, 'ProxyEnable')),
            'close': ('close', (self.registry.handle,)),
        }
        self.assertEqual(self.registry.calls, [calls[stage] for stage in stages])
        self.assertIs(self.registry.closed, 'close' in stages)

    def test_dword_zero_and_explicit_builtin_source(self):
        self.check(True, ('open', 'query', 'close'))
        self.importer.find_spec.assert_called_once_with('winreg')
        self.importer.create_module.assert_called_once_with(self.importer.find_spec.return_value)
        self.importer.exec_module.assert_called_once_with(self.registry)

    def test_missing_key(self):
        self.registry.errors['open'] = FileNotFoundError(CANARY)
        self.check(True, ('open',))

    def test_missing_value_closes_handle(self):
        self.registry.errors['query'] = FileNotFoundError(CANARY)
        self.check(True, ('open', 'query', 'close'))

    def test_nonzero_dword(self):
        for value in (1, 2, -1, 0xffffffff):
            with self.subTest(value=value):
                self.registry.answer = value, 4
                self.check(False, ('open', 'query', 'close'))

    def test_wrong_value_or_registry_type_and_malformed_results(self):
        for answer in ((False, 4), (True, 4), ('0', 4), (0.0, 4), (0j, 4),
                       (None, 4), (0, 1), (0, '4'), (0, 4.0), (0, True),
                       (0, 11), (0,), (0, 4, CANARY), [0, 4], None, CANARY):
            with self.subTest(answer_type=type(answer).__name__):
                self.registry.answer = answer
                self.check(False, ('open', 'query', 'close'))

    def test_open_and_query_errors_are_redacted_and_fail_closed(self):
        stages = {'open': ('open',), 'query': ('open', 'query', 'close')}
        for stage, calls in stages.items():
            for kind in (PermissionError, OSError, RuntimeError,
                         type('UnconfirmedMissing', (FileNotFoundError,), {})):
                with self.subTest(stage=stage, error_type=kind.__name__):
                    self.registry.errors = {stage: kind(CANARY)}
                    self.check(False, calls)

    def test_close_cannot_supply_absence_and_must_succeed(self):
        for kind in (PermissionError, OSError, FileNotFoundError, RuntimeError):
            with self.subTest(error_type=kind.__name__):
                self.registry.errors['close'] = kind(CANARY)
                self.check(False, ('open', 'query', 'close'))
        self.registry.errors.clear()
        self.registry.CloseKey.side_effect = lambda *args: self.registry._close(*args) or CANARY
        self.check(False, ('open', 'query', 'close'))

    def test_missing_builtin_and_builtin_load_error(self):
        with patch.object(self.importer.find_spec, 'return_value', None):
            self.check(False, ())
            self.importer.create_module.assert_not_called()
        with patch.object(self.importer.create_module, 'return_value', None):
            self.check(False, ())
            self.importer.exec_module.assert_not_called()
        for error in (ImportError(CANARY), FileNotFoundError(CANARY)):
            self.importer.exec_module.side_effect = error
            self.check(False, ())

    def test_missing_or_invalid_api_is_rejected_before_open(self):
        for attr, value in (('OpenKey', None), ('QueryValueEx', 3), ('CloseKey', None),
                            ('KEY_QUERY_VALUE', 0x20019), ('KEY_QUERY_VALUE', True),
                            ('HKEY_CURRENT_USER', None), ('HKEY_CURRENT_USER', 0x80000002),
                            ('REG_DWORD', 11), ('REG_DWORD', 4.0)):
            with self.subTest(attr=attr):
                with patch.object(self.registry, attr, value):
                    self.check(False, ())
        with patch.object(self.importer.create_module, 'return_value', SimpleNamespace()):
            self.check(False, ())

    def test_malformed_open_result(self):
        self.registry.handle = None
        self.check(False, ('open',))

    def test_non_windows_never_loads_registry(self):
        with patch.object(proxy.sys, 'platform', 'linux'):
            self.check(False, ())
        self.importer.find_spec.assert_not_called()

    def test_invalid_budget_never_loads_registry(self):
        for args in ((True, self.cancelled), (float('inf'), self.cancelled),
                     (float('nan'), self.cancelled), (self.deadline, object())):
            self.check(False, (), args=args)
            self.importer.find_spec.assert_not_called()

    def test_timeout_and_cancellation_before_and_between_native_calls(self):
        def expire():
            self.now = self.deadline

        for interrupt in (expire, self.cancelled.set):
            for stage, calls in ((None, ()), ('open', ('open', 'close')),
                                 ('query', ('open', 'query', 'close')),
                                 ('close', ('open', 'query', 'close'))):
                with self.subTest(interrupt=interrupt.__name__, stage=stage):
                    self.now = 10
                    self.cancelled.clear()
                    if stage is None:
                        interrupt()
                    self.registry.after = lambda seen: interrupt() if seen == stage else None
                    self.check(False, calls)
                    if stage is None:
                        self.importer.find_spec.assert_not_called()

    def test_interruption_during_builtin_load_prevents_open(self):
        def expire(_):
            self.now = self.deadline

        self.importer.exec_module.side_effect = expire
        self.check(False, ())
        self.now = 10
        self.importer.exec_module.side_effect = lambda _: self.cancelled.set()
        self.check(False, ())

    def test_timeout_or_cancellation_overrides_missing_key_or_value(self):
        for stage, calls in (('open', ('open',)), ('query', ('open', 'query', 'close'))):
            with self.subTest(stage=stage):
                self.cancelled.clear()
                self.registry.errors = {stage: FileNotFoundError(CANARY)}
                self.registry.after = lambda seen: self.cancelled.set() if seen == stage else None
                self.check(False, calls)
