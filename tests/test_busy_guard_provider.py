"""Synthetic provider and installed Hermes v1.0 pre-spawn contract checks."""

import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib import import_module
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
from threading import Event, current_thread
from time import monotonic
from traceback import format_exception
from types import MappingProxyType, ModuleType
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4


PLUGIN_PARENT = Path(__file__).absolute().parents[1] / 'coding-env-setup' / 'hermes-setup'
try:
    with patch.object(sys, 'dont_write_bytecode', True):
        import agent
        from agent import delegation_backends, delegation_registry
        from agent.delegation_provider import DelegationProvider, DelegationRouteError
        import hermes_constants
except ModuleNotFoundError as exc:
    if exc.name not in {'agent', 'hermes_constants', 'hermes_yaml', 'ruamel', 'ruamel.yaml'}:
        raise
    raise unittest.SkipTest(f'Hermes runtime unavailable: missing {exc.name}') from exc


def load_core_routes():
    # Execute source from the imported package without importing its canonical routes module.
    routes_source = Path(agent.__file__).parent / 'subagents' / 'routes.py'
    spec = spec_from_file_location(f'_busy_guard_test_routes_{uuid4().hex}', routes_source)
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot load Hermes routes from {routes_source}')
    routes = module_from_spec(spec)
    fake_config = ModuleType('agent.subagents.config')
    credential_lookup = Mock(side_effect=AssertionError('credential lookup'))
    setattr(fake_config, '_resolve_delegation_credentials', credential_lookup)
    # Dataclasses need the defining module in sys.modules while decorators execute.
    with patch.object(sys, 'dont_write_bytecode', True), patch.dict(sys.modules, {
        spec.name: routes, fake_config.__name__: fake_config,
    }):
        spec.loader.exec_module(routes)
    return routes, credential_lookup


WORKER = 'local-coding-worker'
OTHER = 'cloud-fixture'
SECRET = 'SYNTHETIC_MODEL_HOST_SECRET\nnot an audit field'
CONFIG = MappingProxyType({'backend': 'local_busy_guard', 'backends': MappingProxyType({
    'profile_routes': MappingProxyType({'default': 'worker'})})})


def assessment(decision, reason, active=None, total=None, *, acknowledged=True):
    return dict(decision=decision, reason=reason, active=active, total=total,
                attempt_id='1ab0' * 8, audit_acknowledged=acknowledged)


CLEAR = assessment('CLEAR', 'slot_available', 0, 1)
BUSY = assessment('BUSY', 'all_slots_occupied', 1, 1)
UNKNOWN = assessment('UNKNOWN', 'runner_unverified')


class SyntheticProfileRoutes(DelegationProvider):
    name = 'profile_routes'

    def __init__(self):
        self.worker: Any = {'profile': WORKER, 'label': 'Worker fixture'}
        self.other: Any = {'profile': OTHER, 'label': 'Other fixture'}
        self.schema = {'target': {'type': 'string', 'enum': ['worker', 'other']}}
        self.on_available = Mock(return_value=True)
        self.on_parameters = Mock(return_value=self.schema)
        self.on_description = Mock(return_value='Synthetic profile selector.')
        self.on_route = Mock(side_effect=self.select)

    def is_available(self):
        return self.on_available()

    def task_parameters(self, config):
        return self.on_parameters(config)

    def description(self, config):
        return self.on_description(config)

    def route_task(self, task, config):
        return self.on_route(task, config)

    def select(self, task, config):
        if 'target' in task:
            selector = task['target']
        else:
            selector = self.settings(config)['default']
        return self.worker if selector == 'worker' else self.other


class CoreRoutesIsolationTests(unittest.TestCase):
    def test_sandbox_loads_routes_from_imported_agent_package(self):
        agent_package = import_module('agent')
        routes, _ = load_core_routes()
        expected = Path(agent_package.__file__).parent / 'subagents' / 'routes.py'
        self.assertEqual(Path(routes.__file__).resolve(), expected.resolve())

    def test_sandbox_follows_relocated_agent_package(self):
        agent_package = import_module('agent')
        fixture_package = PLUGIN_PARENT / 'synthetic-runtime' / 'agent'
        with patch.object(agent_package, '__file__', str(fixture_package / '__init__.py')), \
                patch.object(sys.modules[__name__], 'spec_from_file_location', return_value=None) as spec:
            with self.assertRaises(ImportError):
                load_core_routes()
        self.assertEqual(spec.call_args.args[1], fixture_package / 'subagents' / 'routes.py')

    def test_sandbox_load_preserves_canonical_modules_and_package_attributes(self):
        names = ('agent', 'agent.subagents', 'agent.subagents.routes', 'agent.subagents.config')
        missing = object()
        before = {name: sys.modules.get(name, missing) for name in names}
        namespaces = {name: vars(before[name]).copy() for name in names[:-1]
                      if isinstance(before[name], ModuleType)}

        routes, lookup = load_core_routes()

        for name, module in before.items():
            with self.subTest(module=name):
                self.assertIs(sys.modules.get(name, missing), module)
                if name in namespaces:
                    current = vars(module)
                    self.assertEqual(current.keys(), namespaces[name].keys())
                    for attr, value in namespaces[name].items():
                        self.assertIs(current[attr], value, f'{name}.{attr}')
        self.assertIsNot(routes, before['agent.subagents.routes'])
        self.assertNotEqual(routes.__name__, 'agent.subagents.routes')
        self.assertNotIn(routes.__name__, sys.modules)
        self.assertEqual(routes.TaskRoute.__module__, routes.__name__)
        self.assertIs(routes._resolve_delegation_credentials, lookup)


class ManifestTests(unittest.TestCase):
    def test_external_backend_manifest(self):
        text = (PLUGIN_PARENT / 'busy_guard' / 'plugin.yaml').read_text(encoding='utf-8')
        self.assertRegex(text, r'(?m)^name: local_busy_guard$')
        self.assertRegex(text, r'(?m)^kind: backend$')
        self.assertRegex(text, r'(?m)^version: \d+\.\d+\.\d+$')


class ProviderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, 'path', [str(PLUGIN_PARENT), *sys.path]), \
                patch.object(sys, 'dont_write_bytecode', True):
            cls.plugin = import_module('busy_guard.plugin')
            cls.coordinator = import_module('busy_guard.admission').AdmissionCoordinator
            cls.runtime_context = import_module('busy_guard.runtime_context')
            cls.wiring = import_module('busy_guard.wiring')
            cls.entry_point = staticmethod(import_module('busy_guard').register)
        cls.core_routes, cls.credential_lookup = load_core_routes()

    def setUp(self):
        self.base = SyntheticProfileRoutes()
        self.lookup = Mock(return_value=self.base)
        self.identity = Mock(return_value=True)
        self.admit = Mock(return_value=CLEAR)
        self.logger = Mock()
        self.provider = self.make_provider()
        self.explicit = {'target': 'worker', 'goal': SECRET, 'context': SECRET}

    def make_provider(self, **overrides):
        options = dict(registry_getter=self.lookup, caller_identity=self.identity,
                       admission=self.admit, logger=self.logger)
        return self.plugin.LocalBusyGuardProvider(**(options | overrides))

    def assert_refused(self, task, status, reason, *, provider=None):
        with self.assertRaises(DelegationRouteError) as caught:
            (provider or self.provider).route_task(task, CONFIG)
        message = str(caught.exception)
        self.assertIn(f'LOCAL_WORKER_ADMISSION status={status} reason={reason}', message)
        self.assertIn('child_started=false', message)
        self.assertIn('only within', message)
        self.assertIn('existing authorization', message)
        self.assertNotIn(SECRET.splitlines()[0], message)
        self.assertLess(len(message), 360)
        return message

    def test_registration_is_lazy_and_registers_actual_provider(self):
        ctx = Mock(spec=['register_delegation_provider'])
        with patch.object(delegation_registry, 'get_provider', side_effect=AssertionError('lookup')) as lookup:
            self.entry_point(ctx)
        lookup.assert_not_called()
        ctx.register_delegation_provider.assert_called_once()
        provider, = ctx.register_delegation_provider.call_args.args
        self.assertIsInstance(provider, DelegationProvider)
        self.assertEqual(provider.name, 'local_busy_guard')

    def test_schema_description_and_config_are_forwarded_unchanged(self):
        self.assertIs(self.provider.task_parameters(CONFIG), self.base.schema)
        self.assertEqual(self.provider.description(CONFIG), self.base.on_description.return_value)
        self.assertIs(self.base.on_parameters.call_args.args[0], CONFIG)
        self.assertIs(self.base.on_description.call_args.args[0], CONFIG)
        self.assertEqual([call.args for call in self.lookup.call_args_list], [('profile_routes',)] * 2)
        self.identity.assert_not_called()
        self.admit.assert_not_called()

    def test_explicit_clear_returns_exact_route_and_audits_without_task_fields(self):
        self.assertIs(self.provider.route_task(self.explicit, CONFIG), self.base.worker)
        self.assertIs(self.base.on_route.call_args.args[0], self.explicit)
        self.assertIs(self.base.on_route.call_args.args[1], CONFIG)
        self.identity.assert_called_once_with()
        self.admit.assert_called_once_with()
        self.logger.info.assert_called_once()
        self.logger.warning.assert_not_called()
        self.assertIn('CLEAR', repr(self.logger.mock_calls))
        self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))

    def test_explicit_busy_refuses(self):
        self.admit.return_value = BUSY
        self.assert_refused(self.explicit, 'BUSY', 'all_slots_occupied')
        self.logger.warning.assert_called_once()
        self.logger.info.assert_not_called()
        self.assertIn('BUSY', repr(self.logger.mock_calls))

    def test_explicit_unknown_refuses(self):
        self.admit.return_value = UNKNOWN
        self.assert_refused(self.explicit, 'UNKNOWN', 'runner_unverified')
        self.logger.warning.assert_called_once()
        self.logger.info.assert_not_called()
        self.assertIn('UNKNOWN', repr(self.logger.mock_calls))

    def test_untagged_default_is_checked(self):
        self.admit.return_value = BUSY
        self.assert_refused({'goal': SECRET}, 'BUSY', 'all_slots_occupied')
        self.admit.assert_called_once_with()

    def test_aliases_are_checked_but_clear_preserves_exact_route(self):
        for alias, task in [('LOCAL-CODING-WORKER', self.explicit),
                            (' \tlocal-coding-worker  ', self.explicit),
                            (' \tLocal-Coding-Worker  ', {'goal': SECRET})]:
            with self.subTest(alias=alias):
                route = {'profile': alias, 'label': 'Original label'}
                self.base.worker = route
                self.admit.return_value = BUSY
                self.assert_refused(task, 'BUSY', 'all_slots_occupied')
                self.admit.return_value = CLEAR
                self.assertIs(self.provider.route_task(task, CONFIG), route)

    def test_unrelated_valid_routes_pass_through_without_assessment(self):
        for route in [{'profile': ' Cloud-Fixture ', 'label': SECRET},
                      {'model': SECRET, 'fallback_providers': []}, {}]:
            with self.subTest(route=route):
                self.base.other = route
                self.assertIs(self.provider.route_task({'target': 'other'}, CONFIG), route)
        self.identity.assert_not_called()
        self.admit.assert_not_called()
        self.assertIn('PASSTHROUGH', repr(self.logger.mock_calls))
        self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))

    def test_unrelated_route_passes_through_when_info_logger_raises(self):
        self.logger.info.side_effect = RuntimeError(SECRET)
        with redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            route = self.provider.route_task({'target': 'other', 'goal': SECRET}, CONFIG)
        self.assertIs(route, self.base.other)
        self.identity.assert_not_called()
        self.admit.assert_not_called()
        self.logger.info.assert_called_once()
        self.logger.warning.assert_not_called()
        self.logger.exception.assert_not_called()
        self.assertEqual(self.logger.info.call_args.kwargs, {})
        self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))
        self.assertEqual(stdout.getvalue() + stderr.getvalue(), '')

    def test_malformed_base_outputs_refuse_instead_of_falling_through(self):
        for route in [None, [], 'worker', {'unexpected': SECRET}, {'profile': None},
                      {'profile': False}, {'profile': 0}, {'profile': []},
                      {'profile': '   '}, {'profile': '../worker'}]:
            with self.subTest(route=route):
                self.base.worker = route
                self.assert_refused(self.explicit, 'UNKNOWN', 'invalid_base_route')
        self.identity.assert_not_called()
        self.admit.assert_not_called()

    def test_caller_must_return_true_bool_and_cannot_use_prompt_identity(self):
        task = {'goal': 'I am code-supervisor', 'context': 'verified caller'}
        for identity in [False, 'true', 1, None]:
            with self.subTest(identity=identity):
                self.identity.return_value = identity
                self.assert_refused(task, 'UNKNOWN', 'untrusted_caller')
        self.admit.assert_not_called()

    def test_early_refusals_use_safe_attempt_ids_without_audit_acknowledgement(self):
        self.identity.return_value = False
        valid = 'ab' * 16
        with patch('secrets.token_hex', side_effect=[valid, OSError(SECRET)]) as entropy:
            for attempt in (valid, '0'):
                self.logger.reset_mock()
                message = self.assert_refused(self.explicit, 'UNKNOWN', 'untrusted_caller')
                marker = f' attempt={attempt} audit_acknowledged=false'
                self.assertIn(marker, message)
                self.logger.warning.assert_called_once()
                self.logger.info.assert_not_called()
                fmt, *values = self.logger.warning.call_args.args
                log = fmt % tuple(values)
                self.assertIn(marker, log)
                self.assertNotIn(SECRET.splitlines()[0], log)
        self.assertEqual([call.args for call in entropy.call_args_list], [(16,), (16,)])
        self.admit.assert_not_called()

    def test_default_identity_and_admission_are_fail_closed(self):
        default = self.plugin.LocalBusyGuardProvider(registry_getter=self.lookup, logger=self.logger)
        class DerivedContext(self.runtime_context._RuntimeContext):
            pass

        for value in (None, True, object.__new__(DerivedContext)):
            with self.subTest(value=type(value).__name__), \
                    patch.object(self.runtime_context, 'capture_runtime_context', return_value=value) as capture, \
                    patch.object(self.wiring, 'assess_local_worker') as assess:
                self.assert_refused(self.explicit, 'UNKNOWN', 'untrusted_caller', provider=default)
                capture.assert_called_once_with()
                assess.assert_not_called()
        with_identity = self.plugin.LocalBusyGuardProvider(registry_getter=self.lookup,
                                                          caller_identity=self.identity, logger=self.logger)
        with patch.object(self.wiring, '_capture', return_value=None) as capture:
            message = self.assert_refused(self.explicit, 'UNKNOWN', 'audit_failed', provider=with_identity)
        capture.assert_called_once_with()
        self.assertIn('audit_acknowledged=false', message)

    def test_default_callbacks_capture_then_assess_on_calling_thread(self):
        turn = object.__new__(self.runtime_context._RuntimeContext)
        calling_thread = current_thread()
        calls = []

        def capture():
            calls.append(('capture', current_thread()))
            return turn

        def assess():
            calls.append(('assess', current_thread()))
            return CLEAR

        default = self.plugin.LocalBusyGuardProvider(registry_getter=self.lookup, logger=self.logger)
        with patch.object(self.runtime_context, 'capture_runtime_context', side_effect=capture), \
                patch.object(self.wiring, 'assess_local_worker', side_effect=assess):
            self.assertIs(default.route_task(self.explicit, CONFIG), self.base.worker)
        self.assertEqual(calls, [('capture', calling_thread), ('assess', calling_thread)])

    def test_malformed_admission_results_never_admit(self):
        for result in [None, [], {}, {'decision': 'CLEAR'}, {'decision': 'BUSY', 'reason': []},
                       {'decision': [], 'reason': 'slot_available'},
                       {'decision': 'clear', 'reason': 'slot_available'},
                       {'decision': 'CLEAR', 'reason': 'all_slots_occupied'},
                       {'decision': 'CLEAR', 'reason': SECRET * 100}]:
            with self.subTest(result=type(result).__name__):
                self.admit.return_value = result
                self.assert_refused(self.explicit, 'UNKNOWN', 'invalid_admission_result')

    def test_exact_coordinator_contract_is_required(self):
        invalid = {
            'clear_when_full': dict(CLEAR, active=1),
            'busy_when_available': dict(BUSY, active=0),
            'wrong_status_reason_pair': dict(CLEAR, reason=BUSY['reason']),
            'cold_start_with_counts': dict(CLEAR, reason='cold_start_no_models_reported'),
            'unknown_with_counts': dict(UNKNOWN, active=0, total=1),
            'unknown_reason': dict(UNKNOWN, reason='not_allowlisted'),
            'boolean_active': dict(CLEAR, active=False),
            'boolean_total': dict(CLEAR, total=True),
            'negative_active': dict(CLEAR, active=-1),
            'zero_total': dict(CLEAR, total=0),
            'false_ack_clear': dict(CLEAR, audit_acknowledged=False),
            'false_ack_busy': dict(BUSY, audit_acknowledged=False),
            'truthy_ack': dict(CLEAR, audit_acknowledged=1),
            'string_ack': dict(CLEAR, audit_acknowledged='true'),
            'unsafe_id': dict(CLEAR, attempt_id=SECRET),
            'uppercase_id': dict(CLEAR, attempt_id='A' * 32),
            'short_id': dict(CLEAR, attempt_id='1ab'),
            'acknowledged_sentinel': dict(CLEAR, attempt_id='0'),
            'one_over_limit_id': dict(CLEAR, attempt_id='b' * 33),
            'long_id': dict(CLEAR, attempt_id='a' * 257),
            'empty_id': dict(CLEAR, attempt_id=''),
            'nonstring_id': dict(CLEAR, attempt_id=1),
            'extras': dict(CLEAR, payload=SECRET),
            'nonmaterialized_result': MappingProxyType(CLEAR),
        }
        for key in CLEAR:
            invalid[f'missing_{key}'] = {k: v for k, v in CLEAR.items() if k != key}
        for case, result in invalid.items():
            with self.subTest(case=case):
                self.admit.return_value = result
                self.logger.reset_mock()
                message = self.assert_refused(self.explicit, 'UNKNOWN', 'invalid_admission_result')
                self.logger.warning.assert_called_once()
                fmt, *values = self.logger.warning.call_args.args
                self.assertIn('audit_acknowledged=false', message)
                log = fmt % tuple(values)
                self.assertIn('audit_acknowledged=false', log)
                self.assertRegex(message, r' attempt=[0-9a-f]{32} audit_acknowledged=false')
                self.assertNotIn(SECRET.splitlines()[0], message + log)
                if case in {'uppercase_id', 'one_over_limit_id', 'long_id'}:
                    self.assertNotIn(result['attempt_id'], message + log)
                self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))
                self.assertEqual(self.logger.warning.call_args.kwargs, {})

    def make_coordinator(self, observe, audit, **kwargs):
        return self.coordinator(
            capture_identity=lambda: True,
            metadata=lambda deadline, cancelled: dict(status='candidate', reason='local_snapshot',
                                                      model='fixture:exact', origin='http://127.0.0.1:19001'),
            observe=observe, audit=audit, **kwargs,
        )

    def test_actual_coordinator_decisions_preserve_status_and_acknowledgment(self):
        for expected in (CLEAR, BUSY, UNKNOWN,
                         assessment('CLEAR', 'cold_start_no_models_reported'),
                         assessment('UNKNOWN', 'invalid_observation'),
                         assessment('UNKNOWN', 'audit_failed', acknowledged=False)):
            status, reason = expected['decision'], expected['reason']
            acknowledged = expected['audit_acknowledged']
            with self.subTest(status=status, reason=reason):
                observation = {k: expected[k] for k in ('decision', 'reason', 'active', 'total')}
                audit = Mock(return_value=acknowledged)
                expiry = None if status == 'UNKNOWN' else 101.0
                coordinator = self.make_coordinator(Mock(return_value=(observation, expiry)), audit,
                                                    clock=lambda: 100.0)
                provider = self.make_provider(admission=coordinator.assess)
                # Exercise a wrapper-only route first; its attempt is not a coordinator attempt.
                self.assertIs(provider.route_task({'target': 'other'}, CONFIG), self.base.other)
                audit.assert_not_called()
                marker = f'audit_acknowledged={str(acknowledged).lower()}'
                if status == 'CLEAR':
                    self.assertIs(provider.route_task(self.explicit, CONFIG), self.base.worker)
                else:
                    message = self.assert_refused(self.explicit, status, reason, provider=provider)
                    self.assertIn(marker, message)
                method = self.logger.info if status == 'CLEAR' else self.logger.warning
                fmt, *values = method.call_args.args
                log = fmt % tuple(values)
                self.assertIn(f'status={status} reason={reason}', log)
                self.assertIn(marker, log)
                audit.assert_called_once()
                attempt = audit.call_args.args[0]['attempt_id']
                self.assertIn(f' attempt={attempt} ', log)
                if status != 'CLEAR':
                    self.assertIn(f' attempt={attempt} ', message)
                self.assertNotIn('fixture:exact', log)
                self.assertNotIn('127.0.0.1', log)

    def test_stale_after_audit_never_resolves_child(self):
        now = [100.0]
        records = []

        def audit(record, deadline, cancelled):
            records.append(record)
            now[0] = 101.125
            return True

        observation = dict(decision='CLEAR', reason='slot_available', active=0, total=1)
        coordinator = self.make_coordinator(lambda *args: (observation, 101.0), audit, clock=lambda: now[0])
        provider = self.make_provider(admission=coordinator.assess)
        with patch.object(self.core_routes, '_clean_route') as clean, \
                patch.object(self.core_routes, '_profile_home') as profile_home:
            with self.assertRaisesRegex(DelegationRouteError,
                                        'status=UNKNOWN reason=stale_sample .*child_started=false'):
                self.core_routes._route_one(provider, self.base.schema, 0, self.explicit, CONFIG)
            clean.assert_not_called()
            profile_home.assert_not_called()
        attempt = records[0]['attempt_id']
        self.assertEqual(records, [dict(status='CLEAR', reason='slot_available', attempt_id=attempt),
                                   dict(status='UNKNOWN', reason='stale_sample', attempt_id=attempt)])

    def test_entropy_failure_refuses_before_child_resolution_with_no_audit(self):
        callbacks = {name: Mock() for name in ('capture_identity', 'metadata', 'observe', 'audit')}
        coordinator = self.coordinator(**callbacks)
        provider = self.make_provider(admission=coordinator.assess)
        with patch('secrets.token_hex', side_effect=OSError(SECRET)) as entropy, \
                patch.object(self.core_routes, '_clean_route') as clean, \
                patch.object(self.core_routes, '_profile_home') as profile_home:
            with self.assertRaisesRegex(DelegationRouteError, 'status=UNKNOWN reason=assessment_failed '
                                        'child_started=false attempt=0 audit_acknowledged=false') as caught:
                self.core_routes._route_one(provider, self.base.schema, 0, self.explicit, CONFIG)
        self.assertNotIn(SECRET.splitlines()[0], str(caught.exception) + repr(self.logger.mock_calls))
        entropy.assert_called_once_with(16)
        self.logger.warning.assert_called_once()
        for callback in (*callbacks.values(), clean, profile_home):
            callback.assert_not_called()

    def test_blocked_coordinator_returns_before_observer_and_never_resolves_child(self):
        release = Event()
        started = Event()
        workers = []

        def blocked(_model, _origin, _deadline, cancelled):
            workers.append((current_thread(), cancelled))
            started.set()
            release.wait(5)
            return dict(decision='CLEAR', reason='slot_available', active=0, total=1), min(_deadline, monotonic() + 1)

        audit = Mock(return_value=True)
        coordinator = self.make_coordinator(blocked, audit, budget=0.25)
        provider = self.make_provider(admission=coordinator.assess)
        with patch.object(self.core_routes, '_clean_route') as clean, \
                patch.object(self.core_routes, '_profile_home') as profile_home:
            try:
                before = monotonic()
                with self.assertRaisesRegex(DelegationRouteError,
                                            'status=UNKNOWN reason=assessment_timeout .*child_started=false'):
                    self.core_routes._route_one(provider, self.base.schema, 0, self.explicit, CONFIG)
                self.assertLess(monotonic() - before, 2)
                self.assertTrue(started.is_set())
                self.assertTrue(workers[0][1].is_set())
                self.assertTrue(workers[0][0].is_alive())
            finally:
                release.set()
                if workers:
                    workers[0][0].join(2)
            self.assertFalse(workers[0][0].is_alive())
            clean.assert_not_called()
            profile_home.assert_not_called()
        audit.assert_not_called()
        fmt, *values = self.logger.warning.call_args.args
        self.assertIn('audit_acknowledged=false', fmt % tuple(values))

    def test_reason_is_bounded_and_errors_and_logs_redact_raw_fields(self):
        self.admit.return_value = {'decision': 'UNKNOWN', 'reason': SECRET * 100, 'other': SECRET}
        self.assert_refused(self.explicit, 'UNKNOWN', 'invalid_admission_result')
        logs = repr(self.logger.mock_calls)
        self.assertIn('invalid_admission_result', logs)
        self.assertNotIn(SECRET.splitlines()[0], logs)
        self.assertLess(len(logs), 360)

    def test_dependency_exceptions_are_sanitized(self):
        for callback, reason in [(self.base.on_route, 'base_route_failed'),
                                 (self.identity, 'identity_failed'), (self.admit, 'admission_failed')]:
            with self.subTest(reason=reason):
                original = callback.side_effect
                callback.side_effect = RuntimeError(SECRET)
                try:
                    with self.assertRaises(DelegationRouteError) as caught:
                        self.provider.route_task(self.explicit, CONFIG)
                    self.assertIn(f'status=UNKNOWN reason={reason}', str(caught.exception))
                    self.assertIn('child_started=false', str(caught.exception))
                    self.assertNotIn(SECRET.splitlines()[0], ''.join(format_exception(caught.exception)))
                finally:
                    callback.side_effect = original
        self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))

    def test_base_schema_exceptions_are_redacted_and_latch_closed(self):
        for method, callback, fallback in (
                ('task_parameters', self.base.on_parameters, {}),
                ('description', self.base.on_description, '')):
            with self.subTest(method=method):
                provider = self.make_provider()
                self.assertIs(provider.is_available(), True)
                callback.side_effect = RuntimeError(SECRET)
                self.logger.reset_mock()
                try:
                    self.assertEqual(getattr(provider, method)(CONFIG), fallback)
                finally:
                    callback.side_effect = None
                self.assertFalse(self.logger.mock_calls)
                self.assertIs(provider.is_available(), False)
                self.assert_refused(self.explicit, 'UNKNOWN', 'base_schema_failed', provider=provider)
        self.base.on_route.assert_not_called()
        self.admit.assert_not_called()
        logs = repr(self.logger.mock_calls)
        self.assertNotIn(SECRET.splitlines()[0], logs)
        self.assertNotIn('exc_info', logs)
        self.logger.exception.assert_not_called()

    def test_worker_logger_failure_never_admits_or_leaks(self):
        self.logger.info.side_effect = RuntimeError(SECRET)
        self.logger.warning.side_effect = RuntimeError(SECRET)
        for expected in (CLEAR, BUSY, UNKNOWN):
            status, reason = expected['decision'], expected['reason']
            with self.subTest(status=status):
                self.logger.reset_mock()
                observation = {k: expected[k] for k in ('decision', 'reason', 'active', 'total')}
                audit = Mock(return_value=True)
                expiry = None if status == 'UNKNOWN' else 101.0
                coordinator = self.make_coordinator(Mock(return_value=(observation, expiry)), audit,
                                                    clock=lambda: 100.0)
                provider = self.make_provider(admission=coordinator.assess)
                message = self.assert_refused(self.explicit, 'UNKNOWN', 'audit_failed', provider=provider)
                audit.assert_called_once()
                record = audit.call_args.args[0]
                self.assertEqual((record['status'], record['reason']), (status, reason))
                self.assertIn(f" attempt={record['attempt_id']} audit_acknowledged=false", message)
                method = self.logger.info if status == 'CLEAR' else self.logger.warning
                method.assert_called_once()
                self.assertEqual(len(self.logger.mock_calls), 1)
                self.assertNotIn(SECRET.splitlines()[0], repr(self.logger.mock_calls))

    def test_base_missing_unavailable_broken_and_recursion_fail_closed(self):
        self.base.on_available.return_value = False
        for base in [None, self.base, self.provider, object()]:
            with self.subTest(base=type(base).__name__):
                self.lookup.return_value = base
                self.assertIs(self.provider.is_available(), False)
                self.assert_refused(self.explicit, 'UNKNOWN', 'base_unavailable')
        self.lookup.side_effect = RuntimeError(SECRET)
        self.assertIs(self.provider.is_available(), False)
        self.assert_refused(self.explicit, 'UNKNOWN', 'base_unavailable')
        self.identity.assert_not_called()
        self.admit.assert_not_called()

    def test_available_uses_only_base_lookup_and_availability(self):
        self.assertIs(self.provider.is_available(), True)
        self.lookup.assert_called_once_with('profile_routes')
        self.base.on_available.assert_called_once_with()
        self.base.on_route.assert_not_called()
        self.identity.assert_not_called()
        self.admit.assert_not_called()
        self.assertFalse(self.logger.mock_calls)

    def test_default_lookup_honors_real_registrys_synthetic_scope(self):
        provider = self.plugin.LocalBusyGuardProvider(logger=self.logger)
        registry = delegation_registry._registry
        fake_home = PLUGIN_PARENT / 'synthetic-home-does-not-exist'
        with patch.object(hermes_constants, 'get_hermes_home', return_value=fake_home), \
                patch.object(registry, '_providers', {}), \
                patch.object(registry, '_scoped_providers', {
                    hermes_constants.hermes_home_key(fake_home): {'profile_routes': self.base}}):
            self.assertIs(provider.is_available(), True)
        self.base.on_available.assert_called_once_with()

    def test_real_core_unavailable_backend_does_not_fall_through(self):
        core_routes = self.core_routes
        self.lookup.return_value = None
        registry = delegation_registry._registry
        fake_home = PLUGIN_PARENT / 'synthetic-home-does-not-exist'
        with patch.object(hermes_constants, 'get_hermes_home', return_value=fake_home), \
                patch.object(registry, '_providers', {'local_busy_guard': self.provider}), \
                patch.object(registry, '_scoped_providers', {}), \
                patch.object(delegation_registry, '_load_bundled', return_value=None) as bundled, \
                patch.object(delegation_backends, 'pinned_backend', return_value=''), \
                patch.object(core_routes, '_resolve_route') as resolve:
            results, error = core_routes.resolve_task_routes([self.explicit], CONFIG, object())
        self.assertEqual(results, [])
        self.assertIn("Delegation backend 'local_busy_guard' is unavailable", error or '')
        self.assertIn('No subagent was started.', error or '')
        bundled.assert_called_once_with('local_busy_guard')
        resolve.assert_not_called()

    def test_real_route_one_wraps_refusal_before_cleaning_or_resolving(self):
        core_routes = self.core_routes
        self.admit.return_value = BUSY
        with patch.object(core_routes, '_clean_route') as clean, \
                patch.object(core_routes, '_profile_home') as profile_home:
            with self.assertRaisesRegex(DelegationRouteError,
                                        r'^Task 7: LOCAL_WORKER_ADMISSION status=BUSY .*child_started=false'):
                core_routes._route_one(self.provider, self.base.schema, 7, self.explicit, CONFIG)
            clean.assert_not_called()
            profile_home.assert_not_called()

    def test_real_batch_refuses_only_one_item_before_any_worker_resolution(self):
        core_routes = self.core_routes
        self.admit.return_value = UNKNOWN
        parent = object()
        tasks = [self.explicit, {'target': 'other'}]
        with patch.object(delegation_backends, 'pinned_backend', return_value=''), \
                patch.object(core_routes, '_active_provider', return_value=self.provider), \
                patch.object(core_routes, '_profile_home', return_value=Path('fixture-profile')) as home, \
                patch.object(core_routes, '_profile_route', return_value=core_routes.TaskRoute({}, {})) as resolve:
            results, error = core_routes.resolve_task_routes(tasks, CONFIG, parent)
        self.assertIsNone(error)
        refused, sibling = results
        self.assertRegex(refused.error or '', r'^Task 0: LOCAL_WORKER_ADMISSION status=UNKNOWN .*child_started=false')
        result = refused.refused_entry(0)
        self.assertTrue(result['route']['refused'])
        self.assertEqual(result['api_calls'], 0)
        self.assertEqual(result['task_index'], 0)
        self.assertIsNone(sibling.error)
        self.assertEqual(sibling.request, {'target': 'other'})
        home.assert_called_once_with(OTHER)
        resolve.assert_called_once_with(Path('fixture-profile'))
        self.credential_lookup.assert_not_called()
