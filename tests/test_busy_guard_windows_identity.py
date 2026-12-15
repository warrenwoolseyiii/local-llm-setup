import ctypes as C
import importlib
import io
import struct
import sys
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).parent.parent / 'coding-env-setup' / 'hermes-setup'))
try:
    from busy_guard import windows_identity as reader
finally:
    sys.path.pop(0)


V4 = b'\x7f\0\0\x01'
V6 = bytes(15) + b'\x01'
PORT = 11434
OWNER = (17, 0x123456789)
RUNNER = (12345, 28, OWNER[1] + 1)
SNAPSHOT = 0x123456785001 if C.sizeof(C.c_void_p) == 8 else 0x5001
INVALID_HANDLE = C.c_void_p(-1).value
TABLE_PAIR = [('table', family, fill) for family in (2, 23) for fill in (False, True)]
OWNER_QUERIES = [('open', 17), ('image', 501), ('times', 501)]
RUNNER_QUERIES = [('open', 28), ('image', 512), ('times', 512)]
WALK = [('snapshot', 2, 0), ('first', SNAPSHOT), *[('next', SNAPSHOT)] * 3,
        ('close', SNAPSHOT)]
OWNER_WAIT, RUNNER_WAIT = ('wait', 501, 0), ('wait', 512, 0)
LISTENER_CALLS = TABLE_PAIR + OWNER_QUERIES + [OWNER_WAIT] + TABLE_PAIR + [OWNER_WAIT, ('close', 501)]
RUNNER_CALLS = (TABLE_PAIR + OWNER_QUERIES + WALK + RUNNER_QUERIES +
                [OWNER_WAIT, RUNNER_WAIT] + TABLE_PAIR + WALK +
                [OWNER_WAIT, RUNNER_WAIT, ('close', 512), ('close', 501)])


def row4(addr=V4, port=PORT, pid=OWNER[0], state=2):
    return struct.pack('<I4s2s2x8xI', state, addr, port.to_bytes(2, 'big'), pid)


def row6(addr=V6, port=PORT, pid=OWNER[0], state=2, scope=0):
    return struct.pack('<16sI2s2x24xII', addr, scope, port.to_bytes(2, 'big'), state, pid)


def table(*rows):
    return struct.pack('<I', len(rows)) + b''.join(rows)


class FakeAPI:
    def __init__(self):
        self.tables = {2: table(row4()), 23: table()}
        self.calls = []
        self.open_at_call = []
        self.handles = set()
        self.images = {17: r'C:\synthetic\OLLAMA.EXE', 28: r'C:\synthetic\Llama-Server.exe'}
        self.times = {17: OWNER[1], 28: RUNNER[2]}
        self.entries = [(0, 0, 'idle'), (17, 0, 'ollama.exe'), (28, 17, 'LLAMA-SERVER.EXE')]
        self.snapshot_entries = []
        self.index = 0
        self.end_error = 18
        self.error = 0
        self.after = lambda event: None
        self.table_override: Callable[..., int | None] = lambda family, buf, size: None
        self.snapshot = SNAPSHOT
        self.wait_results = {}
        self.cleared = []

    def note(self, *event):
        self.calls.append(event)
        self.open_at_call.append(frozenset(self.handles))
        self.after(event)

    def GetExtendedTcpTable(self, buf, size, order, family, kind, reserved):
        self.note('table', family, buf is not None)
        assert (order, kind, reserved) == (0, 3, 0)
        override = self.table_override(family, buf, size._obj)
        if override is not None:
            return override
        data = self.tables[family]
        if buf is None or size._obj.value < len(data):
            size._obj.value = len(data)
            return 122
        assert C.addressof(buf) % 4 == 0
        C.memmove(buf, data, len(data))
        return 0

    def OpenProcess(self, access, inherit, pid):
        self.note('open', pid)
        assert (access, inherit) == (0x101000, 0)
        if pid not in self.images:
            return None
        handle = 500 + pid - OWNER[0] + 1
        self.handles.add(handle)
        return handle

    def QueryFullProcessImageNameW(self, handle, flags, buf, size):
        self.note('image', handle)
        assert handle in self.handles and flags == 0
        path = self.images[handle - 501 + OWNER[0]].encode('utf-16-le') + b'\0\0'
        assert size._obj.value * 2 >= len(path)
        C.memmove(buf, path, len(path))
        size._obj.value = len(path) // 2 - 1
        return 1

    def GetProcessTimes(self, handle, created, exited, kernel, user):
        self.note('times', handle)
        assert handle in self.handles
        C.memmove(created, struct.pack('<Q', self.times[handle - 501 + OWNER[0]]), 8)
        return 1

    def CloseHandle(self, handle):
        self.handles.remove(handle)
        self.note('close', handle)
        return 1

    def WaitForSingleObject(self, handle, milliseconds):
        assert handle in self.handles and milliseconds == 0
        self.note('wait', handle, milliseconds)
        return self.wait_results.get(len(self.calls), 0x102)

    def CreateToolhelp32Snapshot(self, flags, pid):
        self.note('snapshot', flags, pid)
        assert (flags, pid) == (2, 0)
        self.index = 0
        self.snapshot_entries = self.entries.copy()
        if self.snapshot != INVALID_HANDLE:
            self.handles.add(self.snapshot)
        return self.snapshot

    def _entry(self, label, handle, entry):
        self.note(label, handle)
        assert handle in self.handles
        size = 568 if C.sizeof(C.c_void_p) == 8 else 556
        parent_at, name_at = (32, 44) if size == 568 else (24, 36)
        assert entry._obj.dwSize == size
        if self.index == len(self.snapshot_entries):
            if self.end_error is not None:
                self.error = self.end_error
            return 0
        pid, parent, name = self.snapshot_entries[self.index]
        data = bytearray(size)
        struct.pack_into('<I', data, 0, size)
        struct.pack_into('<I', data, 8, pid)
        struct.pack_into('<I', data, parent_at, parent)
        name = name.encode('utf-16-le')
        data[name_at:name_at + len(name)] = name
        C.memmove(entry, bytes(data), size)
        self.index += 1
        return 1

    def Process32FirstW(self, handle, entry):
        return self._entry('first', handle, entry)

    def Process32NextW(self, handle, entry):
        return self._entry('next', handle, entry)

    def last_error(self):
        return self.error

    def set_last_error(self, value):
        self.cleared.append((len(self.calls), value))
        self.error = value


class WindowsIdentityTests(unittest.TestCase):
    def setUp(self):
        for target in ('socket.socket', 'subprocess.Popen'):
            guard = self.enterContext(patch(target, side_effect=AssertionError('unexpected IO')))
            self.addCleanup(guard.assert_not_called)
        guard = self.enterContext(patch.object(C, 'WinDLL', create=True,
                                              side_effect=AssertionError('unexpected DLL load')))
        self.addCleanup(guard.assert_not_called)

    def read(self, api, host='127.0.0.1', port=PORT, expected_owner=None,
             require_runner=False, deadline=10, clock=lambda: 0):
        self.addCleanup(self.assertFalse, api.handles)
        with patch.object(reader, '_load_api', side_effect=lambda *args: nullcontext(api)):
            return reader.read_identity(host, port, expected_owner, require_runner, deadline, clock)

    def runner_api(self):
        api = FakeAPI()
        api.tables[2] = table(row4(), row4(port=RUNNER[0], pid=RUNNER[1]))
        return api

    def test_one_synthetic_ipv4_owner(self):
        api = FakeAPI()
        result = self.read(api)
        self.assertEqual(result, (OWNER, None))
        self.assertEqual(api.calls, LISTENER_CALLS)
        self.assertEqual(api.open_at_call[7:-1], [{501}] * len(api.calls[7:-1]))

    def test_import_loads_no_win32_apis(self):
        importlib.reload(reader)

    def read_bound(self, api, clock=lambda: 0):
        ip = SimpleNamespace(_handle=81, GetExtendedTcpTable=Mock(wraps=api.GetExtendedTcpTable))
        kernel = SimpleNamespace(_handle=82)
        names = ('OpenProcess', 'QueryFullProcessImageNameW', 'GetProcessTimes', 'CloseHandle',
                 'CreateToolhelp32Snapshot', 'Process32FirstW', 'Process32NextW', 'WaitForSingleObject')
        for name in names:
            setattr(kernel, name, Mock(wraps=getattr(api, name)))
        with (patch.object(reader.sys, 'platform', 'win32'),
              patch.object(C, 'WinDLL', side_effect=[ip, kernel], create=True) as load,
              patch.object(C, 'get_last_error', side_effect=api.last_error, create=True),
              patch.object(C, 'set_last_error', side_effect=api.set_last_error, create=True),
              patch.object(reader, '_free_library', side_effect=lambda _: self.assertFalse(api.handles)) as free):
            result = reader.read_identity('127.0.0.1', PORT, OWNER, True, 10, clock)
        self.assertFalse(api.handles)
        self.assertEqual(load.call_args_list, [
            call('iphlpapi.dll', winmode=0x800, use_last_error=True),
            call('kernel32.dll', winmode=0x800, use_last_error=True),
        ])
        self.assertEqual(free.call_args_list, [call(82), call(81)])
        return result, ip, kernel

    def test_production_binder_with_synthetic_system_dlls(self):
        result, ip, kernel = self.read_bound(self.runner_api())
        self.assertEqual(result, (OWNER, RUNNER))
        self.assertEqual(ip.GetExtendedTcpTable.restype, C.c_uint32)
        self.assertEqual(ip.GetExtendedTcpTable.argtypes, (
            C.c_void_p, C.POINTER(C.c_uint32), C.c_int32, C.c_uint32, C.c_int32, C.c_uint32,
        ))
        self.assertEqual(kernel.OpenProcess.restype, C.c_void_p)
        self.assertEqual(kernel.WaitForSingleObject.restype, C.c_uint32)
        self.assertEqual(kernel.WaitForSingleObject.argtypes, (C.c_void_p, C.c_uint32))
        self.assertEqual(kernel.CreateToolhelp32Snapshot.restype, C.c_void_p)
        self.assertEqual(kernel.QueryFullProcessImageNameW.argtypes[2], C.POINTER(C.c_uint16))
        self.assertEqual(kernel.Process32NextW.argtypes[1], C.POINTER(reader._PROCESSENTRY32W))

    def test_dll_cleanup_on_load_lookup_failure_and_cancellation(self):
        for problem, num_loads, handles in [('load', 2, [81]), ('lookup', 2, [82, 81]),
                                            ('cancel_first', 1, [81]), ('cancel_second', 2, [82, 81])]:
            with self.subTest(problem=problem):
                ip, kernel = SimpleNamespace(_handle=81), SimpleNamespace(_handle=82)
                second = OSError('synthetic load failure') if problem == 'load' else kernel
                with (patch.object(reader.sys, 'platform', 'win32'),
                      patch.object(C, 'WinDLL', side_effect=[ip, second], create=True) as load,
                      patch.object(reader, '_free_library') as free):
                    def clock():
                        if problem.startswith('cancel') and load.call_count >= num_loads:
                            raise TimeoutError
                        return 0

                    self.assertIsNone(reader.read_identity('127.0.0.1', PORT, None, False, 10, clock))
                self.assertEqual(load.call_count, num_loads)
                self.assertEqual(free.call_args_list, [call(handle) for handle in handles])

    def test_sdk_x64_layouts(self):
        self.assertEqual(C.sizeof(reader._DWORD), 4)
        self.assertEqual(C.sizeof(reader._FILETIME), 8)
        self.assertEqual(reader._FILETIME.dwHighDateTime.offset, 4)
        self.assertEqual(C.sizeof(reader._ULONG_PTR), C.sizeof(C.c_void_p))
        if C.sizeof(C.c_void_p) != 8:
            self.skipTest('explicit x64 SDK offsets require a 64-bit interpreter')
        entry = reader._PROCESSENTRY32W
        self.assertEqual((C.sizeof(entry), C.alignment(entry)), (568, 8))
        offsets = (('dwSize', 0), ('cntUsage', 4), ('th32ProcessID', 8),
                   ('th32DefaultHeapID', 16), ('th32ModuleID', 24), ('cntThreads', 28),
                   ('th32ParentProcessID', 32), ('pcPriClassBase', 36), ('dwFlags', 40),
                   ('szExeFile', 44))
        for field, offset in offsets:
            self.assertEqual(getattr(entry, field).offset, offset)
        self.assertEqual(C.sizeof(dict(entry._fields_)['szExeFile']), 520)
        self.assertEqual((reader._ROW4.size, reader._ROW6.size), (24, 56))

    def test_valid_ipv6_and_native_wildcards(self):
        for host, ip4, ip6 in [('::1', (), (row6(),)), ('::1', (), (row6(bytes(16)),)),
                                ('127.0.0.1', (row4(bytes(4)),), ())]:
            with self.subTest(host=host, ipv6=bool(ip6)):
                api = FakeAPI()
                api.tables = {2: table(*ip4), 23: table(*ip6)}
                self.assertEqual(self.read(api, host=host, expected_owner=OWNER), (OWNER, None))

    def test_rejects_nonlisten_even_on_unrelated_port(self):
        for family, row in ((2, row4), (23, row6)):
            with self.subTest(family=family):
                api = FakeAPI()
                rows = (row4(),) if family == 2 else ()
                api.tables[family] = table(*rows, row(port=81, state=5))
                self.assertIsNone(self.read(api))
                self.assertEqual(api.calls, TABLE_PAIR[:2] if family == 2 else TABLE_PAIR)

    def test_ignores_unrelated_bindings(self):
        api = FakeAPI()
        api.tables = {2: table(row4(), row4(b'\x7f\0\0\x02')),
                      23: table(row6(), row6(bytes(16), port=PORT + 1),
                                row6(bytes(10) + b'\xff\xff\x7f\0\0\x02'))}
        self.assertEqual(self.read(api), (OWNER, None))

    def test_network_order_and_unused_upper_port_dword_bytes(self):
        for addr, family, host, port_field, row in [
            (V4, 2, '127.0.0.1', 8, row4), (V6, 23, '::1', 20, row6),
        ]:
            with self.subTest(family=family):
                api = FakeAPI()
                fixture = bytearray(row(addr))
                self.assertEqual(fixture[port_field:port_field + 2], b'\x2c\xaa')
                fixture[port_field + 2:port_field + 4] = b'\xff\xfe'
                api.tables[family] = table(fixture)
                self.assertEqual(self.read(api, host=host), (OWNER, None))
                self.assertIsNone(self.read(api, host=host, port=0xaa2c))

    def test_owner_conflicts_count_rows_and_fail_before_open(self):
        mapped = bytes(10) + b'\xff\xff'
        cases = [('127.0.0.1', (row4(), row4()), ()),
                 ('127.0.0.1', (row4(), row4(bytes(4))), ()),
                 ('127.0.0.1', (row4(),), (row6(bytes(16)),)),
                 ('127.0.0.1', (row4(),), (row6(mapped + V4),)),
                 ('127.0.0.1', (row4(),), (row6(mapped + bytes(4)),)),
                 ('127.0.0.1', (), (row6(mapped + V4),)),
                 ('::1', (), (row6(), row6())),
                 ('::1', (), (row6(), row6(bytes(16)))),
                 ('::1', (), (row6(), row6(mapped + V4))),
                 ('::1', (), (row6(scope=3),)),
                 ('::1', (row4(),), (row6(bytes(16)),))]
        for index, (host, ip4, ip6) in enumerate(cases):
            with self.subTest(index=index):
                api = FakeAPI()
                api.tables = {2: table(*ip4), 23: table(*ip6)}
                self.assertIsNone(self.read(api, host=host))
                self.assertTrue(all(call[0] == 'table' for call in api.calls))

    def test_invalid_inputs_do_not_load_or_read_clock(self):
        args = dict(host='127.0.0.1', port=PORT, expected_owner=None,
                    require_runner=False, deadline=10, clock=lambda: 0)
        cases = [('host', 'localhost'), ('host', '127.1'), ('host', '::1%1'),
                 ('host', '::ffff:127.0.0.1'), ('host', b'127.0.0.1'),
                 ('port', 0), ('port', 65536), ('port', True), ('port', float(PORT)),
                 ('expected_owner', [*OWNER]), ('expected_owner', (17,)),
                 ('expected_owner', (True, OWNER[1])), ('expected_owner', (17, 0)),
                 ('expected_owner', (2**32, 1)), ('expected_owner', (17, 2**64)),
                 ('require_runner', 1), ('deadline', float('nan')),
                 ('deadline', float('inf')), ('deadline', True), ('deadline', '10'),
                 ('clock', 0)]
        with patch.object(reader, '_load_api') as load:
            for key, value in cases:
                with self.subTest(key=key, value=value):
                    clock = Mock()
                    self.assertIsNone(reader.read_identity(**(args | {'clock': clock, key: value})))
                    clock.assert_not_called()
            load.assert_not_called()

    def test_both_tables_required_and_complete(self):
        malformed = [b'', b'\0\0\0', table(row6())[:-4], table(row6())[:-1],
                     struct.pack('<I', 0xffffffff), struct.pack('<I', 1),
                     table(row6(port=0)), table(row6(state=0))]
        for data in malformed:
            with self.subTest(length=len(data), header=data[:4]):
                api = FakeAPI()
                api.tables[23] = data
                self.assertIsNone(self.read(api))
                self.assertFalse(any(call[0] == 'open' for call in api.calls))
        for status in (5, 50, 299):
            api = FakeAPI()
            api.table_override = lambda family, buf, size: status if family == 23 and buf is not None else None
            self.assertIsNone(self.read(api))
            self.assertNotIn(('open', 17), api.calls)

    def test_table_growth_can_retry(self):
        api = FakeAPI()

        def grow(family, buf, size):
            if family == 2 and buf is not None and size.value == 28:
                api.tables[2] = table(row4(), row4(port=PORT + 1, pid=33))
            return None

        api.table_override = grow
        self.assertEqual(self.read(api), (OWNER, None))
        self.assertEqual(api.calls, TABLE_PAIR[:2] + LISTENER_CALLS[1:])

    def test_shrinking_tables_ignore_nonzero_slack(self):
        for short_size in (False, True):
            for family, old, new in ((2, (row4(), row4(pid=33)), (row4(),)),
                                     (23, (row6(bytes(16)),), ())):
                with self.subTest(short_size=short_size, family=family):
                    api = FakeAPI()

                    def shrink(af, buf, size):
                        if af != family:
                            return None
                        capacity = len(table(*old))
                        if buf is None:
                            size.value = capacity
                            return 122
                        self.assertEqual(size.value, capacity)
                        prefix = table(*new)
                        C.memmove(buf, prefix + table(*old)[len(prefix):], capacity)
                        if short_size:
                            size.value = len(prefix)
                        return 0

                    api.table_override = shrink
                    self.assertEqual(self.read(api), (OWNER, None))
                    self.assertEqual(api.calls, LISTENER_CALLS)

    def test_table_growth_exhaustion_and_allocation_caps(self):
        for initial, growth, expected_fills in [(4, 24, 3), (2**32 - 4, 0, 0),
                                                  (4, 2**31, 1), (4, 0, 1)]:
            with self.subTest(initial=initial, growth=growth):
                api = FakeAPI()

                def grow(family, buf, size):
                    size.value = initial if buf is None else size.value + growth
                    return 122

                api.table_override = grow
                self.assertIsNone(self.read(api))
                self.assertEqual(api.calls.count(('table', 2, True)), expected_fills)
                self.assertNotIn(('table', 23, False), api.calls)

    def test_small_count_cap_and_invalid_reported_success_size(self):
        api = FakeAPI()
        api.tables[2] = table(row4(), row4(port=PORT + 1))
        with patch.object(reader, '_MAX_TCP_ROWS', 1):
            self.assertIsNone(self.read(api))
        for actual in (0, 24, 27, 32):
            api = FakeAPI()

            def wrong_size(family, buf, size):
                if family == 2 and buf is not None:
                    C.memmove(buf, table(row4()), 28)
                    size.value = actual
                    return 0
                return None

            api.table_override = wrong_size
            self.assertIsNone(self.read(api))

    def test_owner_open_denied_wrong_basename_creation_and_reuse(self):
        for image, started, expected in [(None, OWNER[1], None), ('not-ollama.exe', OWNER[1], None),
                                         ('ollama.exe.bak', OWNER[1], None),
                                         ('ollama.exe', 0, None), ('ollama.exe', OWNER[1] + 1, OWNER),
                                         ('ollama.exe', OWNER[1], (18, OWNER[1]))]:
            with self.subTest(image=image, started=started, expected=expected):
                api = FakeAPI()
                api.times[17] = started
                if image is None:
                    del api.images[17]
                else:
                    api.images[17] = image
                self.assertIsNone(self.read(api, expected_owner=expected, require_runner=True))
                self.assertNotIn(('snapshot', 2, 0), api.calls)
                self.assertEqual(api.calls.count(('close', 501)), int(image is not None))

    def test_runner_confirms_fresh_tables_and_hierarchy_with_both_handles_open(self):
        api = self.runner_api()
        self.assertEqual(self.read(api, expected_owner=OWNER, require_runner=True), (OWNER, RUNNER))
        self.assertEqual(api.calls, RUNNER_CALLS)
        self.assertEqual(api.cleared, [(i, 0) for i, event in enumerate(RUNNER_CALLS)
                                       if event[0] in ('first', 'next')])
        first_wait = api.calls.index(OWNER_WAIT)
        for event, handles in zip(api.calls[first_wait:-2], api.open_at_call[first_wait:-2]):
            self.assertEqual(handles, {501, 512, SNAPSHOT} if event[0] in ('first', 'next') else {501, 512})

    def test_owner_remapped_after_first_table(self):
        for require_runner in (False, True):
            with self.subTest(require_runner=require_runner):
                api = self.runner_api() if require_runner else FakeAPI()
                original_fill = api.GetExtendedTcpTable

                def remap(*args):
                    result = original_fill(*args)
                    if api.calls == TABLE_PAIR[:2]:
                        extra = (row4(port=RUNNER[0], pid=RUNNER[1]),) if require_runner else ()
                        api.tables[2] = table(row4(pid=33), *extra)
                    return result

                with patch.object(api, 'GetExtendedTcpTable', side_effect=remap):
                    self.assertIsNone(self.read(api, require_runner=require_runner))
                expected = RUNNER_CALLS if require_runner else LISTENER_CALLS
                start = expected.index(OWNER_WAIT) + (2 if require_runner else 1)
                self.assertEqual(api.calls, expected[:start + len(TABLE_PAIR)] + expected[-(2 if require_runner else 1):])

    def test_child_replaced_between_snapshots_with_later_same_name_creation(self):
        api = self.runner_api()

        def replace(event):
            if event == ('close', SNAPSHOT) and api.calls.count(event) == 1:
                # PID reused before OpenProcess; the replacement has the same
                # basename and a plausible creation time, but a different parent.
                api.times[28] += 1
                api.entries[-1] = (28, 18, 'llama-server.exe')

        api.after = replace
        self.assertIsNone(self.read(api, require_runner=True))
        self.assertEqual(api.calls, RUNNER_CALLS[:-4] + RUNNER_CALLS[-2:])

    def test_confirming_tables_reject_binding_change_and_runner_conflicts(self):
        child = row4(port=RUNNER[0], pid=28)
        for problem, rows in (
            ('owner_address', (row4(bytes(4)), child)),
            ('owner_ambiguous', (row4(), row4(pid=33), child)),
            ('runner_port', (row4(), row4(port=RUNNER[0] + 1, pid=28))),
            ('runner_competitor', (row4(), child, row4(port=RUNNER[0], pid=33))),
            ('nonlisten', (row4(), child, row4(port=81, state=5))),
        ):
            with self.subTest(problem=problem):
                api = self.runner_api()

                def change(event):
                    if event == ('table', 2, False) and api.calls.count(event) == 2:
                        api.tables[2] = table(*rows)

                api.after = change
                self.assertIsNone(self.read(api, require_runner=True))
                stop = RUNNER_CALLS.index(OWNER_WAIT) + 2 + (2 if problem == 'nonlisten' else len(TABLE_PAIR))
                self.assertEqual(api.calls, RUNNER_CALLS[:stop] + RUNNER_CALLS[-2:])

    def test_stale_no_more_files_does_not_complete_toolhelp(self):
        api = self.runner_api()
        api.error, api.end_error = 18, None
        self.assertIsNone(self.read(api, require_runner=True))
        self.assertEqual(api.calls, TABLE_PAIR + OWNER_QUERIES + WALK + [('close', 501)])

    def test_confirming_hierarchy_requires_parent_and_same_child(self):
        for problem in ('missing_parent', 'new_child', 'no_child', 'stale_end', 'other_error'):
            with self.subTest(problem=problem):
                api = self.runner_api()

                def change(event):
                    if event != ('snapshot', 2, 0) or api.calls.count(event) != 2:
                        return
                    if problem == 'missing_parent':
                        api.entries[1] = (19, 0, 'ollama.exe')
                    elif problem in ('new_child', 'no_child'):
                        api.entries[2] = (29, 17 if problem == 'new_child' else 19, 'llama-server.exe')
                    else:
                        api.error = 18
                        api.end_error = None if problem == 'stale_end' else 299

                api.after = change
                self.assertIsNone(self.read(api, require_runner=True))
                self.assertEqual(api.calls, RUNNER_CALLS[:-4] + RUNNER_CALLS[-2:])

    def test_toolhelp_end_error_read_before_clock_can_clobber_it(self):
        api = self.runner_api()

        def clock():
            api.error = 299
            return 0

        self.assertEqual(self.read(api, require_runner=True, clock=clock), (OWNER, RUNNER))
        self.assertEqual(api.calls, RUNNER_CALLS)

    def test_every_liveness_boundary_refuses_exit_or_wait_failure(self):
        for require_runner, expected in ((False, LISTENER_CALLS), (True, RUNNER_CALLS)):
            for idx, event in enumerate(expected):
                if event[0] != 'wait':
                    continue
                for status in (0, 0xffffffff, 0x80):
                    with self.subTest(require_runner=require_runner, index=idx, status=status):
                        api = self.runner_api() if require_runner else FakeAPI()
                        api.wait_results[idx + 1] = status
                        self.assertIsNone(self.read(api, require_runner=require_runner))
                        self.assertEqual(api.calls, expected[:idx + 1] + expected[-(2 if require_runner else 1):])

    def test_runner_rejects_parent_mismatch_multiplicity_renaming_and_time(self):
        for problem in ('parent', 'duplicate', 'another', 'snapshot_name', 'actual_name', 'older', 'denied'):
            with self.subTest(problem=problem):
                api = self.runner_api()
                if problem == 'parent':
                    api.entries[-1] = (28, 18, 'llama-server.exe')
                elif problem in ('duplicate', 'another'):
                    api.entries.append((28 if problem == 'duplicate' else 31, 17, 'llama-server.exe'))
                elif problem == 'snapshot_name':
                    api.entries[-1] = (28, 17, 'llama-server.exe.bak')
                elif problem == 'actual_name':
                    api.images[28] = r'C:\llama-server.exe\legitimate.exe'
                elif problem == 'older':
                    api.times[28] = OWNER[1] - 1
                else:
                    del api.images[28]
                self.assertIsNone(self.read(api, require_runner=True))
                self.assertEqual(api.calls.count(('close', SNAPSHOT)), 1)
                if problem in ('parent', 'duplicate', 'another', 'snapshot_name'):
                    self.assertNotIn(('open', 28), api.calls)

    def test_runner_rejects_extra_listeners_anywhere_and_competitors(self):
        port, pid, _ = RUNNER
        mapped = bytes(10) + b'\xff\xff' + V4
        base = row4(port=port, pid=pid)
        for index, (rows4, rows6) in enumerate([
            ((), ()), ((row4(bytes(4), port, pid),), ()),
            ((row4(b'\x0a\0\0\x01', port, pid),), ()), ((), (row6(port=port, pid=pid),)),
            ((base, base), ()), ((base, row4(b'\x0a\0\0\x01', 65535, pid)), ()),
            ((base,), (row6(port=65535, pid=pid),)), ((base, row4(port=port, pid=33)), ()),
            ((base, row4(bytes(4), port, 33)), ()), ((base,), (row6(bytes(16), port, 33),)),
            ((base,), (row6(mapped, port, 33),)),
        ]):
            with self.subTest(index=index):
                api = self.runner_api()
                api.tables = {2: table(row4(), *rows4), 23: table(*rows6)}
                self.assertIsNone(self.read(api, require_runner=True))

    def test_runner_ignores_unrelated_and_accepts_equal_creation(self):
        api = self.runner_api()
        api.entries.append((29, 18, 'llama-server.exe'))
        api.times[28] = OWNER[1]
        api.tables[23] = table(row6(port=RUNNER[0], pid=33))
        self.assertEqual(self.read(api, require_runner=True), (OWNER, (*RUNNER[:2], OWNER[1])))

    def test_toolhelp_incomplete_invalid_empty_and_capped(self):
        for problem in ('snapshot', 'first', 'next', 'empty', 'cap'):
            with self.subTest(problem=problem):
                api = self.runner_api()
                if problem == 'snapshot':
                    api.snapshot = INVALID_HANDLE
                elif problem in ('first', 'empty'):
                    api.entries.clear()
                    if problem == 'first':
                        api.end_error = 299
                elif problem == 'next':
                    api.end_error = 299
                if problem == 'cap':
                    api.entries.append((29, 31, 'unrelated.exe'))
                with patch.object(reader, '_MAX_PROCESSES', 3):
                    self.assertIsNone(self.read(api, require_runner=True))
                self.assertNotIn(('open', 28), api.calls)
                self.assertEqual(api.calls.count(('close', SNAPSHOT)), int(problem != 'snapshot'))

    def test_expired_before_load(self):
        for invalid_now in (10, float('nan'), float('-inf'), True):
            with patch.object(reader, '_load_api') as load:
                self.assertIsNone(reader.read_identity('127.0.0.1', PORT, None, False,
                                                      10, lambda: invalid_now))
                load.assert_not_called()

    def test_deadline_and_cancellation_stop_at_every_native_call_and_release_all(self):
        held = []
        for idx, event in enumerate(RUNNER_CALLS, 1):
            if event[0] == 'open':
                held.append({17: 501, 28: 512}[event[1]])
            elif event[0] == 'snapshot':
                held.append(SNAPSHOT)
            elif event[0] == 'close':
                self.assertEqual(held.pop(), event[1])
            suffix = [('close', handle) for handle in reversed(held)]
            for raise_cancel in (False, True):
                with self.subTest(index=idx, event=event, raise_cancel=raise_cancel):
                    api = self.runner_api()

                    def clock():
                        if len(api.calls) >= idx:
                            if raise_cancel:
                                raise TimeoutError('synthetic cancellation')
                            return 10
                        return 0

                    self.assertIsNone(self.read_bound(api, clock)[0])
                    self.assertEqual(api.calls, RUNNER_CALLS[:idx] + suffix)

    def test_clock_is_checked_inside_table_iteration(self):
        api = FakeAPI()
        api.tables[2] = table(row4(), *(row4(port=p, pid=42) for p in range(1, 21)))
        checks = 0

        def clock():
            nonlocal checks
            if ('table', 2, True) in api.calls:
                checks += 1
            return 10 if checks == 9 else 0

        self.assertIsNone(self.read(api, clock=clock))
        self.assertEqual(checks, 9)
        self.assertNotIn(('table', 23, False), api.calls)

    def test_exceptions_are_redacted_and_acquired_handles_are_closed(self):
        for stage in [('table', 2, True), ('open', 17), ('image', 501), ('times', 501),
                      ('close', 501), ('first', SNAPSHOT), ('next', SNAPSHOT), ('close', SNAPSHOT),
                      ('image', 512), ('times', 512)]:
            with self.subTest(stage=stage):
                api = self.runner_api()

                def fail(event):
                    if stage == event:
                        raise OSError(r'private C:\synthetic\ollama.exe PID 17 port 11434')

                api.after = fail
                out, err = io.StringIO(), io.StringIO()
                with self.assertNoLogs(), redirect_stdout(out), redirect_stderr(err):
                    self.assertIsNone(self.read(api, require_runner=True))
                self.assertIn(stage, api.calls)
                self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))
