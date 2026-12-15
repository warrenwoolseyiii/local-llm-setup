import builtins
import io
import os.path
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from contextvars import ContextVar
from dataclasses import FrozenInstanceError
from os import _Environ
from pathlib import Path, PureWindowsPath
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..',
                                'coding-env-setup', 'hermes-setup'))

from busy_guard.runtime_context import _capture_loaded_context, capture_runtime_context

CANARY = 'DO NOT EXPOSE: synthetic values only'
SUPERVISOR = r'C:\synthetic-private\supervisor'
COORDINATOR = r'C:\synthetic-private\coordinator'
HOST = 'SYNTHETIC_PLUGIN_HOST'
BACKEND = 'hermes_cli.config_backend'
LOADER = 'hermes_cli.env_loader'
WINDOWS_KEYS = ('ProgramFiles(x86)', 'CommonProgramFiles(x86)', 'Synthetic Étiquette')


def _select_synthetic_backend(module, environment, unsupported):
    # Model only the supplied get_config_backend selection branch. Other
    # branches (owner, selector, and bootstrap) are outside the proof.
    if (module._BOOTSTRAPPED is True and module._BOOTSTRAP_OWNER is None
            and 'HERMES_CONFIG_BACKEND' not in environment):
        return module._FILE_BACKEND
    return unsupported


class _Agent(SimpleNamespace):
    def __repr__(self):
        raise AssertionError(CANARY)


class _KeysOnly(dict):
    def __init__(self, forbidden, keys=('SYNTHETIC_TOKEN',)):
        super().__init__(dict.fromkeys(keys, CANARY))
        self._forbidden = forbidden

    def __getitem__(self, *args, **kwargs):
        return self._forbidden(*args, **kwargs)

    get = items = values = __getitem__


class RuntimeContextTests(unittest.TestCase):
    def setUp(self):
        self.forbidden = Mock(side_effect=AssertionError(CANARY))
        self.addCleanup(self.forbidden.assert_not_called)
        self.env = _KeysOnly(self.forbidden)
        self.thread = threading.current_thread()
        self.state = ContextVar('synthetic_turn')
        self.origin = ContextVar[object]('synthetic_origin', default='')
        self.frozen = ContextVar[object]('synthetic_runtime_config', default=None)
        self.agent = _Agent(_delegate_depth=0, persistence=SimpleNamespace(
            scope=SimpleNamespace(profile_dir=PureWindowsPath(SUPERVISOR))))
        self.defaults = dict(agent=self.agent, child=False, process=SUPERVISOR,
                             routing=SUPERVISOR, override=None, scope=None,
                             policy=None, provenance=())
        self.set_turn()
        self.modules = {}
        self.add_module('agent.subagent_lifecycle', get_active_subagent_parent=self.read('agent'))
        self.add_module('agent.delegation_context', is_delegated_child_context=self.read('child'))
        self.add_module('agent.turn_facade', _FORK_ORIGIN=self.origin)
        self.add_module('hermes_cli.plugin_isolation', HOST_PROCESS_ENV=HOST)
        self.add_module('hermes_constants', get_process_hermes_home=self.read('process'),
                        get_routing_process_hermes_home=self.read('routing'),
                        get_hermes_home_override=self.read('override'),
                        get_profile_dir=self.forbidden, get_default_hermes_root=self.forbidden)
        self.add_module('agent.secret_scope', current_secret_scope_home=self.read('scope'),
                        hydrate=self.forbidden, get_secret=self.forbidden)
        self.add_module('agent.safe_worker_policy', _current_policy=self.read('policy'),
                        worker_config_snapshot=self.forbidden)
        self.add_module('hermes_cli.runtime_provider', _FROZEN_RUNTIME_CONFIG=self.frozen,
                        load_auth_pool=self.forbidden)
        file_backend = type('FileBackend', (), {'__module__': BACKEND, 'read': self.forbidden})
        self.add_module(BACKEND, _BOOTSTRAPPED=True, _BOOTSTRAP_OWNER=None,
                        FileBackend=file_backend, _FILE_BACKEND=file_backend(),
                        get_config_backend=self.forbidden, bootstrap=self.forbidden,
                        load_config=self.forbidden)
        self.add_module(LOADER, source_supplied_names=self.read('provenance'),
                        load_env=self.forbidden, load_secret_sources=self.forbidden)

    def set_turn(self, **facts):
        self.state.set(self.defaults | facts)

    def add_module(self, name, **attrs):
        module = ModuleType(name)
        module.__dict__.update(attrs, __getattr__=self.forbidden)
        self.modules[name] = module

    def read(self, name):
        def read():
            self.assertIs(threading.current_thread(), self.thread)
            result = self.state.get()[name]
            if isinstance(result, Exception):
                raise result
            return result
        return read

    def capture(self, *, ambient=False):
        # Patch only across capture; importing and unittest discovery are outside this guard.
        with patch.object(Path, 'resolve', self.forbidden), patch.object(Path, 'stat', self.forbidden), \
                patch.object(Path, 'open', self.forbidden), patch.object(builtins, 'open', self.forbidden), \
                patch.object(io, 'open', self.forbidden), \
                patch.object(builtins, '__import__', self.forbidden):
            if ambient:
                return capture_runtime_context()
            return _capture_loaded_context(self.modules, environment_keys=self.env.keys)

    def test_direct_capture_is_immutable_redacted_and_keys_only(self):
        context = self.capture()
        self.assertIsNotNone(context)
        self.assertIs(context.active_agent, self.agent)
        self.assertEqual((context.process_home, context.routing_home, context.effective_home,
                          context.scoped_home), (SUPERVISOR,) * 4)
        self.assertIs(context.delegated_child, False)
        self.assertIs(context.detached, False)
        self.assertIs(context.in_process, True)
        self.assertIs(context.host_isolated, False)
        self.assertIs(context.backend_clear, True)
        self.assertIs(context.frozen_scope_clear, True)
        self.assertIs(context.source_cache_clear, True)
        self.assertEqual(context.environment_keys, ('SYNTHETIC_TOKEN',))
        for private in (CANARY, SUPERVISOR, 'SYNTHETIC_TOKEN'):
            self.assertNotIn(private, repr(context))
        with self.assertRaises((FrozenInstanceError, AttributeError)):
            context.effective_home = COORDINATOR
        self.set_turn(agent=None, scope=COORDINATOR)
        self.env.clear()
        self.frozen.set({})
        self.assertIs(context.active_agent, self.agent)
        self.assertEqual(context.scoped_home, SUPERVISOR)
        self.assertEqual(context.environment_keys, ('SYNTHETIC_TOKEN',))
        self.assertIs(context.frozen_scope_clear, True)

    def test_routed_capture_uses_routed_profile_not_child_persistence(self):
        child = _Agent(_delegate_depth=1, _delegate_profile_home=PureWindowsPath(SUPERVISOR),
                       persistence=SimpleNamespace(scope=SimpleNamespace(profile_dir=COORDINATOR)))
        self.set_turn(agent=child, child=True, process=COORDINATOR, routing=COORDINATOR,
                      override=SUPERVISOR, scope=SUPERVISOR)
        context = self.capture()
        self.assertIsNotNone(context)
        self.assertIs(context.active_agent, child)
        self.assertIs(context.delegated_child, True)
        self.assertEqual(context.process_home, COORDINATOR)
        self.assertEqual(context.routing_home, COORDINATOR)
        self.assertEqual(context.effective_home, SUPERVISOR)
        self.assertEqual(context.scoped_home, SUPERVISOR)
        for scope in (None, '', COORDINATOR, object()):
            with self.subTest(scope=scope):
                self.set_turn(agent=child, child=True, process=COORDINATOR, routing=COORDINATOR,
                              override=SUPERVISOR, scope=scope)
                self.assertIsNone(self.capture())
        self.set_turn(agent=child, child=True, process=COORDINATOR, routing=COORDINATOR,
                      override=COORDINATOR, scope=COORDINATOR)
        self.assertIsNone(self.capture())

    def test_windows_process_names_in_direct_and_nested_capture(self):
        self.env = _KeysOnly(self.forbidden, WINDOWS_KEYS)
        child = _Agent(_delegate_depth=1, _delegate_profile_home=SUPERVISOR)
        turns = ({}, dict(agent=child, child=True, process=COORDINATOR, routing=COORDINATOR,
                          override=SUPERVISOR, scope=SUPERVISOR))
        for nested, turn in enumerate(turns):
            with self.subTest(nested=bool(nested)):
                self.set_turn(**turn)
                context = self.capture()
                self.assertIsNotNone(context)
                self.assertIs(context.delegated_child, bool(nested))
                self.assertEqual(context.environment_keys, WINDOWS_KEYS)
                for private in (*WINDOWS_KEYS, CANARY):
                    self.assertNotIn(private, repr(context))

    def test_absent_or_conflicting_agent_and_home_facts(self):
        for facts in (dict(agent=None), dict(child=True), dict(child=0), dict(child=None),
                      dict(child='false'), dict(process=None), dict(routing=None),
                      dict(routing=COORDINATOR), dict(override=''), dict(override=SUPERVISOR),
                      dict(scope=COORDINATOR), dict(override=COORDINATOR, scope=COORDINATOR),
                      dict(agent=SimpleNamespace(_delegate_depth=False)),
                      dict(agent=SimpleNamespace(_delegate_depth=0))):
            with self.subTest(fields=tuple(facts)):
                self.set_turn(**facts)
                self.assertIsNone(self.capture())

    def test_detached_and_host_marker_even_when_value_empty(self):
        for origin in ('detached', object(), False, None, b'', type('Str', (str,), {})('')):
            with self.subTest(origin=origin):
                token = self.origin.set(origin)
                self.assertIsNone(self.capture())
                self.origin.reset(token)
        self.env[HOST.lower()] = ''
        self.assertIsNone(self.capture())

    def test_missing_modules_and_attributes_never_import_or_lazy_load(self):
        for name in tuple(self.modules):
            with self.subTest(module=name):
                module = self.modules.pop(name)
                self.assertIsNone(self.capture())
                self.modules[name] = module
        del self.modules['agent.safe_worker_policy']._current_policy
        self.assertIsNone(self.capture())

    def test_backend_proof_matches_supported_selection_without_calling_selector(self):
        module = self.modules[BACKEND]
        unsupported = object()
        self.assertIs(_select_synthetic_backend(module, self.env, unsupported), module._FILE_BACKEND)
        self.assertIsNotNone(self.capture())
        module._BOOTSTRAP_OWNER = object()
        self.assertIs(_select_synthetic_backend(module, self.env, unsupported), unsupported)
        self.assertIsNone(self.capture())
        module._BOOTSTRAP_OWNER = None
        for value in ('', CANARY):
            self.env['HERMES_CONFIG_BACKEND'] = value
            self.assertIs(_select_synthetic_backend(module, self.env, unsupported), unsupported)
            self.assertIsNone(self.capture())

    def test_backend_rejects_missing_or_unsupported_bootstrap_and_backend_facts(self):
        module = self.modules[BACKEND]
        foreign = type('FileBackend', (), {'__module__': 'foreign_config_backend'})
        subclass = type('Derived', (module.FileBackend,), {'__module__': BACKEND})
        for name, values in (
            ('_BOOTSTRAPPED', (False, None, 1)),
            ('_BOOTSTRAP_OWNER', (False, 0, '')),
            ('FileBackend', (None, self.forbidden)),
            ('_FILE_BACKEND', (None, object(), subclass(), foreign())),
        ):
            with self.subTest(missing=name):
                original = module.__dict__.pop(name)
                self.assertIsNone(self.capture())
            for value in values:
                with self.subTest(attribute=name, value=value):
                    module.__dict__[name] = value
                    self.assertIsNone(self.capture())
            module.__dict__[name] = original
        module.FileBackend = foreign
        module._FILE_BACKEND = foreign()
        self.assertIsNone(self.capture())

    def test_foreign_module_type_is_rejected(self):
        class ForeignModule(ModuleType):
            pass

        module = ForeignModule(BACKEND)
        module.__dict__.update(self.modules[BACKEND].__dict__)
        self.modules[BACKEND] = module
        self.assertIsNone(self.capture())

    def test_frozen_empty_runtime_config_and_any_safe_worker_policy_rejected(self):
        for value in ({}, {CANARY: CANARY}, False):
            token = self.frozen.set(value)
            self.assertIsNone(self.capture())
            self.frozen.reset(token)
            self.set_turn(policy=value)
            self.assertIsNone(self.capture())
            self.set_turn()

    def test_missing_contextvar_binding_and_duck_typed_var_are_unconfirmed(self):
        runtime = self.modules['hermes_cli.runtime_provider']
        for unavailable in (ContextVar('unbound'), SimpleNamespace(get=self.forbidden)):
            runtime._FROZEN_RUNTIME_CONFIG = unavailable
            self.assertIsNone(self.capture())

    def test_environment_override_keys_rejected_without_consulting_values(self):
        self.env = _KeysOnly(self.forbidden, WINDOWS_KEYS)
        for name in ('custom_base_url', 'OpenRouter_Base_Url', 'Hermes_Inference_Provider',
                     'HTTP_PROXY', 'http_proxy', 'hTtP_pRoXy', 'hTTps_PrOxY',
                     'ALL_proxy', 'no_proxy', 'ftp_proxy',
                     'hermes_config_backend', 'Hermes_Ignore_User_Config', 'hermes_managed_dir',
                     HOST.swapcase()):
            for key in (name, name.upper(), name.lower()):
                with self.subTest(key=key):
                    self.env[key] = CANARY
                    self.assertIsNone(self.capture())
                    del self.env[key]

    def test_malformed_process_names_refused(self):
        for name in ('', 'BAD\x00KEY', 'BAD=KEY', 'BAD\tKEY', 'BAD\x7fKEY',
                     'BAD\x85KEY', 'X' * 32768, 1, type('Str', (str,), {})('KEY')):
            self.env = _KeysOnly(self.forbidden, (name,))
            self.assertIsNone(self.capture())

    def test_external_secret_name_provenance_must_be_an_exact_empty_tuple(self):
        for value in (None, '', [], {}, False, set(), frozenset(), (CANARY,),
                      type('Tuple', (tuple,), {})()):
            self.set_turn(provenance=value)
            self.assertIsNone(self.capture())
        self.set_turn(provenance=())
        self.assertIsNotNone(self.capture())
        self.modules['env_loader'] = self.modules.pop(LOADER)
        self.assertIsNone(self.capture())

    def test_callback_exceptions_are_silent_and_return_none(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            for field in self.defaults:
                self.set_turn(**{field: RuntimeError(CANARY)})
                self.assertIsNone(self.capture())
            self.set_turn()
            self.assertIsNone(_capture_loaded_context(
                self.modules, environment_keys=Mock(side_effect=RuntimeError(CANARY))))
        self.assertEqual(output.getvalue(), '')

    def test_ambient_entry_point_uses_synthetic_modules_and_keys_only_environment(self):
        self.env = _KeysOnly(self.forbidden, WINDOWS_KEYS)
        environment = _Environ(self.env, self.forbidden, lambda key: key,
                               self.forbidden, self.forbidden)
        with patch('busy_guard.runtime_context.sys', SimpleNamespace(modules=self.modules)), \
                patch('busy_guard.runtime_context.os', SimpleNamespace(environ=environment)):
            context = self.capture(ambient=True)
            self.assertIsNotNone(context)
            self.assertEqual(context.environment_keys, WINDOWS_KEYS)
            del self.modules[BACKEND]._BOOTSTRAP_OWNER
            self.assertIsNone(self.capture(ambient=True))

    def test_ambient_entry_point_rejects_custom_mapping_without_callbacks(self):
        environment = type('CustomEnvironment', (_KeysOnly,), {'keys': self.forbidden})(self.forbidden)
        with patch('busy_guard.runtime_context.sys', SimpleNamespace(modules=self.modules)), \
                patch('busy_guard.runtime_context.os', SimpleNamespace(environ=environment)):
            self.assertIsNone(self.capture(ambient=True))
