import ctypes
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from ctypes import wintypes
from dataclasses import replace
from importlib import import_module
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock, patch

PACKAGE_PARENT = str(Path(__file__).parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PACKAGE_PARENT, *sys.path]):
    authority = import_module('busy_guard.runtime_authority')
    snapshot = import_module('busy_guard.file_snapshot')
    context = import_module('busy_guard.runtime_context')

ROOT = r'C:\Synthetic\Authority'
SUPERVISOR = r'profiles\code-supervisor'
WORKER = r'profiles\local-coding-worker'
MARKER = 'profiles_run_elsewhere'
CANARY = 'synthetic-canary-do-not-echo'
UNKNOWN = dict(status='unknown', model=None, origin=None, reason='runtime_authority_unconfirmed')
PROXY_UNKNOWN = dict(UNKNOWN, reason='file_snapshot_unconfirmed')
CANDIDATE = dict(status='candidate', model='fixture:exact', origin='http://127.0.0.1:19001',
                 reason='local_snapshot')
CONFIG = (b'model:\n  default: fixture:exact\n  provider: custom\n'
          b'  api_mode: chat_completions\n  base_url: http://127.0.0.1:19001/v1\n')


class _Agent(SimpleNamespace):
    pass


def _agent(home, depth=0, **extra):
    return _Agent(_delegate_depth=depth, side_agent=False, **extra,
                  persistence=SimpleNamespace(scope=SimpleNamespace(
                      profile_dir=PureWindowsPath(home))))


def _turn(root, *, nested=False):
    supervisor = root + '\\' + SUPERVISOR
    parent = None
    if nested:
        parent = _agent(root, _active_children_lock=threading.Lock(), _active_children=[])
        agent = _agent(root, depth=1, _delegate_role='orchestrator', _subagent_id='synthetic-child',
                       _delegate_profile_home=supervisor, _delegate_parent_ref=weakref.ref(parent))
        parent._active_children.append(agent)
    else:
        agent = _agent(supervisor)
    launch = root if nested else supervisor
    return context._RuntimeContext(agent, launch, launch, supervisor, supervisor, nested,
                                   False, True, False, True, True, True, ('SYNTHETIC_KEY',)), parent


def _parser(tag, provider, *, custom_ids):
    assert provider == '' and custom_ids == set()
    return '', tag


class _FakeWindows:
    def __init__(self, note):
        self.note = note
        self.retained = set()
        self.changed_stamps = {}
        self.marker_result = None
        self.marker_error = None

    def _retain(self, path, lifetime):
        assert path not in self.retained
        self.retained.add(path)
        lifetime.callback(self.retained.remove, path)
        return path

    def drive(self, drive, budget, lifetime):
        self.note('drive', budget)
        assert drive == ROOT[:3]
        return self._retain(drive, lifetime)

    def open(self, parent, component, directory, budget, lifetime):
        assert parent in self.retained and '\\' not in component
        self.note('open:' + component, budget)
        if not directory:
            assert parent == ROOT and component == MARKER
            if self.marker_error:
                raise self.marker_error
            return self.marker_result
        path = parent + ('' if parent.endswith('\\') else '\\') + component
        assert path in {r'C:\Synthetic', ROOT, ROOT + r'\profiles',
                        ROOT + '\\' + SUPERVISOR, ROOT + '\\' + WORKER}
        return self._retain(path, lifetime)

    def stamp(self, handle, budget):
        assert handle in self.retained
        self.note('stamp:' + handle, budget)
        stamp = snapshot._Stamp(handle, 0x10, (4, len(handle)), 1, 0, (0, 0, 0))
        return stamp._replace(**self.changed_stamps.get(handle, {}))


class RuntimeAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.turn, _ = _turn(ROOT)
        self.event = threading.Event()
        self.deadline = time.monotonic() + 30
        self.trace = []
        self.stop_at = None
        self.ops = _FakeWindows(self.note)
        self.root = Mock(side_effect=self.get_root)
        self.managed = Mock(side_effect=self.managed_absent)
        self.proxy = Mock(side_effect=self.proxy_absent)
        self.lineage = Mock(side_effect=self.lineage_check)
        self.capture = Mock(side_effect=self.snapshot_call)
        self.parser = Mock(side_effect=AssertionError('authority must not invoke parser'))
        self.aliases = frozenset({'builtin-fixture'})
        self.real_lineage = authority.evaluate_caller_lineage
        with ExitStack() as stack:
            stack.enter_context(patch.object(snapshot, '_Windows', side_effect=self.make_windows))
            stack.enter_context(patch.object(snapshot, 'capture_binding', self.capture))
            stack.enter_context(patch.object(authority, 'evaluate_caller_lineage', self.lineage))
            self.addCleanup(stack.pop_all().close)

    def note(self, stage, budget=None):
        if budget is not None:
            self.assertIs(budget.deadline, self.deadline)
            self.assertIs(budget.cancelled, self.event)
        self.trace.append(stage)
        if stage == self.stop_at:
            self.event.set()

    def get_root(self, *, home):
        self.note('root')
        self.assertEqual(home, self.turn.routing_home)
        return PureWindowsPath(ROOT)

    def make_windows(self):
        self.note('native')
        return self.ops

    def managed_absent(self, *, deadline, cancelled):
        self.note('managed')
        self.assertIs(deadline, self.deadline)
        self.assertIs(cancelled, self.event)
        return True

    def lineage_check(self, **kwargs):
        self.note('lineage')
        self.assertIs(kwargs['active_agent'], self.turn.active_agent)
        self.assertIs(kwargs['scope_verified'], True)
        self.assertIs(kwargs['paths_verified'], True)
        return self.real_lineage(**kwargs)

    def proxy_absent(self, *, deadline, cancelled):
        self.assertIs(deadline, self.deadline)
        self.assertIs(cancelled, self.event)
        self.note('proxy')
        return True

    def snapshot_call(self, **kwargs):
        self.note('snapshot')
        self.assertIn(ROOT + '\\' + WORKER, self.ops.retained)
        self.assertIn(ROOT + '\\' + SUPERVISOR, self.ops.retained)
        return CANDIDATE

    def verify(self, *, omit_proxy=False, **changes):
        evidence = dict(
            get_root=self.root, managed_scope_absent=self.managed, parser=self.parser,
            builtin_alias_names=self.aliases, deadline=self.deadline, cancelled=self.event,
        )
        if not omit_proxy:
            evidence['system_proxy_absent'] = self.proxy
        result = authority.verify_runtime_authority(self.turn, **(evidence | changes))
        self.assertFalse(self.ops.retained)
        return result

    def refused(self, **changes):
        self.assertEqual(self.verify(**changes), UNKNOWN)
        self.capture.assert_not_called()

    def test_exact_direct_and_routed_nested_callers(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                self.turn, parent = _turn(ROOT, nested=nested)
                self.capture.reset_mock()
                self.trace.clear()
                self.assertIs(self.verify(), CANDIDATE)
                self.assertEqual(self.trace[-5:], ['open:' + MARKER, 'managed', 'lineage', 'proxy', 'snapshot'])
                self.capture.assert_called_once_with(
                    root=ROOT, worker=ROOT + '\\' + WORKER, managed_scope_absent=True,
                    source_cache_clear=True, frozen_scope_clear=True,
                    process_env_keys=self.turn.environment_keys, parser=self.parser,
                    builtin_alias_names=self.aliases, deadline=self.deadline, cancelled=self.event)
                for key, value in (('deadline', self.deadline), ('cancelled', self.event),
                                   ('process_env_keys', self.turn.environment_keys)):
                    self.assertIs(self.capture.call_args.kwargs[key], value)
                self.parser.assert_not_called()
                self.assertEqual(parent is not None, nested)

    def test_foreign_or_mismatched_captured_homes(self):
        valid = self.turn
        for home in ('process_home', 'routing_home', 'effective_home', 'scoped_home'):
            for path in (ROOT, ROOT + '\\' + WORKER, valid.effective_home.upper(),
                         PureWindowsPath(valid.effective_home), r'D:\Foreign', 'relative'):
                with self.subTest(home=home, path=path):
                    self.turn = replace(valid, **{home: path})
                    self.refused()
        self.turn, parent = _turn(ROOT, nested=True)
        self.turn = replace(self.turn, routing_home=self.turn.effective_home)
        self.refused()
        self.assertIsNotNone(parent)

    def test_malformed_root_never_walks(self):
        for root in (None, 'relative', 'C:\\', r'\\server\share', r'c:\Synthetic\Authority',
                     r'C:\Synthetic\..\Authority', r'C:\Synthetic\Authority.', r'C:\alias~1'):
            with self.subTest(root=root):
                self.trace.clear()
                self.refused(get_root=lambda *, home: root)
                self.assertNotIn('drive', self.trace)

    def test_ambiguous_runtime_flags_and_environment_reject_before_root(self):
        valid = self.turn
        for name, value in (('detached', True), ('host_isolated', True), ('in_process', False),
                            ('frozen_scope_clear', False), ('backend_clear', False),
                            ('source_cache_clear', False), ('delegated_child', 0),
                            ('backend_clear', 1), ('frozen_scope_clear', None),
                            ('source_cache_clear', None), ('active_agent', None),
                            ('environment_keys', ('HERMES_MANAGED_DIR',)),
                            ('environment_keys', ('HTTPS_PROXY',)),
                            ('environment_keys', ('BAD=KEY',)), ('environment_keys', None)):
            with self.subTest(name=name, value=value):
                self.turn = replace(valid, **{name: value})
                self.refused()
        self.root.assert_not_called()

    def test_missing_or_invalid_parser_and_alias_evidence_reject_before_walk(self):
        for changes in (dict(parser=None), dict(parser='parser'), dict(builtin_alias_names=None),
                        dict(builtin_alias_names={'alias': 'target'}),
                        dict(builtin_alias_names={'n/a'}), dict(builtin_alias_names={'a', 'A'}),
                        dict(builtin_alias_names={123})):
            with self.subTest(changes=changes):
                self.refused(**changes)
        self.root.assert_not_called()

    def test_reparse_other_volume_foreign_worker_and_bad_identity(self):
        for path, changes in (
                (ROOT, {'attributes': 0x410}),
                (ROOT + r'\profiles', {'attributes': 0x410}),
                (ROOT + '\\' + SUPERVISOR, {'identity': (5, 1)}),
                (ROOT + '\\' + WORKER, {'identity': (5, 2)}),
                (ROOT + '\\' + WORKER, {'identity': (4, 0)}),
                (ROOT + '\\' + WORKER, {'path': r'D:\Foreign\local-coding-worker'}),
                (ROOT + '\\' + WORKER, {'path': ROOT + '\\' + WORKER.upper()})):
            with self.subTest(path=path, changes=changes):
                self.ops.changed_stamps = {path: changes}
                self.refused()
        self.managed.assert_not_called()
        self.lineage.assert_not_called()

    def test_marker_present_and_unknown_or_denied(self):
        for result, error in ((object(), None), (False, None), (None, PermissionError(CANARY)),
                              (None, snapshot._Unavailable(CANARY)), (None, FileNotFoundError(CANARY))):
            with self.subTest(result=result, error_type=type(error)):
                self.ops.marker_result, self.ops.marker_error = result, error
                self.refused()
        self.managed.assert_not_called()
        self.lineage.assert_not_called()

    def test_managed_scope_requires_literal_true(self):
        for result in (False, None, 1, object()):
            with self.subTest(result=result):
                self.refused(managed_scope_absent=Mock(return_value=result))
        self.refused(managed_scope_absent=None)
        self.refused(managed_scope_absent=Mock(side_effect=PermissionError(CANARY)))
        self.lineage.assert_not_called()
        self.proxy.assert_not_called()

    def test_proxy_requires_literal_true_and_redacts_refusals(self):
        output = io.StringIO()
        for value in (False, None, 1, PermissionError(CANARY)):
            with self.subTest(kind=type(value)), redirect_stdout(output), redirect_stderr(output):
                self.trace.clear()

                def check(**kw):
                    self.proxy_absent(**kw)
                    try:
                        if isinstance(value, Exception):
                            raise value
                        return value
                    finally:
                        self.note('proxy_cleanup')

                self.assertEqual(self.verify(system_proxy_absent=check), PROXY_UNKNOWN)
                self.assertEqual(self.trace[-4:], ['managed', 'lineage', 'proxy', 'proxy_cleanup'])
        self.assertEqual(output.getvalue(), '')
        self.capture.assert_not_called()

    def test_missing_proxy_callback_refuses_after_authority_proof(self):
        self.assertEqual(self.verify(omit_proxy=True), PROXY_UNKNOWN)
        self.assertEqual(self.trace[-3:], ['open:' + MARKER, 'managed', 'lineage'])
        self.proxy.assert_not_called()
        self.capture.assert_not_called()

    def test_late_true_proxy_cannot_start_snapshot_and_releases_handles(self):
        clock = Mock(return_value=self.deadline - 1)

        def late(**kw):
            try:
                return self.proxy_absent(**kw)
            finally:
                clock.return_value = self.deadline
                self.note('proxy_cleanup')

        with patch.object(snapshot, 'time', SimpleNamespace(monotonic=clock)):
            self.assertEqual(self.verify(system_proxy_absent=late), UNKNOWN)
        self.assertEqual(self.trace[-4:], ['managed', 'lineage', 'proxy', 'proxy_cleanup'])
        self.capture.assert_not_called()

    def test_direct_and_nested_lineage_storage_and_route_aliases_rejected(self):
        self.turn.active_agent.persistence.scope.profile_dir = r'D:\Foreign'
        self.refused()
        self.turn.active_agent.persistence.scope.profile_dir = self.turn.effective_home.upper()
        self.refused()
        self.turn, parent = _turn(ROOT, nested=True)
        self.turn.active_agent._delegate_profile_home = self.turn.effective_home.upper()
        self.refused()
        self.turn.active_agent._delegate_profile_home = self.turn.effective_home
        parent.persistence.scope.profile_dir = ROOT.upper()
        self.refused()
        parent.persistence.scope.profile_dir = r'D:\Foreign'
        self.refused()

    def test_nested_lock_attachment_route_and_parent_liveness(self):
        self.turn, parent = _turn(ROOT, nested=True)
        with parent._active_children_lock:
            self.refused()
        parent._active_children.clear()
        self.refused()
        parent._active_children.append(self.turn.active_agent)
        self.turn.active_agent._delegate_role = 'worker'
        self.refused()
        self.turn.active_agent._delegate_role = 'orchestrator'
        del parent
        self.refused()
        self.proxy.assert_not_called()

    def test_cancellation_between_every_operation_prevents_later_operations(self):
        self.event.set()
        self.refused()
        self.assertEqual(self.trace, [])
        self.event.clear()
        self.assertIs(self.verify(), CANDIDATE)
        complete_trace = self.trace.copy()
        self.assertEqual(complete_trace[-1], 'snapshot')
        for index, stage in enumerate(complete_trace):
            with self.subTest(stage=stage):
                self.trace.clear()
                self.event.clear()
                self.capture.reset_mock()
                self.stop_at = stage
                self.assertEqual(self.verify(), UNKNOWN)
                self.assertEqual(self.trace, complete_trace[:index + 1])
                if stage != 'snapshot':
                    self.capture.assert_not_called()

    def test_expired_or_invalid_budget_rejects_before_root(self):
        for deadline in (None, True, float('inf'), time.monotonic() - 1):
            with self.subTest(deadline=deadline):
                self.refused(deadline=deadline)
        self.refused(cancelled=None)
        self.root.assert_not_called()
        self.proxy.assert_not_called()

    def test_callback_and_native_exceptions_are_redacted(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.refused(get_root=Mock(side_effect=RuntimeError(CANARY)))
            self.refused(managed_scope_absent=Mock(side_effect=RuntimeError(CANARY)))
            self.ops.changed_stamps[ROOT] = {'path': CANARY}
            self.refused()
            self.ops.changed_stamps.clear()
            self.capture.side_effect = RuntimeError(CANARY)
            self.assertEqual(self.verify(), UNKNOWN)
        self.assertEqual(output.getvalue(), '')

    def test_snapshot_unknown_is_returned_unchanged(self):
        fixed = dict(UNKNOWN, reason='file_snapshot_unconfirmed')
        self.capture.side_effect = None
        self.capture.return_value = fixed
        self.assertIs(self.verify(), fixed)
        self.capture.assert_called_once()


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows handle APIs')
class RealWindowsAuthorityTests(unittest.TestCase):
    def test_native_tmpdir_path_walk_synthetic_snapshot_and_marker_kinds(self):
        # Check only the current-user membership boolean, without elevation,
        # credential values or process enumeration.
        is_admin = ctypes.WinDLL('shell32.dll', winmode=0x800).IsUserAnAdmin
        is_admin.argtypes, is_admin.restype = (), wintypes.BOOL
        self.assertFalse(is_admin(), 'scratch test must run without enabled administrator membership')
        with tempfile.TemporaryDirectory(prefix='busy-guard-authority-', dir=os.environ['TMPDIR']) as name:
            root = Path(name)
            (root / SUPERVISOR).mkdir(parents=True)
            worker = root / WORKER
            worker.mkdir()
            (worker / 'config.yaml').write_bytes(CONFIG)
            marker = root / MARKER
            turn, _ = _turn(str(root))
            event = threading.Event()
            deadline = time.monotonic() + 10
            root_getter = Mock(return_value=root)
            managed = Mock(return_value=True)
            proxy = Mock(return_value=True)
            parser = Mock(side_effect=_parser)

            def verify(captured=turn):
                return authority.verify_runtime_authority(
                    captured, get_root=root_getter, managed_scope_absent=managed, parser=parser,
                    builtin_alias_names=frozenset(), deadline=deadline, cancelled=event,
                    system_proxy_absent=proxy)

            forbidden = Mock(side_effect=AssertionError('network or process operation attempted'))
            with (patch.object(socket.socket, 'connect', forbidden),
                  patch.object(socket.socket, 'connect_ex', forbidden),
                  patch.object(socket, 'getaddrinfo', forbidden),
                  patch.object(subprocess, 'Popen', forbidden),
                  patch.object(os, 'system', forbidden),
                  patch.object(snapshot, 'capture_binding', wraps=snapshot.capture_binding) as capture):
                self.assertEqual(verify(), CANDIDATE)
                root_getter.assert_called_once_with(home=turn.routing_home)
                managed.assert_called_once_with(deadline=deadline, cancelled=event)
                proxy.assert_called_once_with(deadline=deadline, cancelled=event)
                parser.assert_called()
                capture.assert_called_once()
                nested, parent = _turn(str(root), nested=True)
                self.assertEqual(verify(nested), CANDIDATE)
                root_getter.assert_called_with(home=nested.routing_home)
                self.assertIs(parent._active_children[0], nested.active_agent)
                marker.write_bytes(b'synthetic nonsecret fixture')
                self.assertEqual(verify(), UNKNOWN)
                marker.unlink()
                marker.mkdir()
                self.assertEqual(verify(), UNKNOWN)
                self.assertEqual(capture.call_count, 2)
            forbidden.assert_not_called()
