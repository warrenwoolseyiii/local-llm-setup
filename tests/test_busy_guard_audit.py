import contextlib
import ctypes as C
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from ctypes import wintypes as W
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

PLUGIN_PARENT = str(Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PLUGIN_PARENT, *sys.path]):
    audit = import_module('busy_guard.audit')
    admission = import_module('busy_guard.admission')
    snapshot = import_module('busy_guard.file_snapshot')

ROOT = r'C:\Synthetic\Only'
LOGS = ROOT + r'\logs'
NAME = 'local-busy-admission.jsonl'
LEAF = LOGS + '\\' + NAME
CANARY = 'synthetic-not-for-audit'
KEYS = {'status', 'reason', 'attempt_id', 'timestamp'}
TIMESTAMP = r'\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z\Z'
CLEAR = dict(status='CLEAR', reason='slot_available', attempt_id='1')
BUSY = dict(status='BUSY', reason='all_slots_occupied', attempt_id='2')
UNKNOWN = dict(status='UNKNOWN', reason='invalid_observation', attempt_id='3')
CORRECTION = dict(status='UNKNOWN', reason='stale_sample', attempt_id='1')


def write(record=CLEAR, root=ROOT, **kwargs):
    options = dict(deadline=time.monotonic() + 10, cancelled=threading.Event())
    return audit.write_audit(record, root=root, **dict(options, **kwargs))


class FakeWindows:
    def __init__(self):
        self.steps = []
        self.writes = []
        self.close = []
        self.after = lambda step, budget: None
        self.overrides = {}
        self.size = 0
        self.boundary = b'\n'
        self.short = False
        self.flushed = True

    def step(self, step, budget):
        self.steps.append(step)
        self.after(step, budget)

    def drive(self, drive, budget, lifetime):
        lifetime.callback(self.close.append, drive)
        self.step(('drive', drive), budget)
        return drive

    def open(self, parent, component, directory, budget, lifetime):
        assert directory
        handle = parent.rstrip('\\') + '\\' + component
        lifetime.callback(self.close.append, handle)
        self.step(('open', handle), budget)
        return handle

    def stamp(self, handle, budget):
        self.step(('stamp', handle), budget)
        return snapshot._Stamp(handle, 0x80 if handle == LEAF else 0x10,
                               (1, 2), 1, self.size if handle == LEAF else 0,
                               (0, 0, 0))._replace(**self.overrides.get(handle, {}))

    def open_log(self, parent, budget, lifetime):
        assert parent == LOGS
        lifetime.callback(self.close.append, LEAF)
        self.step(('create', LEAF), budget)
        return LEAF

    def tail(self, handle, size, budget):
        self.step(('tail', handle), budget)
        return self.boundary

    def append(self, handle, line, budget):
        self.writes.append(line)
        self.step(('append', handle), budget)
        return len(line) - int(self.short)

    def flush(self, handle, budget):
        self.step(('flush', handle), budget)
        return self.flushed


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.ops = FakeWindows()
        self.factory = self.enterContext(patch.object(audit, '_AuditWindows', return_value=self.ops))
        self.enterContext(patch.object(sys, 'platform', 'win32'))

    def test_sanitized_clear_busy_unknown_and_correction(self):
        extra = [dict(CLEAR, reason='cold_start_no_models_reported'), *(
            dict(UNKNOWN, reason=reason) for reason in sorted(admission._UNKNOWN_OBSERVATIONS)), *(
            dict(UNKNOWN, reason=reason) for reason in (
                'assessment_failed', 'assessment_in_progress', 'assessment_timeout', 'audit_failed',
                'binding_unavailable', 'identity_unavailable', 'invalid_identity',
                'invalid_observation', 'metadata_failed', 'untrusted_caller'))]
        for record in [CLEAR, BUSY, UNKNOWN, CORRECTION, *extra]:
            with self.subTest(record=record):
                self.assertIs(write(record), True)
                data = self.ops.writes[-1]
                self.assertEqual(data.count(b'\n'), 1)
                self.assertTrue(data.endswith(b'\n'))
                parsed = json.loads(data)
                self.assertEqual(set(parsed), KEYS)
                self.assertRegex(parsed.pop('timestamp'), TIMESTAMP)
                self.assertEqual(parsed, record)

    def test_invalid_records_never_open(self):
        class DictSubclass(dict):
            pass

        class StrSubclass(str):
            pass

        invalid: list[object] = [None, DictSubclass(CLEAR), dict(CLEAR, status=StrSubclass('CLEAR')),
                   dict(CLEAR, status='clear'), dict(CLEAR, status='UNKNOWN'),
                   dict(CLEAR, reason='all_slots_occupied'), dict(BUSY, reason='stale_sample'),
                   dict(UNKNOWN, reason=CANARY), dict(UNKNOWN, reason=OSError(CANARY)),
                   dict(CLEAR, reason='slot_available\n'), dict(status='CLEAR')]
        invalid += [dict(CLEAR, attempt_id=value) for value in (
            True, 15, '', 'f' * 33, 'FE', '0x1', 'a\n', 'é', CANARY)]
        invalid += [dict(CLEAR, **{key: CANARY}) for key in (
            'timestamp', 'count', 'active', 'total', 'path', 'origin', 'model', 'prompt', 'exception')]
        for record in invalid:
            self.assertIs(write(record), False)
        self.factory.assert_not_called()

    def test_invalid_roots_and_entry_budget_never_open(self):
        for root in (r'c:\Synthetic\Only', r'C:\Synthetic\..\Only', 'C:relative',
                     r'\\remote\share', r'\\?\C:\Whatever', ROOT + '\\', ROOT + ':stream', None):
            self.assertIs(write(root=root), False)
        event = threading.Event()
        event.set()
        for args in (dict(cancelled=event), dict(cancelled=None), dict(deadline=float('inf')),
                     dict(deadline=time.monotonic() - 1)):
            self.assertIs(write(**args), False)
        self.factory.assert_not_called()

    def test_reject_unsafe_identity_path_kind_and_bounds_before_append(self):
        for handle, fields in ((ROOT, dict(path=ROOT.lower())), (ROOT, dict(identity=(2, 1))),
                               (LOGS, dict(attributes=0x410)), (LOGS, dict(attributes=0x80)),
                               (LOGS, dict(identity=(2, 1))), (LEAF, dict(attributes=0x480)),
                               (LEAF, dict(attributes=0x40)), (LEAF, dict(attributes=0x10)),
                               (LEAF, dict(links=2)), (LEAF, dict(identity=(2, 1))),
                               (LEAF, dict(path=LEAF.upper())), (LEAF, dict(size=snapshot._MAX_FILE)),
                               (LEAF, dict(size=snapshot._MAX_FILE + 1)), (LEAF, dict(size=-1))):
            with self.subTest(handle=handle, fields=fields):
                self.ops.overrides = {handle: fields}
                self.assertIs(write(), False)
        self.assertEqual(self.ops.writes, [])

    def test_nonlocal_or_unknown_volume_missing_directory_and_io_error(self):
        for step in (('drive', 'C:\\'), ('open', LOGS), ('create', LEAF), ('append', LEAF)):
            with self.subTest(step=step):
                def fail(current, budget):
                    if current == step:
                        raise OSError(CANARY)

                self.ops.after = lambda step, budget: fail(step, budget)
                self.ops.steps.clear()
                output = io.StringIO()
                with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
                    self.assertIs(write(), False)
                self.assertEqual(output.getvalue(), '')
                self.assertEqual(self.ops.steps[-1], step)

    def test_short_write_is_not_flushed_or_acknowledged(self):
        self.ops.short = True
        self.assertIs(write(), False)
        self.assertEqual(self.ops.steps[-1], ('append', LEAF))
        self.assertEqual(len(self.ops.writes), 1)

    def test_flush_failure_is_not_acknowledged(self):
        self.ops.flushed = False
        self.assertIs(write(), False)
        self.assertEqual(self.ops.steps[-1], ('flush', LEAF))
        self.assertEqual(len(self.ops.writes), 1)

    def test_unterminated_existing_line_is_not_extended(self):
        self.ops.size = 10
        self.ops.boundary = b'}'
        self.assertIs(write(), False)
        self.assertEqual(self.ops.steps[-1], ('tail', LEAF))
        self.assertEqual(self.ops.writes, [])

    def test_expired_or_cancelled_at_every_step_stops_later_io_and_closes(self):
        self.ops.size = 1  # exercises the boundary read too
        self.assertIs(write(), True)
        steps = self.ops.steps[:]
        acquired = {'drive', 'open', 'create'}
        self.assertEqual(len(self.ops.writes), 1)
        self.assertEqual(steps[-1], ('flush', LEAF))
        for index, step in enumerate(steps):
            for cancel in (False, True):
                with self.subTest(step=step, cancel=cancel):
                    self.ops.steps.clear()
                    self.ops.writes.clear()
                    self.ops.close.clear()

                    def expire(step, budget):
                        if len(self.ops.steps) == index + 1:
                            if cancel:
                                budget.cancelled.set()
                            else:
                                budget.deadline = 0

                    self.ops.after = expire
                    self.assertIs(write(), False)
                    self.assertEqual(self.ops.steps, steps[:index + 1])
                    expected = [handle for kind, handle in self.ops.steps if kind in acquired]
                    self.assertEqual(self.ops.close, expected[::-1])
                    self.assertEqual(len(self.ops.writes), int(('append', LEAF) in self.ops.steps))


@unittest.skipUnless(sys.platform == 'win32', 'requires native Windows I/O')
class RealWindowsScratchTests(unittest.TestCase):
    def setUp(self):
        is_admin = C.WinDLL('shell32.dll', winmode=0x800).IsUserAnAdmin
        is_admin.argtypes, is_admin.restype = (), W.BOOL
        self.assertFalse(is_admin(), 'scratch test must not be elevated')
        folder = self.enterContext(tempfile.TemporaryDirectory(prefix='busy-guard-audit-',
                                                               dir=os.environ['TMPDIR']))
        self.root = Path(folder)
        self.logs = self.root / 'logs'
        self.log = self.logs / NAME
        for target, name in ((socket.socket, 'connect'), (socket.socket, 'connect_ex'),
                             (socket.socket, 'sendto'), (socket, 'getaddrinfo')):
            guard = self.enterContext(patch.object(target, name, side_effect=AssertionError))
            self.addCleanup(guard.assert_not_called)

    def test_real_fixed_volume_creation_append_flush_and_jsonl_readback(self):
        self.logs.mkdir()
        ops = audit._AuditWindows()
        with (patch.object(audit, '_AuditWindows', return_value=ops),
              patch.object(ops, '_drive_type', wraps=ops._drive_type) as drive,
              patch.object(ops, 'flush', wraps=ops.flush) as flush,
              patch.object(ops, 'append', wraps=ops.append) as append):
            self.assertIs(write(dict(CLEAR, model=CANARY), str(self.root)), False)
            self.assertEqual(list(self.logs.iterdir()), [])
            self.assertIs(write(CLEAR, str(self.root)), True, 'native create/append/flush not acknowledged')
            first = self.log.read_bytes()
            for record in (BUSY, UNKNOWN, CORRECTION):
                self.assertIs(write(record, str(self.root)), True, 'native existing-file append not acknowledged')
        self.assertEqual((drive.call_count, append.call_count, flush.call_count), (4, 4, 4))
        for (guid,), kwargs in drive.call_args_list:
            self.assertFalse(kwargs)
            self.assertIsNotNone(snapshot._VOLUME_GUID_ROOT.fullmatch(guid))
        self.assertEqual({p.relative_to(self.root).as_posix() for p in self.root.rglob('*')},
                         {'logs', 'logs/' + NAME})
        data = self.log.read_bytes()
        self.assertNotIn(CANARY.encode(), data)
        self.assertEqual(data.splitlines(keepends=True)[0], first)
        self.assertEqual(data.count(b'\n'), 4)
        parsed = [json.loads(line) for line in data.splitlines()]
        for actual, expected in zip(parsed, (CLEAR, BUSY, UNKNOWN, CORRECTION), strict=True):
            self.assertEqual(set(actual), KEYS)
            self.assertRegex(actual.pop('timestamp'), TIMESTAMP)
            self.assertEqual(actual, expected)
        print('Windows scratch: non-admin; retained disk/GUID checks passed; DRIVE_FIXED=3; '
              '4 native appends and flush acknowledgements; exact JSONL readback',
              file=sys.stderr, flush=True)

    def test_real_flush_failure_separate_from_successful_write(self):
        self.logs.mkdir()
        ops = audit._AuditWindows()
        with (patch.object(audit, '_AuditWindows', return_value=ops),
              patch.object(ops, '_flush', return_value=0) as flush):
            self.assertIs(write(CLEAR, str(self.root)), False)
            flush.assert_called_once()
        # Failure is not rollback: WriteFile already returned a full count.
        self.assertEqual(json.loads(self.log.read_bytes())['reason'], CLEAR['reason'])

    def test_native_short_count_never_starts_flush(self):
        self.logs.mkdir()
        ops = audit._AuditWindows()

        def short_write(handle, data, size, count, overlapped):
            count._obj.value = size - 1
            return 1

        with (patch.object(audit, '_AuditWindows', return_value=ops),
              patch.object(ops, '_write', side_effect=short_write) as native,
              patch.object(ops, '_flush', wraps=ops._flush) as flush):
            self.assertIs(write(CLEAR, str(self.root)), False)
            native.assert_called_once()
            flush.assert_not_called()
        self.assertEqual(self.log.read_bytes(), b'')

    def test_native_budget_boundaries_stop_the_next_call(self):
        self.logs.mkdir()
        ops = audit._AuditWindows()
        native_names = ('_query_drive', '_open', '_query_volume', '_path', '_drive_type',
                        '_file_type', '_info', '_create', '_seek', '_read', '_write', '_flush')
        self.assertIs(write(CLEAR, str(self.root)), True)  # exercise existing-file path

        def trace(fail_after=None, cancel=False):
            seen = []
            event = threading.Event()
            deadline = time.monotonic() + 10
            now = time.monotonic

            def clock():
                return deadline if fail_after == len(seen) and not cancel else now()

            def instrument(name, native):
                def invoke(*args):
                    result = native(*args)
                    seen.append(name)
                    if fail_after == len(seen) and cancel:
                        event.set()
                    return result
                return invoke

            with contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(audit, '_AuditWindows', return_value=ops))
                stack.enter_context(patch.object(snapshot, 'time', SimpleNamespace(monotonic=clock)))
                for name in native_names:
                    stack.enter_context(patch.object(ops, name, instrument(name, getattr(ops, name))))
                result = write(BUSY, str(self.root), deadline=deadline, cancelled=event)
            return result, seen

        result, calls = trace()
        self.assertIs(result, True)
        self.assertEqual(set(calls), set(native_names))
        for index, name in enumerate(calls, 1):
            for cancel in (False, True):
                with self.subTest(index=index, native=name, cancelled=cancel):
                    result, observed = trace(index, cancel)
                    self.assertIs(result, False)
                    self.assertEqual(observed, calls[:index])

    def test_real_missing_logs_and_hardlink_rejected_without_modification(self):
        self.assertIs(write(CLEAR, str(self.root)), False)
        self.assertEqual(list(self.root.iterdir()), [])
        self.logs.mkdir()
        target = self.root / 'synthetic-target'
        target.write_bytes(b'{}\n')
        os.link(target, self.log)
        self.assertIs(write(CLEAR, str(self.root)), False)
        self.assertEqual(target.read_bytes(), b'{}\n')
        self.assertEqual(self.log.read_bytes(), b'{}\n')

    def test_real_junction_is_not_followed(self):
        import _winapi

        target = self.root / 'synthetic-target'
        target.mkdir()
        _winapi.CreateJunction(str(target), str(self.logs))
        try:
            self.assertIs(write(CLEAR, str(self.root)), False)
            self.assertEqual(list(target.iterdir()), [])
        finally:
            self.logs.rmdir()

    def test_real_leaf_directory_reparse_is_not_followed(self):
        import _winapi

        self.logs.mkdir()
        target = self.root / 'synthetic-target'
        target.mkdir()
        _winapi.CreateJunction(str(target), str(self.log))
        try:
            self.assertIs(write(CLEAR, str(self.root)), False)
            self.assertEqual(list(target.iterdir()), [])
        finally:
            self.log.rmdir()
