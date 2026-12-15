import io
import json
import subprocess
import sys
import threading
import time
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
sys.path.insert(0, str(SETUP))

TARGET = 'worker:exact'
ORIGIN = 'http://127.0.0.1:11434'
RUNNER_PORT = 49152
OWNER = (2468, 638000000000000000)
RUNNER = (RUNNER_PORT, 9753, OWNER[1] + 1)
NATIVE_OWNER = (2468, 133000000000000000)
NATIVE_RUNNER = (RUNNER_PORT, 9753, NATIVE_OWNER[1] + 1)
SECRET = 'private prompt (never return this)'
DIGEST = 'a' * 64
RESIDENT = {'models': [{'name': TARGET, 'digest': DIGEST}]}
TAGS = {'models': [{'name': TARGET, 'digest': DIGEST, 'size': 10, 'details': {'format': 'gguf'}}]}


def slots(*flags):
    return [{'id': i, 'is_processing': flag, 'prompt': SECRET}
            for i, flag in enumerate(flags)]


def props(total):
    return {'total_slots': total, 'model_alias': 'different', 'private': SECRET}


class Clock:
    def __init__(self):
        self.now = 10.0

    def __call__(self):
        return self.now


class FakeSocket:
    def __init__(self, wire, clock=None, drift=0):
        self.wire = io.BytesIO(wire)
        self.clock, self.drift = clock, drift
        self.addresses, self.requests, self.timeouts = [], [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def connect(self, address):
        self.addresses.append(address)

    def sendall(self, request):
        self.requests.append(request)

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def recv(self, size):
        if self.clock:
            self.clock.now += self.drift
            size = min(size, 10)
        return self.wire.read(size)


def response(body):
    return (b'HTTP/1.1 200 OK\r\nContent-Length: ' + str(len(body)).encode()
            + b'\r\n\r\n' + body)


class AdmissionProbe(unittest.TestCase):
    def setUp(self):
        self.m = import_module('busy_guard.probe')
        self.clock = Clock()
        self.calls = []
        self.runner_owners = []
        self.samples = {'/api/ps': RESIDENT, '/api/tags': TAGS, '/slots': slots(False), '/props': props(1)}
        self.delays = {}
        self.runner = RUNNER
        self.runner_recheck = RUNNER
        self.guard_socket = patch.object(self.m.socket, 'socket', side_effect=AssertionError('real socket forbidden'))
        self.guard_process = patch.object(subprocess, 'Popen', side_effect=AssertionError('real process forbidden'))
        self.guard_reader = patch.object(self.m, '_read_identity', side_effect=AssertionError('real Win32 forbidden'))
        self.no_socket = self.guard_socket.start()
        self.no_process = self.guard_process.start()
        self.no_reader = self.guard_reader.start()
        self.addCleanup(self.guard_reader.stop)
        self.addCleanup(self.guard_socket.stop)
        self.addCleanup(self.guard_process.stop)
        self.addCleanup(self.no_socket.assert_not_called)
        self.addCleanup(self.no_process.assert_not_called)
        self.addCleanup(self.no_reader.assert_not_called)

    def fetch(self, host, port, path, deadline, clock):
        self.calls.append((host, port, path, deadline, clock()))
        self.clock.now += self.delays.get(path, 0)
        value = self.samples[path]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    def verify_listener(self, host, port, deadline, clock):
        stage = 'listener_recheck' if 'listener' in self.paths() else 'listener'
        self.calls.append((host, port, 'listener', deadline, clock()))
        self.clock.now += self.delays.get(stage, 0)
        return OWNER

    def resolve(self, host, port, owner, deadline, clock):
        self.runner_owners.append(owner)
        recheck = 'resolve' in self.paths()
        self.calls.append((host, port, 'resolve', deadline, clock()))
        self.clock.now += self.delays.get('resolve_recheck' if recheck else 'resolve', 0)
        token = self.runner_recheck if recheck else self.runner
        if isinstance(token, Exception):
            raise token
        return token

    def observe(self, target=TARGET, origin=ORIGIN, *args, **override):
        kwargs = dict(fetch=self.fetch, verify_listener=self.verify_listener,
                      resolve=self.resolve, clock=self.clock, platform='win32')
        kwargs.update(override)
        result = self.m.observe(target, origin, *args, **kwargs)
        self.assertTrue(all(owner == OWNER for owner in self.runner_owners))
        self.assertEqual(set(result), {'decision', 'reason', 'active', 'total'})
        self.assertNotIn(SECRET, repr(result))
        return result

    def assert_unknown(self, result, reason=None):
        self.assertEqual((result['decision'], result['active'], result['total']), ('UNKNOWN', None, None))
        if reason:
            self.assertEqual(result['reason'], reason)

    def paths(self):
        return [call[2] for call in self.calls]

    def test_native_resident_refuses_before_runner_discovery_or_http(self):
        for transport in ({}, {'fetch': self.m._fetch}):
            with self.subTest(explicit_fetch=bool(transport)):
                # Extra prompt-free fake responses expose attempted runner GETs
                # in RED; the production path must never reach those sockets.
                sockets = [FakeSocket(response(json.dumps(body).encode())) for body in
                           (RESIDENT, TAGS, RESIDENT, TAGS, {'total_slots': 1}, [], RESIDENT)]

                def read(host, port, expected_owner, require_runner, deadline, clock):
                    return NATIVE_OWNER, NATIVE_RUNNER if require_runner else None

                with patch.object(self.m, '_read_identity', side_effect=read) as identity, \
                        patch.object(self.m.socket, 'socket', side_effect=sockets) as connect:
                    result, fresh_until = self.m.observe_with_freshness(
                        TARGET, ORIGIN, clock=self.clock, platform='win32', **transport)

                requests = [(address, request.split(b'\r\n', 1)[0]) for sock in sockets
                            for address in sock.addresses for request in sock.requests]
                with self.subTest(check='requests'):
                    self.assertEqual(requests, [(('127.0.0.1', 11434), b'GET /api/ps HTTP/1.1'),
                                                (('127.0.0.1', 11434), b'GET /api/tags HTTP/1.1')])
                    self.assertEqual(connect.call_count, 2)
                with self.subTest(check='identity'):
                    self.assertEqual([call.args[:5] for call in identity.call_args_list],
                                     [('127.0.0.1', 11434, None, False, 13.0)])
                with self.subTest(check='result'):
                    self.assertEqual(result, dict(decision='UNKNOWN', reason='slot_privacy_unverified',
                                                  active=None, total=None))
                    self.assertIsNone(fresh_until)

    def test_native_transport_refuses_runner_paths_and_variants_before_socket(self):
        for path in ('/slots', '/props', '/slots?fail_on_no_slot=1', '/slots/', '/%73lots',
                     '/api/ps?x=1', '/api/tags/', '/api/ps\r\nGET /slots',
                     'http://127.0.0.1:49152/slots'):
            with self.subTest(path=path), \
                    patch.object(self.m.socket, 'socket', return_value=FakeSocket(b'')) as opened:
                with self.assertRaises(ValueError):
                    self.m._fetch('127.0.0.1', RUNNER_PORT, path, 13.0, self.clock)
                opened.assert_not_called()

    def test_synthetic_resident_uses_one_combined_read_per_runner_checkpoint(self):
        def read(host, port, expected_owner, require_runner, deadline, clock):
            self.calls.append((host, port, 'combined' if require_runner else 'native_listener',
                               deadline, clock()))
            self.assertIsNot(clock, self.clock)
            self.assertEqual(expected_owner, NATIVE_OWNER if require_runner else None)
            return NATIVE_OWNER, NATIVE_RUNNER if require_runner else None

        with patch.object(self.m, '_read_identity', side_effect=read) as identity:
            result = self.observe(TARGET, ORIGIN, 12.25, verify_listener=None, resolve=None)
        with self.subTest(check='decision'):
            self.assertEqual(result, dict(decision='CLEAR', reason='slot_available', active=0, total=1))
        with self.subTest(check='identity checkpoints'):
            self.assertEqual([call.args[:5] for call in identity.call_args_list], [
                ('127.0.0.1', 11434, None, False, 12.25),
                ('127.0.0.1', 11434, NATIVE_OWNER, True, 12.25),
                ('127.0.0.1', 11434, NATIVE_OWNER, True, 12.25)])
        self.assertEqual([call[:4] for call in self.calls], [
            ('127.0.0.1', 11434, 'native_listener', 12.25),
            ('127.0.0.1', 11434, '/api/ps', 12.25), ('127.0.0.1', 11434, '/api/tags', 12.25),
            ('127.0.0.1', 11434, 'combined', 12.25),
            ('127.0.0.1', 11434, '/api/ps', 12.25), ('127.0.0.1', 11434, '/api/tags', 12.25),
            ('127.0.0.1', RUNNER_PORT, '/props', 12.25), ('127.0.0.1', RUNNER_PORT, '/slots', 12.25),
            ('127.0.0.1', 11434, '/api/ps', 12.25), ('127.0.0.1', 11434, 'combined', 12.25)])


    def test_capacity_and_fixed_destinations(self):
        for flags, expected in [((False,), ('CLEAR', 0, 1)), ((True,), ('BUSY', 1, 1)),
                                ((True, False), ('CLEAR', 1, 2)), ((True, True), ('BUSY', 2, 2))]:
            with self.subTest(flags=flags):
                self.calls.clear()
                self.samples['/slots'] = slots(*flags)
                self.samples['/props'] = props(len(flags))
                result = self.observe()
                self.assertEqual((result['decision'], result['active'], result['total']), expected)
                self.assertEqual([call[:4] for call in self.calls], [
                    ('127.0.0.1', 11434, 'listener', 13.0),
                    ('127.0.0.1', 11434, '/api/ps', 13.0), ('127.0.0.1', 11434, '/api/tags', 13.0),
                    ('127.0.0.1', 11434, 'resolve', 13.0),
                    ('127.0.0.1', 11434, '/api/ps', 13.0), ('127.0.0.1', 11434, '/api/tags', 13.0),
                    ('127.0.0.1', RUNNER_PORT, '/props', 13.0),
                    ('127.0.0.1', RUNNER_PORT, '/slots', 13.0), ('127.0.0.1', 11434, '/api/ps', 13.0),
                    ('127.0.0.1', 11434, 'listener', 13.0), ('127.0.0.1', 11434, 'resolve', 13.0)])

    def test_cold_requires_exact_installed_tag_and_skips_runner(self):
        self.samples['/api/ps'] = {'models': []}
        self.assertEqual(self.observe(), dict(decision='CLEAR', reason='cold_start_no_models_reported',
                                              active=None, total=None))
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'listener'])
        self.calls.clear()
        self.assert_unknown(self.observe('worker'), 'target_not_installed')
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags'])

    def test_listener_recheck_rejects_replaced_or_invalid_owner(self):
        for cold in (True, False):
            self.samples['/api/ps'] = {'models': []} if cold else RESIDENT
            for value in ((OWNER[0] + 1, OWNER[1]), (OWNER[0], OWNER[1] + 1),
                          None, list(OWNER), (True, OWNER[1]), RuntimeError(SECRET)):
                with self.subTest(cold=cold, value=value):
                    self.calls.clear()

                    def verify_listener(*args):
                        owner = self.verify_listener(*args)
                        if self.paths().count('listener') == 1:
                            return owner
                        if isinstance(value, Exception):
                            raise value
                        return value

                    reason = 'observation_failed' if isinstance(value, Exception) else 'listener_unverified'
                    self.assert_unknown(self.observe(verify_listener=verify_listener), reason)
                    self.assertEqual(self.paths().count('listener'), 2)
                    self.assertEqual(self.paths().count('resolve'), 0 if cold else 1)
                    self.assertEqual(self.paths()[-2:], ['/api/tags' if cold else '/api/ps', 'listener'])

    def test_external_deadline_is_shared_by_every_io_and_capped_by_standalone_budget(self):
        for supplied, expected in ((10.625, 10.625), (30, 13.0)):
            with self.subTest(supplied=supplied):
                self.calls.clear()
                cancelled = threading.Event()
                self.assertEqual(self.observe(TARGET, ORIGIN, supplied, cancelled)['decision'], 'CLEAR')
                self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'resolve',
                                                '/api/ps', '/api/tags', '/props', '/slots', '/api/ps',
                                                'listener', 'resolve'])
                self.assertEqual({call[3] for call in self.calls}, {expected})
                self.assertFalse(cancelled.is_set())

    def test_invalid_or_expired_inputs_fail_closed_without_io(self):
        class FakeEvent:
            def is_set(self):
                raise AssertionError('must not call an untrusted cancellation method')

        class DerivedEvent(threading.Event):
            is_set = FakeEvent.is_set

        preset = threading.Event()
        preset.set()
        invalid_deadlines = (9.0, 10.0, float('inf'), float('-inf'), float('nan'), True, '11.0', object())
        cases = [(value, None) for value in invalid_deadlines]
        cases.extend([(11.0, preset), (11.0, FakeEvent()), (11.0, DerivedEvent())])
        for deadline, cancelled in cases:
            with self.subTest(deadline=deadline, event_type=type(cancelled)):
                self.assert_unknown(self.observe(deadline=deadline, cancelled=cancelled), 'observation_timeout')
                self.assertEqual(self.calls, [])

    def test_cancellation_during_stalled_discovery_prevents_later_fetch(self):
        for name, adapter, expected in (('verify_listener', self.verify_listener, ['listener']),
                                        ('resolve', self.resolve, ['listener', '/api/ps', '/api/tags', 'resolve'])):
            with self.subTest(adapter=name):
                self.calls.clear()
                entered, release, cancelled = (threading.Event() for _ in range(3))
                workers, results = [], []

                def stalled(*args):
                    workers.append(threading.current_thread())
                    value = adapter(*args)
                    entered.set()
                    release.wait(2.0)
                    return value

                def call_probe():
                    results.append(self.observe(deadline=11.0, cancelled=cancelled, **{name: stalled}))

                caller = threading.Thread(target=call_probe, daemon=True)
                caller.start()
                try:
                    self.assertTrue(entered.wait(1.0))
                    cancelled.set()
                    caller.join(0.5)
                    self.assertFalse(caller.is_alive(), 'caller did not observe cancellation')
                    self.assertTrue(workers[0].is_alive())
                    self.assert_unknown(self.observe(), 'observation_in_progress')
                finally:
                    release.set()
                    caller.join(2.0)
                    for worker in workers:
                        worker.join(1.0)
                self.assertFalse(workers[0].is_alive())
                self.assert_unknown(results[0], 'observation_timeout')
                self.assertEqual(self.paths(), expected)

    def test_short_real_deadline_returns_while_worker_keeps_guard(self):
        entered, release = threading.Event(), threading.Event()
        workers = []

        def stalled(*args):
            workers.append(threading.current_thread())
            entered.set()
            release.wait(2.0)
            return OWNER

        try:
            started = time.monotonic()
            self.assert_unknown(self.observe(deadline=started + 0.3, clock=time.monotonic,
                                             verify_listener=stalled), 'observation_timeout')
            self.assertTrue(entered.is_set())
            self.assertLess(time.monotonic() - started, 1.0)
            self.assertTrue(workers[0].is_alive())
            self.assert_unknown(self.observe(), 'observation_in_progress')
        finally:
            release.set()
            for worker in workers:
                worker.join(1.0)
        self.assertFalse(workers[0].is_alive())
        self.assertEqual(self.calls, [])
        self.assertEqual(self.observe()['decision'], 'CLEAR')

    def test_cancellation_at_final_sample_or_caller_freshness_prevents_clear(self):
        for cancel_in_fetch in (True, False):
            with self.subTest(cancel_in_fetch=cancel_in_fetch):
                self.calls.clear()
                cancelled = threading.Event()
                caller = threading.current_thread()
                fresh = self.m._fresh

                def fetch(*args):
                    value = self.fetch(*args)
                    if cancel_in_fetch and self.paths().count('/api/ps') == 3:
                        cancelled.set()
                    return value

                def freshness(*args):
                    if not cancel_in_fetch and threading.current_thread() is caller:
                        cancelled.set()
                    return fresh(*args)

                with patch.object(self.m, '_fresh', side_effect=freshness):
                    self.assert_unknown(self.observe(cancelled=cancelled, fetch=fetch), 'observation_timeout')
                self.assertTrue(cancelled.is_set())
                tail = ['/slots', '/api/ps'] if cancel_in_fetch else ['/slots', '/api/ps', 'listener', 'resolve']
                self.assertEqual(self.paths()[-len(tail):], tail)

    def test_coordinator_passes_original_deadline_to_actual_probe(self):
        coordinator = import_module('busy_guard.admission').AdmissionCoordinator
        audit_records, evidence = [], []

        def metadata(deadline, cancelled):
            self.clock.now += 0.25
            return dict(status='candidate', reason='local_snapshot', model=TARGET, origin=ORIGIN)

        def audit(record, deadline, cancelled):
            audit_records.append(record)
            return True

        def observe(*args):
            value = self.m.observe_with_freshness(*args, fetch=self.fetch, clock=self.clock, platform='win32')
            evidence.append(value)
            return value

        with patch.object(self.m, '_read_identity', side_effect=[(NATIVE_OWNER, None),
                          (NATIVE_OWNER, NATIVE_RUNNER), (NATIVE_OWNER, NATIVE_RUNNER)]) as native:
            result = coordinator(capture_identity=lambda: True, metadata=metadata, observe=observe,
                                 audit=audit, clock=self.clock, budget=1.0).assess()
        self.assertEqual((result['decision'], result['reason'], result['audit_acknowledged']),
                         ('CLEAR', 'slot_available', True))
        self.assertEqual(audit_records, [dict(status='CLEAR', reason='slot_available',
                                              attempt_id=result['attempt_id'])])
        self.assertEqual({call[3] for call in self.calls}, {11.0})
        self.assertEqual(evidence, [(dict(decision='CLEAR', reason='slot_available', active=0, total=1), 11.0)])
        self.assertEqual([call.args[:5] for call in native.call_args_list], [
            ('127.0.0.1', 11434, None, False, 11.0),
            ('127.0.0.1', 11434, NATIVE_OWNER, True, 11.0),
            ('127.0.0.1', 11434, NATIVE_OWNER, True, 11.0)])
        for private in (SECRET, TARGET, ORIGIN, str(NATIVE_OWNER[1]), str(NATIVE_RUNNER[1])):
            self.assertNotIn(private, repr((result, evidence, audit_records)))

    def test_coordinator_uses_actual_oldest_decisive_sample_after_identity_rechecks(self):
        coordinator = import_module('busy_guard.admission').AdmissionCoordinator
        for cold, processing, expiry in ((True, False, 11.125), (False, False, 11.75), (False, True, 11.75)):
            for mode in ('immediate', 'slow_audit', 'slow_recheck'):
                with self.subTest(cold=cold, processing=processing, mode=mode):
                    self.clock.now = 10.0
                    self.calls.clear()
                    self.runner_owners.clear()
                    self.samples['/api/ps'] = {'models': []} if cold else RESIDENT
                    self.samples['/slots'] = slots(processing)
                    self.delays = {'listener': 0.125, '/api/ps': 0.125, '/api/tags': 0.125,
                                   'resolve': 0.375, 'listener_recheck': 0.125, 'resolve_recheck': 0.125}
                    if mode == 'slow_recheck':
                        self.delays['listener_recheck' if cold else 'resolve_recheck'] = 1.0
                    records, evidence = [], []

                    def observe(*args):
                        value = self.m.observe_with_freshness(
                            *args, fetch=self.fetch, verify_listener=self.verify_listener,
                            resolve=self.resolve, clock=self.clock, platform='win32')
                        evidence.append((value, self.clock.now))
                        return value

                    def audit(record, deadline, cancelled):
                        records.append(record)
                        if mode == 'slow_audit':
                            self.clock.now = expiry + 0.125
                        return True

                    actual = coordinator(capture_identity=lambda: True, metadata=lambda deadline, cancelled: dict(
                        status='candidate', reason='local_snapshot', model=TARGET, origin=ORIGIN),
                        observe=observe, audit=audit, clock=self.clock).assess()
                    [(pair, observed_at)] = evidence
                    self.assertIs(type(pair), tuple)
                    observation, fresh_until = pair
                    self.assertIs(type(observation), dict)
                    self.assertEqual(set(observation), {'decision', 'reason', 'active', 'total'})
                    self.assertEqual(self.paths().count('listener'), 2)
                    self.assertEqual(self.paths()[-1], 'listener' if cold else 'resolve')
                    self.assertEqual(self.runner_owners, [] if cold else [OWNER, OWNER])
                    status = 'BUSY' if processing else 'CLEAR'
                    reason = ('cold_start_no_models_reported' if cold else
                              'all_slots_occupied' if processing else 'slot_available')
                    initial = dict(status=status, reason=reason, attempt_id=actual['attempt_id'])
                    stale = dict(initial, status='UNKNOWN', reason='stale_sample')
                    ps_starts = [call[4] for call in self.calls if call[2] == '/api/ps']
                    self.assertEqual(ps_starts[0 if cold else 1] + 1.0, expiry)
                    self.assertEqual(fresh_until, None if mode == 'slow_recheck' else expiry)
                    self.assertEqual(observation['decision'], 'UNKNOWN' if mode == 'slow_recheck' else status)
                    if mode != 'slow_recheck':
                        self.assertLess(self.calls[-1][4], observed_at)
                        self.assertLess(observed_at, fresh_until)
                    self.assertEqual(records, {'immediate': [initial], 'slow_audit': [initial, stale],
                                               'slow_recheck': [stale]}[mode])
                    self.assertEqual(actual['decision'], status if mode == 'immediate' else 'UNKNOWN')
                    self.assertTrue(actual['audit_acknowledged'])
                    self.assertLess(self.clock.now, 13.0)
                    for private in (SECRET, TARGET, ORIGIN, str(OWNER[1]), str(RUNNER[1])):
                        self.assertNotIn(private, repr((evidence, actual, records)))

    def test_coordinator_refuses_probe_evidence_from_offset_clock(self):
        coordinator = import_module('busy_guard.admission').AdmissionCoordinator
        self.samples['/api/ps'] = {'models': []}
        evidence, records = [], []

        def observe(*args):
            value = self.m.observe_with_freshness(
                *args, fetch=self.fetch, verify_listener=self.verify_listener,
                resolve=self.resolve, clock=lambda: self.clock() + 0.5, platform='win32')
            evidence.append(value)
            return value

        def audit(record, deadline, cancelled):
            records.append(record)
            return True

        actual = coordinator(capture_identity=lambda: True, metadata=lambda deadline, cancelled: dict(
            status='candidate', reason='local_snapshot', model=TARGET, origin=ORIGIN),
            observe=observe, audit=audit, clock=self.clock).assess()
        self.assertEqual(evidence, [(dict(decision='CLEAR', reason='cold_start_no_models_reported',
                                          active=None, total=None), 11.5)])
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'listener'])
        self.assertEqual((actual['decision'], actual['reason'], actual['audit_acknowledged']),
                         ('UNKNOWN', 'invalid_observation', True))
        self.assertEqual(records, [dict(status='UNKNOWN', reason='invalid_observation',
                                        attempt_id=actual['attempt_id'])])

    def test_unverified_listener_cannot_clear_cold(self):
        self.samples['/api/ps'] = {'models': []}
        with patch.object(self.m, '_read_identity', return_value=None) as native:
            self.assert_unknown(self.observe(verify_listener=None, resolve=None), 'listener_unverified')
        self.assertEqual(native.call_args.args[:5], ('127.0.0.1', 11434, None, False, 13.0))
        native.assert_called_once()
        self.assertEqual(self.paths(), [])

    def test_slow_runner_lookup_uses_fresh_matching_evidence(self):
        for processing, decision in ((False, 'CLEAR'), (True, 'BUSY')):
            with self.subTest(processing=processing):
                self.clock.now = 10.0
                self.calls.clear()
                self.delays = {'resolve': 1.5, '/api/tags': 0.125, '/slots': 0.125}
                self.samples['/slots'] = slots(processing)
                result = self.observe()
                self.assertEqual((result['decision'], result['active'], result['total']),
                                 (decision, int(processing), 1))
                self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'resolve',
                                                '/api/ps', '/api/tags', '/props', '/slots', '/api/ps',
                                                'listener', 'resolve'])
                self.assertGreater(self.clock.now - self.calls[2][4], 1.0)
                self.assertLess(self.clock.now, 13.0)

    def test_changed_or_ambiguous_evidence_after_discovery_skips_slot_queries(self):
        new_digest = 'b' * 64
        changed_ps = {'models': [{'name': TARGET, 'digest': new_digest}]}
        changed_tags = {'models': [dict(TAGS['models'][0], digest=new_digest)]}
        for ps, tags in (({'models': []}, TAGS),
                         ({'models': [{'name': 'other:exact', 'digest': DIGEST}]}, TAGS),
                         (changed_ps, TAGS), (RESIDENT, changed_tags), (changed_ps, changed_tags),
                         ({'models': RESIDENT['models'] * 2}, TAGS),
                         (RESIDENT, {'models': TAGS['models'] * 2})):
            with self.subTest(ps=ps, tags=tags):
                self.calls.clear()
                self.samples.update({'/api/ps': RESIDENT, '/api/tags': TAGS})

                def resolve(*args):
                    runner = self.resolve(*args)
                    self.samples.update({'/api/ps': ps, '/api/tags': tags})
                    return runner

                self.assert_unknown(self.observe(resolve=resolve), 'residency_changed')
                self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'resolve',
                                                '/api/ps', '/api/tags'])

    def test_refreshed_evidence_can_age_out_before_total_deadline(self):
        self.delays = {'resolve': 1.25, '/slots': 0.25}

        def fetch(host, port, path, deadline, clock):
            value = self.fetch(host, port, path, deadline, clock)
            if path == '/api/ps' and self.paths().count('/api/ps') == 2:
                self.clock.now += 0.875
            return value

        self.assert_unknown(self.observe(fetch=fetch), 'stale_sample')
        self.assertEqual(self.paths()[-3:], ['/props', '/slots', '/api/ps'])
        self.assertLess(self.clock.now, 13.0)

    def test_runner_lookup_past_deadline_never_refreshes(self):
        self.delays = {'resolve': 3.125}
        self.assert_unknown(self.observe(), 'observation_timeout')
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'resolve'])

    def test_stale_cold_evidence_never_discovers_runner(self):
        self.samples['/api/ps'] = {'models': []}
        self.delays = {'/api/tags': 1.125}
        self.assert_unknown(self.observe(), 'stale_sample')
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags'])

    def test_changed_residency_after_slot_read_is_unknown(self):
        for changed in ({'models': []}, {'models': [{'name': TARGET, 'digest': 'b' * 64}]},
                        {'models': [*RESIDENT['models'], {'name': 'other:exact'}]}):
            with self.subTest(changed=changed):
                self.calls.clear()
                self.samples['/api/ps'] = RESIDENT

                def fetch(host, port, path, deadline, clock):
                    value = self.fetch(host, port, path, deadline, clock)
                    if path == '/slots':
                        self.samples['/api/ps'] = changed
                    return value

                self.assert_unknown(self.observe(fetch=fetch), 'residency_changed')
                self.assertEqual(self.paths()[-2:], ['/slots', '/api/ps'])

    def test_partial_slots_and_unsupported_props_are_unknown(self):
        for props in ({'total_slots': 2}, {}, {'total_slots': True}, {'total_slots': '1'},
                      {'total_slots': 0}, {'total_slots': -1}, []):
            with self.subTest(props=props):
                self.samples['/props'] = props
                self.assert_unknown(self.observe(), 'slot_capacity_unverified')

    def test_unavailable_digest_never_probes_runner(self):
        for row in ({'name': TARGET}, {'name': TARGET, 'digest': 'b' * 64}):
            with self.subTest(row=row):
                self.calls.clear()
                self.samples['/api/ps'] = {'models': [row]}
                self.assert_unknown(self.observe(), 'resident_digest_unverified')
                self.assertNotIn('resolve', self.paths())

    def test_non_loopback_and_non_bare_origins_never_call_io(self):
        for bad in (None, '', 'http://10.0.0.1:11434', 'http://localhost.evil:11434',
                    'http://localhost@127.0.0.1:11434', 'http://127.0.0.1:11434/v1',
                    ORIGIN + '/', ORIGIN + '?', ORIGIN + '#', ORIGIN + '?x=y', ORIGIN + '#x',
                    ORIGIN + '\r\n', ORIGIN + '\\evil', 'http://127.1:11434',
                    'http://[::1%12]:11434', 'http://127.0.0.1:0', 'http://localhost:65536',
                    'http://localhost:', 'https://localhost:11434'):
            with self.subTest(origin=bad):
                self.assert_unknown(self.observe(origin=bad), 'invalid_origin')
        self.assertEqual(self.calls, [])

    def test_localhost_is_pinned_and_ipv6_is_literal(self):
        self.samples['/api/ps'] = {'models': []}
        self.assertEqual(self.observe(origin='http://localhost:23')['decision'], 'CLEAR')
        self.assertEqual(self.calls[0][:2], ('127.0.0.1', 23))
        self.calls.clear()
        self.assertEqual(self.observe(origin='http://[::1]:11434')['decision'], 'CLEAR')
        self.assertEqual(self.calls[0][:2], ('::1', 11434))

    def test_unsupported_platform_and_invalid_target_skip_io(self):
        self.assert_unknown(self.observe(platform='linux'), 'unsupported_platform')
        self.assert_unknown(self.observe(target='worker:cloud'), 'invalid_target')
        self.assertEqual(self.calls, [])

    def test_other_models_and_bad_observations_never_probe_runner(self):
        for ps, tags in [({'models': [{'name': 'other:exact'}]}, TAGS),
                         ({'models': [*RESIDENT['models'], {'name': 'other:exact'}]}, TAGS),
                         ({'models': [*RESIDENT['models'], None]}, TAGS), ({}, TAGS),
                         (RESIDENT, {'models': [*TAGS['models'], None]}), (RESIDENT, {}),
                         (RESIDENT, {'models': []}), (b'{"models": [', TAGS),
                         (b'{"models":[],"models":[]}', TAGS), (RESIDENT, b'{"models": [')]:
            with self.subTest(ps=ps, tags=tags):
                self.calls.clear()
                self.samples.update({'/api/ps': ps, '/api/tags': tags})
                self.assert_unknown(self.observe())
                self.assertNotIn('resolve', self.paths())
                self.assertNotIn('/slots', self.paths())

    def test_raw_invalid_slot_arrays_are_not_filtered(self):
        for bad in ([], {}, [*slots(False), None], [*slots(False), *slots(True)],
                    [{'id': 0, 'is_processing': 0}], b'[{"id": 0'):
            self.calls.clear()
            self.samples['/slots'] = bad
            self.assert_unknown(self.observe())
            self.assertEqual(self.paths().count('listener'), 1)
            self.assertEqual(self.paths().count('resolve'), 1)

    def test_resolver_missing_ambiguous_or_untrusted_result(self):
        for bad in (None, list(RUNNER), RUNNER_PORT, RUNNER[:2], (*RUNNER, 1),
                    (True, *RUNNER[1:]), (0, *RUNNER[1:]), (65536, *RUNNER[1:]),
                    (11434, *RUNNER[1:]), (RUNNER_PORT, True, RUNNER[2]),
                    (RUNNER_PORT, 0, RUNNER[2]), (*RUNNER[:2], True),
                    (*RUNNER[:2], 0), (*RUNNER[:2], OWNER[1] - 1)):
            self.runner = bad
            self.calls.clear()
            self.assert_unknown(self.observe(), 'runner_unverified')
            self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags', 'resolve'])

    def test_runner_recheck_rejects_replaced_or_invalid_identity(self):
        for value in ((RUNNER_PORT, RUNNER[1] + 1, RUNNER[2]),
                      (*RUNNER[:2], RUNNER[2] + 1), (RUNNER_PORT + 1, *RUNNER[1:]),
                      None, list(RUNNER), (True, *RUNNER[1:]), (65536, *RUNNER[1:]),
                      (RUNNER_PORT, True, RUNNER[2]), (*RUNNER[:2], 0), RuntimeError(SECRET)):
            with self.subTest(value=value):
                self.calls.clear()
                self.samples['/slots'] = slots(True)
                self.runner_recheck = value
                reason = 'observation_failed' if isinstance(value, Exception) else 'runner_unverified'
                self.assert_unknown(self.observe(), reason)
                self.assertEqual(self.paths()[-3:], ['/api/ps', 'listener', 'resolve'])
                self.assertEqual(self.paths().count('resolve'), 2)

    def test_timeout_after_final_probe_or_during_a_recheck_stops_io(self):
        for stage, tail in (('fetch', ['/slots', '/api/ps']),
                            ('listener_recheck', ['/api/ps', 'listener']),
                            ('resolve_recheck', ['listener', 'resolve'])):
            with self.subTest(stage=stage):
                self.clock.now = 10.0
                self.calls.clear()
                self.delays = {stage: 3.0}
                workers = []

                def fetch(*args):
                    value = self.fetch(*args)
                    if self.paths().count('/api/ps') == 3:
                        workers.append(threading.current_thread())
                        if stage == 'fetch':
                            self.clock.now = 13.0
                    return value

                try:
                    result = self.observe(fetch=fetch)
                finally:
                    for worker in workers:
                        worker.join(1.0)
                self.assert_unknown(result, 'observation_timeout')
                self.assertEqual(self.paths()[-2:], tail)
                self.assertEqual({call[3] for call in self.calls}, {13.0})

    def test_cancellation_during_listener_recheck_skips_runner_recheck(self):
        cancelled = threading.Event()
        workers = []

        def verify_listener(*args):
            value = self.verify_listener(*args)
            if self.paths().count('listener') == 2:
                workers.append(threading.current_thread())
                cancelled.set()
            return value

        try:
            result = self.observe(cancelled=cancelled, verify_listener=verify_listener)
        finally:
            for worker in workers:
                worker.join(1.0)
        self.assert_unknown(result, 'observation_timeout')
        self.assertEqual(self.paths()[-2:], ['/api/ps', 'listener'])
        self.assertEqual(self.paths().count('resolve'), 1)

    def test_rechecks_cannot_admit_samples_that_age_out(self):
        for cold, stage in ((True, 'listener'), (False, 'listener'), (False, 'resolve')):
            with self.subTest(cold=cold, stage=stage):
                self.clock.now = 10.0
                self.calls.clear()
                self.delays = {stage + '_recheck': 1.125}
                self.samples['/api/ps'] = {'models': []} if cold else RESIDENT
                self.assert_unknown(self.observe(), 'stale_sample')
                self.assertEqual(self.paths().count(stage), 2)
                self.assertEqual(self.paths().count('resolve'), 0 if cold else (1 if stage == 'listener' else 2))
                self.assertLess(self.clock.now, 13.0)

    def test_exceptions_are_sanitized(self):
        self.samples['/api/ps'] = OSError(SECRET)
        self.assert_unknown(self.observe())
        self.samples['/api/ps'] = RESIDENT
        self.runner = RuntimeError(SECRET)
        self.assert_unknown(self.observe())

    def test_invalid_classifier_result_is_sanitized_and_skips_runner(self):
        invalid = {'decision': 'BUSY', 'reason': SECRET, 'active': 10, 'total': 1}
        with patch.object(self.m, 'classify', side_effect=[
                self.m.classify(TARGET, None), invalid]):
            self.assert_unknown(self.observe(), 'invalid_classification')
        self.assertEqual(self.paths(), ['listener', '/api/ps', '/api/tags'])

    def test_oversized_samples_at_any_endpoint(self):
        old = self.samples.copy()
        for endpoint in old:
            self.samples.update(old)
            self.samples[endpoint] = b' ' * self.m.MAX_JSON_BYTES + b'[]'
            self.assert_unknown(self.observe())

    def test_deadline_exhaustion_stops_later_io(self):
        native = ['listener', '/api/ps', '/api/tags']
        discovery = [*native, 'resolve']
        runner = [*discovery, '/api/ps', '/api/tags', '/props']
        for stage, expected in [('listener', ['listener']), ('/api/ps', native[:2]),
                                ('resolve', discovery), ('/props', runner),
                                ('/slots', [*runner, '/slots'])]:
            self.clock.now = 10.0
            self.calls.clear()
            self.delays = {stage: 3.0}
            self.assert_unknown(self.observe(), 'observation_timeout')
            self.assertEqual(self.paths(), expected)

    def test_age_uses_start_of_decisive_request(self):
        self.samples['/api/ps'] = {'models': []}
        self.delays['/api/tags'] = 1.01
        self.assert_unknown(self.observe(), 'stale_sample')
        self.delays['/api/tags'] = 1.0
        self.assertEqual(self.observe()['decision'], 'CLEAR')
        self.samples['/api/ps'] = RESIDENT
        self.delays['/api/tags'] = 1.25
        self.assert_unknown(self.observe(), 'stale_sample')
        self.delays['/api/tags'] = 0
        self.delays['/slots'] = 1.01
        self.assert_unknown(self.observe(), 'stale_sample')

    def test_refresh_delay_cannot_hide_stale_slots(self):
        def fetch(host, port, path, deadline, clock):
            if path == '/api/ps' and '/slots' in self.paths():
                self.clock.now += 1.01
            return self.fetch(host, port, path, deadline, clock)

        self.assert_unknown(self.observe(fetch=fetch), 'stale_sample')

    def test_synthetic_blocked_combined_read_keeps_single_flight_until_cleanup(self):
        release = threading.Event()
        workers, stopped = [], []

        def stuck(host, port, expected_owner, require_runner, deadline, clock):
            if not require_runner:
                return NATIVE_OWNER, None
            workers.append(threading.current_thread())
            release.wait(2.0)
            try:
                clock()
            except TimeoutError:
                stopped.append(True)
            return NATIVE_OWNER, NATIVE_RUNNER

        def observe_fixture():
            return self.m.observe(TARGET, ORIGIN, deadline=10.3, fetch=self.fetch,
                                  clock=self.clock, platform='win32')

        try:
            with patch.object(self, 'fetch', wraps=self.fetch) as fetch, \
                    patch.object(self.m, '_read_identity', side_effect=stuck) as native:
                self.assert_unknown(observe_fixture(), 'observation_timeout')
                self.assertEqual(len(workers), 1)
                self.assertTrue(workers[0].is_alive())
                for _ in range(3):
                    self.assert_unknown(observe_fixture(), 'observation_in_progress')
                self.assertEqual([call.args[2:4] for call in native.call_args_list],
                                 [(None, False), (NATIVE_OWNER, True)])
                release.set()
                workers[0].join(1.0)
                self.assertFalse(workers[0].is_alive())
                self.assertEqual(stopped, [True])
                self.assertEqual(self.paths(), ['/api/ps', '/api/tags'])
                self.assertEqual(fetch.call_count, 2)
                native.side_effect = None
                native.return_value = None
                self.assert_unknown(observe_fixture(), 'listener_unverified')
                self.assertEqual(native.call_count, 3)
                self.assertEqual(fetch.call_count, 2)
        finally:
            release.set()
            for worker in workers:
                worker.join(1.0)

    def test_direct_transport_ignores_proxy_and_does_not_follow_redirect(self):
        redirect = (b'HTTP/1.1 302 Found\r\nLocation: http://10.0.0.1/private\r\n'
                    b'Content-Length: 0\r\n\r\n')
        sock = FakeSocket(redirect)
        with patch('urllib.request.getproxies', return_value={'http': 'http://10.0.0.1:123'}) as proxies, \
                patch.object(self.m.socket, 'socket', return_value=sock) as connect:
            self.assert_unknown(self.observe(origin='http://localhost:11434', fetch=None))
        proxies.assert_not_called()
        self.assertEqual(connect.call_count, 1)
        self.assertEqual(sock.addresses, [('127.0.0.1', 11434)])
        self.assertEqual(len(sock.requests), 1)
        self.assertTrue(sock.requests[0].startswith(b'GET /api/ps HTTP/1.1\r\n'))
        self.assertNotIn(b'private', sock.requests[0])

    def test_transport_requires_complete_framing_and_bounds_wire(self):
        body = b'{"models": []}'
        chunked = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n'
        frame = b'%x\r\n%s\r\n0\r\n\r\n' % (len(body), body)
        for wire in (response(body)[:-1], response(body) + b'x',
                     response(body).replace(b'\r\n', b'\n'),
                     response(body).replace(b'OK\r\n', b'OK\n'),
                     response(body).replace(b'\r\n\r\n', b'\r\n\n'),
                     response(body).replace(b'200 OK', b'2000 OK'),
                     response(body).replace(b'200 OK', b'200 OK\x00'),
                     response(body).replace(b'Content-Length:', b'X-Test: good\r\n folded\r\nContent-Length:'),
                     response(body).replace(b'Content-Length:', b'Content-Length: 14\r\ncontent-length:'),
                     response(body).replace(b'Content-Length:', b'Transfer-Encoding: chunked\r\nContent-Length:'),
                     chunked + frame[:-2], chunked + frame + b'x',
                     response(b'x' * (self.m.MAX_JSON_BYTES + 65536))):
            sock = FakeSocket(wire)
            with patch.object(self.m.socket, 'socket', return_value=sock) as connect:
                self.assert_unknown(self.observe(fetch=None))
            self.assertEqual(connect.call_count, 1)
        for wire in (response(body), chunked + frame):
            with patch.object(self.m.socket, 'socket', side_effect=[FakeSocket(wire),
                              FakeSocket(response(json.dumps(TAGS).encode()))]):
                self.assertEqual(self.observe(fetch=None)['decision'], 'CLEAR')

    def test_transport_checks_absolute_deadline_while_reading(self):
        sock = FakeSocket(response(b'{"models": []}'), self.clock, 0.75)
        with patch.object(self.m.socket, 'socket', return_value=sock):
            self.assert_unknown(self.observe(fetch=None), 'observation_timeout')
        self.assertEqual(sock.timeouts[-1], 0.75)

    def test_native_cold_checks_only_listener_and_sends_only_fixed_gets(self):
        events = []
        sockets = [FakeSocket(response(json.dumps(body).encode())) for body in ({'models': []}, TAGS)]

        def read(host, port, expected_owner, require_runner, deadline, clock):
            events.append(('read', host, port, expected_owner, require_runner, deadline, clock()))
            return NATIVE_OWNER, None

        def open_socket(*args):
            events.append(('socket', *args))
            return sockets[sum(event[0] == 'socket' for event in events) - 1]

        with patch.object(self.m, '_read_identity', side_effect=read), \
                patch.object(self.m.socket, 'socket', side_effect=open_socket):
            result, fresh_until = self.m.observe_with_freshness(TARGET, 'http://[::1]:11434', 12.25,
                                                               clock=self.clock, platform='win32')
        self.assertEqual(result, dict(decision='CLEAR', reason='cold_start_no_models_reported',
                                      active=None, total=None))
        self.assertEqual(fresh_until, 11.0)
        socket_args = ('socket', self.m.socket.AF_INET6, self.m.socket.SOCK_STREAM)
        self.assertEqual(events, [('read', '::1', 11434, None, False, 12.25, 10.0), socket_args, socket_args,
                                  ('read', '::1', 11434, NATIVE_OWNER, False, 12.25, 10.0)])
        for sock, path in zip(sockets, (b'/api/ps', b'/api/tags')):
            self.assertEqual(sock.addresses, [('::1', 11434)])
            self.assertEqual(sock.requests, [b'GET ' + path + b' HTTP/1.1\r\nHost: [::1]:11434\r\n'
                                             b'Accept: application/json\r\nConnection: close\r\n\r\n'])

    def test_native_listener_rejects_malformed_and_replaced_identity(self):
        good = (NATIVE_OWNER, None)
        self.samples['/api/ps'] = {'models': []}
        malformed = (None, (), b'', list(good), good[:1], (*good, SECRET),
                     (None, None), (list(NATIVE_OWNER), None), ((0, NATIVE_OWNER[1]), None),
                     ((True, NATIVE_OWNER[1]), None), ((2**32, NATIVE_OWNER[1]), None),
                     ((NATIVE_OWNER[0], 0), None), ((NATIVE_OWNER[0], 2**64), None),
                     (NATIVE_OWNER, NATIVE_RUNNER))
        replaced = ((OWNER, None), ((NATIVE_OWNER[0] + 1, NATIVE_OWNER[1]), None))
        for final in (False, True):
            for value in malformed + (replaced if final else ()):
                with self.subTest(final=final, value=value):
                    self.calls.clear()
                    replies = [good, value] if final else [value]
                    with patch.object(self.m, '_read_identity', side_effect=replies) as native:
                        self.assert_unknown(self.observe(verify_listener=None, resolve=None), 'listener_unverified')
                    self.assertEqual(native.call_count, len(replies))
                    self.assertEqual(self.paths(), ['/api/ps', '/api/tags'] if final else [])

    def test_native_combined_rejects_refusal_malformed_and_changed_identity(self):
        listener = (NATIVE_OWNER, None)
        good = (NATIVE_OWNER, NATIVE_RUNNER)
        malformed = (None, (), list(good), good[:1], (*good, SECRET), listener,
                     (OWNER, RUNNER), ((NATIVE_OWNER[0] + 1, NATIVE_OWNER[1]), NATIVE_RUNNER))
        bad_runners = (list(NATIVE_RUNNER), NATIVE_RUNNER[:2], (11434, *NATIVE_RUNNER[1:]),
                       (0, *NATIVE_RUNNER[1:]), (65536, *NATIVE_RUNNER[1:]),
                       ('49152', *NATIVE_RUNNER[1:]), (True, *NATIVE_RUNNER[1:]),
                       (RUNNER_PORT, 0, NATIVE_RUNNER[2]), (RUNNER_PORT, 2**32, NATIVE_RUNNER[2]),
                       (RUNNER_PORT, True, NATIVE_RUNNER[2]), (RUNNER_PORT, *NATIVE_OWNER),
                       (*NATIVE_RUNNER[:2], 0), (*NATIVE_RUNNER[:2], 2**64),
                       (*NATIVE_RUNNER[:2], NATIVE_OWNER[1] - 1))
        changed_runners = ((RUNNER_PORT + 1, *NATIVE_RUNNER[1:]),
                           (RUNNER_PORT, NATIVE_RUNNER[1] + 1, NATIVE_RUNNER[2]),
                           (*NATIVE_RUNNER[:2], NATIVE_RUNNER[2] + 1), RUNNER)
        for final in (False, True):
            runners = bad_runners + (changed_runners if final else ())
            for value in malformed + tuple((NATIVE_OWNER, runner) for runner in runners):
                with self.subTest(final=final, value=value):
                    self.calls.clear()
                    replies = [listener, good, value] if final else [listener, value]
                    # In particular, None is the native contract for a binding/address
                    # collision, access denial or ambiguous process topology.
                    with patch.object(self.m, '_read_identity', side_effect=replies) as native:
                        self.assert_unknown(self.observe(verify_listener=None, resolve=None), 'runner_unverified')
                    self.assertEqual(native.call_count, len(replies))
                    expected = ['/api/ps', '/api/tags']
                    if final:
                        expected += ['/api/ps', '/api/tags', '/props', '/slots', '/api/ps']
                    self.assertEqual(self.paths(), expected)

    def test_native_identity_is_not_mixed_with_single_custom_callback(self):
        for adapters in (dict(verify_listener=None), dict(resolve=None)):
            with self.subTest(adapters=adapters):
                self.assert_unknown(self.observe(**adapters), 'invalid_identity_adapters')
        self.assertEqual(self.calls, [])

    def test_native_final_read_cannot_reset_freshness_or_use_inclusive_deadline(self):
        for cold in (True, False):
            for delay, deadline, expected in ((1.0, 13.0, 'CLEAR'), (1.125, 13.0, 'stale_sample'),
                                              (1.0, 11.0, 'observation_timeout')):
                with self.subTest(cold=cold, delay=delay, deadline=deadline):
                    self.clock.now = 10.0
                    self.calls.clear()
                    self.samples['/api/ps'] = {'models': []} if cold else RESIDENT
                    reads, workers = [], []

                    def read(host, port, expected_owner, require_runner, received_deadline, clock):
                        reads.append((expected_owner, require_runner, received_deadline))
                        workers.append(threading.current_thread())
                        if len(reads) == (2 if cold else 3):
                            self.clock.now += delay
                        return NATIVE_OWNER, NATIVE_RUNNER if require_runner else None

                    with patch.object(self.m, '_read_identity', side_effect=read):
                        try:
                            result, fresh_until = self.m.observe_with_freshness(
                                TARGET, ORIGIN, deadline, fetch=self.fetch, clock=self.clock, platform='win32')
                        finally:
                            for worker in workers:
                                worker.join(1.0)
                    if expected == 'CLEAR':
                        self.assertEqual((result['decision'], fresh_until), ('CLEAR', 11.0))
                    else:
                        self.assert_unknown(result, expected)
                        self.assertIsNone(fresh_until)
                    self.assertEqual(reads, [(None, False, deadline)] +
                                     [(NATIVE_OWNER, not cold, deadline)] * (1 if cold else 2))
                    paths = ['/api/ps', '/api/tags']
                    if not cold:
                        paths += ['/api/ps', '/api/tags', '/props', '/slots', '/api/ps']
                    self.assertEqual(self.paths(), paths)

    def test_native_middle_read_stops_io_on_cancellation_or_exclusive_deadline(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.clock.now = 10.0
                self.calls.clear()
                cancelled = threading.Event()
                workers, cancellation_seen = [], []

                def read(host, port, expected_owner, require_runner, deadline, clock):
                    workers.append(threading.current_thread())
                    if require_runner:
                        if cancel:
                            cancelled.set()
                            try:
                                clock()
                            except TimeoutError:
                                cancellation_seen.append(True)
                        else:
                            self.clock.now = deadline
                    return NATIVE_OWNER, NATIVE_RUNNER if require_runner else None

                with patch.object(self.m, '_read_identity', side_effect=read) as native:
                    try:
                        result = self.observe(deadline=12.25, cancelled=cancelled, verify_listener=None, resolve=None)
                    finally:
                        for worker in workers:
                            worker.join(1.0)
                self.assert_unknown(result, 'observation_timeout')
                self.assertEqual(native.call_count, 2)
                self.assertEqual(cancellation_seen, [True] if cancel else [])
                self.assertEqual(self.paths(), ['/api/ps', '/api/tags'])
