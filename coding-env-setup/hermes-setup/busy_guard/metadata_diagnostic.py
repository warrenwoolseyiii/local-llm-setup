"""Synthetic Windows metadata consistency diagnostic (not a guard provider).

No live provider is implemented. Under a trusted Windows OS and collector,
matching observations support only metadata consistency, not same-process
identity, liveness, socket authentication, or task admission. PID reuse or
replacement/change-revert between (or within) snapshots can go unseen.
CIM's six fractional digits are a representation, not a guarantee of source
clock precision or unique process birth. Equal birth instants are refused.
Metadata is local to one assessment worker in memory. It is not cached for
later assessments, compared across boots, logged, published, or written to
durable storage. A blocked worker can outlive its caller and keep earlier
snapshots in memory until it exits.
"""

import re
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread
from time import monotonic

from . import windows_identity as _binding

_FLAGS = ('ipv4_complete', 'ipv6_complete', 'processes_complete')
_KEYS = frozenset((*_FLAGS, 'listeners', 'processes'))
_DMTF = re.compile(r'[0-9]{14}\.[0-9]{6}[+-][0-9]{3}')
_ADDRESS_BYTES = {_binding._AF_INET: 4, _binding._AF_INET6: 16}
_DWORD_MAX = 2**32 - 1
_MAX_ROWS_PER_FAMILY = _binding._MAX_TCP_ROWS
_MAX_PROCESSES = _binding._MAX_PROCESSES
_MAX_NAME_CHARS = 260
_CANCEL_POLL_SECONDS = 0.01
_flight = Lock()
_worker: Thread | None = None


class _Stopped(Exception):
    pass


def _uint(value, minimum, maximum=_DWORD_MAX):
    return type(value) is int and minimum <= value <= maximum


def _utc(token):
    if type(token) is not str or len(token) != 25 or not _DMTF.fullmatch(token):
        raise ValueError
    offset = timezone(timedelta(minutes=int(token[21:])))
    return datetime(int(token[:4]), int(token[4:6]), int(token[6:8]),
                    int(token[8:10]), int(token[10:12]), int(token[12:14]),
                    int(token[15:21]), tzinfo=offset).astimezone(timezone.utc)


def _listener_rows(rows, check):
    if type(rows) is not tuple or len(rows) > 2 * _MAX_ROWS_PER_FAMILY:
        raise ValueError
    counts = dict.fromkeys(_ADDRESS_BYTES, 0)
    seen = set()
    for row in rows:
        check()
        if type(row) is not tuple or len(row) != 5:
            raise ValueError
        family, address, scope, port, pid = row
        if (type(family) is not int or family not in _ADDRESS_BYTES
                or type(address) is not bytes or len(address) != _ADDRESS_BYTES[family]
                or not _uint(scope, 0) or (family == _binding._AF_INET and scope != 0)
                or not _uint(port, 1, 65535) or not _uint(pid, 1) or row in seen):
            raise ValueError
        seen.add(row)
        counts[family] += 1
        if counts[family] > _MAX_ROWS_PER_FAMILY:
            raise ValueError
    return rows


def _process_rows(rows, check):
    if type(rows) is not tuple or len(rows) > _MAX_PROCESSES:
        raise ValueError
    processes = {}
    for row in rows:
        check()
        if type(row) is not tuple or len(row) != 4:
            raise ValueError
        pid, parent, name, created = row
        if (not _uint(pid, 1) or not _uint(parent, 0) or parent == pid or pid in processes
                or type(name) is not str or not 1 <= len(name) <= _MAX_NAME_CHARS
                or name in ('.', '..')
                or any(ord(char) < 32 or char in '\\/:*?"<>|' for char in name)):
            raise ValueError
        processes[pid] = (pid, parent, name, _utc(created))
    return processes


def _identity(sample, host, port, check):
    if (type(sample) is not dict or len(sample) != len(_KEYS)
            or any(type(key) is not str or len(key) > 18 or key not in _KEYS for key in sample)
            or any(sample[flag] is not True for flag in _FLAGS)):
        raise ValueError
    rows = _listener_rows(sample['listeners'], check)
    processes = _process_rows(sample['processes'], check)
    owner_row = _binding._owner_binding(rows, host, port, check)
    owner = processes.get(owner_row[4])
    if owner is None or not _binding._exact_name(owner[2], _binding._OWNER_EXE):
        raise ValueError
    runner = None
    for process in processes.values():
        check()
        if process[1] == owner[0] and _binding._exact_name(process[2], _binding._RUNNER_EXE):
            if runner is not None:
                raise ValueError
            runner = process
    if runner is None or runner[3] <= owner[3]:
        raise ValueError
    runner_port = _binding._runner_port(rows, runner[0], check)
    if runner_port == port:
        raise ValueError
    runner_row = next(row for row in rows if row[4] == runner[0])
    return owner_row, runner_row, owner, runner


def _sample(host, port, collector, check):
    first = None
    envelopes = []
    for _ in range(3):
        check()
        try:
            sample = collector()
        except BaseException:
            # Do not let collector exceptions (even SystemExit) reach a logger.
            return 'collector_failed'
        check()
        if any(sample is previous for previous in envelopes):
            return 'invalid_snapshot'
        # Retain envelopes locally to detect object reuse, not to prove freshness.
        envelopes.append(sample)
        try:
            identity = _identity(sample, host, port, check)
        except (ValueError, OverflowError, _binding._Unverified):
            return 'invalid_snapshot'
        if first is None:
            first = identity
        elif identity != first:
            return 'changed'
    return 'consistent'


def _result(reason):
    return {'status': 'metadata_consistent' if reason == 'consistent' else 'unverified',
            'reason': reason}


def assess_metadata(host, port, collector, *, deadline, cancel=None):
    """Assess a configured literal loopback endpoint using synthetic snapshots.

    ``collector`` is trusted internal code, never supplied by a task. Each
    no-argument call must independently recollect and transfer a fresh dict
    (no caching or subsequent mutation) with exactly these fields:

    * ``ipv4_complete`` and ``ipv6_complete``: literal True only if that whole
      TCP_LISTEN family was observed, even when it had no listeners.
    * ``processes_complete``: literal True only after a complete enumeration
      for the projection, including the owner, all direct runner candidates
      and any conflicting PID rows. Do not preselect or deduplicate candidates.
    * ``listeners``: tuple of (Windows family 2 or 23, packed address bytes,
      scope DWORD, port integer, PID DWORD). IPv4 scope must be zero.
    * ``processes``: tuple of (PID DWORD, parent PID DWORD, executable basename,
      full raw absolute CIM DMTF CreationDate string). No rounded/truncated
      adapters, raw paths, command lines or other fields. Parent PID may be 0.

    Caps apply per family, to the process count, and to individual fields.
    The existing owner collision rules allow an unambiguous owner wildcard;
    the runner must have exactly one 127.0.0.1 listener on a distinct port.

    ``deadline`` is absolute in ``time.monotonic()`` seconds. ``cancel`` is an
    optional threading.Event; once set, do not clear it during the assessment.
    Thread.start() runs synchronously and cannot be preempted by either the
    deadline or cancellation. Once it returns, the caller abandons the result
    of a blocked collector at the deadline or on cancellation, subject to
    Python/OS scheduling and cancellation polling. This is not a hard
    real-time guarantee, and abandoning the result does not stop the thread.

    The worker retains earlier snapshot envelopes to detect object reuse. If
    the second or third collection stalls, those envelopes (process basenames,
    PIDs, and creation timestamps, plus listener bindings and completeness
    flags; no prompt content) can remain in worker memory after the caller
    returns. Nothing is logged or written to durable storage. The worker
    holds the single flight until it exits; there is no queue.
    """
    global _worker

    if (type(host) is not str or host not in ('127.0.0.1', '::1')
            or not _uint(port, 1, 65535) or not callable(collector)
            or not _binding._finite_number(deadline) or (cancel is not None and type(cancel) is not Event)):
        return _result('invalid_arguments')

    def stop_reason(now):
        if cancel is not None and cancel.is_set():
            return 'canceled'
        if now >= deadline:
            return 'deadline'
        return None

    if (reason := stop_reason(monotonic())) is not None:
        return _result(reason)

    abandoned = Event()
    outcome = 'worker_failed'  # This invocation's private slot holds only a fixed token.

    def check():
        if abandoned.is_set() or stop_reason(monotonic()) is not None:
            raise _Stopped

    def run():
        nonlocal outcome
        try:
            reason = _sample(host, port, collector, check)
            check()
        except _Stopped:
            return
        except BaseException:
            # Never forward a worker traceback or exception to threading.excepthook.
            return
        outcome = reason

    if not _flight.acquire(blocking=False):
        return _result('in_progress')
    try:
        if _worker is not None and _worker.is_alive():
            return _result('in_progress')
        if (reason := stop_reason(monotonic())) is not None:
            return _result(reason)
        worker = Thread(target=run, daemon=True)
        try:
            _worker = worker
            worker.start()
        except Exception:
            abandoned.set()
            return _result('worker_failed')
    finally:
        _flight.release()

    try:
        while worker.is_alive():
            now = monotonic()
            if (reason := stop_reason(now)) is not None:
                return _result(reason)
            worker.join(min(deadline, now + _CANCEL_POLL_SECONDS) - now)
        # Completion is not permission to publish if time/cancel already won.
        return _result(stop_reason(monotonic()) or outcome)
    finally:
        abandoned.set()
        # Never join in cleanup. If still running, the next caller reaps the
        # thread reference only after it exits. No metadata is in that slot.
        if _flight.acquire(blocking=False):
            try:
                if _worker is worker and not worker.is_alive():
                    _worker = None
            finally:
                _flight.release()
