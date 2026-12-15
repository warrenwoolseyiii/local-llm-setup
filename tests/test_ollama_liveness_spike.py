"""Offline contract tests for the standalone liveness spike."""
import asyncio
import contextlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import httpx


PROBE = Path(__file__).resolve().parents[1] / 'spikes' / '001-ollama-liveness' / 'probe.py'
MODEL = 'fixture:target'
BASE = 'http://localhost:11434/v1'
CANARY = 'PRIVATE_FIXTURE_CONTENT_DO_NOT_PRINT'


def load_probe():
    spec = importlib.util.spec_from_file_location('ollama_liveness_spike', PROBE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ps(*models):
    return httpx.Response(200, json={'models': models})


def completed():
    return httpx.Response(200, json={'done': True, 'response': CANARY})


class TrackedTransport(httpx.MockTransport):
    closed = False

    async def aclose(self):
        self.closed = True
        await super().aclose()


class Body(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if callable(chunk):
                chunk = await chunk()
            yield chunk

    async def aclose(self):
        self.closed = True


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for api in ('socket.getaddrinfo', 'socket.socket.connect', 'socket.socket.connect_ex',
                    'subprocess.run', 'subprocess.Popen', 'shutil.which', 'os.getenv',
                    'httpx._client.get_environment_proxies', 'urllib.request.getproxies'):
            guard = self.enterContext(patch(api, side_effect=AssertionError(api)))
            self.addCleanup(guard.assert_not_called)

    async def cli(self, probe, argv, transport, clock=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = await probe.run_cli(argv, transport=transport, clock=clock)
        self.assertEqual(err.getvalue(), '')
        self.assertNotIn(CANARY, out.getvalue())
        return code, json.loads(out.getvalue())

    async def exchange(self, probe, residency, generation=None, **kwargs):
        calls = []

        def handler(request):
            calls.append((request.method, request.url.path))
            self.assertNotIn('authorization', request.headers)
            if request.url.path == '/api/ps':
                return residency
            if isinstance(generation, httpx.HTTPError):
                raise generation
            assert generation is not None
            return generation

        transport = TrackedTransport(handler)
        result = await probe.check_liveness(MODEL, BASE, transport=transport, **kwargs)
        self.assertTrue(transport.closed)
        self.assertNotIn(CANARY, json.dumps(result))
        return result, calls

    async def test_loaded_cli_is_responsive_and_emits_only_status(self):
        probe = load_probe()
        seen = []
        clock = [100.0]

        async def handler(request):
            seen.append((request.method, str(request.url), request.content))
            self.assertNotIn('authorization', request.headers)
            if request.url.path == '/api/ps':
                clock[0] += 4
                return httpx.Response(200, json={'models': [{'name': MODEL}]})
            clock[0] += 0.25
            return httpx.Response(200, json={'done': True, 'response': CANARY})

        with patch.object(probe, 'read_default_config') as read_default, \
                self.assertLogs('httpx', 'DEBUG') as logs:
            code, result = await self.cli(probe, ['--model', MODEL, '--base-url', BASE],
                                          httpx.MockTransport(handler), lambda: clock[0])
        read_default.assert_not_called()
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            'decision': 'RESPONSIVE', 'loaded': True, 'timeout_seconds': 30,
            'elapsed_seconds': 0.25,
        })
        self.assertNotIn(CANARY, '\n'.join(logs.output))
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], ('GET', 'http://localhost:11434/api/ps', b''))
        self.assertEqual(seen[1][:2], ('POST', 'http://localhost:11434/api/generate'))
        self.assertEqual(json.loads(seen[1][2]), {
            'model': MODEL, 'prompt': 'Reply with hello.', 'stream': False,
            'think': False, 'options': {'num_predict': 4},
        })

    async def test_cli_timeout_before_headers_uses_one_client_and_one_post(self):
        probe = load_probe()
        loop = asyncio.get_running_loop()
        now = [loop.time()]
        cancelled = False
        calls = []

        async def handler(request):
            nonlocal cancelled
            calls.append(request.url.path)
            if request.url.path == '/api/ps':
                now[0] += 4
                return ps({'name': MODEL})
            now[0] += 30
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled = True
                raise
            self.fail('mock POST must be cancelled')

        transport = TrackedTransport(handler)
        with patch.object(loop, 'time', lambda: now[0]), \
                patch.object(loop, 'slow_callback_duration', float('inf')), \
                patch.object(probe.httpx, 'AsyncClient', wraps=httpx.AsyncClient) as client:
            code, result = await self.cli(probe, ['--model', MODEL, '--base-url', BASE], transport, loop.time)
        client.assert_called_once()
        self.assertIs(client.call_args.kwargs['trust_env'], False)
        self.assertIs(client.call_args.kwargs['follow_redirects'], False)
        self.assertEqual(code, 2)
        self.assertEqual(result, {'decision': 'TIMEOUT', 'loaded': True, 'timeout_seconds': 30,
                                  'elapsed_seconds': 30, 'reason': 'slow_or_unavailable'})
        self.assertEqual(calls, ['/api/ps', '/api/generate'])
        self.assertTrue(cancelled)
        self.assertTrue(transport.closed)

    async def test_cold_if_only_unrelated_or_near_match_models_are_loaded(self):
        probe = load_probe()
        for models in ((), ({'name': MODEL + '-other'}, {'model': MODEL.upper()})):
            with self.subTest(models=models):
                result, calls = await self.exchange(probe, ps(*models), completed())
                self.assertEqual(result['decision'], 'RESPONSIVE')
                self.assertIs(result['loaded'], False)
                self.assertEqual(result['timeout_seconds'], 60)
                self.assertEqual(calls, [('GET', '/api/ps'), ('POST', '/api/generate')])

    async def test_default_cli_lazily_calls_existing_helper_with_custom_config(self):
        probe = load_probe()
        helper = Mock(return_value={'provider': 'custom', 'default': MODEL,
                                    'base_url': 'http://[::1]:11434'})
        loader = Mock()
        loader.exec_module.side_effect = lambda module: setattr(module, 'read_worker_model', helper)
        spec = importlib.machinery.ModuleSpec('liveness_worker_profile', loader)
        loader.create_module.return_value = None
        handler = Mock(side_effect=[ps({'name': 'other', 'model': MODEL}), completed()])
        with patch.object(probe.importlib.util, 'spec_from_file_location', return_value=spec) as locate:
            code, result = await self.cli(probe, [], httpx.MockTransport(handler))
        locate.assert_called_once_with('liveness_worker_profile', PROBE.parents[2] /
                                       'coding-env-setup' / 'hermes-setup' / 'worker_profile.py')
        helper.assert_called_once_with()
        self.assertEqual((code, result['loaded'], result['timeout_seconds']), (0, True, 30))
        self.assertEqual([str(call.args[0].url) for call in handler.call_args_list], [
            'http://[::1]:11434/api/ps', 'http://[::1]:11434/api/generate',
        ])

    async def test_unknown_config_and_invalid_arguments_never_connect(self):
        probe = load_probe()
        handler = Mock(side_effect=AssertionError('unexpected HTTP request'))
        transport = httpx.MockTransport(handler)
        for config in (None, {}, {'provider': 'cloud', 'default': CANARY, 'base_url': BASE},
                       {'provider': 'custom', 'base_url': BASE}):
            with self.subTest(), patch.object(probe, 'read_default_config', return_value=config):
                self.assertEqual((await self.cli(probe, [], transport))[0], 3)
        with patch.object(probe, 'read_default_config', side_effect=ValueError(CANARY)):
            code, result = await self.cli(probe, [], transport)
            self.assertEqual((code, result['reason']), (3, 'worker_configuration_unavailable'))
        endpoints = ('https://localhost', 'http://192.0.2.1', 'http://localhost.example',
                     'http://127.1', 'http://localhost/v1/extra', 'http://localhost:0',
                     'http://localhost:99999', 'http://localhost?', 'http://localhost#',
                     'http://[::1]extra', 'http://localhost\\extra', 'http://[fe80::1]',
                     f'http://{CANARY}@localhost', f'http://localhost/?secret={CANARY}',
                     f'http://localhost/#{CANARY}')
        args_cases = [['--model', CANARY], ['--base-url', BASE], [CANARY],
                      *(['--model', MODEL, '--base-url', url] for url in endpoints)]
        with patch.object(probe, 'read_default_config') as config:
            for args in args_cases:
                with self.subTest():
                    code, result = await self.cli(probe, args, transport)
                    self.assertEqual((code, result['decision']), (3, 'UNKNOWN'))
            config.assert_not_called()
        handler.assert_not_called()

    async def test_bad_residency_is_unknown_and_never_posts(self):
        probe = load_probe()
        for residency in (httpx.Response(503, text=CANARY),
                          httpx.Response(302, headers={'location': 'http://192.0.2.1'}),
                          httpx.Response(200, text=CANARY), httpx.Response(200, json={}),
                          httpx.Response(200, json={'models': {}}),
                          ps({'name': MODEL}, {'id': CANARY}), ps({'model': 1}), ps(None)):
            with self.subTest(), self.assertLogs('httpx', 'DEBUG') as logs:
                result, calls = await self.exchange(probe, residency)
                self.assertEqual(result, {'decision': 'UNKNOWN', 'loaded': None, 'timeout_seconds': None,
                                          'elapsed_seconds': None, 'reason': 'residency_unavailable'})
                self.assertEqual(calls, [('GET', '/api/ps')])
            self.assertNotIn(CANARY, '\n'.join(logs.output))

    async def test_bad_generation_is_unknown_without_retry_or_body_leak(self):
        probe = load_probe()
        failed = (httpx.Response(400, text=CANARY),  # e.g. unsupported think flag
                  httpx.Response(302, headers={'location': 'http://192.0.2.1'}),
                  httpx.Response(200, text=CANARY), httpx.Response(200, json=[CANARY]),
                  httpx.Response(200, json={'response': CANARY}),
                  httpx.Response(200, json={'done': True}),
                  httpx.Response(200, json={'done': True, 'response': None}),
                  *(httpx.Response(200, json={'done': done, 'response': CANARY})
                    for done in (False, 1, 'true', None)), httpx.ReadError(CANARY))
        for generation in failed:
            with self.subTest(), self.assertLogs('httpx', 'DEBUG') as logs:
                result, calls = await self.exchange(probe, ps({'model': MODEL}), generation)
                self.assertEqual(result['decision'], 'UNKNOWN')
                self.assertEqual(result['reason'], 'generation_unavailable')
                self.assertIs(result['loaded'], True)
                self.assertEqual(result['timeout_seconds'], 30)
                self.assertEqual(calls, [('GET', '/api/ps'), ('POST', '/api/generate')])
            self.assertNotIn(CANARY, '\n'.join(logs.output))

    async def completed_generation_cli(self, target, **fields):
        probe = load_probe()
        generation = httpx.Response(200, json={'done': True, 'response': CANARY, **fields})
        handler = Mock(side_effect=[ps({'name': target}), generation])
        with self.assertLogs('httpx', 'DEBUG') as logs:
            code, result = await self.cli(probe, ['--model', target, '--base-url', BASE],
                                          httpx.MockTransport(handler), lambda: 0.0)
        self.assertNotIn(CANARY, '\n'.join(logs.output))
        requests = [call.args[0] for call in handler.call_args_list]
        self.assertEqual([(req.method, req.url.path) for req in requests],
                         [('GET', '/api/ps'), ('POST', '/api/generate')])
        self.assertEqual(json.loads(requests[1].content)['model'], target)
        return code, result

    async def test_completed_generation_with_error_field_is_unknown(self):
        for error in (CANARY, None, ''):
            with self.subTest(error=error):
                code, result = await self.completed_generation_cli(MODEL, model=MODEL, error=error)
                self.assertEqual((code, result['decision'], result.get('reason')),
                                 (3, 'UNKNOWN', 'generation_unavailable'))

    async def test_completed_generation_with_invalid_or_conflicting_model_is_unknown(self):
        cases = ((MODEL, CANARY), (MODEL, 'fixture'), (MODEL, 'fixture:latest'),
                 ('team/fixture', 'team/fixture:other'), (MODEL, MODEL.upper()),
                 *((MODEL, value) for value in ('', ' ', None, 1)))
        for target, reported in cases:
            with self.subTest(target=target, reported=reported):
                code, result = await self.completed_generation_cli(target, model=reported)
                self.assertEqual((code, result['decision'], result.get('reason')),
                                 (3, 'UNKNOWN', 'generation_unavailable'))

    async def test_completed_generation_accepts_exact_legacy_and_latest_responses(self):
        cases = ((MODEL, {'model': MODEL}), (MODEL, {}),
                 ('team/fixture', {'model': 'team/fixture:latest'}),
                 ('team/fixture:latest', {'model': 'team/fixture'}))
        for target, fields in cases:
            with self.subTest(target=target, fields=fields):
                code, result = await self.completed_generation_cli(target, **fields)
                self.assertEqual((code, result['decision']), (0, 'RESPONSIVE'))

    async def test_both_bodies_are_bounded_and_closed(self):
        probe = load_probe()
        for stage in ('residency', 'generation'):
            with self.subTest(stage=stage):
                unread = Mock(side_effect=AssertionError('read continued past byte limit'))
                stream = Body([b'x' * (probe.MAX_JSON_BYTES - 1), CANARY.encode(), unread])
                oversized = httpx.Response(200, stream=stream)
                residency = oversized if stage == 'residency' else ps()
                generation = oversized if stage == 'generation' else None
                result, calls = await self.exchange(probe, residency, generation)
                self.assertEqual(result['decision'], 'UNKNOWN')
                self.assertEqual(result['reason'], stage + '_unavailable')
                self.assertEqual(len(calls), 1 if stage == 'residency' else 2)
                self.assertTrue(stream.closed)
                unread.assert_not_called()

    async def test_real_asyncio_deadlines_cancel_waiting_body_and_close_client(self):
        probe = load_probe()
        loop = asyncio.get_running_loop()
        for stage, loaded, budget in (('residency', None, 5), ('generation', True, 0.125),
                                      ('generation', False, 0.25)):
            with self.subTest(stage=stage, loaded=loaded):
                now = [loop.time()]
                cancelled, late, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
                deadlines = []
                real_timeout = asyncio.timeout

                def track_timeout(delay):
                    deadline = real_timeout(delay)
                    deadlines.append(deadline)
                    return deadline

                async def wait_for_tail():
                    self.assertEqual(deadlines[-1].when(), now[0] + budget)
                    now[0] += budget
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        cancelled.set()
                        raise
                    late.set()
                    return b'"done":true,"response":"too late"}'

                stream = Body([b'{', wait_for_tail])
                waiting = httpx.Response(200, stream=stream)
                residency = waiting if stage == 'residency' else ps(*([{'model': MODEL}] if loaded else []))
                generation = waiting if stage == 'generation' else None
                with patch.object(loop, 'time', lambda: now[0]), \
                        patch.object(loop, 'slow_callback_duration', float('inf')), \
                        patch.object(probe.asyncio, 'timeout', side_effect=track_timeout) as timer:
                    result, calls = await self.exchange(probe, residency, generation, clock=loop.time,
                                                        loaded_timeout=0.125, cold_timeout=0.25)
                    release.set()
                    await asyncio.sleep(0)
                self.assertTrue(cancelled.is_set())
                self.assertTrue(stream.closed)
                self.assertFalse(late.is_set())
                self.assertTrue(deadlines[-1].expired())
                self.assertIs(result['loaded'], loaded)
                timers = [call.args[0] for call in timer.call_args_list]
                if stage == 'residency':
                    self.assertEqual(timers, [5])
                    self.assertEqual(calls, [('GET', '/api/ps')])
                    self.assertEqual((result['decision'], result['reason']), ('UNKNOWN', 'residency_timeout'))
                    self.assertIsNone(result['elapsed_seconds'])
                else:
                    self.assertEqual(timers, [5, budget])
                    self.assertEqual(calls, [('GET', '/api/ps'), ('POST', '/api/generate')])
                    self.assertEqual((result['decision'], result['reason']), ('TIMEOUT', 'slow_or_unavailable'))
                    self.assertEqual((result['timeout_seconds'], result['elapsed_seconds']), (budget, budget))
