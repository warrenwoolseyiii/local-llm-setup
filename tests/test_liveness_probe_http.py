"""Exercise http.client with in-memory wire streams; never open a socket."""
import contextlib
import importlib.util
import io
import json
import socket
import sys
import unittest
from unittest.mock import Mock, patch

from tests.test_liveness_backend import PLUGIN, load_wrapper, sandbox

SPEC = importlib.util.spec_from_file_location('test_probe_http', PLUGIN / 'probe_http.py')
assert SPEC is not None and SPEC.loader is not None
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
MODEL = 'synthetic-model:Tag'
BASE = 'http://localhost:11434/v1/'


def wire(status, body=b'', headers=None):
    fields = {'Content-Length': str(len(body))} if headers is None else headers
    return (f'HTTP/1.1 {status} Test\r\n' + ''.join(f'{key}: {value}\r\n' for key, value in fields.items())
            + '\r\n').encode() + body


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('unexpected network')))
        self.transport = self.enterContext(patch('socket.create_connection', side_effect=AssertionError('unexpected TCP')))
        self.resolve = self.enterContext(patch('socket.getaddrinfo', return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 11434)),
        ]))
        self.open_socket = self.enterContext(patch('socket.socket', side_effect=AssertionError('unexpected socket')))

    def reply(self, raw):
        socket = Mock()
        socket.makefile.return_value = io.BytesIO(raw)
        self.open_socket.side_effect = None
        self.open_socket.return_value = socket
        return socket

    def test_exact_urls_and_payload_without_credentials(self):
        ps = self.reply(wire(200, json.dumps({'models': [{'name': MODEL}]}).encode()))
        self.assertEqual(probe.probe('ps', MODEL, BASE), 'LOADED')
        ps.connect.assert_called_once_with(('127.0.0.1', 11434))
        self.assertEqual(ps.sendall.call_args.args[0].split(b'\r\n')[0], b'GET /api/ps HTTP/1.1')
        gen = self.reply(wire(200, json.dumps({'done': True, 'response': 'hello', 'model': MODEL}).encode()))
        self.assertEqual(probe.probe('generate', MODEL, BASE), 'RESPONSIVE')
        request, payload = [entry.args[0] for entry in gen.sendall.call_args_list]
        self.assertEqual(request.split(b'\r\n')[0], b'POST /api/generate HTTP/1.1')
        self.assertNotIn(b'Authorization:', request)
        self.assertEqual(json.loads(payload), {'model': MODEL, 'prompt': 'Reply with hello.', 'stream': False,
                                              'think': False, 'options': {'num_predict': 4}})
        self.assertEqual(self.open_socket.call_count, 2)
        self.transport.assert_not_called()

    def test_residency_cold_valid_only(self):
        for raw, expected in ((b'{"models":[]}', 'COLD'), (b'{"models":[{"model":"other"}]}', 'COLD'),
                              (b'{"models":[{}]}', 'UNKNOWN'), (b'{"error":"private","models":[]}', 'UNKNOWN'),
                              (b'{"models":null}', 'UNKNOWN'),
                              (b'{"models":[{"name":"synthetic-model:latest"}]}', 'COLD')):
            with self.subTest(expected=expected):
                self.reply(wire(200, raw))
                self.assertEqual(probe.probe('ps', MODEL, BASE), expected)
        for status, expected in ((503, 'UNAVAILABLE'), (403, 'UNKNOWN'), (401, 'UNKNOWN'), (302, 'UNKNOWN')):
            with self.subTest(status=status):
                self.reply(wire(status))
                self.assertEqual(probe.probe('ps', MODEL, BASE), expected)

    def test_residency_latest_matches_untagged_exactly(self):
        for actual, expected in (('syn:latest', 'LOADED'), ('Syn:latest', 'COLD'), ('syn:tag', 'COLD')):
            with self.subTest(actual=actual):
                self.reply(wire(200, json.dumps({'models': [{'name': actual}]}).encode()))
                self.assertEqual(probe.probe('ps', 'syn', BASE), expected)

    def test_namespaced_tags_and_latest(self):
        model = 'hf.co/user/model'
        self.reply(wire(200, json.dumps({'models': [{'name': model + ':latest'}]}).encode()))
        self.assertEqual(probe.probe('ps', model, BASE), 'LOADED')
        tagged = model + ':Q4_K_M'
        self.reply(wire(200, json.dumps({'done': True, 'response': 'hello', 'model': tagged}).encode()))
        self.assertEqual(probe.probe('generate', tagged, BASE), 'RESPONSIVE')
        self.open_socket.reset_mock()
        for rejected in (model + ':cloud', 'user//model', 'user/../model', 'user/model:'):
            self.assertEqual(probe.probe('generate', rejected, BASE), 'UNKNOWN')
        self.open_socket.assert_not_called()

    def test_http_and_json_fail_closed(self):
        cases = [(wire(code), 'UNAVAILABLE') for code in (500, 502, 503, 504)]
        cases += [(wire(501), 'UNKNOWN'), (wire(505), 'UNKNOWN'), (wire(403), 'UNKNOWN'), (wire(404), 'UNKNOWN'),
                 (wire(302, headers={'Location': 'http://remote.invalid', 'Content-Length': '0'}), 'UNKNOWN'),
                 (wire(200, b'<private>'), 'UNKNOWN'), (wire(200, b'[]'), 'UNKNOWN'),
                 (wire(200, b' ' * (probe.MAX_JSON_BYTES + 1)), 'UNKNOWN'),
                 (wire(200, b' ' * (probe.MAX_JSON_BYTES + 1), headers={}), 'UNKNOWN'),
                 (wire(200, b'{"done":true,"response":"hello"}', headers={'Content-Length': '90'}), 'UNKNOWN'),
                 (wire(200, b'{"done":true,"response":"hello","other":NaN}'), 'UNKNOWN'),
                 (wire(200, b'?', headers={'Content-Encoding': 'gzip'}), 'UNKNOWN')]
        for index, (raw, expected) in enumerate(cases):
            with self.subTest(index=index), self.assertNoLogs():
                self.reply(raw)
                prior = self.open_socket.call_count
                self.assertEqual(probe.probe('generate', MODEL, BASE), expected)
                self.assertEqual(self.open_socket.call_count, prior + 1)

    def test_result_validation_requires_matching_model(self):
        payload = {'done': True, 'response': 'synthetic private output'}
        for plus, expected in (({}, 'UNKNOWN'), ({'model': 'syn:latest'}, 'RESPONSIVE'),
                               ({'model': 'syn'}, 'RESPONSIVE'), ({'model': 'syn:'}, 'UNKNOWN'),
                               ({'model': 'other:latest'}, 'UNKNOWN'), ({'model': None}, 'UNKNOWN'),
                               ({'error': None}, 'UNKNOWN'), ({'done': 1}, 'UNKNOWN'),
                               ({'response': None}, 'UNKNOWN')):
            with self.subTest(expected=expected):
                self.reply(wire(200, json.dumps({**payload, **plus}).encode()))
                self.assertEqual(probe.probe('generate', 'syn', BASE), expected)

    def test_transport_timeout_unreachable_and_permission(self):
        for error, expected in ((TimeoutError, 'TIMEOUT'), (ConnectionRefusedError, 'UNAVAILABLE'),
                                (PermissionError, 'UNKNOWN')):
            with self.subTest(error=error):
                self.reply(b'').connect.side_effect = error('synthetic private error')
                self.assertEqual(probe.probe('generate', MODEL, BASE), expected)
                self.assertEqual(probe.probe('ps', MODEL, BASE), expected)

    def test_localhost_without_loopback_answer_sends_nothing(self):
        wire_socket = self.reply(wire(200, b'{"models":[]}'))
        with patch('socket.getaddrinfo', return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 11434)),
        ]) as resolve, patch('socket.socket') as open_socket:
            self.assertEqual(probe.probe('ps', MODEL, BASE), 'UNKNOWN')
        resolve.assert_called_once()
        open_socket.assert_not_called()
        self.transport.assert_not_called()
        wire_socket.sendall.assert_not_called()

    def test_localhost_uses_numeric_loopback_from_mixed_answers(self):
        wire_socket = self.reply(wire(200, b'{"models":[]}'))
        with patch('socket.getaddrinfo', return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 11434)),
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 11434, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 11434)),
        ]) as resolve, patch('socket.socket', return_value=wire_socket) as open_socket:
            self.assertEqual(probe.probe('ps', MODEL, BASE), 'COLD')
        resolve.assert_called_once()
        open_socket.assert_called_once_with(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        wire_socket.connect.assert_called_once_with(('::1', 11434, 0, 0))
        self.transport.assert_not_called()
        self.assertIn(b'\r\nHost: localhost:11434\r\n', wire_socket.sendall.call_args.args[0])

    def test_localhost_falls_back_to_ipv4_without_resolving_again(self):
        wire_socket = self.reply(wire(200, b'{"models":[]}'))
        ipv6 = Mock()
        ipv6.connect.side_effect = ConnectionRefusedError
        self.resolve.return_value = [
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 11434, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', 11434)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 11434)),
        ]
        self.open_socket.side_effect = [ipv6, wire_socket]
        self.assertEqual(probe.probe('ps', MODEL, BASE), 'COLD')
        self.resolve.assert_called_once()
        ipv6.connect.assert_called_once_with(('::1', 11434, 0, 0))
        ipv6.close.assert_called_once()
        ipv6.sendall.assert_not_called()
        wire_socket.connect.assert_called_once_with(('127.0.0.1', 11434))
        self.assertEqual(self.open_socket.call_count, 2)

    def test_localhost_permission_denial_preserves_original_error_on_close_failure(self):
        ipv6, ipv4 = Mock(), Mock()
        denied = PermissionError('synthetic permission denial')
        ipv6.connect.side_effect = denied
        ipv6.close.side_effect = ConnectionRefusedError
        ipv4.connect.side_effect = ConnectionRefusedError
        self.resolve.return_value = [
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('::1', 11434, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 11434)),
        ]
        self.open_socket.side_effect = [ipv6, ipv4]
        with self.assertRaises(PermissionError) as error:
            probe._connect_loopback(('localhost', 11434), 5, None)
        self.assertIs(error.exception, denied)
        ipv6.close.assert_called_once()
        ipv4.connect.assert_not_called()

    def test_literal_loopback_skips_resolution_and_denies_remote(self):
        for base, expected in (('http://127.0.0.1', ('127.0.0.1', 80)),
                               ('http://[::1]:11434/v1', ('::1', 11434, 0, 0))):
            wire_socket = self.reply(wire(200, b'{"models":[]}'))
            self.assertEqual(probe.probe('ps', MODEL, base), 'COLD')
            wire_socket.connect.assert_called_once_with(expected)
        self.open_socket.reset_mock()
        for base in ('http://127.0.0.2', 'http://localhost.', 'http://remote.invalid/v1', 'http://100.64.0.1',
                     'http://localhost:0', 'http://localhost:65536', 'http://localhost/#', 'http://localhost/?',
                     'http://private@localhost', 'http://localhost/a', 'https://localhost', 'http://localhost\n',
                     'http://[::1%25eth0]', 'http://localhost\\v1'):
            with self.subTest(base=base):
                self.assertEqual(probe.probe('generate', MODEL, base), 'UNKNOWN')
        self.open_socket.assert_not_called()
        self.resolve.assert_not_called()

    def test_helper_prints_only_fixed_status(self):
        body = json.dumps({'done': True, 'response': 'synthetic private output', 'model': MODEL}).encode()
        chunked = b''.join(f'{len(chunk):X}\r\n'.encode() + chunk + b'\r\n' for chunk in (body[:8], body[8:]))
        self.reply(wire(200, chunked + b'0\r\n\r\n', {'Transfer-Encoding': 'chunked'}))
        data = json.dumps({'operation': 'generate', 'model': MODEL, 'endpoint': BASE}).encode()
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, 'stdin', Mock(buffer=io.BytesIO(data))), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            probe.main()
        self.assertEqual(stdout.getvalue(), 'RESPONSIVE\n')
        self.assertEqual(stderr.getvalue(), '')

    def test_trickled_stdlib_body_cannot_extend_parent_wall_budget(self):
        sandbox(self)
        wrapper = load_wrapper(self)
        now = 0

        class Trickle(io.BytesIO):
            def read(self, size=-1):
                nonlocal now
                if size > 2:
                    now += 10  # Three body chunks arrive below the socket's idle timeout.
                return super().read(size)

        body = json.dumps({'done': True, 'response': 'hello', 'model': MODEL}).encode()
        chunks = (body[:8], body[8:16], body[16:])
        framed = b''.join(f'{len(chunk):X}\r\n'.encode() + chunk + b'\r\n' for chunk in chunks)
        ps = self.reply(wire(200, json.dumps({'models': [{'name': MODEL}]}).encode()))
        gen = Mock()
        gen.makefile.return_value = Trickle(wire(200, framed + b'0\r\n\r\n', {'Transfer-Encoding': 'chunked'}))
        self.open_socket.side_effect = [ps, gen]

        def fake_child(input_bytes, *, timeout):
            request = json.loads(input_bytes)
            start = now
            child_status = wrapper.probe_http.probe(request['operation'], request['model'], request['endpoint'])
            if request['operation'] == 'generate':
                self.assertEqual(timeout, 30)
                self.assertEqual(child_status, 'RESPONSIVE')  # the transport's idle bound alone didn't stop it
                self.assertEqual(now - start, 30)
            return child_status.encode(), None

        children = [Mock(returncode=0), Mock(returncode=0)]
        for child in children:
            child.communicate.side_effect = fake_child
        with patch.object(wrapper.subprocess, 'Popen', side_effect=children), \
             patch.object(wrapper.time, 'monotonic', side_effect=lambda: now):
            self.assertEqual(wrapper._probe(MODEL, 'http://127.0.0.1:11434/v1/'), 'TIMEOUT')
        self.assertEqual(self.open_socket.call_count, 2)
