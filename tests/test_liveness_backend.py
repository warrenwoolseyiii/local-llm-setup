import asyncio
import importlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import Mock, call, patch

PLUGIN = (Path(__file__).resolve().parents[1] / 'coding-env-setup/hermes-setup'
          / 'plugins/local-worker-liveness')
WORKER = 'local-coding-worker'
BACKEND = 'local_worker_liveness'
MODEL = 'hf.co/user/model:Q4_K_M'
ENDPOINT = 'http://127.0.0.1:21434/v1'
PRIVATE = 'synthetic-private-sentinel'
CONFIGURED = 'http://127.0.0.1:11434/v1'
REAL_POPEN = subprocess.Popen


def sandbox(case, *, require_core=True):
    core = os.environ.get('LIVENESS_TEST_HERMES_CORE')
    if require_core and (not core or not (Path(core) / 'hermes_constants.py').is_file()):
        case.skipTest('Set LIVENESS_TEST_HERMES_CORE to an installed Hermes source checkout')
    stack = case.enterContext(ExitStack())
    root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))))
    home = root / 'profiles/code-supervisor'
    home.mkdir(parents=True)
    os_env = {key: os.environ[key] for key in ('SystemRoot',) if key in os.environ}
    stack.enter_context(patch.dict(os.environ, {
        **os_env,
        'HERMES_HOME': str(home), 'HOME': str(root), 'USERPROFILE': str(root),
        'LOCALAPPDATA': str(root), 'APPDATA': str(root), 'XDG_CONFIG_HOME': str(root),
        'TMPDIR': str(root), 'TEMP': str(root), 'TMP': str(root),
    }, clear=True))
    stack.enter_context(patch.object(tempfile, 'tempdir', None))
    if require_core and core:
        stack.enter_context(patch.object(sys, 'path', [str(Path(core).resolve()), *sys.path]))
    if sys.platform == 'win32':
        # Python's own platform detection can otherwise shell out to `ver` on Windows.
        stack.enter_context(patch('platform._syscmd_ver', return_value=('', '', '')))
    stack.enter_context(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
    stack.enter_context(patch('socket.getaddrinfo', side_effect=AssertionError('unexpected network lookup')))
    stack.enter_context(patch('subprocess.Popen', side_effect=AssertionError('unexpected process')))
    return stack, home


def load_wrapper(case):
    name = '_test_local_worker_liveness'
    spec = importlib.util.spec_from_file_location(name, PLUGIN / '__init__.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    case.enterContext(patch.dict(sys.modules, {name: module}))
    spec.loader.exec_module(module)
    return module


class BackendTests(unittest.TestCase):
    def test_sandbox_does_not_leave_cached_tempdir_in_removed_fixture(self):
        with patch.object(tempfile, 'tempdir', None):
            child = unittest.TestCase()
            _, home = sandbox(child, require_core=False)
            tempfile.gettempdir()
            child.doCleanups()
            cached = tempfile.tempdir
            self.assertFalse(cached and Path(cached).is_relative_to(home.parent.parent))

    def setUp(self):
        _, self.home = sandbox(self)
        self.routes = importlib.import_module('agent.subagents.routes')
        self.registry = importlib.import_module('agent.delegation_registry')._registry
        from agent.delegation_provider import DelegationProvider

        class Base(DelegationProvider):
            name = 'profile_routes'
            display_name = 'Synthetic base'
            route_keys = ('synthetic_key',)

            def task_parameters(self, config):
                return {'profile': {'type': 'string', 'enum': [WORKER, 'other']}}

            def description(self, config):
                return 'Synthetic profiles'

            def route_task(self, task, config):
                return {'profile': task.get('profile', self.settings(config)['default'])}

        self.base = Base()
        self.config = {'backend': BACKEND, 'backends': {'profile_routes': {'default': WORKER}}}
        self.register(self.base)
        self.wrapper = load_wrapper(self)
        self.provider = self.wrapper.LocalWorkerLiveness()
        self.register(self.provider)
        self.error = importlib.import_module('agent.delegation_provider').DelegationRouteError

    def register(self, provider):
        before = self.registry.snapshot_registration(provider.name, scope=str(self.home))
        self.registry.register(provider, scope=str(self.home))
        self.addCleanup(self.registry.restore_registration, provider.name, provider, before,
                        scope=str(self.home))

    def test_default_worker_timeout_is_refused_by_hermes_route_one(self):
        self.assertIs(self.routes._active_provider(self.config), self.provider)
        declared = self.routes._declared_parameters(self.provider, self.config)
        with patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost:11434')), \
             patch.object(self.wrapper, '_probe', return_value='TIMEOUT'):
            with self.assertRaisesRegex(self.error,
                                        r'^Task 0: LOCAL_WORKER_LIVENESS decision=TIMEOUT child_started=false'):
                self.routes._route_one(self.provider, declared, 0, {'goal': 'synthetic'}, self.config)

    def test_explicit_worker_passes_in_running_event_loop_and_preserves_task_and_route(self):
        task = {'goal': 'synthetic', 'context': 'synthetic private data', 'profile': WORKER}
        result = {'profile': ' LOCAL-CODING-WORKER ', 'label': 'original', 'other': object()}
        with patch.object(self.base, 'route_task', return_value=result) as base, \
             patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')) as config, \
             patch.object(self.wrapper, '_probe', return_value='RESPONSIVE') as probe:
            async def inside_loop():
                self.assertTrue(asyncio.get_running_loop().is_running())
                return self.provider.route_task(task, self.config)

            class LoopWithoutIO(asyncio.SelectorEventLoop):
                def _make_self_pipe(self):
                    pass

                def _close_self_pipe(self):
                    pass

            selector = Mock()
            selector.select.return_value = []
            with asyncio.Runner(loop_factory=lambda: LoopWithoutIO(selector=selector)) as runner:
                self.assertIs(runner.run(inside_loop()), result)
        base.assert_called_once()
        sent_task, view = base.call_args.args
        self.assertIs(sent_task, task)
        self.assertIs(view['backends'], self.config['backends'])
        self.assertEqual(view, {**self.config, 'backend': 'profile_routes'})
        config.assert_called_once_with(self.home)
        probe.assert_called_once_with('model:tag', 'http://localhost')

    def test_schema_parity_and_no_reads_for_non_worker_route(self):
        self.config['other'] = object()
        view = {**self.config, 'backend': 'profile_routes'}
        route = {'profile': 'other', 'label': 'preserve'}
        with patch.object(self.wrapper, '_worker_config') as read, patch.object(self.wrapper, '_probe') as probe, \
             patch.object(self.base, 'route_task', return_value=route) as base, \
             patch.object(self.base, 'task_parameters', wraps=self.base.task_parameters) as schema, \
             patch.object(self.base, 'description', wraps=self.base.description) as description:
            self.assertTrue(self.provider.is_available())
            self.assertEqual(self.provider.task_parameters(self.config), self.base.task_parameters(view))
            self.assertEqual(schema.call_args_list, [call(view), call(view)])
            self.assertEqual(self.provider.description(self.config), 'Synthetic profiles')
            description.assert_called_once_with(view)
            self.assertEqual(self.provider.route_keys, self.base.route_keys)
            # The task asks for the worker; only the returned profile controls the gate.
            self.assertIs(self.provider.route_task({'profile': WORKER}, self.config), route)
        base.assert_called_once()
        read.assert_not_called()
        probe.assert_not_called()

    def test_no_credential_resolution_on_worker_refusal(self):
        task = {'profile': WORKER, 'goal': 'synthetic'}
        with patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')), \
             patch.object(self.wrapper, '_probe', return_value='UNAVAILABLE'), \
             patch.object(self.routes, '_route_to_task_route', side_effect=AssertionError('late dispatch')) as build:
            routes, error = self.routes.resolve_task_routes([task], self.config, None)
        self.assertIsNone(error)
        self.assertEqual(len(routes), 1)
        entry = routes[0].refused_entry(0)
        self.assertIn('LOCAL_WORKER_LIVENESS decision=UNAVAILABLE child_started=false', entry['error'])
        self.assertTrue(entry['route']['refused'])
        self.assertEqual(entry['api_calls'], 0)
        build.assert_not_called()

    def test_base_refusal_and_exception_are_redacted(self):
        for error in (self.error('synthetic sensitive value'), RuntimeError('synthetic sensitive value'),
                      PermissionError('synthetic sensitive value')):
            with self.subTest(error=type(error)), patch.object(self.base, 'route_task', side_effect=error), \
                 patch.object(self.wrapper, '_worker_config') as read, self.assertNoLogs():
                with self.assertRaisesRegex(self.error, '^LOCAL_WORKER_LIVENESS_REFUSED reason=base_route_failed') as exc:
                    self.provider.route_task({}, self.config)
                self.assertNotIn('sensitive value', str(exc.exception))
                read.assert_not_called()

    def test_only_intentional_empty_mapping_can_inherit_parent_route(self):
        invalid = ({}, {'model': 'synthetic'}, {'base_url': 'http://localhost'},
                   {'profile': ''}, {'profile': '  ', 'model': 'synthetic'}, {'profile': None})
        for route in invalid:
            with self.subTest(route=route), patch.object(self.base, 'route_task', return_value=route), \
                 patch.object(self.wrapper, '_worker_config') as read, \
                 self.assertRaisesRegex(self.error, 'reason=invalid_base_route'):
                self.provider.route_task({}, self.config)
            read.assert_not_called()
        parent = {**self.config, 'backends': {'profile_routes': {'profiles': [{'name': WORKER}]}}}
        route = {}
        with patch.object(self.base, 'route_task', return_value=route), \
             patch.object(self.wrapper, '_worker_config') as read:
            self.assertIs(self.provider.route_task({}, parent), route)
            with self.assertRaisesRegex(self.error, 'reason=invalid_base_route'):
                self.provider.route_task({'profile': WORKER}, parent)
        read.assert_not_called()

    def test_missing_base_and_unsupported_host_refuse(self):
        with patch.object(self.wrapper.delegation_registry, 'get_provider', return_value=None) as lookup, \
             patch.object(self.wrapper, '_worker_config') as read:
            self.assertEqual(self.provider.task_parameters(self.config), {})
            with self.assertRaisesRegex(self.error, 'reason=base_route_unavailable'):
                self.provider.route_task({}, self.config)
            self.assertEqual(lookup.call_args_list, [call('profile_routes'), call('profile_routes')])
            with patch.dict(os.environ, {self.wrapper.HOST_PROCESS_ENV: '1'}), \
                 self.assertRaisesRegex(self.error, 'reason=unsupported_plugin_host'):
                self.provider.route_task({}, self.config)
            read.assert_not_called()

    def test_nested_override_uses_effective_home_on_calling_thread(self):
        constants = self.wrapper.hermes_constants
        other = self.home.with_name('coordinator')
        with patch.dict(os.environ, {'HERMES_HOME': str(other)}), \
             patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')) as read, \
             patch.object(self.wrapper, '_probe', return_value='RESPONSIVE'):
            with self.assertRaisesRegex(self.error, 'reason=untrusted_scope'):
                self.provider.route_task({}, self.config)
            token = constants.set_hermes_home_override(self.home)
            try:
                self.assertEqual(self.provider.route_task({}, self.config), {'profile': WORKER})
            finally:
                constants.reset_hermes_home_override(token)
            with self.assertRaisesRegex(self.error, 'reason=untrusted_scope'):
                self.provider.route_task({}, self.config)
            read.assert_called_once_with(self.home)

    def test_permission_and_unknown_do_not_authorize_takeover(self):
        for target in ('_worker_config', '_probe'):
            with self.subTest(target=target), \
                 patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')), \
                 patch.object(self.wrapper, target, side_effect=PermissionError('private')), \
                 self.assertRaisesRegex(self.error, '^LOCAL_WORKER_LIVENESS_REFUSED') as exc:
                self.provider.route_task({}, self.config)
            self.assertNotIn('private', str(exc.exception))
        with patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')), \
             patch.object(self.wrapper, '_probe', return_value='UNKNOWN'), \
             self.assertRaisesRegex(self.error, '^LOCAL_WORKER_LIVENESS_REFUSED reason=probe_unknown'):
            self.provider.route_task({}, self.config)

    def test_single_snapshot_drives_both_http_calls(self):
        binding = dict(model=MODEL, base_url=ENDPOINT, provider='custom',
                       api_mode='chat_completions', has_fallbacks=False)
        snapshot, ps, gen = (Mock(returncode=0) for _ in range(3))
        snapshot.communicate.return_value = (json.dumps(binding).encode(), PRIVATE.encode())
        ps.communicate.return_value = (b'LOADED', None)
        gen.communicate.return_value = (b'RESPONSIVE', None)
        with patch.dict(os.environ, {'OPENAI_API_KEY': PRIVATE, 'CUSTOM_BASE_URL': PRIVATE}), \
             patch.object(self.wrapper.subprocess, 'Popen', side_effect=[snapshot, ps, gen]) as launch, \
             patch.object(self.wrapper.time, 'monotonic', return_value=100), self.assertNoLogs():
            self.assertEqual(self.provider.route_task({'goal': PRIVATE}, self.config), {'profile': WORKER})
        self.assertEqual(launch.call_count, 3)
        (argv,), kwargs = launch.call_args_list[0]
        self.assertTrue(Path(argv[0]).is_absolute())
        self.assertTrue(Path(argv[4]).is_absolute())
        self.assertNotIn('-c', argv)
        self.assertEqual(kwargs['stderr'], subprocess.PIPE)
        context = json.loads(snapshot.communicate.call_args.args[0])
        self.assertEqual(context['supervisor_home'], str(self.home))
        self.assertNotIn(PRIVATE, repr((context, kwargs)))
        self.assertEqual(snapshot.communicate.call_args.kwargs['timeout'], 15)
        for item, child, operation in zip(launch.call_args_list[1:], (ps, gen), ('ps', 'generate')):
            self.assertEqual(item.kwargs['stderr'], subprocess.DEVNULL)
            self.assertEqual(json.loads(child.communicate.call_args.args[0]),
                             dict(operation=operation, model=MODEL, endpoint=ENDPOINT))
        for item in launch.call_args_list:
            for value in (MODEL, ENDPOINT, PRIVATE):
                self.assertNotIn(value, repr(item.args))

    def test_worker_config_keeps_globals_but_omits_terminal_secrets(self):
        excluded_env = {
            'TERMINAL_DOCKER_ENV': 'fixture-env-map',
            'TERMINAL_DOCKER_EXTRA_ARGS': 'fixture-extra-args',
            'TERMINAL_DOCKER_SHARED_CONTAINER_KEY': '',
            'TERMINAL_FIXTURE_TOKEN': 'synthetic-terminal-token',
            'TERMINAL_FIXTURE_PASSWORD': 'synthetic-terminal-password',
            'TERMINAL_FIXTURE_SECRET': 'synthetic-terminal-secret',
        }
        globals_env = {'TERMINAL_BACKEND': 'local', 'LANG': 'en_US.UTF-8', 'COMSPEC': 'synthetic-shell'}
        binding = dict(model=MODEL, base_url=ENDPOINT, provider='custom',
                       api_mode='chat_completions', has_fallbacks=False)
        with patch.dict(os.environ, {**excluded_env, **globals_env, 'OPENAI_API_KEY': PRIVATE}), \
             patch.object(self.wrapper, '_communicate', return_value=(0, json.dumps(binding).encode(), b'')) as send, \
             self.assertNoLogs(level='DEBUG'):
            self.assertEqual(self.wrapper._worker_config(self.home), (MODEL, ENDPOINT))
        send.assert_called_once()
        args, kwargs = send.call_args
        self.assertEqual(args[0][-2], str(self.wrapper.SNAPSHOT))
        for key, value in globals_env.items():
            self.assertEqual(kwargs['env'].get(key), value)
        self.assertEqual(set(kwargs['env']) & (excluded_env.keys() | {'OPENAI_API_KEY'}), set())
        for value in (PRIVATE, *filter(None, excluded_env.values())):
            self.assertTrue(value not in repr(args[0]) and value.encode() not in kwargs['data'],
                            'excluded environment value escaped through the resolver launch')

    def test_localhost_permission_denial_refuses_route_without_generation_or_child(self):
        endpoint = 'http://localhost:11434'
        ipv6, ipv4 = Mock(), Mock()
        ipv6.connect.side_effect = PermissionError
        ipv4.connect.side_effect = ConnectionRefusedError
        answers = [
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 11434, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 11434)),
        ]

        def fake_probe_child(_argv, _deadline, *, data, **_kwargs):
            request = json.loads(data)
            self.assertEqual(request, dict(operation='ps', model=MODEL, endpoint=endpoint))
            status = self.wrapper.probe_http.probe(request['operation'], MODEL, endpoint)
            return 0, status.encode(), b''

        with patch.object(socket, 'getaddrinfo', return_value=answers), \
             patch.object(socket, 'socket', side_effect=[ipv6, ipv4]) as open_socket, \
             patch.object(self.wrapper, '_worker_config', return_value=(MODEL, endpoint)), \
             patch.object(self.wrapper, '_communicate', side_effect=fake_probe_child) as send, \
             patch.object(self.routes, '_route_to_task_route') as build:
            routes, error = self.routes.resolve_task_routes([{'goal': 'synthetic'}], self.config, None)
        self.assertIsNone(error)
        self.assertIn('LOCAL_WORKER_LIVENESS_REFUSED reason=probe_unknown', routes[0].error or '')
        self.assertNotIn('decision=', routes[0].error or '')
        send.assert_called_once()
        build.assert_not_called()
        open_socket.assert_called_once_with(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        ipv6.connect.assert_called_once_with(('::1', 11434, 0, 0))
        ipv6.close.assert_called_once()
        ipv6.sendall.assert_not_called()
        ipv4.connect.assert_not_called()

    def test_invalid_snapshot_and_errors_do_not_start_probe_or_delegate(self):
        baseline = dict(model=MODEL, base_url=ENDPOINT, provider='custom',
                        api_mode='chat_completions', has_fallbacks=False)
        cases = [(0, json.dumps({**baseline, **change}).encode()) for change in (
            {'provider': 'openrouter'}, {'api_mode': 'codex_responses'}, {'has_fallbacks': True},
            {'has_fallbacks': []}, {'base_url': 'http://remote.invalid/v1'},
            {'base_url': f'http://{PRIVATE}@127.0.0.1'}, {'model': 'model:cloud'},
            {'model': 'openrouter:foo'}, {'api_key': PRIVATE},
        )] + [(0, PRIVATE.encode()), (1, json.dumps(baseline).encode())]
        for index, (rc, output) in enumerate(cases):
            with self.subTest(index=index), patch.object(self.wrapper, '_probe') as probe, \
                 patch.object(self.routes, '_route_to_task_route') as build, self.assertNoLogs():
                child = Mock(returncode=rc)
                child.communicate.return_value = (output, PRIVATE.encode())
                with patch.object(self.wrapper.subprocess, 'Popen', return_value=child) as launch:
                    routes, error = self.routes.resolve_task_routes([{'goal': PRIVATE}], self.config, None)
                self.assertIsNone(error)
                self.assertIn('LOCAL_WORKER_LIVENESS_REFUSED reason=worker_configuration_or_policy', routes[0].error or '')
                self.assertNotIn(PRIVATE, routes[0].error or '')
                launch.assert_called_once()
                probe.assert_not_called()
                build.assert_not_called()

    def test_snapshot_timeout_kills_reaps_and_does_not_authorize_takeover(self):
        child = Mock()
        child.communicate.side_effect = subprocess.TimeoutExpired(['synthetic'], 15, output=PRIVATE)
        with patch.object(self.wrapper.subprocess, 'Popen', return_value=child) as launch, \
             patch.object(self.wrapper, '_probe') as probe, patch.object(self.routes, '_route_to_task_route') as build:
            routes, error = self.routes.resolve_task_routes([{'goal': 'synthetic'}], self.config, None)
        self.assertIsNone(error)
        self.assertIn('LOCAL_WORKER_LIVENESS_REFUSED reason=worker_configuration_or_policy', routes[0].error or '')
        self.assertNotIn(PRIVATE, routes[0].error or '')
        launch.assert_called_once()
        self.assertEqual(child.mock_calls[-2:], [call.kill(), call.wait()])
        probe.assert_not_called()
        build.assert_not_called()

    def test_real_blocked_snapshot_process_is_reaped_without_http(self):
        children = []

        def launch_blocked(argv, **kwargs):
            child = REAL_POPEN([*argv[:4], str(Path(__file__).resolve()), '--snapshot-blocked'], **kwargs)
            children.append(child)
            return child

        with patch.object(self.wrapper, 'CONFIG_TIMEOUT', 2), \
             patch.object(subprocess, 'Popen', side_effect=launch_blocked) as launch, \
             patch.object(self.wrapper, '_probe') as probe, \
             self.assertRaisesRegex(self.error, 'REFUSED reason=worker_configuration_or_policy'):
            self.provider.route_task({'goal': PRIVATE}, self.config)
        launch.assert_called_once()
        probe.assert_not_called()
        self.assertIsNotNone(children[0].returncode)
        self.assertIsNotNone(children[0].poll())

    def test_policy_denies_provider_selection_before_runtime_and_foreign_pool_before_load(self):
        from hermes_cli import runtime_provider as runtime

        worker = self.home.with_name(WORKER)
        worker.mkdir()
        real = self.wrapper.route_snapshot
        file = worker / 'config.yaml'
        for provider, model in (('openrouter', 'worker'), ('auto', 'worker'), ('custom', 'openrouter:worker'),
                                ('custom', 'anthropic/worker'), ('custom', 'worker:cloud')):
            with self.subTest(provider=provider, model=model):
                file.write_text(json.dumps({'model': dict(provider=provider, default=model),
                                            'providers': {'anthropic': {'base_url': ENDPOINT}}}), encoding='utf-8')
                with patch.object(runtime, 'resolve_runtime_provider', side_effect=AssertionError) as resolver, \
                     self.assertRaises(real._UnsafeRoute):
                    real._snapshot_worker(worker, self.wrapper.probe_http)
                resolver.assert_not_called()

        file.write_text(json.dumps({'model': dict(provider='custom', default=MODEL),
                                    'providers': {'custom': {'base_url': ENDPOINT}}}), encoding='utf-8')
        with patch.object(runtime, 'custom_provider_pool_key_candidates', return_value=['openai-codex']), \
             patch.object(runtime, 'load_pool') as load, self.assertRaises(real._UnsafeRoute):
            real._snapshot_worker(worker, self.wrapper.probe_http)
        load.assert_not_called()

    def test_real_resolver_subprocess_matches_direct_and_nested_profile_routes(self):
        from agent.runtime_scope import bind_state, scope_for_profile
        from hermes_cli.left_core_migration.locks import installs_held

        worker = self.home.with_name(WORKER)
        worker.mkdir()
        coordinator = self.home.with_name('coordinator')
        coordinator.mkdir()
        (self.home.parent.parent / 'config.yaml').write_text('{}', encoding='utf-8')
        for nested in (False, True):
            cases = [(False, False), (True, False)] + ([(True, True)] if nested else [])
            for pool_override, has_fallbacks in cases:
                with self.subTest(nested=nested, pool_override=pool_override, has_fallbacks=has_fallbacks), \
                     ExitStack() as stack:
                    config = {'model': {'provider': 'custom', 'default': 'worker-alias',
                                        'base_url': CONFIGURED, 'api_mode': 'chat_completions'},
                              'model_aliases': {'worker-alias': {'model': MODEL, 'provider': 'custom'}},
                              'fallback_providers': [{'provider': 'openrouter'}] if has_fallbacks else []}
                    if not pool_override:
                        config['providers'] = {'custom': {'base_url': '${WORKER_ENDPOINT}',
                                                         'api_mode': 'chat_completions', 'api_key': PRIVATE}}
                    (worker / 'config.yaml').write_text(json.dumps(config), encoding='utf-8')
                    stack.enter_context(patch.dict(os.environ, {
                        'HERMES_HOME': str(coordinator if nested else self.home),
                        'OPENAI_API_KEY': PRIVATE, 'WORKER_ENDPOINT': 'http://127.0.0.1:1/v1',
                        'LANG': 'en_US.UTF-8',
                    }))
                    if nested:
                        stack.enter_context(bind_state(scope_for_profile(self.home), secrets={'OPENAI_API_KEY': PRIVATE},
                                                       hydrate_secrets=False, terminal=False))
                    with synthetic_pool(worker, require_pick=pool_override), installs_held():
                        reference = self.routes._profile_route(worker)
                    self.assertTrue(reference.creds['api_key'] == PRIVATE)
                    binding = {key: reference.creds[key] for key in ('model', 'base_url', 'provider', 'api_mode')}
                    self.assertEqual(binding, dict(model=MODEL, base_url=ENDPOINT, provider='custom',
                                                   api_mode='chat_completions'))
                    self.assertNotEqual(binding['model'], config['model']['default'])
                    self.assertNotEqual(binding['base_url'], config['model']['base_url'])
                    self.assertIs(bool(reference.routing_cfg['fallback_providers']), has_fallbacks)
                    del reference

                    def launch_fixture(argv, **kwargs):
                        self.assertEqual(argv[:4], [sys.executable, '-I', '-B', '-Xutf8'])
                        self.assertEqual(argv[-2:], [str(self.wrapper.SNAPSHOT), str(self.wrapper.CORE)])
                        self.assertEqual(kwargs['env']['HERMES_HOME'], str(coordinator if nested else self.home))
                        self.assertEqual(kwargs['env']['LANG'], 'en_US.UTF-8')
                        self.assertNotIn('OPENAI_API_KEY', kwargs['env'])
                        self.assertNotIn('WORKER_ENDPOINT', kwargs['env'])
                        return REAL_POPEN([*argv[:4], str(Path(__file__).resolve()), '--snapshot-fixture', *argv[-2:]],
                                          **kwargs)

                    launch = stack.enter_context(patch.object(subprocess, 'Popen', side_effect=launch_fixture))
                    communicate = self.wrapper._communicate
                    evidence = []

                    def check_protocol(*args, **kwargs):
                        rc, output, errors = communicate(*args, **kwargs)
                        matches = rc == 0 and json.loads(output) == {**binding, 'has_fallbacks': has_fallbacks}
                        evidence.append((rc, matches, not errors))  # never report either stream
                        return rc, output, errors

                    stack.enter_context(patch.object(self.wrapper, '_communicate', side_effect=check_protocol))
                    probe = stack.enter_context(patch.object(self.wrapper, '_probe', return_value='RESPONSIVE'))
                    stack.enter_context(self.assertNoLogs())
                    if has_fallbacks:
                        with self.assertRaisesRegex(self.error, 'REFUSED reason=worker_configuration_or_policy'):
                            self.provider.route_task({'goal': PRIVATE}, self.config)
                        launch.assert_called_once()
                        self.assertEqual(evidence, [(0, True, True)])
                        probe.assert_not_called()
                        continue
                    try:
                        routed = self.provider.route_task({'goal': PRIVATE}, self.config)
                    except self.error:
                        diagnostics = Path(os.environ['TMPDIR']) / 'snapshot-fixture-stages.json'
                        if diagnostics.is_file():
                            self.fail(diagnostics.read_text(encoding='ascii'))
                        raise
                    self.assertEqual(routed, {'profile': WORKER})
                    launch.assert_called_once()
                    self.assertEqual(evidence, [(0, True, True)])
                    probe.assert_called_once_with(binding['model'], binding['base_url'])

    def test_worker_secret_source_cache_must_match_cold_helper_before_probe(self):
        from hermes_cli.env_loader import _SECRET_SOURCE_VALUES_BY_HOME
        from hermes_cli.left_core_migration.locks import installs_held

        worker = self.home.with_name(WORKER)
        worker.mkdir()
        (self.home.parent.parent / 'config.yaml').write_text('{}', encoding='utf-8')
        (worker / 'config.yaml').write_text(json.dumps({
            'model': {'provider': 'custom', 'default': 'worker-alias',
                      'base_url': CONFIGURED, 'api_mode': 'chat_completions'},
            'model_aliases': {'worker-alias': {'model': MODEL, 'provider': 'custom'}},
            'providers': {'custom': {'base_url': '${WORKER_ENDPOINT}', 'api_key': PRIVATE,
                                     'api_mode': 'chat_completions'}},
        }), encoding='utf-8')
        cached_endpoint = 'http://127.0.0.1:31434/v1'
        cases = (
            ('endpoint drift', {'WORKER_ENDPOINT': cached_endpoint, 'FIXTURE_TOKEN': PRIVATE}, False),
            ('other source drift', {'WORKER_ENDPOINT': ENDPOINT, 'FIXTURE_TOKEN': PRIVATE + '-changed'}, False),
            ('equal in different order', {'FIXTURE_TOKEN': PRIVATE, 'WORKER_ENDPOINT': ENDPOINT}, True),
            ('cold parent', {}, True),
        )
        for label, sources, allowed in cases:
            with self.subTest(case=label), ExitStack() as stack:
                stack.enter_context(patch.dict(_SECRET_SOURCE_VALUES_BY_HOME, {
                    self.wrapper.hermes_constants.hermes_home_key(worker): sources,
                }))
                if sources:
                    with synthetic_pool(worker, require_pick=False, endpoint=sources['WORKER_ENDPOINT'],
                                        sources=sources), installs_held():
                        reference = self.routes._profile_route(worker)
                    self.assertEqual((reference.creds['model'], reference.creds['base_url']),
                                     (MODEL, sources['WORKER_ENDPOINT']))

                def launch_fixture(argv, **kwargs):
                    self.assertEqual(argv[:4], [sys.executable, '-I', '-B', '-Xutf8'])
                    self.assertEqual(argv[-2:], [str(self.wrapper.SNAPSHOT), str(self.wrapper.CORE)])
                    return REAL_POPEN([*argv[:4], str(Path(__file__).resolve()), '--snapshot-fixture', *argv[-2:]],
                                      **kwargs)

                exchange = self.wrapper._communicate
                protocol = []

                def check_protocol(*args, **kwargs):
                    rc, output, errors = exchange(*args, **kwargs)
                    protocol.append((rc, bool(output), bool(errors)))
                    context = json.loads(kwargs['data'])
                    if sources:
                        digest = context.get('sources_digest', '')
                        self.assertTrue(len(digest) == 64 and all(char in '0123456789abcdef' for char in digest))
                        self.assertFalse(digest.encode() in output or digest.encode() in (errors or b''))
                        self.assertFalse(digest in repr((args, kwargs['env'])))
                    else:
                        self.assertNotIn('sources_digest', context)
                    if rc and allowed:
                        diagnostics = Path(os.environ['TMPDIR']) / 'snapshot-fixture-stages.json'
                        if diagnostics.is_file():
                            self.fail(diagnostics.read_text(encoding='ascii'))
                    return rc, output, errors

                launch = stack.enter_context(patch.object(subprocess, 'Popen', side_effect=launch_fixture))
                send = stack.enter_context(patch.object(self.wrapper, '_communicate', side_effect=check_protocol))
                probe = stack.enter_context(patch.object(self.wrapper, '_probe', return_value='RESPONSIVE'))
                build = stack.enter_context(patch.object(self.routes, '_route_to_task_route',
                                                         return_value=reference if sources else None))
                stack.enter_context(self.assertNoLogs())
                if allowed:
                    self.assertEqual(self.provider.route_task({}, self.config), {'profile': WORKER})
                    probe.assert_called_once_with(MODEL, ENDPOINT)
                    self.assertEqual(protocol, [(0, True, False)])
                else:
                    routed, error = self.routes.resolve_task_routes([{'goal': 'synthetic'}], self.config, None)
                    self.assertIsNone(error)
                    self.assertIn('REFUSED reason=worker_configuration_or_policy child_started=false',
                                  routed[0].error or '')
                    probe.assert_not_called()
                    self.assertEqual(protocol, [(1, False, False)])
                launch.assert_called_once()  # only the snapshot subprocess
                build.assert_not_called()
                context_bytes = send.call_args.kwargs['data']
                self.assertFalse(any(value.encode() in context_bytes for value in (PRIVATE, ENDPOINT, cached_endpoint)))

    def test_unsupported_cached_sources_refuse_before_launch(self):
        for invalid in ({'FIXTURE_TOKEN': [PRIVATE]}, {1: PRIVATE}, []):
            with self.subTest(kind=type(invalid).__name__), \
                 patch('hermes_cli.env_loader.get_secret_source_values', return_value=invalid) as cached, \
                 patch.object(self.wrapper, '_communicate') as send, patch.object(self.wrapper, '_probe') as probe, \
                 self.assertNoLogs(), self.assertRaisesRegex(self.error, 'reason=worker_configuration_or_policy') as exc:
                self.provider.route_task({}, self.config)
            cached.assert_called_once_with(self.home.with_name(WORKER))
            self.assertNotIn(PRIVATE, str(exc.exception))
            send.assert_not_called()
            probe.assert_not_called()

    def test_generation_budgets_and_timeout_kills_and_reaps_only_generation(self):
        for residency, budget in ((b'LOADED', 30), (b'COLD', 60)):
            with self.subTest(residency=residency):
                ps = Mock(returncode=0)
                ps.communicate.return_value = (residency + b'\n', None)
                generation = Mock()
                generation.communicate.side_effect = subprocess.TimeoutExpired(['synthetic'], budget)
                with patch.object(self.wrapper.subprocess, 'Popen', side_effect=[ps, generation]) as launch, \
                     patch.object(self.wrapper.time, 'monotonic', return_value=100), \
                     patch.object(self.wrapper, '_worker_config', return_value=('exact-model:Tag', 'http://localhost')):
                    with self.assertRaisesRegex(self.error, 'decision=TIMEOUT child_started=false'):
                        self.provider.route_task({}, self.config)
                self.assertEqual(launch.call_count, 2)
                for child, operation, limit in ((ps, 'ps', 5), (generation, 'generate', budget)):
                    data = child.communicate.call_args.args[0]
                    self.assertEqual(json.loads(data), {'operation': operation, 'model': 'exact-model:Tag',
                                                       'endpoint': 'http://localhost'})
                    self.assertEqual(child.communicate.call_args.kwargs['timeout'], limit)
                for args, kwargs in launch.call_args_list:
                    self.assertEqual(args[0][1:4], ['-I', '-S', '-B'])
                    self.assertTrue(Path(args[0][-1]).is_absolute())
                    self.assertNotIn('exact-model', str(args))
                    self.assertNotIn('localhost', str(args))
                    self.assertEqual(kwargs['stderr'], subprocess.DEVNULL)
                ps.kill.assert_not_called()
                self.assertEqual(generation.mock_calls[-2:], [call.kill(), call.wait()])

    def test_residency_timeout_or_cancellation_does_not_launch_generation(self):
        for error in (subprocess.TimeoutExpired(['synthetic'], 5), asyncio.CancelledError()):
            child = Mock()
            child.communicate.side_effect = error
            with self.subTest(error=type(error)), patch.object(self.wrapper.subprocess, 'Popen', return_value=child) as launch:
                if isinstance(error, asyncio.CancelledError):
                    with self.assertRaises(asyncio.CancelledError):
                        self.wrapper._probe('model:tag', 'http://localhost')
                else:
                    self.assertEqual(self.wrapper._probe('model:tag', 'http://localhost'), 'TIMEOUT')
            launch.assert_called_once()
            self.assertEqual(child.mock_calls[-2:], [call.kill(), call.wait()])

    def test_deadline_includes_launch_and_rejects_late_responsive_result(self):
        ps = Mock(returncode=0)
        ps.communicate.return_value = (b'LOADED\n', None)
        generation = Mock(returncode=0)
        generation.communicate.return_value = (b'RESPONSIVE\n', None)
        # The mocked child finishes receiving a trickled body after the total warm budget.
        ticks = [0, 0, 1, 2, 2, 2, 3, 32]
        with patch.object(self.wrapper.subprocess, 'Popen', side_effect=[ps, generation]), \
             patch.object(self.wrapper.time, 'monotonic', side_effect=ticks):
            self.assertEqual(self.wrapper._probe('model:tag', 'http://localhost'), 'TIMEOUT')
        self.assertEqual(ps.communicate.call_args.kwargs['timeout'], 4)
        self.assertEqual(generation.communicate.call_args.kwargs['timeout'], 29)
        generation.kill.assert_not_called()  # communicate already reaped it

        late_launch = Mock()
        with patch.object(self.wrapper.subprocess, 'Popen', return_value=late_launch), \
             patch.object(self.wrapper.time, 'monotonic', side_effect=[0, 0, 5]):
            self.assertEqual(self.wrapper._probe('model:tag', 'http://localhost'), 'TIMEOUT')
        late_launch.communicate.assert_not_called()  # don't pass input after expiry
        self.assertEqual(late_launch.mock_calls, [call.kill(), call.wait()])

    def test_residency_status_controls_pre_spawn_decision_without_generation(self):
        for result in ('UNAVAILABLE', 'TIMEOUT', 'UNKNOWN'):
            child = Mock(returncode=0)
            child.communicate.return_value = (result.encode(), None)
            marker = (f'decision={result} child_started=false' if result != 'UNKNOWN'
                      else 'REFUSED reason=probe_unknown child_started=false')
            with self.subTest(result=result), \
                 patch.object(self.wrapper.subprocess, 'Popen', return_value=child) as launch, \
                 patch.object(self.wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')), \
                 self.assertRaisesRegex(self.error, marker):
                self.provider.route_task({}, self.config)
            launch.assert_called_once()
            self.assertEqual(json.loads(child.communicate.call_args.args[0])['operation'], 'ps')


@contextmanager
def synthetic_pool(worker, *, require_pick=True, endpoint=ENDPOINT, sources=None):
    """Inject data at the pool loader and secret-source boundary; run the real selection ladder."""
    from agent.credential_pool import CredentialPool, PooledCredential
    from agent.secret_scope import current_secret_scope_home, get_secret, is_multiplex_active
    from hermes_cli import runtime_provider
    from hermes_cli.left_core_migration.locks import _installs_held
    from hermes_constants import get_hermes_home, hermes_home_key

    env_loader = importlib.import_module('hermes_cli.env_loader')
    if sources is None:
        sources = {'WORKER_ENDPOINT': endpoint, 'FIXTURE_TOKEN': PRIVATE}

    def load(key):
        if not (get_hermes_home() == worker and current_secret_scope_home() == str(worker)
                and is_multiplex_active() and _installs_held.get()
                and get_secret('OPENAI_API_KEY') is None and get_secret('WORKER_ENDPOINT') == endpoint):
            # Bypass core's unreadable-pool handler: a fixture scope mismatch must be fatal.
            raise SystemExit(90)
        entry = PooledCredential(key, 'fixture', 'fixture', 'api_key', 0, 'manual:fixture', PRIVATE,
                                 base_url=endpoint)
        return CredentialPool(key, [entry])

    with patch.object(runtime_provider, 'load_pool', side_effect=load) as pool, \
         patch.object(env_loader, 'hydrate_profile_secret_sources', return_value={}) as hydrate, \
         patch.dict(env_loader._SECRET_SOURCE_VALUES_BY_HOME, {hermes_home_key(worker): sources}), \
         patch.object(CredentialPool, '_persist', return_value=None):
        yield pool
    hydrate.assert_called_once_with(worker)
    if require_pick:
        pool.assert_called_once()


def _snapshot_fixture(snapshot, core):
    """Child harness: no network or descendant processes, real installed resolver underneath."""
    sys.path.insert(0, core)
    with patch('socket.socket.connect', side_effect=SystemExit(91)), \
         patch('socket.create_connection', side_effect=SystemExit(91)), \
         patch('socket.getaddrinfo', side_effect=SystemExit(91)), \
         patch('subprocess.Popen', side_effect=SystemExit(92)), \
         patch('platform._syscmd_ver', return_value=('', '', '')):
        from agent.subagents import routes
        from hermes_constants import get_default_hermes_root, get_hermes_home

        worker = get_default_hermes_root() / 'profiles' / WORKER
        original = routes._profile_route

        def noisy_route(home):
            assert home == worker and get_hermes_home().name == 'code-supervisor'
            print(PRIVATE, flush=True)
            print(PRIVATE, file=sys.stderr, flush=True)
            return original(home)

        sys.argv = [snapshot, core]
        main = runpy.run_path(snapshot)['main']
        globals_ = main.__globals__
        resolve = globals_['_snapshot']

        def capture_stage(*args):
            try:
                return resolve(*args)
            except BaseException as error:
                # Synthetic fixture only: never record messages, locals or streams.
                stages = [(frame.name, frame.lineno) for frame in traceback.extract_tb(error.__traceback__)]
                target = Path(os.environ['TMPDIR']) / 'snapshot-fixture-stages.json'
                target.write_text(json.dumps((type(error).__name__, stages)), encoding='ascii')
                raise

        # This resolver-only fixture starts in the test interpreter with real
        # dependencies; its disposable Hermes home owns no committed environment.
        # The bootstrap suite exercises PM selection/attachment in a bare child.
        with patch.dict(globals_, {'_snapshot': capture_stage,
                                   '_committed_environment': lambda _: (None, None),
                                   '_attach_dependencies': lambda *_: None}), \
             synthetic_pool(worker), patch.object(routes, '_profile_route', side_effect=noisy_route) as seam:
            result = main()
            seam.assert_called_once_with(worker)
        raise SystemExit(result)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--snapshot-fixture']:
        _snapshot_fixture(*sys.argv[2:])
    elif sys.argv[1:2] == ['--snapshot-blocked']:
        threading.Event().wait()
