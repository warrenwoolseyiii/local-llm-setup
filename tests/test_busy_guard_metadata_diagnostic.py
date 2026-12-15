import ast
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from threading import Event, Thread, current_thread
from time import monotonic
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'coding-env-setup' / 'hermes-setup'))
try:
    from busy_guard import metadata_diagnostic as diagnostic
finally:
    sys.path.pop(0)


HOST, PORT = '127.0.0.1', 11434
V4, V6 = b'\x7f\0\0\x01', bytes(15) + b'\x01'
OWNER = (17, 0, 'ollama.exe', '20260104000000.000001+000')
RUNNER = (28, 17, 'llama-server.exe', '20260104000000.000002+000')
OWNER_BINDING = (2, V4, 0, PORT, 17)
RUNNER_BINDING = (2, V4, 0, 49152, 28)
CONSISTENT = {'status': 'metadata_consistent', 'reason': 'consistent'}
INVALID = {'status': 'unverified', 'reason': 'invalid_snapshot'}
CHANGED = {'status': 'unverified', 'reason': 'changed'}
TIMED_OUT = {'status': 'unverified', 'reason': 'deadline'}
CANCELED = {'status': 'unverified', 'reason': 'canceled'}
IN_PROGRESS = {'status': 'unverified', 'reason': 'in_progress'}


def snapshot(**changes):
    return dict({'ipv4_complete': True, 'ipv6_complete': True, 'processes_complete': True,
                 'listeners': (OWNER_BINDING, RUNNER_BINDING), 'processes': (OWNER, RUNNER)},
                **changes)


class MetadataDiagnosticTests(unittest.TestCase):
    def assess(self, collector, *, deadline=None, cancel=None, host=HOST, port=PORT):
        return diagnostic.assess_metadata(host, port, collector, cancel=cancel,
                                          deadline=monotonic() + 2 if deadline is None else deadline)

    def test_stable_complete_pair_uses_three_fresh_collections(self):
        calls = []

        def collector():
            value = snapshot()
            calls.append(value)
            return value

        self.assertEqual(self.assess(collector), CONSISTENT)
        self.assertEqual(len(calls), 3)
        self.assertEqual(len({id(sample) for sample in calls}), 3)

    def test_requires_fresh_envelopes(self):
        value = snapshot()
        self.assertEqual(self.assess(lambda: value), INVALID)

    def test_attestations_must_all_be_literal_true(self):
        for field in ('ipv4_complete', 'ipv6_complete', 'processes_complete'):
            for value in (False, 1, None):
                with self.subTest(field=field, value=value):
                    self.assertEqual(self.assess(lambda: snapshot(**{field: value})), INVALID)
            value = snapshot()
            del value[field]
            self.assertEqual(self.assess(value.copy), INVALID)

    def test_child_selection_and_unique_pids(self):
        for rows in (
            (OWNER,),
            (OWNER, RUNNER, (99, *RUNNER[1:])),
            (OWNER, (RUNNER[0], 99, *RUNNER[2:])),
            (OWNER, RUNNER, OWNER),
            (OWNER, RUNNER, (28, 99, 'other.exe', RUNNER[3])),
            (OWNER, (17, *RUNNER[1:])),
            ((17, 0, 'not-ollama.exe', OWNER[3]), RUNNER),
            ((17, 17, *OWNER[2:]), RUNNER),
        ):
            with self.subTest(rows=rows):
                self.assertEqual(self.assess(lambda: snapshot(processes=rows)), INVALID)

    def test_owner_binding_collisions_across_families(self):
        mapped = bytes(10) + b'\xff\xff' + V4
        for extra in (OWNER_BINDING, (2, bytes(4), 0, PORT, 99),
                      (23, bytes(16), 0, PORT, 99), (23, mapped, 0, PORT, 99),
                      (23, mapped[:12] + bytes(4), 0, PORT, 99)):
            with self.subTest(extra=extra):
                self.assertEqual(self.assess(lambda: snapshot(
                    listeners=(OWNER_BINDING, RUNNER_BINDING, extra))), INVALID)
        owner6 = (23, V6, 0, PORT, 17)
        for extra in ((23, bytes(16), 0, PORT, 99), (23, mapped, 0, PORT, 99)):
            self.assertEqual(self.assess(lambda: snapshot(listeners=(owner6, RUNNER_BINDING, extra)),
                                         host='::1'), INVALID)
        self.assertEqual(self.assess(lambda: snapshot(listeners=(owner6, RUNNER_BINDING)),
                                     host='::1'), CONSISTENT)
        self.assertEqual(self.assess(lambda: snapshot(listeners=(
            (23, bytes(16), 0, PORT, 17), RUNNER_BINDING, (2, V4, 0, PORT, 99))),
            host='::1'), INVALID)

    def test_unambiguous_owner_wildcard_follows_existing_helper(self):
        rows = ((2, bytes(4), 0, PORT, 17), RUNNER_BINDING)
        self.assertEqual(self.assess(lambda: snapshot(listeners=rows)), CONSISTENT)

    def test_runner_requires_one_distinct_ipv4_loopback_listener(self):
        for rows in ((), ((2, bytes(4), 0, 49152, 28),), ((23, V6, 0, 49152, 28),),
                     ((2, V4, 0, PORT, 28),), (RUNNER_BINDING, RUNNER_BINDING),
                     (RUNNER_BINDING, (2, b'\xc0\0\x02\x01', 0, 49153, 28)),
                     (RUNNER_BINDING, (23, V6, 0, 49153, 28)),
                     (RUNNER_BINDING, (23, bytes(16), 0, 49152, 99))):
            with self.subTest(rows=rows):
                self.assertEqual(self.assess(lambda: snapshot(listeners=(OWNER_BINDING, *rows))),
                                 INVALID)

    def test_rejects_malformed_or_oversized_snapshot_data(self):
        for row in ((True, V4, 0, 1, 99), (3, V4, 0, 1, 99), (2, V6, 0, 1, 99),
                    (23, bytearray(V6), 0, 1, 99), (2, V4, 1, 1, 99),
                    (23, V6, True, 1, 99), (23, V6, 2**32, 1, 99),
                    (23, V6, 0, True, 99), (23, V6, 0, 65536, 99),
                    (23, V6, 0, 1, True), (23, V6, 0, 1, 0),
                    [2, V4, 0, 1, 99], (2, V4, 0, 1, 99, 2)):
            with self.subTest(row=row):
                self.assertEqual(self.assess(lambda: snapshot(
                    listeners=(OWNER_BINDING, RUNNER_BINDING, row))), INVALID)
        for row in ((True, 0, *OWNER[2:]), (99, True, *OWNER[2:]),
                    (99, -1, *OWNER[2:]), (2**32, 0, *OWNER[2:]),
                    (99, 0, 'a' * 261, OWNER[3]), (99, 0, r'C:\secret\raw.exe', OWNER[3]),
                    (99, 0, 'bad\0name.exe', OWNER[3]), (99, 0, 'other.exe', 42)):
            with self.subTest(row=row):
                self.assertEqual(self.assess(lambda: snapshot(processes=(OWNER, RUNNER, row))),
                                 INVALID)
        for changes in (dict(listeners=(OWNER_BINDING,) * 32769),
                        dict(processes=(OWNER,) * 8193), dict(processes=[OWNER, RUNNER]),
                        dict(extra='CANARY_NOT_OUTPUT')):
            self.assertEqual(self.assess(lambda: snapshot(**changes)), INVALID)
        self.assertEqual(self.assess(lambda: None), INVALID)

    def test_rejects_invalid_and_non_absolute_dmtf(self):
        for bad in ('', '20260104000000.00002+000', '20260104000000.0000002+000',
                    '20260104000000.000002', '20260104000000.******+000',
                    '20260104000000.000002+***', '20260104000000.000002:000',
                    '20260104000000.000002+1000', '20260104000000.000002+00１',
                    '20260230000000.000002+000', '20260104000060.000002+000',
                    '00010101000000.000002+001', '99991231235959.999999-001',
                    '20260104000000.000002+000\n'):
            with self.subTest(bad=bad):
                self.assertEqual(self.assess(lambda: snapshot(processes=(OWNER, (*RUNNER[:3], bad)))),
                                 INVALID)

    def test_birth_order_is_strict_at_microsecond_resolution_across_offsets(self):
        for token in ('20260104010000.000001+060', '20260103230000.000000-060'):
            self.assertEqual(self.assess(lambda: snapshot(processes=(OWNER, (*RUNNER[:3], token)))),
                             INVALID)
        samples = iter((snapshot(), snapshot(processes=(
            (*OWNER[:3], '20260103230000.000001-060'),
            (*RUNNER[:3], '20260104010000.000002+060'))), snapshot()))
        self.assertEqual(self.assess(samples.__next__), CONSISTENT)

    def test_checks_identity_change_at_each_of_the_three_collections(self):
        for field, value in (
            ('runner_pid', snapshot(listeners=(OWNER_BINDING, (*RUNNER_BINDING[:4], 29)),
                                    processes=(OWNER, (29, *RUNNER[1:])))),
            ('owner_pid', snapshot(listeners=((*OWNER_BINDING[:4], 18), RUNNER_BINDING),
                                    processes=((18, *OWNER[1:]), (28, 18, *RUNNER[2:])))),
            ('date', snapshot(processes=(OWNER, (*RUNNER[:3], '20260104000000.000003+000')))),
            ('parent_link', snapshot(processes=((17, 99, *OWNER[2:]), RUNNER))),
            ('owner_binding', snapshot(listeners=((2, bytes(4), 0, PORT, 17), RUNNER_BINDING))),
            ('runner_binding', snapshot(listeners=(OWNER_BINDING, (2, V4, 0, 49153, 28)))),
        ):
            for index in range(3):
                with self.subTest(field=field, index=index):
                    samples = iter(value if i == index else snapshot() for i in range(3))
                    self.assertEqual(self.assess(samples.__next__), CHANGED)

    def test_unrelated_rows_may_vary_and_reorder(self):
        samples = iter(snapshot(
            listeners=((23, V6, 0, PORT + i, 99 + i), RUNNER_BINDING, OWNER_BINDING),
            processes=(RUNNER, (99 + i, 0, 'other.exe', RUNNER[3]), OWNER)) for i in range(3))
        self.assertEqual(self.assess(samples.__next__), CONSISTENT)

    def test_invisible_replace_and_revert_is_not_detectable(self):
        underlying = ['original']
        observations = []

        def collector():
            if observations:
                underlying.extend(('replacement', 'original'))
            observations.append(underlying[-1])
            return snapshot()

        self.assertEqual(self.assess(collector), CONSISTENT)
        self.assertEqual(observations, ['original'] * 3)
        self.assertIn('replacement', underlying)

    def test_bad_arguments_never_call_collector(self):
        calls = []

        def collector():
            calls.append(True)
            return snapshot()

        for kwargs in ({'host': 'localhost'}, {'host': '127.000.0.1'}, {'host': '0.0.0.0'},
                       {'port': True}, {'port': 0}, {'port': 65536},
                       {'deadline': float('nan')}, {'deadline': float('inf')},
                       {'deadline': True}, {'cancel': object()}):
            self.assertEqual(self.assess(collector, **kwargs),
                             {'status': 'unverified', 'reason': 'invalid_arguments'})
        self.assertEqual(self.assess(None), {'status': 'unverified', 'reason': 'invalid_arguments'})
        self.assertEqual(calls, [])

    def test_expired_deadline_and_precancel_never_call_collector(self):
        calls = []

        def collector():
            calls.append(True)
            return snapshot()

        self.assertEqual(self.assess(collector, deadline=monotonic()), TIMED_OUT)
        cancel = Event()
        cancel.set()
        self.assertEqual(self.assess(collector, cancel=cancel), CANCELED)
        self.assertEqual(calls, [])

    def test_cancellation_between_callbacks_prevents_next_collection(self):
        for stop_at in (1, 2, 3):
            with self.subTest(stop_at=stop_at):
                cancel = Event()
                calls = []

                def collector():
                    calls.append(current_thread())
                    if len(calls) == stop_at:
                        cancel.set()
                    return snapshot()

                try:
                    self.assertEqual(self.assess(collector, cancel=cancel), CANCELED)
                finally:
                    if calls and calls[0] is not current_thread():
                        calls[0].join(2)
                self.assertEqual(len(calls), stop_at)

    def check_blocked_call(self, *, block_at, cancel_while_blocked):
        entered, release, returned, cancel = Event(), Event(), Event(), Event()
        calls, results, unexpected_calls = [], [], []

        def blocked():
            calls.append(current_thread())
            if len(calls) == block_at:
                entered.set()
                release.wait(5)
            return snapshot()

        def caller():
            results.append(self.assess(blocked, deadline=monotonic() + (
                4 if cancel_while_blocked else 0.4), cancel=cancel))
            returned.set()

        def overlap():
            unexpected_calls.append(True)
            return snapshot()

        calling_thread = Thread(target=caller, daemon=True)
        calling_thread.start()
        try:
            self.assertTrue(entered.wait(2), 'collector never reached the blocked callback')
            self.assertEqual(self.assess(overlap), IN_PROGRESS)
            if cancel_while_blocked:
                cancel.set()
            self.assertTrue(returned.wait(1.5), 'caller did not return while callback was blocked')
            self.assertEqual(results, [CANCELED if cancel_while_blocked else TIMED_OUT])
            self.assertTrue(calls[0].daemon)
            self.assertIsNot(calls[0], calling_thread)
            self.assertTrue(calls[0].is_alive())
            self.assertEqual(self.assess(overlap), IN_PROGRESS)
            self.assertEqual(unexpected_calls, [])
        finally:
            release.set()
            calling_thread.join(2)
            if calls and calls[0] is not calling_thread:
                calls[0].join(2)
        self.assertFalse(calling_thread.is_alive())
        self.assertFalse(calls[0].is_alive())
        self.assertEqual(len(calls), block_at)
        self.assertEqual(results, [CANCELED if cancel_while_blocked else TIMED_OUT])
        self.assertEqual(unexpected_calls, [])
        self.assertEqual(self.assess(lambda: snapshot(processes=(OWNER,))), INVALID)
        self.assertEqual(self.assess(snapshot), CONSISTENT)

    def test_blocked_callback_times_out_without_overlap_or_late_success(self):
        for block_at in (1, 2, 3):
            with self.subTest(block_at=block_at):
                self.check_blocked_call(block_at=block_at, cancel_while_blocked=False)

    def test_blocked_callback_can_cancel_without_overlap_or_late_success(self):
        for block_at in (1, 2, 3):
            with self.subTest(block_at=block_at):
                self.check_blocked_call(block_at=block_at, cancel_while_blocked=True)

    def test_cancellation_cannot_preempt_synchronous_thread_start(self):
        entered, release, returned, cancel = Event(), Event(), Event(), Event()
        observations = []

        def stalled_start():
            entered.set()
            self.assertTrue(release.wait(5), 'helper never released fake startup')

        def cancel_and_release():
            try:
                if entered.wait(2):
                    cancel.set()
                    observations.append(returned.wait(0.1))
            finally:
                release.set()

        helper = Thread(target=cancel_and_release, daemon=True)
        with patch.object(diagnostic, 'Thread') as fake_thread:
            fake_thread.return_value.start.side_effect = stalled_start
            fake_thread.return_value.is_alive.return_value = False
            helper.start()
            try:
                result = self.assess(snapshot, deadline=monotonic() + 5, cancel=cancel)
            finally:
                returned.set()
                release.set()
                helper.join(2)

        self.assertFalse(helper.is_alive())
        fake_thread.return_value.start.assert_called_once_with()
        self.assertEqual(observations, [False], 'caller returned while startup was stalled')
        self.assertEqual(result, CANCELED)

    def test_exception_and_data_canaries_never_reach_output(self):
        canary = 'CANARY_NEVER_PUBLISH'
        output = io.StringIO()
        errors = io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            for kind in (OSError, SystemExit):
                def collector():
                    raise kind(canary)

                self.assertEqual(self.assess(collector),
                                 {'status': 'unverified', 'reason': 'collector_failed'})
            self.assertEqual(self.assess(lambda: snapshot(extra=canary)), INVALID)
            self.assertEqual(self.assess(lambda: snapshot(processes=(OWNER, RUNNER,
                (999, 0, canary, OWNER[3])))), CONSISTENT)
        self.assertEqual((output.getvalue(), errors.getvalue()), ('', ''))

    def test_only_pure_windows_helpers_and_no_system_api_imports(self):
        tree = ast.parse(Path(diagnostic.__file__).read_text(encoding='utf-8'))
        imports = {(node.level, node.module, tuple(alias.name for alias in node.names))
                   if isinstance(node, ast.ImportFrom)
                   else (0, None, tuple(alias.name for alias in node.names))
                   for node in ast.walk(tree) if isinstance(node, (ast.ImportFrom, ast.Import))}
        self.assertLessEqual(imports, {
            (0, None, ('re',)), (0, 'datetime', ('datetime', 'timedelta', 'timezone')),
            (0, 'threading', ('Event', 'Lock', 'Thread')), (0, 'time', ('monotonic',)),
            (1, None, ('windows_identity',)),
        })
        self.assertEqual({node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call)
                          and isinstance(node.func, ast.Attribute)
                          and isinstance(node.func.value, ast.Name) and node.func.value.id == '_binding'},
                         {'_owner_binding', '_runner_port', '_exact_name', '_finite_number'})
        binding = sys.modules['busy_guard.windows_identity']
        with patch.object(binding, '_load_api', side_effect=AssertionError('unexpected native call')) as native:
            self.assertEqual(self.assess(snapshot), CONSISTENT)
        native.assert_not_called()
