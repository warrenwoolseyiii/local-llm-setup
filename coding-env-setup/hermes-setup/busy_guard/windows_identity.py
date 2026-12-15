"""Bounded, best-effort Windows listener identity sampling.

IP Helper, Tool Help and process handles give separate, non-atomic views. A
change (including PID reuse) and revert can escape detection. A token is only
evidence for the current assessment, not executable authentication or a
reservation. The caller owns single-flight and any hard wall-clock timeout;
an individual synchronous native call cannot be preempted here.
"""

from __future__ import annotations

import ctypes as C
import math
import ntpath
import struct
import sys
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace

_DWORD = C.c_uint32
_LONG = C.c_int32
_BOOL = C.c_int32
_ULONG_PTR = C.c_size_t
_WCHAR = C.c_uint16  # The Windows API uses UTF-16 code units, not host wchar_t.
_HANDLE = C.c_void_p
_INVALID_HANDLE = _HANDLE(-1).value


class _FILETIME(C.Structure):
    _fields_ = [('dwLowDateTime', _DWORD), ('dwHighDateTime', _DWORD)]


class _PROCESSENTRY32W(C.Structure):
    _fields_ = [
        ('dwSize', _DWORD), ('cntUsage', _DWORD), ('th32ProcessID', _DWORD),
        ('th32DefaultHeapID', _ULONG_PTR), ('th32ModuleID', _DWORD), ('cntThreads', _DWORD),
        ('th32ParentProcessID', _DWORD), ('pcPriClassBase', _LONG), ('dwFlags', _DWORD),
        ('szExeFile', _WCHAR * 260),
    ]


_AF_INET, _AF_INET6 = 2, 23
_TCP_TABLE_OWNER_PID_LISTENER = 3
_MIB_TCP_STATE_LISTEN = 2
_ERROR_INSUFFICIENT_BUFFER, _ERROR_NO_MORE_FILES = 122, 18
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 0x102
_TH32CS_SNAPPROCESS = 0x00000002
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
_TCP_HEADER = struct.Struct('<I')
# MIB_TCP[6]ROW_OWNER_PID. All fields are DWORD-aligned; the first row starts
# at offset 4 in either table. Address/port bytes are in network order. The
# upper two bytes of each port DWORD are not part of the port.
_ROW4 = struct.Struct('<I4s2s10xI')
_ROW6 = struct.Struct('<16sI2s26xII')
_MAX_TABLE_BYTES = 1024 * 1024
_MAX_TCP_ROWS = 16_384
_MAX_TABLE_FILLS = 3
_MAX_PROCESSES = 8192
_IMAGE_CHARS = 32_768
_V4_ANY, _V4_LOOP = bytes(4), b'\x7f\0\0\x01'
_V6_ANY, _V6_LOOP = bytes(16), bytes(15) + b'\x01'
_V4_MAPPED = bytes(10) + b'\xff\xff'
_V4_BINDINGS = (_V4_ANY, _V4_LOOP)
_V6_BINDINGS = (_V6_ANY, _V6_LOOP)
_OWNER_EXE, _RUNNER_EXE = 'ollama.exe', 'llama-server.exe'


class _Unverified(Exception):
    pass


def _checked(check, call, *args, **kwargs):
    check()
    try:
        return call(*args, **kwargs)
    finally:
        check()


def _cleanup(check, call, *args):
    try:
        check()
    finally:
        # A failing clock must never skip release. Do not retry a close.
        try:
            result = call(*args)
        finally:
            check()
    return result


def _free_library(handle):
    # CPython's Windows wrapper around the documented FreeLibrary API.
    from _ctypes import FreeLibrary

    FreeLibrary(handle)


@contextmanager
def _system_dll(name, check):
    dll = None
    check()
    try:
        try:
            dll = C.WinDLL(name, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32, use_last_error=True)
        finally:
            check()
        yield dll
    finally:
        if dll is not None:
            _cleanup(check, _free_library, dll._handle)


@contextmanager
def _load_api(check):
    """Private test seam; load only system DLLs, only during an assessment."""
    if sys.platform != 'win32':
        raise _Unverified
    with _system_dll('iphlpapi.dll', check) as ip, _system_dll('kernel32.dll', check) as kernel:
        def bind(dll, name, result, *args):
            fn = _checked(check, getattr, dll, name)
            fn.argtypes = args
            fn.restype = result
            return fn

        dword_ptr = C.POINTER(_DWORD)
        filetime_ptr = C.POINTER(_FILETIME)
        entry_ptr = C.POINTER(_PROCESSENTRY32W)
        yield SimpleNamespace(
            GetExtendedTcpTable=bind(ip, 'GetExtendedTcpTable', _DWORD,
                                    C.c_void_p, dword_ptr, _BOOL, _DWORD, _LONG, _DWORD),
            OpenProcess=bind(kernel, 'OpenProcess', _HANDLE, _DWORD, _BOOL, _DWORD),
            QueryFullProcessImageNameW=bind(kernel, 'QueryFullProcessImageNameW', _BOOL,
                                            _HANDLE, _DWORD, C.POINTER(_WCHAR), dword_ptr),
            GetProcessTimes=bind(kernel, 'GetProcessTimes', _BOOL, _HANDLE, *([filetime_ptr] * 4)),
            WaitForSingleObject=bind(kernel, 'WaitForSingleObject', _DWORD, _HANDLE, _DWORD),
            CloseHandle=bind(kernel, 'CloseHandle', _BOOL, _HANDLE),
            CreateToolhelp32Snapshot=bind(kernel, 'CreateToolhelp32Snapshot', _HANDLE, _DWORD, _DWORD),
            Process32FirstW=bind(kernel, 'Process32FirstW', _BOOL, _HANDLE, entry_ptr),
            Process32NextW=bind(kernel, 'Process32NextW', _BOOL, _HANDLE, entry_ptr),
            last_error=C.get_last_error,
            set_last_error=C.set_last_error,
        )


@contextmanager
def _owned_handle(api, check, acquire, *args):
    handle = None
    check()
    try:
        try:
            handle = acquire(*args)
        finally:
            check()
        if not handle or handle == _INVALID_HANDLE:
            raise _Unverified
        yield handle
    finally:
        if handle and handle != _INVALID_HANDLE:
            if not _cleanup(check, api.CloseHandle, handle):
                raise _Unverified


def _table_bytes(api, family, check):
    size = _DWORD()
    read = api.GetExtendedTcpTable
    status = _checked(check, read, None, C.byref(size), 0, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
    if status != _ERROR_INSUFFICIENT_BUFFER:
        raise _Unverified
    for _ in range(_MAX_TABLE_FILLS):
        check()
        capacity = size.value
        if not _TCP_HEADER.size <= capacity <= _MAX_TABLE_BYTES:
            raise _Unverified
        word = C.sizeof(_DWORD)
        data = (_DWORD * ((capacity + word - 1) // word))()
        status = _checked(check, read, data, C.byref(size), 0, family, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if status == 0:
            if not _TCP_HEADER.size <= size.value <= capacity:
                raise _Unverified
            # DWORD array guarantees alignment. The reported span may still
            # be the input capacity; the row count defines the used prefix.
            return C.string_at(data, size.value)
        if status != _ERROR_INSUFFICIENT_BUFFER or size.value <= capacity:
            raise _Unverified
    raise _Unverified


def _listener_rows(api, family, only_port, check):
    data = _table_bytes(api, family, check)
    count, = _TCP_HEADER.unpack_from(data)
    row = _ROW4 if family == _AF_INET else _ROW6
    offset = _TCP_HEADER.size
    # Both layouts have no inter-row padding. Do not interpret trailing slack.
    if count > _MAX_TCP_ROWS or offset + count * row.size > len(data):
        raise _Unverified
    for _ in range(count):
        check()
        fields = row.unpack_from(data, offset)
        offset += row.size
        if family == _AF_INET:
            state, addr, raw_port, pid = fields
            scope = 0
        else:
            addr, scope, raw_port, state, pid = fields
        if state != _MIB_TCP_STATE_LISTEN:
            raise _Unverified
        port = int.from_bytes(raw_port, 'big')
        if port == 0:
            raise _Unverified
        if only_port is None or port == only_port:
            yield family, addr, scope, port, pid


def _read_tables(api, only_port, check):
    rows = list(_listener_rows(api, _AF_INET, only_port, check))
    rows.extend(_listener_rows(api, _AF_INET6, only_port, check))
    return rows


def _owner_binding(rows, host, port, check):
    candidate = None
    v4_present = False
    for row in rows:
        check()
        family, addr, scope, local_port, _ = row
        if local_port != port:
            continue
        if host == '127.0.0.1':
            if family == _AF_INET6:
                if addr == _V6_ANY or (addr.startswith(_V4_MAPPED) and addr[12:] in _V4_BINDINGS):
                    raise _Unverified
                continue
            is_candidate = addr in _V4_BINDINGS
        else:
            if family == _AF_INET:
                v4_present = True
                continue
            if addr.startswith(_V4_MAPPED):
                raise _Unverified
            is_candidate = addr in _V6_BINDINGS
        if is_candidate:
            if candidate is not None or scope != 0:
                raise _Unverified
            candidate = row
    if candidate is None or (v4_present and candidate[1] == _V6_ANY):
        raise _Unverified
    return candidate


def _exact_name(name, expected):
    return name.isascii() and name.lower() == expected


@contextmanager
def _process_identity(api, pid, expected_exe, check):
    if pid == 0:
        raise _Unverified
    access = _PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE
    with _owned_handle(api, check, api.OpenProcess, access, 0, pid) as handle:
        image = (_WCHAR * _IMAGE_CHARS)()
        length = _DWORD(len(image))
        if not _checked(check, api.QueryFullProcessImageNameW, handle, 0, image, C.byref(length)):
            raise _Unverified
        if not 0 < length.value < len(image) or image[length.value] != 0:
            raise _Unverified
        path = C.string_at(image, length.value * C.sizeof(_WCHAR)).decode('utf-16-le', 'surrogatepass')
        if '\0' in path or not _exact_name(ntpath.basename(path), expected_exe):
            raise _Unverified
        created, exited, kernel, user = (_FILETIME() for _ in range(4))
        times = (C.byref(created), C.byref(exited), C.byref(kernel), C.byref(user))
        if not _checked(check, api.GetProcessTimes, handle, *times):
            raise _Unverified
        filetime = (created.dwHighDateTime << 32) | created.dwLowDateTime
        if filetime == 0:
            raise _Unverified
        yield handle, filetime


def _require_live(api, handles, check):
    for handle in handles:
        if _checked(check, api.WaitForSingleObject, handle, 0) != _WAIT_TIMEOUT:
            raise _Unverified


def _runner_pid(api, owner_pid, check):
    found = None
    ambiguous = False
    owner_seen = False
    with _owned_handle(api, check, api.CreateToolhelp32Snapshot, _TH32CS_SNAPPROCESS, 0) as snapshot:
        entry = _PROCESSENTRY32W()
        visit = api.Process32FirstW

        def advance():
            # Capture ctypes' thread-local copy immediately, before the clock
            # can clobber it. Only ERROR_NO_MORE_FILES ends a complete walk.
            ptr = C.byref(entry)
            api.set_last_error(0)
            ok = visit(snapshot, ptr)
            if not ok and api.last_error() != _ERROR_NO_MORE_FILES:
                raise _Unverified
            return ok

        for index in range(_MAX_PROCESSES + 1):
            check()
            entry.dwSize = C.sizeof(entry)
            if not _checked(check, advance):
                break
            if index == _MAX_PROCESSES or entry.dwSize != C.sizeof(entry):
                raise _Unverified
            visit = api.Process32NextW
            is_owner = entry.th32ProcessID == owner_pid
            is_child = entry.th32ParentProcessID == owner_pid
            if is_owner or is_child:
                name = entry.szExeFile
                end = list(name).index(0)
                exe = bytes(name)[:end * C.sizeof(_WCHAR)].decode('utf-16-le', 'surrogatepass')
                if is_owner:
                    ambiguous |= owner_seen or not _exact_name(exe, _OWNER_EXE)
                    owner_seen = True
                if is_child and _exact_name(exe, _RUNNER_EXE):
                    ambiguous |= found is not None
                    found = entry.th32ProcessID
    if ambiguous or not owner_seen or not found or found == owner_pid:
        raise _Unverified
    return found


def _runner_port(rows, runner_pid, check):
    port = None
    for family, addr, _, local_port, pid in rows:
        check()
        if pid != runner_pid:
            continue
        if port is not None or family != _AF_INET or addr != _V4_LOOP:
            raise _Unverified
        port = local_port
    if port is None or _owner_binding(rows, '127.0.0.1', port, check)[4] != runner_pid:
        raise _Unverified
    return port


def _finite_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _valid_owner(owner):
    return (owner is None or (type(owner) is tuple and len(owner) == 2
            and type(owner[0]) is int and 0 < owner[0] < 2**32
            and type(owner[1]) is int and 0 < owner[1] < 2**64))


def read_identity(host, port, expected_owner, require_runner, deadline, clock):
    """Return ((pid, FILETIME), optional runner token), or None if unverified.

    ``clock`` is trusted and cancellation-aware: it can signal stop by raising
    (e.g. TimeoutError) or by returning a time at or beyond ``deadline``.
    """
    if (type(host) is not str or host not in ('127.0.0.1', '::1')
            or type(port) is not int or not 1 <= port <= 65535
            or not _valid_owner(expected_owner) or type(require_runner) is not bool
            or not _finite_number(deadline) or not callable(clock)):
        return None

    def check():
        now = clock()
        if not _finite_number(now) or now >= deadline:
            raise _Unverified

    try:
        check()
        with _load_api(check) as api, ExitStack() as processes:
            only_port = None if require_runner else port
            rows = _read_tables(api, only_port, check)
            binding = _owner_binding(rows, host, port, check)
            pid = binding[4]
            owner_handle, created = processes.enter_context(_process_identity(api, pid, _OWNER_EXE, check))
            owner = (pid, created)
            if expected_owner is not None and owner != expected_owner:
                raise _Unverified
            handles = [owner_handle]
            runner = None
            if require_runner:
                child = _runner_pid(api, pid, check)
                child_handle, started = processes.enter_context(_process_identity(api, child, _RUNNER_EXE, check))
                if started < owner[1]:
                    raise _Unverified
                handles.append(child_handle)
                runner = (_runner_port(rows, child, check), child, started)

            # Discovery is only a PID hint. Resample while the queried process
            # objects are held and confirmed live on both sides of the samples.
            _require_live(api, handles, check)
            current = _read_tables(api, only_port, check)
            if _owner_binding(current, host, port, check) != binding:
                raise _Unverified
            if runner is not None:
                runner_port, child, _ = runner
                if _runner_port(current, child, check) != runner_port or _runner_pid(api, pid, check) != child:
                    raise _Unverified
            _require_live(api, handles, check)
        check()
        return owner, runner
    except Exception:
        # No diagnostic from this boundary may contain process or table data.
        return None
