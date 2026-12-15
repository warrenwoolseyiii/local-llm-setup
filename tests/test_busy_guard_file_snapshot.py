import contextlib
import ctypes as C
import io
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from ctypes import wintypes as W
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock, patch

PLUGIN_PARENT = str(Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup')
with patch.object(sys, 'path', [PLUGIN_PARENT, *sys.path]):
    snapshot = import_module('busy_guard.file_snapshot')

ROOT = 'C:\\Synthetic\\Only'
WORKER = ROOT + '\\profiles\\local-coding-worker'
ALLOWED = {WORKER + '\\' + name for name in ('config.yaml', '.env', '.op.env', 'auth.json')}
ALLOWED |= {ROOT + '\\' + name for name in ('.env', '.op.env', 'auth.json')}
CANARY = 'scratch-synthetic-never-echo-this-token'
CONFIG = (b'model:\n  default: fixture:exact\n  provider: custom\n'
          b'  api_mode: chat_completions\n  base_url: http://127.0.0.1:19001/v1\n'
          b'copilot_token: ' + CANARY.encode() + b'\n')
CANDIDATE = dict(status='candidate', model='fixture:exact', origin='http://127.0.0.1:19001',
                 reason='local_snapshot')
UNKNOWN = dict(status='unknown', model=None, origin=None, reason='file_snapshot_unconfirmed')
GUID_ROOT = '\\\\?\\Volume{12345678-9aBC-def0-1234-56789abcdef0}\\'
GUID_ROOT_PATTERN = (r'\\\\\?\\Volume\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}'
                     r'-[0-9A-Fa-f]{12}\}\\')


def parser(tag, provider, *, custom_ids):
    assert provider == '' and custom_ids == set()
    return '', tag


def capture(root=ROOT, worker=WORKER, **changes):
    args = dict(root=root, worker=worker, managed_scope_absent=True, source_cache_clear=True,
                frozen_scope_clear=True, process_env_keys=(), builtin_alias_names=frozenset(),
                parser=parser, deadline=time.monotonic() + 10, cancelled=threading.Event())
    return snapshot.capture_binding(**dict(args, **changes))


class FakeWindows:
    def __init__(self, base):
        self.base = base
        self.opens = []
        self.reads = []
        self.errors = {}
        self.overrides = {}
        self.after_open = lambda path: None
        self.after_stamp = lambda path: None
        self.after_read = lambda path: None

    def disk_path(self, path):
        return self.base.joinpath(*path[3:].split('\\'))

    def drive(self, drive, budget, lifetime):
        self.opens.append(drive)
        if drive in self.errors:
            raise self.errors[drive]
        return drive

    def open(self, parent, component, directory, budget, lifetime):
        self_test = parent + ('' if parent.endswith('\\') else '\\') + component
        self.opens.append(self_test)
        if self_test in self.errors:
            raise self.errors[self_test]
        self.after_open(self_test)
        if not self.disk_path(self_test).exists():
            return None
        return self_test

    def stamp(self, handle, budget):
        path = self.disk_path(handle)
        info = path.stat()
        original = snapshot._Stamp(handle, 0x10 if path.is_dir() else 0x80,
                                   (info.st_dev, info.st_ino), info.st_nlink, info.st_size,
                                   (info.st_ctime_ns, info.st_mtime_ns, info.st_ctime_ns))
        self.after_stamp(handle)
        return self.overrides.get(handle, original)

    def read(self, handle, size, budget):
        self.reads.append(handle)
        with self.disk_path(handle).open('rb') as stream:
            data = stream.read(size)
        self.after_read(handle)
        return data


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='busy-guard-synthetic-', dir=os.environ['TMPDIR'])
        self.addCleanup(scratch.cleanup)
        self.ops = FakeWindows(Path(scratch.name))
        self.ops.disk_path(WORKER).mkdir(parents=True)
        self.config = WORKER + '\\config.yaml'
        self.put(self.config, CONFIG)
        for target, value in ((sys, 'win32'),):
            platform = patch.object(target, 'platform', value)
            platform.start()
            self.addCleanup(platform.stop)
        backend = patch.object(snapshot, '_Windows', return_value=self.ops)
        backend.start()
        self.addCleanup(backend.stop)

    def put(self, path, data):
        self.ops.disk_path(path).write_bytes(data)

    def test_candidate_exact_only_fixed_paths_no_source_writes(self):
        before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.ops.base.rglob('*')}
        self.assertEqual(capture(), CANDIDATE)
        after = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.ops.base.rglob('*')}
        self.assertEqual(before, after)
        directories = {'C:\\', 'C:\\Synthetic', ROOT, ROOT + '\\profiles', WORKER}
        self.assertEqual(set(self.ops.opens), ALLOWED | directories)
        self.assertTrue(all(self.ops.opens.count(p) == 2 for p in ALLOWED))
        self.assertEqual(self.ops.reads, [self.config])

    def test_localhost_snapshot_is_redacted_unknown_without_network(self):
        self.put(self.config, CONFIG.replace(b'127.0.0.1', b'localhost'))
        output = io.StringIO()
        with (patch.object(socket, 'getaddrinfo', side_effect=AssertionError) as resolve,
              patch.object(socket.socket, 'connect', side_effect=AssertionError) as connect,
              patch.object(socket.socket, 'connect_ex', side_effect=AssertionError) as connect_ex,
              contextlib.redirect_stderr(output), contextlib.redirect_stdout(output)):
            result = capture()
        for operation in (resolve, connect, connect_ex):
            operation.assert_not_called()
        self.assertEqual(result, UNKNOWN)
        self.assertEqual(output.getvalue(), '')
        for text in (CANARY, 'localhost', '/v1', 'fixture:exact', self.config):
            self.assertNotIn(text, repr(result))

    def test_auth_pools_both_scopes(self):
        for scope in (ROOT, WORKER):
            with self.subTest(scope=scope):
                path = scope + '\\auth.json'
                self.put(path, b'{"credential_pool":{"custom":[],"custom:fixture":[]}}')
                self.assertEqual(capture(), CANDIDATE)
                self.put(path, ('{"credential_pool":{"custom:fixture":[{"token":"' + CANARY
                                + '"}]}}').encode())
                self.assertEqual(capture(), UNKNOWN)
                self.ops.disk_path(path).unlink()

    def test_provider_prefix_rejected_by_trusted_parser(self):
        self.put(self.config, CONFIG.replace(b'fixture:exact', b'openrouter:latest'))
        routed = Mock(return_value=('openrouter', 'latest'))
        self.assertEqual(capture(parser=routed), UNKNOWN)
        routed.assert_called_once_with('openrouter:latest', '', custom_ids=set())

    def test_env_op_env_conflicts_in_both_scopes(self):
        for scope in (ROOT, WORKER):
            ordinary, op = scope + '\\.env', scope + '\\.op.env'
            self.put(ordinary, b'TOKEN=' + CANARY.encode())  # intentionally no newline
            self.put(op, b'\xef\xbb\xbfOTHER=' + CANARY.encode())
            self.assertEqual(capture(), CANDIDATE)
            self.put(op, b'\xef\xbb\xbfCUSTOM_BASE_URL=' + CANARY.encode())
            self.assertEqual(capture(), UNKNOWN)
            self.put(op, b'OTHER=' + CANARY.encode())
            self.put(ordinary, b'CUSTOM_BASE_URL=' + CANARY.encode())
            self.assertEqual(capture(), UNKNOWN)
            self.ops.disk_path(ordinary).unlink()
            self.ops.disk_path(op).unlink()

    def test_missing_config(self):
        self.ops.disk_path(self.config).unlink()
        self.assertEqual(capture(), UNKNOWN)
        self.assertEqual(self.ops.reads, [])

    def test_denial_is_not_absence_and_exceptions_are_redacted(self):
        self.ops.errors[ROOT + '\\auth.json'] = PermissionError(CANARY)
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            self.assertEqual(capture(), UNKNOWN)
        self.assertEqual(output.getvalue(), '')

    def test_oversize_and_nonregular_are_never_read(self):
        self.put(self.config, b'x' * (2**20 + 1))
        self.assertEqual(capture(), UNKNOWN)
        self.ops.disk_path(self.config).unlink()
        self.ops.disk_path(self.config).mkdir()
        self.assertEqual(capture(), UNKNOWN)
        self.assertEqual(self.ops.reads, [])

    def test_changed_during_read(self):
        self.ops.after_read = lambda path: self.put(path, CONFIG + b'\n')
        self.assertEqual(capture(), UNKNOWN)

    def test_changed_or_new_at_batch_recheck(self):
        last = ROOT + '\\auth.json'
        for changed, data in ((self.config, CONFIG + b'\n'), (WORKER + '\\.env', b'A=1')):
            with self.subTest(path=changed):
                def after_open(path):
                    if path == last:
                        self.put(changed, data)

                self.ops.after_open = after_open
                self.assertEqual(capture(), UNKNOWN)
                self.put(self.config, CONFIG)

    def test_invalid_or_unconfirmed_input_never_opens(self):
        for changes in ({'managed_scope_absent': False}, {'source_cache_clear': None},
                        {'frozen_scope_clear': 1}, {'worker': WORKER.lower()},
                        {'worker': ROOT + '\\profiles\\different'}, {'root': '\\\\remote\\share'},
                        {'root': 'C:relative'}, {'root': 'C:\\a\\..\\b'}, {'root': 'C:\\a.'},
                        {'root': '\\\\?\\C:\\a'}, {'parser': None}, {'builtin_alias_names': None},
                        {'process_env_keys': None}, {'process_env_keys': ['CUSTOM_BASE_URL']}):
            with self.subTest(changes=changes):
                self.assertEqual(capture(**changes), UNKNOWN)
        self.assertEqual(self.ops.opens, [])

    def test_unsafe_drive_or_directory_reparse_never_opens_source(self):
        self.ops.errors['C:\\'] = OSError('synthetic remote or unknown drive')
        self.assertEqual(capture(), UNKNOWN)
        self.assertEqual(self.ops.opens, ['C:\\'])
        self.ops.errors.clear()
        self.ops.overrides[ROOT] = snapshot._Stamp(ROOT, 0x410, (1, 2), 1, 0, (1, 2, 3))
        self.assertEqual(capture(), UNKNOWN)
        self.assertNotIn(self.config, self.ops.opens)

    def test_leaf_reparse_case_and_short_path_alias_never_read(self):
        for attrs, path in ((0x480, self.config), (0x80, self.config.lower()),
                            (0x80, self.config.replace('Synthetic', 'SYNTHE~1')),
                            (0x80, '\\\\remote\\share\\config.yaml')):
            with self.subTest(attrs=attrs, path=path):
                self.ops.overrides[self.config] = snapshot._Stamp(path, attrs, (1, 2), 1, 1, (1, 2, 3))
                self.assertEqual(capture(), UNKNOWN)
        self.assertEqual(self.ops.reads, [])

    def test_cancellation_and_deadline_at_entry(self):
        event = threading.Event()
        event.set()
        self.assertEqual(capture(cancelled=event), UNKNOWN)
        self.assertEqual(capture(deadline=time.monotonic() - 1), UNKNOWN)
        self.assertEqual(self.ops.opens, [])

    def test_late_open_and_read_cannot_start_next_operation_or_parse(self):
        event = threading.Event()
        self.ops.after_open = lambda path: event.set() if path == self.config else None
        never = Mock(side_effect=AssertionError(CANARY))
        self.assertEqual(capture(cancelled=event, parser=never), UNKNOWN)
        self.assertEqual(self.ops.opens[-1], self.config)
        self.assertEqual(self.ops.reads, [])
        event.clear()
        self.ops.after_open = lambda path: None
        self.ops.after_read = lambda path: event.set()
        self.assertEqual(capture(cancelled=event, parser=never), UNKNOWN)
        self.assertEqual(self.ops.opens[-1], self.config)
        never.assert_not_called()

    def test_deadline_between_native_steps_and_during_parser(self):
        clock = [1.0]
        observed = Mock(return_value=('', 'fixture:exact'))
        self.ops.after_stamp = lambda path: clock.__setitem__(0, 3.0) if path == self.config else None
        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(capture(deadline=2.0, parser=observed), UNKNOWN)
        self.assertEqual(self.ops.reads, [])
        observed.assert_not_called()
        clock[0] = 1.0
        self.ops.after_stamp = lambda path: None

        def late_parser(tag, *args, **kwargs):
            clock[0] = 3.0
            return '', tag

        late = Mock(side_effect=late_parser)
        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: clock[0]):
            self.assertEqual(capture(deadline=2.0, parser=late), UNKNOWN)
        late.assert_called_once()


class VolumeDeviceTests(unittest.TestCase):
    def setUp(self):
        self.cancelled = threading.Event()
        self.budget = snapshot._Budget(time.monotonic() + 10, self.cancelled)
        self.kernel, self.ntdll = Mock(), Mock()
        self.target = r'\Device\HarddiskVolume12'
        self.drive_type = self.kernel.GetDriveTypeW
        self.drive_type.side_effect = self.classify_drive
        self.drive_type_result = 3
        self.guid = GUID_ROOT
        self.path_result = None
        self.kernel.GetFinalPathNameByHandleW.side_effect = self.final_path
        self.kernel.QueryDosDeviceW.side_effect = self.map_drive
        self.ntdll.NtOpenFile.side_effect = self.open_volume
        self.ntdll.NtQueryVolumeInformationFile.side_effect = self.query_volume
        self.response = (0, 8, 7, 0x00220020)
        self.events = []

    def backend(self):
        with patch.object(snapshot.C, 'WinDLL', side_effect=[self.kernel, self.ntdll], create=True):
            return snapshot._Windows()

    def map_drive(self, letter, target, capacity):
        self.events.append(('map', letter))
        target.value = self.target
        self.target = r'\Device\HarddiskVolume99'  # simulate a remap after resolution
        return len(target.value) + 2

    def open_volume(self, handle, access, attrs, status, sharing, options):
        name = attrs._obj.ObjectName.contents.Buffer
        self.events.append(('open', name))
        self.assertIsNone(attrs._obj.RootDirectory)
        self.assertTrue(attrs._obj.Attributes & 0x1000)  # OBJ_DONT_REPARSE
        self.assertTrue(options & 0x200000)  # FILE_OPEN_REPARSE_POINT
        handle._obj.value = 123
        return 0

    def query_volume(self, handle, status, output, size, info_class):
        self.events.append(('query', handle))
        self.assertEqual((handle.value, size, info_class), (123, 8, 4))
        result, length, device, flags = self.response
        status._obj.Information = length
        # Model the documented ABI independently of the adapter's structure.
        fields = C.cast(output, C.POINTER(C.c_uint32 * 2)).contents
        fields[:] = (device, flags)
        return result

    def final_path(self, handle, path, capacity, flags):
        self.events.append(('guid', handle))
        self.assertEqual(flags, 0x9)  # FILE_NAME_OPENED | VOLUME_NAME_GUID
        self.assertIs(handle, self.events[-2][1])
        if self.path_result == 'too_large':
            return capacity + 1
        path.value = self.guid
        return len(self.guid) if self.path_result is None else self.path_result

    def classify_drive(self, root):
        self.events.append(('type', root))
        self.assertEqual(root, GUID_ROOT)  # never the remapped letter or a second pathname
        return self.drive_type_result

    def test_remap_uses_only_original_native_target_and_retained_handle(self):
        ops = self.backend()
        with ExitStack() as lifetime:
            handle = ops.drive('C:\\', self.budget, lifetime)
            self.assertEqual(self.events, [('map', 'C:'), ('open', '\\Device\\HarddiskVolume12\\'),
                                           ('query', handle), ('guid', handle), ('type', GUID_ROOT)])
            self.assertIs(self.events[2][1], handle)
            self.assertIs(self.events[3][1], handle)
            self.drive_type.assert_called_once_with(GUID_ROOT)
            self.kernel.CloseHandle.assert_not_called()
        self.kernel.CloseHandle.assert_called_once_with(handle)

    def assert_rejected_before_walk(self, ops):
        with (patch.object(snapshot, '_Windows', return_value=ops),
              patch.object(ops, 'stamp') as stamp, patch.object(ops, 'open') as opened):
            with self.assertRaises(snapshot._Unavailable):
                snapshot._load_files(ROOT, WORKER, self.budget)
            stamp.assert_not_called()
            opened.assert_not_called()

    def test_rejects_bad_volume_responses_before_any_descendant_open(self):
        mounted = 0x20
        prohibited = (0x10, 0x80000, 0x40, 0x2000, 0x1000, 0x10000, 0x1, 0x4, 0x40000)
        cases = [(0, 8, 7, mounted | flag | extra)
                 for flag in prohibited + (0x80000000,)
                 for extra in (0, 0x00200000)]
        cases += [(0, 8, 7, 0x00220000), (0, 8, 0x14, mounted), (0, 7, 7, mounted),
                  (0, 9, 7, mounted), (0x103, 8, 7, mounted), (-1, 8, 7, mounted)]
        ops = self.backend()
        for response in cases:
            with self.subTest(response=response):
                self.response = response
                self.ntdll.NtQueryVolumeInformationFile.reset_mock()
                self.kernel.CloseHandle.reset_mock()
                self.assert_rejected_before_walk(ops)
                self.ntdll.NtQueryVolumeInformationFile.assert_called_once()
                self.kernel.GetFinalPathNameByHandleW.assert_not_called()
                self.drive_type.assert_not_called()
                self.kernel.CloseHandle.assert_called_once()

    def test_bad_guid_path_never_classifies_or_walks(self):
        cases = (('', 0), (GUID_ROOT, 0), (GUID_ROOT, 'too_large'), (GUID_ROOT, len(GUID_ROOT) - 1),
                 (GUID_ROOT[:-1], None), (GUID_ROOT + 'x', None), (GUID_ROOT + '\\', None),
                 (GUID_ROOT.replace('12345678', 'z2345678'), None),
                 (GUID_ROOT.replace('9aBC-', '9aBC_'), None),
                 (GUID_ROOT.replace('Volume', 'volume'), None), ('\\\\?\\C:\\', None),
                 ('\\\\?\\UNC\\synthetic\\share\\', None))
        ops = self.backend()
        for self.guid, self.path_result in cases:
            with self.subTest(path=self.guid, result=self.path_result):
                self.kernel.GetFinalPathNameByHandleW.reset_mock()
                self.kernel.CloseHandle.reset_mock()
                self.assert_rejected_before_walk(ops)
                self.kernel.GetFinalPathNameByHandleW.assert_called_once()
                self.drive_type.assert_not_called()
                self.kernel.CloseHandle.assert_called_once()

    def test_unknown_or_nonfixed_drive_type_never_walks(self):
        ops = self.backend()
        for self.drive_type_result in (0, 1, 2, 4, 5, 6, 99):
            with self.subTest(drive_type=self.drive_type_result):
                self.drive_type.reset_mock()
                self.kernel.CloseHandle.reset_mock()
                self.assert_rejected_before_walk(ops)
                self.drive_type.assert_called_once_with(GUID_ROOT)
                self.kernel.CloseHandle.assert_called_once()

    def test_bad_dos_stamp_after_fixed_check_never_opens_child(self):
        for path in ('UNC\\synthetic\\share\\', 'D:\\', 'C:\\unexpected'):
            with self.subTest(path=path):
                self.drive_type.reset_mock()
                self.kernel.CloseHandle.reset_mock()
                ops = self.backend()
                stamp = snapshot._Stamp(path, 0x10, (1, 2), 1, 0, (1, 2, 3))
                with (patch.object(snapshot, '_Windows', return_value=ops),
                      patch.object(ops, 'stamp', return_value=stamp), patch.object(ops, 'open') as opened):
                    with self.assertRaises(snapshot._Unavailable):
                        snapshot._load_files(ROOT, WORKER, self.budget)
                    opened.assert_not_called()
                self.drive_type.assert_called_once_with(GUID_ROOT)
                self.kernel.CloseHandle.assert_called_once()

    def test_native_exceptions_are_redacted_and_never_walk(self):
        for library, name in ((self.ntdll, 'NtQueryVolumeInformationFile'),
                              (self.kernel, 'GetFinalPathNameByHandleW'), (self.kernel, 'GetDriveTypeW')):
            with self.subTest(api=name), patch.object(library, name) as api:
                self.kernel.CloseHandle.reset_mock()
                output = io.StringIO()
                ops = self.backend()
                never = Mock(side_effect=AssertionError(CANARY))
                api.side_effect = OSError(CANARY + ' ' + ROOT + ' ' + GUID_ROOT)
                with (patch.object(sys, 'platform', 'win32'),
                      patch.object(snapshot, '_Windows', return_value=ops),
                      patch.object(ops, 'stamp') as stamp, patch.object(ops, 'open') as opened,
                      contextlib.redirect_stderr(output), contextlib.redirect_stdout(output)):
                    self.assertEqual(capture(parser=never), UNKNOWN)
                self.assertEqual(output.getvalue(), '')
                stamp.assert_not_called()
                opened.assert_not_called()
                never.assert_not_called()
                api.assert_called_once()
                self.kernel.CloseHandle.assert_called_once()

    def test_bad_mapping_never_opens_or_queries(self):
        self.target = r'\Device\HarddiskVolume12\unexpected'
        self.assert_rejected_before_walk(self.backend())
        self.ntdll.NtOpenFile.assert_not_called()
        self.ntdll.NtQueryVolumeInformationFile.assert_not_called()

    def test_missing_query_api_fails_closed_before_mapping(self):
        del self.ntdll.NtQueryVolumeInformationFile
        with (patch.object(sys, 'platform', 'win32'),
              patch.object(snapshot.C, 'WinDLL', side_effect=[self.kernel, self.ntdll], create=True)):
            self.assertEqual(capture(), UNKNOWN)
        self.kernel.QueryDosDeviceW.assert_not_called()
        self.ntdll.NtOpenFile.assert_not_called()

    def test_cancellation_after_open_stops_before_query(self):
        def late_open(*args):
            self.open_volume(*args)
            self.cancelled.set()
            return 0

        self.ntdll.NtOpenFile.side_effect = late_open
        self.assert_rejected_before_walk(self.backend())
        self.ntdll.NtQueryVolumeInformationFile.assert_not_called()
        self.kernel.CloseHandle.assert_called_once()

    def test_cancellation_or_deadline_after_each_volume_call_stops_before_walk(self):
        calls = (self.ntdll.NtQueryVolumeInformationFile, self.kernel.GetFinalPathNameByHandleW,
                 self.drive_type)
        for index, call in enumerate(calls):
            for late in ('cancelled', 'expired'):
                with self.subTest(index=index, late=late):
                    clock = [1.0]
                    self.cancelled.clear()
                    for api in (*calls, self.kernel.CloseHandle):
                        api.reset_mock()
                    self.budget = snapshot._Budget(2.0, self.cancelled)
                    original = call.side_effect

                    def late_call(*args):
                        result = original(*args)
                        if late == 'cancelled':
                            self.cancelled.set()
                        else:
                            clock[0] = 2.0
                        return result

                    call.side_effect = late_call
                    try:
                        with patch.object(snapshot.time, 'monotonic', side_effect=lambda: clock[0]):
                            self.assert_rejected_before_walk(self.backend())
                    finally:
                        call.side_effect = original
                    call.assert_called_once()
                    for later in calls[index + 1:]:
                        later.assert_not_called()
                    self.kernel.CloseHandle.assert_called_once()

    def test_local_disk_continues_to_verified_relative_walk(self):
        self.response = (0, 8, 7, 0x20 | 0x100)
        ops = self.backend()
        root_stamp = snapshot._Stamp('C:\\', 0x10, (1, 2), 1, 0, (1, 2, 3))
        with (patch.object(snapshot, '_Windows', return_value=ops),
              patch.object(ops, 'stamp', return_value=root_stamp) as stamp,
              patch.object(ops, 'open', side_effect=snapshot._Unavailable) as opened):
            with self.assertRaises(snapshot._Unavailable):
                snapshot._load_files(ROOT, WORKER, self.budget)
            retained = self.events[2][1]
            self.drive_type.assert_called_once_with(GUID_ROOT)
            stamp.assert_called_once_with(retained, self.budget)
            opened.assert_called_once()
            self.assertIs(opened.call_args.args[0], retained)
            self.assertEqual(opened.call_args.args[1:3], ('Synthetic', True))


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows handle APIs')
class RealWindowsScratchTests(unittest.TestCase):
    def test_real_scratch_fixed_volume_and_synthetic_read(self):
        is_admin = C.WinDLL('shell32.dll', winmode=0x800).IsUserAnAdmin
        is_admin.argtypes, is_admin.restype = (), W.BOOL
        self.assertFalse(is_admin(), 'scratch test must run without enabled administrator membership')
        with tempfile.TemporaryDirectory(prefix='busy-guard-native-', dir=os.environ['TMPDIR']) as name:
            root = Path(name)
            worker = root / 'profiles' / 'local-coding-worker'
            worker.mkdir(parents=True)
            config = worker / 'config.yaml'
            config.write_bytes(CONFIG)
            before = config.stat()
            ops = snapshot._Windows()
            query, final_path, opened = ops._query_volume, ops._path, ops.open
            drive_type = getattr(ops, '_drive_type', None)
            devices, guids, drive_types, fixture_handles = [], [], [], []

            def observed_query(handle, status, output, *args):
                result = query(handle, status, output, *args)
                device, flags = C.cast(output, C.POINTER(C.c_uint32 * 2)).contents
                devices.append((handle, result, status._obj.Information, device, flags))
                return result

            def observed_path(handle, path, capacity, flags):
                count = final_path(handle, path, capacity, flags)
                if flags == 0x9:
                    guids.append((handle, count, path.value))
                return count

            def observed_type(guid):
                assert callable(drive_type)
                result = drive_type(guid)
                drive_types.append((guid, result))
                return result

            def observed_open(parent, component, directory, *args):
                handle = opened(parent, component, directory, *args)
                if not directory and component == 'config.yaml':
                    fixture_handles.append(handle)
                return handle

            def forbidden_request(*args, **kwargs):
                raise AssertionError('network request attempted during synthetic snapshot')

            with (patch.object(snapshot, '_Windows', return_value=ops),
                  patch.object(ops, '_query_volume', side_effect=observed_query),
                  patch.object(ops, '_path', side_effect=observed_path),
                  patch.object(ops, '_drive_type', side_effect=observed_type, create=True),
                  patch.object(ops, 'open', side_effect=observed_open),
                  patch.object(ops, 'read', wraps=ops.read) as read,
                  patch.object(socket.socket, 'connect', side_effect=forbidden_request) as connect,
                  patch.object(socket.socket, 'connect_ex', side_effect=forbidden_request) as connect_ex,
                  patch.object(socket, 'getaddrinfo', side_effect=forbidden_request) as resolve):
                binding = capture(str(root), str(worker))
                for request in (connect, connect_ex, resolve):
                    request.assert_not_called()

            after = config.stat()
            self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
            self.assertEqual(len(devices), 1)
            retained, status, length, device, flags = devices[0]
            exact_root = (len(guids) == 1 and guids[0][1] == len(guids[0][2])
                          and re.fullmatch(GUID_ROOT_PATTERN, guids[0][2]) is not None)
            types = [result for _, result in drive_types]
            print(f'Windows scratch: non-admin; NTSTATUS={status}, bytes={length}, device={device}, '
                  f'characteristics=0x{flags:08X}, exact GUID root={exact_root}, '
                  f'drive types={types}, fixture reads={read.call_count}', file=sys.stderr, flush=True)
            self.assertEqual((status, length, device), (0, 8, 7))
            self.assertTrue(exact_root)
            self.assertIs(guids[0][0], retained)
            self.assertEqual(len(drive_types), 1)
            self.assertTrue(drive_types[0] == (guids[0][2], 3), 'GUID root did not report DRIVE_FIXED')
            self.assertEqual(binding, CANDIDATE)
            self.assertEqual(len(fixture_handles), 2)  # initial open and freshness recheck
            read.assert_called_once()
            self.assertIs(read.call_args.args[0], fixture_handles[0])
            self.assertEqual(read.call_args.args[1], len(CONFIG))
