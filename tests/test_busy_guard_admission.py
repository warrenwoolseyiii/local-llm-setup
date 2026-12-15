import json
import logging
import os.path
import sys
import threading
import time
import unittest
from contextvars import ContextVar
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..',
                                'coding-env-setup', 'hermes-setup'))

from busy_guard.admission import AdmissionCoordinator
from busy_guard.binding import evaluate_binding

TAG = 'fixture-private:exact'
ORIGIN = 'http://127.0.0.1:19001'
SECRET = 'private task/password/path'


def candidate():
    return evaluate_binding(
        {'model': {'default': TAG, 'provider': 'custom', 'api_mode': 'chat_completions',
                   'base_url': ORIGIN + '/v1'}},
        dict.fromkeys(('no_managed_scope', 'no_external_secret_sources',
                       'no_scoped_env_override', 'no_custom_credential_pool_ambiguity',
                       'no_managed_worker_or_frozen_config'), True),
        parser=lambda tag, provider, *, custom_ids: ('', tag), builtin_alias_names=set(),
    )


def result(decision, reason, active=None, total=None):
    return dict(decision=decision, reason=reason, active=active, total=total)


CLEAR = result('CLEAR', 'slot_available', 0, 1)


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.capture = Mock(return_value=True)
        self.metadata = Mock(side_effect=self.snapshot)
        self.observe = Mock(return_value=(CLEAR, 101.0))
        self.audit = Mock(return_value=True)
        for path in ('subprocess.Popen', 'socket.socket'):
            forbidden = self.enterContext(patch(path, side_effect=AssertionError('forbidden I/O')))
            self.addCleanup(forbidden.assert_not_called)

    @staticmethod
    def snapshot(deadline, cancelled):
        return candidate()

    def coordinator(self, **overrides):
        adapters = dict(capture_identity=self.capture, metadata=self.metadata,
                        observe=self.observe, audit=self.audit, clock=lambda: self.now)
        return AdmissionCoordinator(**(adapters | overrides))

    def assert_decision(self, actual, expected, acknowledged=True):
        self.assertEqual(actual, dict(expected, audit_acknowledged=acknowledged,
                                     attempt_id=actual['attempt_id']))
        self.assertRegex(actual['attempt_id'], r'^(?:[0-9a-f]{32}|0)$')
        for secret in TAG, ORIGIN, SECRET:
            self.assertNotIn(secret, repr(actual))
        if acknowledged:
            record, _, cancelled = self.audit.call_args.args
            self.assertEqual(record, {'status': expected['decision'],
                'reason': expected['reason'], 'attempt_id': actual['attempt_id']})
            self.assertIs(type(cancelled), threading.Event)

    def assert_unknown(self, actual, reason, acknowledged=True):
        self.assert_decision(actual, result('UNKNOWN', reason), acknowledged)

    def test_attempt_ids_use_independent_entropy_and_match_acknowledged_records(self):
        ids = ('0123456789abcdef' * 2, 'fedcba9876543210' * 2)
        coordinators = [self.coordinator(), self.coordinator()]
        with patch('secrets.token_hex', side_effect=ids) as entropy:
            for coordinator, expected_id in zip(coordinators, ids):
                actual = coordinator.assess()
                self.assertEqual(actual['attempt_id'], expected_id)
                self.assert_decision(actual, CLEAR)
        self.assertEqual([call.args for call in entropy.call_args_list], [(16,), (16,)])

    def test_failed_or_invalid_entropy_refuses_before_identity_or_worker_start(self):
        for value in (OSError(SECRET), SECRET, 'ab', 'A' * 32, 'f' * 33, 'a' * 32 + '\n', 1):
            with self.subTest(value=value), patch('secrets.token_hex') as entropy, \
                    patch.object(threading.Thread, 'start', side_effect=AssertionError('unexpected start')) as start:
                if isinstance(value, Exception):
                    entropy.side_effect = value
                else:
                    entropy.return_value = value
                actual = self.coordinator().assess()
                self.assert_unknown(actual, 'assessment_failed', False)
                self.assertEqual(actual['attempt_id'], '0')
                entropy.assert_called_once_with(16)
                for callback in (self.capture, self.metadata, self.observe, self.audit, start):
                    callback.assert_not_called()

    def test_valid_decisions_and_minimal_audit(self):
        ids = set()
        for observed in (CLEAR, result('BUSY', 'all_slots_occupied', 2, 2),
                         result('CLEAR', 'cold_start_no_models_reported'),
                         result('UNKNOWN', 'runner_unverified')):
            with self.subTest(observed=observed):
                self.observe.return_value = (observed, None if observed['decision'] == 'UNKNOWN' else 101.0)
                actual = self.coordinator().assess()
                self.assert_decision(actual, observed)
                ids.add(actual['attempt_id'])
        self.assertEqual(len(ids), 4)

    def test_replaced_cold_listener_is_audited_without_identity_or_counts(self):
        observe = import_module('busy_guard.probe').observe_with_freshness
        payloads = {
            '/api/ps': {'models': []},
            '/api/tags': {'models': [{'name': TAG, 'digest': 'a' * 64, 'size': 10,
                                      'details': {'format': 'gguf'}}]},
        }
        verify = Mock(side_effect=[(2468, 638000000000000000), (9753, 638000000000000001)])
        fetch = Mock(side_effect=lambda host, port, path, deadline, clock: json.dumps(payloads[path]).encode())
        resolve = Mock(side_effect=AssertionError('cold observation must not resolve a runner'))
        self.observe.side_effect = lambda *args: observe(
            *args, platform='win32', verify_listener=verify, fetch=fetch, resolve=resolve, clock=lambda: self.now)
        self.assert_unknown(self.coordinator().assess(), 'listener_unverified')
        self.assertEqual(verify.call_count, 2)
        self.assertEqual([call.args[2] for call in fetch.call_args_list], ['/api/ps', '/api/tags'])
        resolve.assert_not_called()

    def test_resident_privacy_refusal_is_acknowledged_and_redacted(self):
        probe = import_module('busy_guard.probe')
        owner = (2468, 133000000000000000)
        model = {'name': TAG, 'digest': 'a' * 64}
        payloads = {
            '/api/ps': {'models': [model]},
            '/api/tags': {'models': [dict(model, size=10, details={'format': 'gguf'})]},
        }
        # A runner response is not available from this fake, even if requested.
        # The canary in the runner-refusal exception must not reach audit output.
        canary = 'synthetic-only prompt at X:\\private-slot\\prompt.txt'

        def fetch(host, port, path, deadline, clock):
            if (host, port) != ('127.0.0.1', 19001) or path not in payloads:
                raise AssertionError(canary)
            return json.dumps(payloads[path]).encode()

        def identity(host, port, expected_owner, require_runner, deadline, clock):
            return owner, (49152, 9753, owner[1] + 1) if require_runner else None

        def observe(*args):
            return probe.observe_with_freshness(*args, clock=lambda: self.now, platform='win32')

        with patch.object(probe, '_fetch', side_effect=fetch) as transport, \
                patch.object(probe, '_read_identity', side_effect=identity) as reader, \
                patch('secrets.token_hex', return_value='a' * 32):
            actual = self.coordinator(observe=observe).assess()

        with self.subTest(check='I/O'):
            self.assertEqual([call.args[:3] for call in transport.call_args_list],
                             [('127.0.0.1', 19001, '/api/ps'), ('127.0.0.1', 19001, '/api/tags')])
            self.assertEqual([call.args[:5] for call in reader.call_args_list],
                             [('127.0.0.1', 19001, None, False, 103.0)])
        with self.subTest(check='audit'):
            self.assert_unknown(actual, 'slot_privacy_unverified')
            self.audit.assert_called_once()
            for private in (canary, 'private-slot', TAG, ORIGIN, '/props', '/slots'):
                self.assertNotIn(private, repr((actual, self.audit.call_args.args[0])))

    def test_captures_caller_context_and_uses_one_daemon_and_original_deadline(self):
        active = ContextVar('active')
        token = active.set(True)
        self.addCleanup(active.reset, token)
        now = [100.0]
        steps = []

        def mark(value, elapsed):
            steps.append(threading.current_thread())
            now[0] += elapsed
            return value

        self.capture.side_effect = lambda: mark(active.get(), 0.5)
        self.metadata.side_effect = lambda deadline, cancelled: mark(candidate(), 0.5)
        self.observe.side_effect = lambda *args: mark((CLEAR, 102.0), 0.5)
        self.audit.side_effect = lambda record, deadline, cancelled: mark(True, 0.5)
        self.assert_decision(self.coordinator(clock=lambda: now[0]).assess(), CLEAR)
        self.assertIs(steps[0], threading.current_thread())
        self.assertIsNot(steps[1], steps[0])
        self.assertTrue(steps[1].daemon)
        self.assertEqual(steps[1:], [steps[1]] * 3)
        target, origin, deadline, cancelled = self.observe.call_args.args
        self.assertEqual((target, origin, deadline), (TAG, ORIGIN, 103.0))
        self.assertIsInstance(cancelled, threading.Event)
        self.assertFalse(cancelled.is_set())
        self.capture.assert_called_once_with()
        self.metadata.assert_called_once_with(deadline, cancelled)

    def test_metadata_observer_audit_and_correction_share_attempt_context(self):
        steps = []

        def capture():
            steps.append(('identity', threading.current_thread()))
            self.now = 100.25
            return True

        def metadata(deadline, cancelled):
            steps.append(('metadata', threading.current_thread(), deadline, cancelled))
            return candidate()

        def observe(target, origin, deadline, cancelled):
            steps.append(('observe', threading.current_thread(), deadline, cancelled))
            return CLEAR, 101.0

        def audit(record, deadline, cancelled):
            steps.append((record['status'], threading.current_thread(), deadline, cancelled))
            self.now = 101.125
            return True

        self.capture.side_effect = capture
        self.metadata.side_effect = metadata
        self.observe.side_effect = observe
        self.audit.side_effect = audit
        actual = self.coordinator(budget=5.0).assess()

        self.assertEqual(actual, dict(result('UNKNOWN', 'stale_sample'),
                                     audit_acknowledged=True, attempt_id=actual['attempt_id']))
        self.assertEqual([step[0] for step in steps], ['identity', 'metadata', 'observe', 'CLEAR', 'UNKNOWN'])
        self.assertIs(steps[0][1], threading.current_thread())
        _, worker, deadline, cancelled = steps[1]
        self.assertIsNot(worker, threading.current_thread())
        self.assertTrue(worker.daemon)
        self.assertEqual(deadline, 103.0)
        self.assertIs(type(cancelled), threading.Event)
        self.assertFalse(cancelled.is_set())
        for _, thread, other_deadline, other_cancelled in steps[2:]:
            self.assertIs(thread, worker)
            self.assertIs(other_deadline, deadline)
            self.assertIs(other_cancelled, cancelled)

    def test_identity_rejections_are_audited_without_metadata(self):
        for value, reason in ((False, 'untrusted_caller'), (1, 'invalid_identity'),
                              (None, 'identity_unavailable'), (SECRET, 'invalid_identity')):
            with self.subTest(value=value):
                self.capture.return_value = value
                self.assert_unknown(self.coordinator().assess(), reason)
        self.capture.side_effect = RuntimeError(SECRET)
        self.assert_unknown(self.coordinator().assess(), 'identity_unavailable')
        self.metadata.assert_not_called()
        self.observe.assert_not_called()
        self.assertEqual(self.audit.call_count, 5)

    def test_capture_consumes_deadline_no_other_callbacks(self):
        now = [20.0]

        def capture():
            now[0] = 23.0
            return True

        self.assert_unknown(self.coordinator(capture_identity=capture, clock=lambda: now[0]).assess(),
                            'assessment_timeout', False)
        self.metadata.assert_not_called()
        self.observe.assert_not_called()
        self.audit.assert_not_called()

    def test_metadata_raising_or_missing_candidate_is_audited(self):
        self.metadata.side_effect = RuntimeError(SECRET)
        self.assert_unknown(self.coordinator().assess(), 'metadata_failed')
        self.metadata.side_effect = None
        for metadata in (None, {'status': 'unknown', 'model': None, 'origin': None, 'reason': SECRET},
                         {'status': 'candidate'}, dict(candidate(), model=True),
                         dict(candidate(), origin='http://external.invalid'),
                         dict(candidate(), origin='http://localhost:65536'),
                         dict(candidate(), model='fixture:cloud'),
                         dict(candidate(), model=SECRET), dict(candidate(), reason=SECRET),
                         dict(candidate(), status=True), dict(candidate(), extra=SECRET)):
            with self.subTest(metadata=metadata):
                self.metadata.return_value = metadata
                self.assert_unknown(self.coordinator().assess(), 'binding_unavailable')
        self.observe.assert_not_called()

    def test_malformed_observations_are_redacted_and_audited(self):
        for observed in (None, dict(CLEAR, extra=SECRET), dict(CLEAR, reason=SECRET),
                         dict(CLEAR, decision=True), dict(CLEAR, reason=[]), dict(CLEAR, active=True),
                         dict(CLEAR, total=True), dict(CLEAR, active=-1), dict(CLEAR, total=0),
                         dict(CLEAR, active=1), dict(CLEAR, active=2), dict(CLEAR, active=0.0),
                         dict(CLEAR, total=None), result('BUSY', 'all_slots_occupied', 0, 1),
                         result('BUSY', 'slot_available', 1, 1),
                         result('CLEAR', 'cold_start_no_models_reported', 0, 1),
                         result('UNKNOWN', 'runner_unverified', 0, 1),
                         result('UNKNOWN', SECRET), result('OTHER', 'slot_available', 0, 1)):
            with self.subTest(observed=observed):
                self.observe.return_value = (observed, 101.0)
                self.assert_unknown(self.coordinator().assess(), 'invalid_observation')
        self.observe.side_effect = RuntimeError(SECRET)
        self.assert_unknown(self.coordinator().assess(), 'observation_failed')

    def test_invalid_freshness_is_redacted_before_audit(self):
        class Pair(tuple):
            pass

        class Observation(dict):
            pass

        invalid = [CLEAR, (CLEAR,), (CLEAR, 101.0, SECRET), [CLEAR, 101.0],
                   Pair((CLEAR, 101.0)), (Observation(CLEAR), 101.0),
                   (result('UNKNOWN', 'runner_unverified'), 101.0)]
        invalid.extend((CLEAR, expiry) for expiry in (
            None, '101.0', True, float('nan'), float('inf'), float('-inf'),
            10**400, 103.125, 102.0))  # 102 fits the deadline but not the sample age.
        for observed in invalid:
            with self.subTest(observed=observed):
                self.audit.reset_mock()
                self.observe.return_value = observed
                self.assert_unknown(self.coordinator().assess(), 'invalid_observation')
                self.audit.assert_called_once()

    def test_stale_on_arrival_is_audited_only_as_unknown(self):
        self.now = 101.125
        self.assert_unknown(self.coordinator().assess(), 'stale_sample')
        self.audit.assert_called_once()

    def test_boundary_and_after_audit_staleness(self):
        for observed in (CLEAR, result('BUSY', 'all_slots_occupied', 1, 1)):
            for after in (101.0, 101.125):
                with self.subTest(observed=observed, after=after):
                    self.now = 100.0
                    self.audit.reset_mock()
                    self.observe.return_value = (observed, 101.0)

                    def audit(record, deadline, cancelled):
                        self.now = after
                        return True

                    self.audit.side_effect = audit
                    actual = self.coordinator().assess()
                    records = [call.args[0] for call in self.audit.call_args_list]
                    initial = dict(status=observed['decision'], reason=observed['reason'],
                                   attempt_id=actual['attempt_id'])
                    if after == 101.0:
                        self.assert_decision(actual, observed)
                        self.assertEqual(records, [initial])
                    else:
                        self.assert_unknown(actual, 'stale_sample')
                        self.assertEqual(records, [initial, dict(initial, status='UNKNOWN', reason='stale_sample')])

    def test_stale_correction_failure_or_lateness_is_not_acknowledged(self):
        for failure in (False, RuntimeError(SECRET), 'late'):
            with self.subTest(failure=failure):
                self.now = 100.0
                self.audit.reset_mock()

                def audit(record, deadline, cancelled):
                    if record['status'] == 'CLEAR':
                        self.now = 101.125
                        return True
                    if failure == 'late':
                        self.now = 103.0
                        return True
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                self.audit.side_effect = audit
                actual = self.coordinator().assess()
                self.assert_unknown(actual, 'stale_sample', False)
                self.assertEqual([call.args[0] for call in self.audit.call_args_list], [
                    dict(status='CLEAR', reason='slot_available', attempt_id=actual['attempt_id']),
                    dict(status='UNKNOWN', reason='stale_sample', attempt_id=actual['attempt_id']),
                ])

    def test_expiry_during_daemon_teardown_is_corrected_before_publication(self):
        real_thread = threading.Thread
        workers, audit_threads = [], []

        def audit(record, deadline, cancelled):
            audit_threads.append(threading.current_thread())
            return True

        def delayed_exit(*, target, daemon):
            def run():
                target()
                self.now = 101.125

            worker = real_thread(target=run, daemon=daemon)
            workers.append(worker)
            return worker

        self.audit.side_effect = audit
        with patch('busy_guard.admission.threading.Thread', side_effect=delayed_exit):
            actual = self.coordinator().assess()
        self.assert_unknown(actual, 'stale_sample')
        self.assertEqual([call.args[0] for call in self.audit.call_args_list], [
            dict(status='CLEAR', reason='slot_available', attempt_id=actual['attempt_id']),
            dict(status='UNKNOWN', reason='stale_sample', attempt_id=actual['attempt_id']),
        ])
        self.assertEqual(len(workers), 2)
        self.assertEqual(audit_threads, workers)
        self.assertTrue(all(worker.daemon for worker in workers))
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.observe.assert_called_once()
        deadline, cancelled = self.observe.call_args.args[-2:]
        for call in self.audit.call_args_list:
            self.assertIs(call.args[1], deadline)
            self.assertIs(call.args[2], cancelled)

    def test_blocked_correction_is_unacknowledged_and_keeps_guard(self):
        release = threading.Event()
        workers = []
        self.observe.return_value = (CLEAR, 100.0625)

        def audit(record, deadline, cancelled):
            if record['status'] == 'CLEAR':
                self.now = 100.125
            else:
                workers.append(threading.current_thread())
                release.wait(2.0)
            return True

        self.audit.side_effect = audit
        try:
            actual = self.coordinator(budget=0.25).assess()
            self.assert_unknown(actual, 'stale_sample', False)
            self.assertEqual([call.args[0]['status'] for call in self.audit.call_args_list], ['CLEAR', 'UNKNOWN'])
            (worker,) = workers
            self.assertTrue(worker.is_alive())
            self.assertTrue(self.observe.call_args.args[3].is_set())
            self.assert_unknown(self.coordinator().assess(), 'assessment_in_progress', False)
        finally:
            release.set()
            for worker in workers:
                worker.join(1.0)
        self.assertFalse(workers[0].is_alive())

    def test_audit_requires_literal_acknowledgement(self):
        logger = logging.Logger('fixture-filtered')
        logger.addFilter(lambda record: False)
        for ack in (False, None, 1, 'True'):
            with self.subTest(ack=ack):
                self.audit.return_value = ack
                self.assert_unknown(self.coordinator().assess(), 'audit_failed', False)
        self.audit.side_effect = lambda record, deadline, cancelled: logger.warning('%s', record)
        self.assert_unknown(self.coordinator().assess(), 'audit_failed', False)
        self.audit.side_effect = RuntimeError(SECRET)
        self.assert_unknown(self.coordinator().assess(), 'audit_failed', False)
        self.assertEqual(self.audit.call_count, 6)

    def test_default_adapters_never_admit(self):
        self.assert_unknown(AdmissionCoordinator().assess(), 'audit_failed', False)
        self.assert_unknown(AdmissionCoordinator(audit=self.audit).assess(), 'identity_unavailable')
        self.assert_unknown(AdmissionCoordinator(capture_identity=self.capture, audit=self.audit).assess(),
                            'binding_unavailable')
        self.assert_unknown(AdmissionCoordinator(capture_identity=self.capture, metadata=self.metadata,
                                                 audit=self.audit).assess(), 'admission_unavailable')

    def test_task_cannot_supply_routing_arguments(self):
        with self.assertRaises(TypeError):
            self.coordinator().assess(task=SECRET, target=TAG, origin=ORIGIN)
        self.capture.assert_not_called()

    def check_blocked_stage(self, stage):
        entered, release = threading.Event(), threading.Event()
        threads, contexts = [], []

        def block(*args):
            threads.append(threading.current_thread())
            contexts.append(args[-2:])
            entered.set()
            if not release.wait(2.0):
                return None
            return {'metadata': candidate, 'observe': lambda: (CLEAR, 100.125), 'audit': lambda: True}[stage]()

        getattr(self, stage).side_effect = block
        budget = 0.15
        self.observe.return_value = (CLEAR, 100.125)
        started = time.monotonic()
        try:
            actual = self.coordinator(budget=budget).assess()
            self.assertTrue(entered.is_set())
            self.assertLess(time.monotonic() - started, 0.75)
            self.assert_unknown(actual, 'assessment_timeout', False)
            self.assertTrue(threads[0].is_alive())
            [(deadline, cancelled)] = contexts
            self.assertEqual(deadline, self.now + budget)
            self.assertIs(type(cancelled), threading.Event)
            self.assertTrue(cancelled.is_set())
            # Across coordinator instances: do not start another worker, even to audit.
            with patch('busy_guard.admission.threading.Thread') as thread_factory:
                self.assert_unknown(self.coordinator().assess(), 'assessment_in_progress', False)
                thread_factory.assert_not_called()
        finally:
            release.set()
            if threads:
                threads[0].join(1.0)
        self.assertFalse(threads[0].is_alive())
        self.metadata.assert_called_once_with(deadline, cancelled)
        self.assertEqual(self.observe.call_count, int(stage != 'metadata'))
        self.assertEqual(self.audit.call_count, int(stage == 'audit'))
        self.assert_unknown(actual, 'assessment_timeout', False)
        self.metadata.side_effect = self.snapshot
        self.observe.side_effect = self.audit.side_effect = None
        self.assert_decision(self.coordinator().assess(), CLEAR)

    def test_blocked_metadata_keeps_guard_and_cannot_start_late_probe(self):
        self.check_blocked_stage('metadata')

    def test_blocked_observer_sees_cancel_and_cannot_start_late_audit(self):
        self.check_blocked_stage('observe')

    def test_blocked_audit_cannot_publish_late_acknowledgement(self):
        self.check_blocked_stage('audit')

    def test_cancelled_concrete_adapters_do_not_start_next_operation(self):
        snapshot = import_module('busy_guard.file_snapshot')
        sink = import_module('busy_guard.audit')
        root = r'X:\synthetic-root'

        def capture_file_binding(deadline, cancelled):
            return snapshot.capture_binding(
                root=root, worker=root + r'\profiles\local-coding-worker', managed_scope_absent=True,
                source_cache_clear=True, frozen_scope_clear=True, process_env_keys=(),
                parser=Mock(), builtin_alias_names=set(), deadline=deadline, cancelled=cancelled,
            )

        def write_audit(record, deadline, cancelled):
            return sink.write_audit(record, root=root, deadline=deadline, cancelled=cancelled)

        for stage, adapter, module, factory in (
            ('metadata', capture_file_binding, snapshot, '_Windows'),
            ('audit', write_audit, sink, '_AuditWindows'),
        ):
            with self.subTest(stage=stage):
                release = threading.Event()
                entered = threading.Event()
                calls = []
                ops = Mock()

                def drive(drive_name, budget, lifetime):
                    calls.append((threading.current_thread(), budget))
                    lifetime.callback(ops.close, 'mock handle')
                    entered.set()
                    release.wait(5.0)
                    return 'mock handle'

                ops.drive.side_effect = drive
                self.observe.reset_mock()
                self.observe.return_value = (CLEAR, 100.125)
                # Freeze both clocks: only the coordinator's Event can stop
                # the next adapter operation after the mocked drive returns.
                with patch.object(snapshot, 'time', SimpleNamespace(monotonic=lambda: self.now)), \
                        patch.object(module, 'sys', SimpleNamespace(platform='win32')), \
                        patch.object(module, factory, return_value=ops):
                    try:
                        actual = self.coordinator(budget=0.25, **{stage: adapter}).assess()
                        self.assert_unknown(actual, 'assessment_timeout', False)
                        self.assertTrue(entered.is_set())
                        [(worker, budget)] = calls
                        self.assertTrue(worker.is_alive())
                        self.assertEqual(budget.deadline, 100.25)
                        self.assertTrue(budget.cancelled.is_set())
                        if stage == 'audit':
                            self.assertIs(budget.cancelled, self.observe.call_args.args[-1])
                        self.assert_unknown(self.coordinator().assess(), 'assessment_in_progress', False)
                    finally:
                        release.set()
                        for worker, _ in calls:
                            worker.join(1.0)
                self.assertFalse(worker.is_alive())
                ops.drive.assert_called_once()
                ops.stamp.assert_not_called()
                ops.open.assert_not_called()
                ops.close.assert_called_once_with('mock handle')
                self.assertEqual(self.observe.call_count, int(stage == 'audit'))
                self.audit.assert_not_called()

    def test_guard_refuses_during_daemon_teardown(self):
        real_thread = threading.Thread
        release = threading.Event()
        workers = []

        def delayed_exit(*, target, daemon):
            def run():
                target()
                release.wait(2.0)

            worker = real_thread(target=run, daemon=daemon)
            workers.append(worker)
            return worker

        try:
            with patch('busy_guard.admission.threading.Thread', side_effect=delayed_exit) as factory:
                self.observe.return_value = (CLEAR, 100.125)
                self.assert_unknown(self.coordinator(budget=0.15).assess(), 'assessment_timeout', False)
                self.assertTrue(workers[0].is_alive())
                self.audit.assert_called_once()
                self.assert_unknown(self.coordinator().assess(), 'assessment_in_progress', False)
                factory.assert_called_once()
        finally:
            release.set()
            for worker in workers:
                worker.join(1.0)
        self.assertFalse(workers[0].is_alive())
        self.assert_decision(self.coordinator().assess(), CLEAR)

    def test_post_callback_clock_checks_even_when_callbacks_return_normally(self):
        for stage in ('metadata', 'observe', 'audit'):
            with self.subTest(stage=stage):
                now = [100.0]
                adapter = getattr(self, stage)
                original = adapter.side_effect
                value = {'metadata': candidate(), 'observe': (CLEAR, 101.0), 'audit': True}[stage]
                workers = []

                def expired(*args):
                    workers.append(threading.current_thread())
                    now[0] = 103.0
                    return value

                adapter.side_effect = expired
                try:
                    self.assert_unknown(self.coordinator(clock=lambda: now[0]).assess(),
                                        'assessment_timeout', False)
                finally:
                    adapter.side_effect = original
                    for worker in workers:
                        worker.join(1.0)
                self.assertFalse(workers[0].is_alive())
                self.assertEqual(self.observe.call_count, int(stage != 'metadata'))
                self.assertEqual(self.audit.call_count, int(stage == 'audit'))
                self.observe.reset_mock()
                self.audit.reset_mock()
