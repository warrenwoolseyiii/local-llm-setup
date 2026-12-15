"""Bounded Windows JSONL sink for repo-only local-worker admission.

No runtime wiring or default root. A future caller must independently trust and
approve the root and keep the directory under trusted control. Windows-reported
fixed storage and a successful OS flush are not proof of physical persistence.
Attempt IDs are process-local; timestamps are context, not a uniqueness guarantee.
Do not deduplicate across processes without a separately designed session identity.
"""

import ctypes as C
import json
import re
import sys
from contextlib import ExitStack
from ctypes import wintypes as W
from datetime import datetime, timezone

from .admission import _UNKNOWN_OBSERVATIONS, _has_shape
from .file_snapshot import (
    _MAX_FILE, _Budget, _IoStatus, _ObjectAttributes, _UnicodeString, _Unavailable,
    _Windows, _api, _verified,
)
from .identity import _canonical_drive_path

_NAME = 'local-busy-admission.jsonl'
_KEYS = frozenset({'status', 'reason', 'attempt_id'})
_ATTEMPT_ID = re.compile(r'[0-9a-f]{1,32}')
# Match the coordinator's output schema (plugin._validated_decision) without
# importing the plugin or its Hermes dependencies.
_REASONS = {
    'CLEAR': frozenset({'cold_start_no_models_reported', 'slot_available'}),
    'BUSY': frozenset({'all_slots_occupied'}),
    'UNKNOWN': _UNKNOWN_OBSERVATIONS | {
        'assessment_failed', 'assessment_in_progress', 'assessment_timeout', 'audit_failed',
        'binding_unavailable', 'identity_unavailable', 'invalid_identity',
        'invalid_observation', 'metadata_failed', 'untrusted_caller',
    },
}
_MAX_REASON = max(len(reason) for reasons in _REASONS.values() for reason in reasons)


def _encode(record):
    if type(record) is not dict or len(record) != len(_KEYS):
        raise _Unavailable
    record = record.copy()
    if not _has_shape(record, _KEYS):
        raise _Unavailable
    status, reason, attempt = record['status'], record['reason'], record['attempt_id']
    if (type(status) is not str or len(status) > 7
            or type(reason) is not str or len(reason) > _MAX_REASON
            or reason not in _REASONS.get(status, ())
            or type(attempt) is not str or not _ATTEMPT_ID.fullmatch(attempt)):
        raise _Unavailable
    record['timestamp'] = datetime.now(timezone.utc).isoformat(timespec='microseconds')[:-6] + 'Z'
    return (json.dumps(record, separators=(',', ':'), ensure_ascii=True) + '\n').encode('ascii')


class _AuditWindows(_Windows):
    def __init__(self):
        super().__init__()
        kernel = C.WinDLL('kernel32.dll', winmode=0x800)
        ntdll = C.WinDLL('ntdll.dll', winmode=0x800)
        self._create = _api(ntdll, 'NtCreateFile', W.LONG, C.POINTER(W.HANDLE), W.DWORD,
                            C.POINTER(_ObjectAttributes), C.POINTER(_IoStatus), C.c_void_p,
                            W.ULONG, W.ULONG, W.ULONG, W.ULONG, C.c_void_p, W.ULONG)
        self._seek = _api(kernel, 'SetFilePointerEx', W.BOOL, W.HANDLE, C.c_longlong,
                          C.POINTER(C.c_longlong), W.DWORD)
        self._write = _api(kernel, 'WriteFile', W.BOOL, W.HANDLE, C.c_void_p, W.DWORD,
                           C.POINTER(W.DWORD), C.c_void_p)
        self._flush = _api(kernel, 'FlushFileBuffers', W.BOOL, W.HANDLE)

    def _close_log(self, handle):
        if not self._close(handle):
            raise _Unavailable

    def open_log(self, parent, budget, lifetime):
        if not parent:
            raise _Unavailable
        length = len(_NAME) * 2  # fixed ASCII name, no separators or stream specifier
        text = _UnicodeString(length, length + 2, _NAME)
        # OBJ_DONT_REPARSE | OBJ_CASE_INSENSITIVE. Verify exact spelling after opening.
        attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(text),
                                  0x1000 | 0x40, None, None)
        handle, status = W.HANDLE(), _IoStatus()
        # SYNCHRONIZE | FILE_READ_ATTRIBUTES | FILE_APPEND_DATA | FILE_READ_DATA.
        # No FILE_WRITE_DATA or delete access. Deny sharing so another writer
        # cannot race the size check and append. FILE_OPEN_IF never overwrites.
        access = 0x100085
        # OPEN_REPARSE_POINT | OPEN_NO_RECALL | NON_DIRECTORY | SYNCHRONOUS_IO_NONALERT.
        options = 0x200000 | 0x400000 | 0x40 | 0x20
        budget.check()
        try:
            result = self._create(C.byref(handle), access, C.byref(attrs), C.byref(status),
                                  None, 0x80, 0, 3, options, None, 0)
        finally:
            if handle.value:
                lifetime.callback(self._close_log, handle)
            budget.check()
        if result != 0 or not handle.value or status.Information not in (1, 2):
            raise _Unavailable
        return handle

    def tail(self, handle, size, budget):
        # Check only the line boundary, not the contents of existing records.
        # Never extend a partial line from an earlier failed write.
        if not budget.call(self._seek, handle, size - 1, None, 0):  # FILE_BEGIN
            raise _Unavailable
        return self.read(handle, 1, budget)

    def append(self, handle, line, budget):
        count = W.DWORD()
        if not budget.call(self._write, handle, line, len(line), C.byref(count), None):
            raise _Unavailable
        return count.value

    def flush(self, handle, budget):
        return bool(budget.call(self._flush, handle))


def _append(root, line, budget):
    ops = budget.call(_AuditWindows)
    drive = root[:3]
    with ExitStack() as lifetime:
        handle = budget.call(ops.drive, drive, budget, lifetime)
        volume = _verified(ops, handle, drive, True, budget).identity[0]
        if not volume:
            raise _Unavailable
        expected = drive
        for component in ((root[3:].split('\\') if root != drive else []) + ['logs']):
            parent = handle
            handle = budget.call(ops.open, parent, component, True, budget, lifetime)
            if not handle:
                raise _Unavailable
            expected += ('' if expected == drive else '\\') + component
            if _verified(ops, handle, expected, True, budget).identity[0] != volume:
                raise _Unavailable

        handle = budget.call(ops.open_log, handle, budget, lifetime)
        stamp = _verified(ops, handle, expected + '\\' + _NAME, False, budget)
        if stamp.identity[0] != volume or stamp.size + len(line) > _MAX_FILE:
            raise _Unavailable
        if stamp.size and budget.call(ops.tail, handle, stamp.size, budget) != b'\n':
            raise _Unavailable
        if budget.call(ops.append, handle, line, budget) != len(line):
            raise _Unavailable
        if budget.call(ops.flush, handle, budget) is not True:
            raise _Unavailable
    budget.check()


def write_audit(record, *, root, deadline, cancelled):
    """Append one redacted line, acknowledging only a full, in-budget OS flush.

    ``deadline`` uses time.monotonic; ``cancelled`` is the coordinator's Event.
    Cancellation cannot interrupt a native call. False is not rollback: a file
    can have been created or a write can be partial, complete or still in flight.
    The coordinator must keep its daemon/guard until native work finishes and
    must not admit on late results. This sink never retries or repairs a log.
    """
    try:
        budget = _Budget(deadline, cancelled)
        budget.check()
        if sys.platform != 'win32' or not _canonical_drive_path(root):
            return False
        line = budget.call(_encode, record)
        _append(root, line, budget)
    except Exception:
        return False
    return True
