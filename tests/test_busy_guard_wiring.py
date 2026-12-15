import ast
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import weakref
from contextvars import ContextVar
from ctypes import wintypes
from dataclasses import replace
from importlib import import_module
from pathlib import Path, PureWindowsPath
from types import ModuleType, SimpleNamespace
from typing import Optional
from unittest.mock import Mock, patch

PACKAGE_PARENT = str(Path(__file__).parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PACKAGE_PARENT, *sys.path]):
    wiring = import_module('busy_guard.wiring')
    context = import_module('busy_guard.runtime_context')
    snapshot = import_module('busy_guard.file_snapshot')
    system_proxy = import_module('busy_guard.system_proxy')

ROOT = r'C:\Synthetic\Hermes'
SUPERVISOR = r'profiles\code-supervisor'
WORKER = r'profiles\local-coding-worker'
ORIGIN = 'http://127.0.0.1:19001'
TAG = 'fixture-local:exact'
CANARY = 'synthetic-canary-do-not-log'
LOG = 'local-busy-admission.jsonl'
CONSTANTS = 'hermes_constants'
MODELS = 'hermes_cli.models'
SWITCH = 'hermes_cli.model_switch'
CONFIG = (f'model:\n  default: {TAG}\n  provider: custom\n'
          f'  api_mode: chat_completions\n  base_url: {ORIGIN}/v1\n')


class _Agent(SimpleNamespace):
    pass


def _agent(home, depth=0, **extra):
    return _Agent(_delegate_depth=depth, side_agent=False, **extra,
                  persistence=SimpleNamespace(scope=SimpleNamespace(
                      profile_dir=PureWindowsPath(home))))


def _turn(root, nested=False):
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


def _module(name, **values):
    module = ModuleType(name)
    vars(module).update(values)
    return module


def _result(decision, reason, active=None, total=None):
    return dict(decision=decision, reason=reason, active=active, total=total)


def _forbid(*args, **kwargs):
    raise AssertionError('forbidden operation')


class _Harness(unittest.TestCase):
    def setup(self, root):
        self.turn, self.parent = _turn(str(root))
        self.capture = self.enterContext(patch.object(wiring, '_capture', return_value=self.turn))
        self.managed = self.enterContext(patch.object(wiring, '_managed_absent', return_value=True))
        self.proxy = self.enterContext(patch.object(wiring, '_system_proxy_absent', return_value=True))
        self.observer = self.enterContext(patch.object(wiring, '_observe', side_effect=self.observe_clear))
        self.verify = self.enterContext(patch.object(wiring, '_verify', wraps=wiring._verify))
        self.write = self.enterContext(patch.object(wiring, '_write_audit', wraps=wiring._write_audit))
        self.snapshot = self.enterContext(patch.object(snapshot, 'capture_binding', wraps=snapshot.capture_binding))
        self.root_calls = Mock(return_value=PureWindowsPath(root))
        self.real_parser_calls = Mock(side_effect=_forbid)

        def get_root(*, home):
            return self.root_calls(home=home)

        def core_parser(*args, **kwargs):
            return self.real_parser_calls(*args, **kwargs)

        self.modules = {
            CONSTANTS: _module(CONSTANTS, get_default_hermes_root=get_root),
            MODELS: _module(MODELS, _KNOWN_PROVIDER_NAMES={'custom', 'openrouter', 'fixture-provider'},
                            parse_model_input=core_parser),
            SWITCH: _module(SWITCH, _BUILTIN_DIRECT_ALIASES={}),
        }
        self.enterContext(patch.object(wiring, '_loaded_modules', return_value=self.modules))
        self.forbidden = Mock(side_effect=_forbid)
        for owner, name in ((socket.socket, 'connect'), (socket.socket, 'connect_ex'),
                            (socket, 'getaddrinfo'), (subprocess, 'Popen'), (os, 'system'),
                            (system_proxy, '_load_winreg')):
            self.enterContext(patch.object(owner, name, self.forbidden))
        self.addCleanup(self.real_parser_calls.assert_not_called)
        self.addCleanup(self.forbidden.assert_not_called)

    @staticmethod
    def observe_clear(target, origin, deadline, cancelled):
        return _result('CLEAR', 'slot_available', 0, 1), min(deadline, time.monotonic() + 0.75)

    def assert_decision(self, actual, expected, acknowledged):
        self.assertRegex(actual['attempt_id'], r'^[0-9a-f]{32}$')
        self.assertEqual(actual, dict(expected, attempt_id=actual['attempt_id'],
                                      audit_acknowledged=acknowledged))
        for value in (TAG, ORIGIN, CANARY, self.turn.effective_home):
            self.assertNotIn(value, repr(actual))

    def assert_no_authorized_io(self):
        self.proxy.assert_not_called()
        self.snapshot.assert_not_called()
        self.observer.assert_not_called()
        self.write.assert_not_called()


class WiringTests(_Harness):
    def setUp(self):
        self.setup(ROOT)

    def test_missing_or_invalid_capture_never_resolves_root_or_verifies(self):
        for invalid in (None, True, CANARY, RuntimeError(CANARY)):
            with self.subTest(kind=type(invalid)):
                self.capture.side_effect = invalid if isinstance(invalid, Exception) else None
                self.capture.return_value = invalid
                self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.root_calls.assert_not_called()
        self.verify.assert_not_called()
        self.managed.assert_not_called()
        self.assert_no_authorized_io()

    def test_invalid_frozen_hosted_selector_and_proxy_captures_refuse_before_root(self):
        for changes in (dict(host_isolated=True), dict(frozen_scope_clear=False),
                        dict(active_agent=None), dict(environment_keys=('hermes_managed_dir',)),
                        dict(environment_keys=('HTTPS_PROXY',))):
            with self.subTest(changes=changes):
                self.capture.return_value = replace(self.turn, **changes)
                self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.managed.assert_not_called()
        self.root_calls.assert_not_called()
        self.assert_no_authorized_io()

    def test_missing_modules_or_invalid_loaded_shapes_do_not_resolve_root(self):
        for name in (CONSTANTS, MODELS, SWITCH):
            with self.subTest(name=name):
                with patch.dict(self.modules):
                    del self.modules[name]
                    self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        for module, attribute, value in (
                (CONSTANTS, 'get_default_hermes_root', None),
                (MODELS, 'parse_model_input', None),
                (MODELS, '_KNOWN_PROVIDER_NAMES', frozenset({'custom'})),
                (MODELS, '_KNOWN_PROVIDER_NAMES', {'custom', 1}),
                (MODELS, '_KNOWN_PROVIDER_NAMES', set()),
                (MODELS, '_KNOWN_PROVIDER_NAMES', {'custom', 'fixture-provider'}),
                (SWITCH, '_BUILTIN_DIRECT_ALIASES', set()),
                (SWITCH, '_BUILTIN_DIRECT_ALIASES', {'bad/key': CANARY}),
                (SWITCH, '_BUILTIN_DIRECT_ALIASES', {1: CANARY}),
        ):
            with self.subTest(attribute=attribute, kind=type(value)):
                with patch.object(self.modules[module], attribute, value):
                    self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.root_calls.assert_not_called()
        self.managed.assert_not_called()
        self.assert_no_authorized_io()

    def test_malformed_and_nonlocal_roots_refuse_before_native_walk(self):
        native = self.enterContext(patch.object(snapshot, '_Windows', side_effect=_forbid))
        for value in (None, 'relative', r'\\server\share', 'C:\\', r'c:\Synthetic\Hermes',
                      r'C:\Synthetic\..\Hermes', r'C:\Synthetic\Hermes.'):
            with self.subTest(value=value):
                self.root_calls.return_value = value
                self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        native.assert_not_called()
        self.managed.assert_not_called()
        self.assert_no_authorized_io()

    def test_capture_expiry_does_not_start_metadata(self):
        now = time.monotonic()
        clock = Mock(side_effect=(now, now, now + 3.0))
        coordinator = wiring.AdmissionCoordinator
        self.enterContext(patch.object(wiring, 'AdmissionCoordinator',
                                       side_effect=lambda **kw: coordinator(clock=clock, **kw)))
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'assessment_timeout'), False)
        self.capture.assert_called_once_with()
        self.verify.assert_not_called()
        self.root_calls.assert_not_called()
        self.assert_no_authorized_io()

    def test_entrypoint_accepts_no_routing_input(self):
        with self.assertRaises(TypeError):
            wiring.assess_local_worker(task=CANARY, model=TAG, origin=ORIGIN)
        self.capture.assert_not_called()

    def test_non_supervisor_does_not_check_system_proxy(self):
        target_home = ROOT + '\\' + WORKER
        self.capture.return_value = replace(self.turn, process_home=target_home, routing_home=target_home,
                                            effective_home=target_home, scoped_home=target_home,
                                            active_agent=_agent(target_home))
        native = self.enterContext(patch.object(snapshot, '_Windows', side_effect=_forbid))
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        native.assert_not_called()
        self.assert_no_authorized_io()

    def test_narrow_evidence_uses_immutable_keys_and_refuses_outside_domain(self):
        models, switch = self.modules[MODELS], self.modules[SWITCH]
        switch._BUILTIN_DIRECT_ALIASES[TAG] = object()
        parser, keys = wiring._binding_evidence(self.modules)
        models._KNOWN_PROVIDER_NAMES.clear()
        switch._BUILTIN_DIRECT_ALIASES.clear()
        self.assertEqual(keys, frozenset({TAG}))
        self.assertEqual(parser(TAG, '', custom_ids=set()), ('', TAG))
        self.assertNotEqual(parser('Fixture-Provider:exact', '', custom_ids=set()),
                            ('', 'Fixture-Provider:exact'))
        for tag, provider, ids in ((f' {TAG}', '', set()), ('a:b:c', '', set()),
                                   ('é:exact', '', set()), (TAG, 'custom', set()),
                                   (TAG, '', frozenset()), (TAG, '', {'custom:fake'})):
            with self.subTest(tag=tag, provider=provider, ids=ids):
                with self.assertRaises(ValueError):
                    parser(tag, provider, custom_ids=ids)


class CurrentCoreParserTests(unittest.TestCase):
    def test_parity_from_current_source_without_importing_core_or_loading_profile(self):
        # Execute just the source definitions under synthetic globals, not the
        # module body: its imports and registry initialization are out of scope.
        source = Path('C:/Users/budge/AppData/Local/hermes/hermes-agent/hermes_cli')
        models = ast.parse((source / 'models.py').read_text(encoding='utf-8'))
        catalog = ast.parse((source / 'models_catalog_static.py').read_text(encoding='utf-8'))

        def load(nodes, namespace):
            exec(compile(ast.Module(body=nodes, type_ignores=[]), '<installed Hermes source>', 'exec'),
                 namespace)

        # No import builtin in the isolated definitions. A new dynamic import
        # outside the patched alias lookup would fail this check, not load core.
        ns = {'Optional': Optional, '__name__': 'synthetic_parser_fixture',
              '__builtins__': {'__build_class__': __build_class__, 'dict': dict, 'len': len,
                               'set': set, 'str': str, 'tuple': tuple, 'sorted': sorted,
                               'iter': iter}, '_configured_custom_provider_ids': Mock(side_effect=_forbid)}
        aliases_class = [node for node in catalog.body
                         if isinstance(node, ast.ClassDef) and node.name == '_CatalogAliases']
        self.assertEqual(len(aliases_class), 1)
        load(aliases_class, ns)
        aliases_type = ns['_CatalogAliases']
        plugin_lookup = Mock(return_value={'fixture-plugin': 'fixture-plugin-provider'})
        with patch.object(aliases_type, '_plugin_aliases', plugin_lookup):
            ns['_PROVIDER_LABELS'] = {'fixture-provider': 'Synthetic provider'}
            ns['_PROVIDER_ALIASES'] = aliases_type({'fixture-alias': 'fixture-provider'})
            definitions = [node for node in models.body if (
                isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
                and node.target.id == '_KNOWN_PROVIDER_NAMES' or isinstance(node, ast.FunctionDef)
                and node.name in ('parse_model_input', 'normalize_provider'))]
            self.assertEqual(len(definitions), 3)
            load(definitions, ns)
            modules = {MODELS: _module(MODELS, _KNOWN_PROVIDER_NAMES=ns['_KNOWN_PROVIDER_NAMES'],
                                       parse_model_input=ns['parse_model_input']),
                       SWITCH: _module(SWITCH, _BUILTIN_DIRECT_ALIASES={})}
            narrow, _ = wiring._binding_evidence(modules)
            for tag, unchanged in ((TAG, True), ('Fixture-Local:Exact', True),
                                   ('fixture-provider:exact', False), ('Fixture-Alias:exact', False),
                                   ('fixture-plugin:exact', False), ('custom:fixture', False)):
                with self.subTest(tag=tag):
                    actual = ns['parse_model_input'](tag, '', custom_ids=set())
                    self.assertIs(actual == ('', tag), unchanged)
                    before = plugin_lookup.call_count
                    self.assertIs(narrow(tag, '', custom_ids=set()) == ('', tag), unchanged)
                    self.assertEqual(plugin_lookup.call_count, before)
        self.assertGreater(plugin_lookup.call_count, 0)
        ns['_configured_custom_provider_ids'].assert_not_called()


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows handle APIs')
class WindowsWiringTests(_Harness):
    def setUp(self):
        is_admin = ctypes.WinDLL('shell32.dll', winmode=0x800).IsUserAnAdmin
        is_admin.argtypes, is_admin.restype = (), wintypes.BOOL
        self.assertFalse(is_admin(), 'scratch test must run without enabled administrator membership')
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(
            prefix='busy-guard-wiring-', dir=os.environ['TMPDIR'])))
        self.supervisor, self.worker = self.root / SUPERVISOR, self.root / WORKER
        self.supervisor.mkdir(parents=True)
        self.worker.mkdir()
        self.config = self.worker / 'config.yaml'
        self.config.write_text(CONFIG, encoding='utf-8')
        self.log = self.root / 'logs' / LOG
        self.log.parent.mkdir()
        self.setup(self.root)

    def assert_log(self, *expected):
        text = self.log.read_text(encoding='ascii')
        rows = [json.loads(line) for line in text.splitlines()]
        self.assertEqual(len(rows), len(expected))
        for row, (decision, status, reason) in zip(rows, expected):
            self.assertRegex(row.pop('timestamp'), r'^\d{4}-\d\d-\d\dT.*Z$')
            self.assertEqual(row, dict(status=status, reason=reason, attempt_id=decision['attempt_id']))
        for forbidden in (TAG, ORIGIN, str(self.root), CANARY, 'synthetic-child'):
            self.assertNotIn(forbidden, text)
        self.assertEqual(list(self.log.parent.iterdir()), [self.log])

    def wrapper(self):
        # Discovery puts the sibling test module on sys.path.
        fixtures = import_module('test_busy_guard_provider')
        with patch.object(sys, 'path', [PACKAGE_PARENT, *sys.path]):
            plugin = import_module('busy_guard.plugin')
        routes, credentials = fixtures.load_core_routes()
        self.addCleanup(credentials.assert_not_called)
        base = fixtures.SyntheticProfileRoutes()
        logger = Mock()
        provider = plugin.LocalBusyGuardProvider(registry_getter=Mock(return_value=base), logger=logger)
        self.enterContext(patch.object(context, 'capture_runtime_context', side_effect=lambda: self.capture()))
        return routes, fixtures.CONFIG, base, provider, logger, fixtures.DelegationRouteError

    def scratch_contents(self):
        return {p.relative_to(self.root): None if p.is_dir() else p.read_bytes()
                for p in self.root.rglob('*') if p != self.log}

    @staticmethod
    def wrapper_log(logger, level='info'):
        fmt, *values = getattr(logger, level).call_args.args
        return fmt % tuple(values)

    def test_wrapper_logger_failure_does_not_acknowledge_final_refusal(self):
        routes, route_config, base, provider, logger, refusal = self.wrapper()
        logger.info.side_effect = RuntimeError(CANARY)
        with patch.object(routes, '_clean_route', side_effect=_forbid) as clean, \
                patch.object(routes, '_profile_home', side_effect=_forbid) as home:
            with self.assertRaises(refusal) as caught:
                routes._route_one(provider, base.schema, 4, {'goal': CANARY}, route_config)
            clean.assert_not_called()
            home.assert_not_called()
        self.write.assert_called_once()
        logger.info.assert_called_once()
        logger.warning.assert_not_called()
        row = self.write.call_args.args[0]
        self.assert_log((row, 'CLEAR', 'slot_available'))
        message = str(caught.exception)
        self.assertIn('status=UNKNOWN reason=audit_failed child_started=false', message)
        self.assertNotIn(CANARY, message + self.wrapper_log(logger))
        self.assertIn(f" attempt={row['attempt_id']} audit_acknowledged=false", message)

    def test_wrapper_core_handoff_and_persisted_correlation_for_direct_and_nested_turns(self):
        routes, route_config, base, provider, logger, refusal = self.wrapper()
        (self.worker / 'auth.json').write_text(json.dumps({'fixture-provider': CANARY}), encoding='utf-8')
        before = self.scratch_contents()
        calling_thread = threading.current_thread()
        active = ContextVar('synthetic_wrapper_turn', default=None)
        capture_threads, observe_threads = [], []

        def capture():
            capture_threads.append(threading.current_thread())
            return active.get()

        def observe(target, origin, deadline, cancelled):
            observe_threads.append(threading.current_thread())
            return evidence, None if status == 'UNKNOWN' else min(deadline, time.monotonic() + 0.75)

        self.capture.side_effect = capture
        self.observer.side_effect = observe
        expected = []
        for nested in (False, True):
            turn, parent = _turn(str(self.root), nested)
            self.assertEqual(parent is not None, nested)  # Keep the coordinator parent alive.
            token = active.set(turn)
            try:
                for evidence in (_result('CLEAR', 'slot_available', 0, 1),
                                 _result('BUSY', 'all_slots_occupied', 1, 1),
                                 _result('UNKNOWN', 'listener_unverified')):
                    status, reason = evidence['decision'], evidence['reason']
                    with self.subTest(nested=nested, status=status), \
                            patch.object(routes, '_clean_route', wraps=routes._clean_route) as clean, \
                            patch.object(routes, '_profile_home', side_effect=_forbid) as home:
                        task = {'goal': CANARY} if nested else {'target': 'worker', 'goal': CANARY}
                        message = ''
                        if status == 'CLEAR':
                            routes._route_one(provider, base.schema, 4, task, route_config)
                            clean.assert_called_once()
                            self.assertIs(clean.call_args.args[1], base.worker)
                        else:
                            with self.assertRaises(refusal) as caught:
                                routes._route_one(provider, base.schema, 4, task, route_config)
                            message = str(caught.exception)
                            self.assertTrue(message.startswith(f'Task 4: LOCAL_WORKER_ADMISSION '
                                                               f'status={status} reason={reason} '))
                            self.assertIn('child_started=false', message)
                            clean.assert_not_called()
                        home.assert_not_called()
                        text = self.log.read_text(encoding='ascii')
                        records = [json.loads(line) for line in text.splitlines()]
                        persisted = records[-1]
                        attempt = persisted['attempt_id']
                        self.assertRegex(attempt, r'^[0-9a-f]{32}$')
                        expected.append((persisted, status, reason))
                        self.assert_log(*expected)
                        marker = f' attempt={attempt} audit_acknowledged=true'
                        log = self.wrapper_log(logger, 'info' if status == 'CLEAR' else 'warning')
                        self.assertIn(marker, log)
                        if message:
                            self.assertIn(marker, message)
                        for secret in (CANARY, TAG, ORIGIN, str(self.root), 'synthetic-child', 'SYNTHETIC_KEY'):
                            self.assertNotIn(secret, message + log + text)
                        self.assertEqual(capture_threads[-2:], [calling_thread, calling_thread])
                        self.assertIsNot(observe_threads[-1], calling_thread)
                        self.assertTrue(observe_threads[-1].daemon)
                        self.assertIs(self.verify.call_args.args[0], turn)
            finally:
                active.reset(token)
        self.assertEqual(len(capture_threads), 2 * len(expected))
        self.assertEqual(self.snapshot.call_count, len(expected))
        self.assertEqual(self.scratch_contents(), before)

    def test_wrapper_refuses_without_authority_and_passes_through_unrelated_route(self):
        routes, route_config, base, provider, logger, refusal = self.wrapper()
        before = self.scratch_contents()
        marker = self.root / 'profiles_run_elsewhere'
        task = {'target': 'worker', 'goal': CANARY}
        with patch.object(routes, '_clean_route', side_effect=_forbid) as clean, \
                patch.object(routes, '_profile_home', side_effect=_forbid) as home:
            for case, captures, reason in (
                    ('first_missing', [None], 'untrusted_caller'),
                    ('second_missing', [self.turn, None], 'audit_failed'),
                    ('second_host_isolated', [self.turn, replace(self.turn, host_isolated=True)], 'audit_failed'),
                    ('managed', [self.turn, self.turn], 'audit_failed'),
                    ('marker', [self.turn, self.turn], 'audit_failed')):
                with self.subTest(case=case):
                    self.capture.reset_mock()
                    self.capture.side_effect = captures
                    self.managed.return_value = case != 'managed'
                    if case == 'marker':
                        marker.write_text(CANARY, encoding='utf-8')
                    try:
                        with self.assertRaisesRegex(refusal, f'^Task 5: .*status=UNKNOWN reason={reason} '
                                                    r'child_started=false attempt=[0-9a-f]{32} '
                                                    'audit_acknowledged=false'):
                            routes._route_one(provider, base.schema, 5, task, route_config)
                    finally:
                        if case == 'marker':
                            marker.unlink()
                    self.assertEqual(self.capture.call_count, len(captures))
                    self.assertFalse(self.log.exists())
            home.assert_not_called()
            clean.assert_not_called()
        self.assert_no_authorized_io()
        self.capture.reset_mock()
        self.assertIs(provider.route_task({'target': 'other', 'goal': CANARY}, route_config), base.other)
        self.capture.assert_not_called()
        self.proxy.assert_not_called()
        self.assertRegex(self.wrapper_log(logger), r' status=PASSTHROUGH .*attempt=[0-9a-f]{1,32} '
                         'audit_acknowledged=false$')
        self.assertEqual(self.scratch_contents(), before)

    def test_native_clear_busy_and_listener_unknown_with_shared_budget_and_fixed_sources(self):
        (self.supervisor / 'config.yaml').write_text(CANARY, encoding='utf-8')
        (self.supervisor / 'auth.json').write_text(CANARY, encoding='utf-8')
        self.config.write_text(CONFIG + f'agent:\n  fixture: {CANARY}\n', encoding='utf-8')
        (self.worker / 'auth.json').write_text(json.dumps({'fixture-provider': CANARY}), encoding='utf-8')
        original_open = snapshot._Windows.open
        native_leaves = []

        def note_open(ops, parent, component, directory, budget, lifetime):
            if not directory:
                native_leaves.append((ops.stamp(parent, budget).path, component))
            return original_open(ops, parent, component, directory, budget, lifetime)

        self.enterContext(patch.object(snapshot._Windows, 'open', note_open))
        active = ContextVar('synthetic_turn', default=None)
        self.addCleanup(active.reset, active.set(self.turn))
        threads = []

        def capture():
            threads.append(threading.current_thread())
            return active.get()

        def observe(target, origin, deadline, cancelled):
            threads.append(threading.current_thread())
            return evidence, None if evidence['decision'] == 'UNKNOWN' else min(deadline, time.monotonic() + 0.75)

        self.capture.side_effect = capture
        self.observer.side_effect = observe
        rows = []
        for nested, evidence in ((False, _result('CLEAR', 'slot_available', 0, 1)),
                                 (True, _result('BUSY', 'all_slots_occupied', 1, 1)),
                                 (False, _result('UNKNOWN', 'listener_unverified'))):
            turn, parent = _turn(str(self.root), nested)
            token = active.set(turn)
            try:
                actual = wiring.assess_local_worker()
            finally:
                active.reset(token)
            self.assert_decision(actual, evidence, True)
            rows.append((actual, evidence['decision'], evidence['reason']))
            self.assertIs(self.verify.call_args.args[0], turn)
            self.root_calls.assert_called_with(home=turn.routing_home)
            self.assertIs(threads[-2], threading.current_thread())
            self.assertIsNot(threads[-1], threads[-2])
            self.assertTrue(threads[-1].daemon)
            self.assertEqual(parent is not None, nested)
            self.assertEqual(self.observer.call_args.args[:2], (TAG, ORIGIN))
            deadline, cancelled = self.observer.call_args.args[-2:]
            for adapter in (self.verify, self.managed, self.proxy, self.snapshot, self.write):
                kw = adapter.call_args.kwargs
                self.assertIs(kw['deadline'], deadline)
                self.assertIs(kw['cancelled'], cancelled)
            self.assertIs(type(cancelled), threading.Event)
            self.assertFalse(cancelled.is_set())
            self.assertIs(self.managed.call_args.kwargs['selector_absent'], True)
            self.assertIs(self.snapshot.call_args.kwargs['root'], self.write.call_args.kwargs['root'])
            self.assertEqual(self.snapshot.call_args.kwargs['worker'], str(self.worker))
        expected_leaves = {(str(self.root), 'profiles_run_elsewhere'), (str(self.worker), 'config.yaml')}
        expected_leaves |= {(str(home), name) for home in (self.root, self.worker)
                            for name in ('.env', '.op.env', 'auth.json')}
        self.assertEqual(set(native_leaves), expected_leaves)
        self.assertEqual(self.root_calls.call_count, len(rows))
        self.assertEqual(self.snapshot.call_count, len(rows))
        self.assert_log(*rows)

    def test_binding_rejections_audit_only_after_authority_verified(self):
        rows = []
        aliases = self.modules[SWITCH]._BUILTIN_DIRECT_ALIASES
        aliases[TAG] = object()
        rejected = wiring.assess_local_worker()
        self.assert_decision(rejected, _result('UNKNOWN', 'binding_unavailable'), True)
        rows.append((rejected, 'UNKNOWN', 'binding_unavailable'))
        aliases.clear()
        for config in (CONFIG.replace(TAG, 'Fixture-Provider:exact'),
                       CONFIG.replace(ORIGIN, 'https://remote.invalid'),
                       CONFIG + f'model_aliases:\n  {TAG}: fixture-other:exact\n'):
            self.config.write_text(config, encoding='utf-8')
            rejected = wiring.assess_local_worker()
            self.assert_decision(rejected, _result('UNKNOWN', 'binding_unavailable'), True)
            rows.append((rejected, 'UNKNOWN', 'binding_unavailable'))
        self.assertEqual(self.snapshot.call_count, len(rows))
        self.observer.assert_not_called()
        self.assert_log(*rows)

    def test_system_proxy_refuses_loopback_before_snapshot_or_observation(self):
        self.proxy.return_value = False
        actual = wiring.assess_local_worker()
        self.assert_decision(actual, _result('UNKNOWN', 'binding_unavailable'), True)
        deadline, cancelled = self.verify.call_args.kwargs['deadline'], self.verify.call_args.kwargs['cancelled']
        self.proxy.assert_called_once_with(deadline=deadline, cancelled=cancelled)
        self.snapshot.assert_not_called()
        self.observer.assert_not_called()
        self.write.assert_called_once_with(dict(status='UNKNOWN', reason='binding_unavailable',
                                                attempt_id=actual['attempt_id']),
                                           root=str(self.root), deadline=deadline, cancelled=cancelled)
        self.assert_log((actual, 'UNKNOWN', 'binding_unavailable'))

    def test_system_proxy_refusal_does_not_acknowledge_failed_audit(self):
        self.log.parent.rmdir()
        self.proxy.side_effect = PermissionError(CANARY)
        actual = wiring.assess_local_worker()
        self.assert_decision(actual, _result('UNKNOWN', 'audit_failed'), False)
        self.proxy.assert_called_once()
        self.snapshot.assert_not_called()
        self.observer.assert_not_called()
        self.write.assert_called_once()
        self.assertEqual(self.write.call_args.args[0],
                         dict(status='UNKNOWN', reason='binding_unavailable', attempt_id=actual['attempt_id']))
        self.assertFalse(self.log.exists())

    def test_timed_out_system_proxy_cleanup_cannot_start_late_operations(self):
        release = threading.Event()
        cleaned = threading.Event()
        threads = []

        def late(*, deadline, cancelled):
            threads.append(threading.current_thread())
            try:
                return release.wait(5)
            finally:
                cleaned.set()

        self.proxy.side_effect = late
        try:
            actual = wiring.assess_local_worker()
            self.assert_decision(actual, _result('UNKNOWN', 'assessment_timeout'), False)
            self.proxy.assert_called_once()
            self.assertTrue(self.proxy.call_args.kwargs['cancelled'].is_set())
            self.assertFalse(cleaned.is_set())
        finally:
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertTrue(cleaned.is_set())
        self.assertFalse(threads[0].is_alive())
        self.snapshot.assert_not_called()
        self.observer.assert_not_called()
        self.write.assert_not_called()
        self.assertFalse(self.log.exists())

    def test_managed_marker_and_lineage_refusals_do_not_probe_or_audit(self):
        for outcome in (False, None, PermissionError(CANARY)):
            self.managed.side_effect = outcome if isinstance(outcome, Exception) else None
            self.managed.return_value = outcome
            self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.assertEqual(self.managed.call_count, 3)
        self.managed.reset_mock(side_effect=True, return_value=True)
        self.managed.return_value = True
        marker = self.root / 'profiles_run_elsewhere'
        marker.write_text(CANARY, encoding='utf-8')
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.managed.assert_not_called()
        marker.unlink()
        turn, parent = _turn(str(self.root), nested=True)
        parent._active_children.clear()
        self.capture.return_value = turn
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.managed.assert_called_once()
        self.assert_no_authorized_io()
        self.assertFalse(self.log.exists())

    def test_cancelled_managed_callback_cannot_start_late_snapshot_or_log(self):
        def cancel(*, selector_absent, deadline, cancelled):
            cancelled.set()
            return True

        self.managed.side_effect = cancel
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'assessment_timeout'), False)
        self.managed.assert_called_once()
        self.assertTrue(self.managed.call_args.kwargs['cancelled'].is_set())
        self.assert_no_authorized_io()
        self.assertFalse(self.log.exists())

    def test_missing_log_directory_cannot_admit(self):
        routes, route_config, base, provider, logger, refusal = self.wrapper()
        self.log.parent.rmdir()
        with patch.object(routes, '_clean_route', side_effect=_forbid) as clean, \
                patch.object(routes, '_profile_home', side_effect=_forbid) as home:
            with self.assertRaisesRegex(refusal, r'^Task 6: .*status=UNKNOWN reason=audit_failed '
                                        r'child_started=false attempt=[0-9a-f]{32} '
                                        'audit_acknowledged=false'):
                routes._route_one(provider, base.schema, 6, {'goal': CANARY}, route_config)
            clean.assert_not_called()
            home.assert_not_called()
        self.observer.assert_called_once()
        self.write.assert_called_once()
        attempt = self.write.call_args.args[0]['attempt_id']
        self.assertIn(f' attempt={attempt} audit_acknowledged=false', self.wrapper_log(logger, 'warning'))
        self.assertFalse(self.log.exists())

    def test_denied_log_open_cannot_admit(self):
        audit = import_module('busy_guard.audit')
        denied = self.enterContext(patch.object(audit._AuditWindows, 'open_log',
                                                side_effect=PermissionError(CANARY)))
        self.assert_decision(wiring.assess_local_worker(), _result('UNKNOWN', 'audit_failed'), False)
        self.observer.assert_called_once()
        self.write.assert_called_once()
        denied.assert_called_once()
        self.assertFalse(self.log.exists())

    def test_stale_after_real_audit_is_corrected_using_same_root_and_budget(self):
        routes, route_config, base, provider, logger, refusal = self.wrapper()
        offset = 0.0
        coordinator = wiring.AdmissionCoordinator
        sink = self.write._mock_wraps

        def clock():
            return time.monotonic() + offset

        def write(record, **kw):
            nonlocal offset
            ack = sink(record, **kw)
            if record['status'] == 'CLEAR':
                offset = 1.0
            return ack

        self.enterContext(patch.object(wiring, 'AdmissionCoordinator',
                                       side_effect=lambda **kw: coordinator(clock=clock, **kw)))
        self.write.side_effect = write
        with patch.object(routes, '_clean_route', side_effect=_forbid) as clean, \
                patch.object(routes, '_profile_home', side_effect=_forbid) as home:
            with self.assertRaisesRegex(refusal, r'^Task 7: .*status=UNKNOWN reason=stale_sample '
                                        r'child_started=false attempt=[0-9a-f]{32} '
                                        'audit_acknowledged=true') as caught:
                routes._route_one(provider, base.schema, 7, {'target': 'worker', 'goal': CANARY}, route_config)
            clean.assert_not_called()
            home.assert_not_called()
        first, second = self.write.call_args_list
        for key in ('root', 'deadline', 'cancelled'):
            self.assertIs(first.kwargs[key], second.kwargs[key])
        self.root_calls.assert_called_once()
        record = first.args[0]
        marker = f" attempt={record['attempt_id']} audit_acknowledged=true"
        self.assertIn(marker, str(caught.exception))
        self.assertIn(marker, self.wrapper_log(logger, 'warning'))
        self.assert_log((record, 'CLEAR', 'slot_available'), (record, 'UNKNOWN', 'stale_sample'))
