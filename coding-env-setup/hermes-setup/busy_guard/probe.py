"""Best-effort Windows-only local Ollama admission telemetry; not a reservation.

Only trusted configuration may supply the exact model and bare native HTTP
origin. The native observer only samples Ollama residency and installation.
It cannot establish capacity for a resident target without a verified
counts-only interface: runner slot state may contain other users' prompts.
The legacy runner and slot classifier path is for synthetic tests only.
This is not cryptographic executable authentication: local impersonation is
outside the trusted-local-host threat model. Identity and HTTP samples do not
rule out a change-and-revert. This adapter does not lock the host or reserve
capacity.
"""
from __future__ import annotations

import io
import json
import math
import re
import socket
import sys
import threading
import time

from .decision import classify
from .windows_identity import read_identity as _read_identity

MAX_JSON_BYTES = 1024 * 1024
_MAX_HEADER_BYTES = 32 * 1024
_MAX_WIRE_BYTES = MAX_JSON_BYTES + _MAX_HEADER_BYTES
_BUDGET = 3.0
_CANCEL_POLL = 0.02
_MAX_AGE = 1.0
_ORIGIN = re.compile(r'http://(localhost|127\.0\.0\.1|\[::1\])(?::([1-9][0-9]{0,4}))?', re.ASCII)
_PATHS = ('/api/ps', '/api/tags')
_STATUS = re.compile(rb'HTTP/1\.[01] 200 [\t\x20-\x7e\x80-\xff]*\r\n')
_HEADER = re.compile(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):([\t\x20-\x7e\x80-\xff]*)\r\n")
_IN_FLIGHT = threading.Lock()
_WORKER = None  # Protected by _IN_FLIGHT; also covers Thread teardown.
_UNKNOWN_REASONS = frozenset({
    'invalid_target', 'invalid_residency_response', 'remote_model_reported_resident',
    'target_not_resident_other_model_reported', 'other_model_also_resident',
    'installation_status_unknown', 'target_not_installed', 'resident_digest_unverified',
    'empty_slots', 'invalid_slots',
})


def _unknown(reason):
    return {'decision': 'UNKNOWN', 'reason': reason, 'active': None, 'total': None}


def _remaining(deadline, clock):
    remaining = deadline - clock()
    if not remaining > 0:
        raise TimeoutError
    return remaining


def _endpoint(origin):
    match = _ORIGIN.fullmatch(origin) if type(origin) is str else None
    if match is None:
        return None
    host, port = match.groups()
    port = int(port) if port else 80
    if port > 65535:
        return None
    # No DNS, hosts-file lookup, IPv6 scope IDs or address fallback.
    return ('::1' if host == '[::1]' else '127.0.0.1'), port


def _chunked(fp, deadline, clock):
    body = bytearray()
    while True:
        _remaining(deadline, clock)
        line = fp.readline(10)
        if not re.fullmatch(rb'[0-9A-Fa-f]{1,6}\r\n', line):
            raise ValueError
        size = int(line[:-2], 16)
        if size == 0:
            if fp.read(3) != b'\r\n':  # no trailers or trailing bytes
                raise ValueError
            return bytes(body)
        if size > MAX_JSON_BYTES - len(body):
            raise ValueError
        chunk = fp.read(size)
        if len(chunk) != size or fp.read(2) != b'\r\n':
            raise ValueError
        body.extend(chunk)


def _http_body(wire, deadline, clock):
    # One final response, CRLF framing, no folded headers or close-delimited body.
    status = wire.readline(_MAX_HEADER_BYTES)
    if not _STATUS.fullmatch(status):
        raise ValueError
    framing = {}
    while True:
        _remaining(deadline, clock)
        line = wire.readline(_MAX_HEADER_BYTES - wire.tell())
        if line == b'\r\n':
            break
        field = _HEADER.fullmatch(line)
        if field is None:
            raise ValueError
        key, value = field.groups()
        key = key.lower()
        if key == b'content-encoding' or key in framing:
            raise ValueError
        if key in (b'content-length', b'transfer-encoding'):
            framing[key] = value.strip(b' \t')
    if framing.keys() == {b'transfer-encoding'}:
        if status.startswith(b'HTTP/1.1 ') and framing[b'transfer-encoding'].lower() == b'chunked':
            return _chunked(wire, deadline, clock)
        raise ValueError
    if framing.keys() != {b'content-length'} or not re.fullmatch(rb'[0-9]{1,7}', framing[b'content-length']):
        raise ValueError
    size = int(framing[b'content-length'])
    if size > MAX_JSON_BYTES:
        raise ValueError
    body = wire.read(size + 1)
    if len(body) != size:
        raise ValueError
    return body


def _fetch(host, port, path, deadline, clock):
    # Direct numeric sockets cannot consult ambient proxies, follow a redirect,
    # or accept a caller/server-supplied path. Request and response stay local.
    if (host not in ('127.0.0.1', '::1') or type(path) is not str or path not in _PATHS
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError
    authority = '[::1]' if host == '::1' else host
    request = (f'GET {path} HTTP/1.1\r\nHost: {authority}:{port}\r\n'
               'Accept: application/json\r\nConnection: close\r\n\r\n').encode('ascii')
    _remaining(deadline, clock)
    with io.BytesIO() as wire, socket.socket(
            socket.AF_INET6 if host == '::1' else socket.AF_INET, socket.SOCK_STREAM) as conn:
        conn.settimeout(_remaining(deadline, clock))
        _remaining(deadline, clock)
        conn.connect((host, port))
        conn.settimeout(_remaining(deadline, clock))
        _remaining(deadline, clock)
        conn.sendall(request)
        while True:
            conn.settimeout(_remaining(deadline, clock))
            _remaining(deadline, clock)
            part = conn.recv(min(65536, _MAX_WIRE_BYTES - wire.tell() + 1))
            if not part:
                break
            if wire.tell() + len(part) > _MAX_WIRE_BYTES:
                raise ValueError
            wire.write(part)
        _remaining(deadline, clock)
        wire.seek(0)
        return _http_body(wire, deadline, clock)


def _positive_int_tuple(token, size):
    return (type(token) is tuple and len(token) == size
            and all(type(value) is int and value > 0 for value in token))


def _valid_runner(token, host, port, parent_started):
    return (_positive_int_tuple(token, 3) and token[0] <= 65535
            and (host != '127.0.0.1' or token[0] != port)
            and token[2] >= parent_started)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError


def _sample(fetch, host, port, path, deadline, clock):
    started = clock()
    if not started < deadline:
        raise TimeoutError
    raw = fetch(host, port, path, deadline, clock)
    _remaining(deadline, clock)
    if type(raw) is not bytes or len(raw) > MAX_JSON_BYTES:
        raise ValueError
    return json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_object,
                      parse_constant=_invalid_constant), started


def _checked(result):
    if type(result) is dict and result.keys() == {'decision', 'reason', 'active', 'total'}:
        decision, reason, active, total = (result[k] for k in ('decision', 'reason', 'active', 'total'))
        if active is None and total is None:
            if ((decision == 'UNKNOWN' and reason in _UNKNOWN_REASONS)
                    or (decision == 'CLEAR' and reason == 'cold_start_no_models_reported')):
                return result
        elif type(active) is int and type(total) is int and 0 <= active <= total and total > 0:
            if ((active == total and (decision, reason) == ('BUSY', 'all_slots_occupied'))
                    or (active < total and (decision, reason) == ('CLEAR', 'slot_available'))):
                return result
    return _unknown('invalid_classification')


def _identity(callback, deadline, clock, *args):
    _remaining(deadline, clock)
    token = callback(*args, deadline, clock)
    _remaining(deadline, clock)
    return token


def _native_owner(token):
    return _positive_int_tuple(token, 2) and token[0] < 2**32 and token[1] < 2**64


def _native_identity(host, port, expected_owner, require_runner, deadline, clock):
    if (require_runner or expected_owner is not None) and not _native_owner(expected_owner):
        return None
    pair = _identity(_read_identity, deadline, clock, host, port, expected_owner, require_runner)
    if type(pair) is not tuple or len(pair) != 2:
        return None
    owner, runner = pair
    if not _native_owner(owner) or (expected_owner is not None and owner != expected_owner):
        return None
    if require_runner:
        if (not _valid_runner(runner, host, port, owner[1]) or runner[1] == owner[0]
                or runner[1] >= 2**32 or runner[2] >= 2**64):
            return None
    elif runner is not None:
        return None
    return pair


def _listener(verify_listener, deadline, clock, host, port, expected_owner=None):
    if verify_listener is None:
        pair = _native_identity(host, port, expected_owner, False, deadline, clock)
        return pair[0] if pair is not None else None
    current = _identity(verify_listener, deadline, clock, host, port)
    if _positive_int_tuple(current, 2) and (expected_owner is None or current == expected_owner):
        return current
    return None


def _runner(resolve, deadline, clock, host, port, owner):
    if resolve is None:
        pair = _native_identity(host, port, owner, True, deadline, clock)
        return pair[1] if pair is not None else None
    current = _identity(resolve, deadline, clock, host, port, owner)
    return current if _valid_runner(current, host, port, owner[1]) else None


def _measure(target, host, port, fetch, verify_listener, resolve, deadline, clock):
    native_transport = fetch is None or fetch is _fetch
    if native_transport:
        fetch = _fetch
    owner = _listener(verify_listener, deadline, clock, host, port)
    if owner is None:
        return _unknown('listener_unverified'), ()
    ps, ps_start = _sample(fetch, host, port, '/api/ps', deadline, clock)
    tags, tags_start = _sample(fetch, host, port, '/api/tags', deadline, clock)
    starts = (ps_start, tags_start)
    # With no slots supplied, invalid_slots is the classifier's signal that
    # both upstream samples are valid and exactly the target is resident.
    result = _checked(classify(target, ps, tags))
    cold = result['reason'] == 'cold_start_no_models_reported'
    if not cold and result['reason'] != 'invalid_slots':
        return (result if result['decision'] == 'UNKNOWN' else _unknown('invalid_classification')), ()
    _remaining(deadline, clock)
    if not _fresh(starts, clock()):
        return _unknown('stale_sample'), ()
    if cold:
        if _listener(verify_listener, deadline, clock, host, port, owner) is None:
            return _unknown('listener_unverified'), ()
        return result, starts
    if native_transport:
        # Do not discover or query the runner: /slots can carry user prompts,
        # and no counts-only interface has been verified.
        return _unknown('slot_privacy_unverified'), ()

    # Only the trusted in-memory test callback can exercise the legacy path.
    # Keep only the validated digest to veto a model change across discovery.
    # Neither initial payload is evidence for a resident slot decision.
    discovery_digest = ps['models'][0]['digest']
    del ps, tags
    runner = _runner(resolve, deadline, clock, host, port, owner)
    if runner is None:
        return _unknown('runner_unverified'), ()
    runner_port = runner[0]
    ps, ps_start = _sample(fetch, host, port, '/api/ps', deadline, clock)
    tags, tags_start = _sample(fetch, host, port, '/api/tags', deadline, clock)
    if (_checked(classify(target, ps, tags))['reason'] != 'invalid_slots'
            or ps['models'][0]['digest'] != discovery_digest):
        return _unknown('residency_changed'), ()
    starts = (ps_start, tags_start)
    if not _fresh(starts, clock()):
        return _unknown('stale_sample'), ()
    props, props_start = _sample(fetch, '127.0.0.1', runner_port, '/props', deadline, clock)
    capacity = props.get('total_slots') if type(props) is dict else None
    if type(capacity) is not int or capacity <= 0:
        return _unknown('slot_capacity_unverified'), ()
    slots, slots_start = _sample(fetch, '127.0.0.1', runner_port, '/slots', deadline, clock)
    result = _checked(classify(target, ps, tags, slots))
    if result['decision'] == 'UNKNOWN':
        return result, ()
    if result['total'] != capacity:
        return _unknown('slot_capacity_unverified'), ()
    final_ps, final_ps_start = _sample(fetch, host, port, '/api/ps', deadline, clock)
    # Both samples must independently confirm the same singleton (target,
    # catalog digest). Ignore unrelated time-varying fields such as expires_at.
    if _checked(classify(target, final_ps, tags))['reason'] != 'invalid_slots':
        return _unknown('residency_changed'), ()
    starts = (*starts, props_start, slots_start, final_ps_start)
    if not _fresh(starts, clock()):
        return _unknown('stale_sample'), ()
    # A stable digest alone cannot identify the processes that served the HTTP
    # samples. The native runner check also rechecks the owner in one read.
    # Only the paired test callbacks need a separate final listener check.
    # Observe checks freshness again using the original HTTP start times.
    if verify_listener is not None:
        if _listener(verify_listener, deadline, clock, host, port, owner) is None:
            return _unknown('listener_unverified'), ()
        if not _fresh(starts, clock()):
            return _unknown('stale_sample'), ()
    current = _runner(resolve, deadline, clock, host, port, owner)
    if current != runner:
        return _unknown('runner_unverified'), ()
    return result, starts


def _fresh(starts, now):
    return all(0 <= now - started <= _MAX_AGE for started in starts)


def observe(target, origin, deadline=None, cancelled=None, *, fetch=None, verify_listener=None, resolve=None,
            clock=time.monotonic, platform=sys.platform):
    """Return the admission classifier schema from one deadline-bound snapshot.

    See observe_with_freshness for the shared deadline and adapter contract.
    """
    result, _ = observe_with_freshness(target, origin, deadline, cancelled, fetch=fetch,
                                       verify_listener=verify_listener, resolve=resolve,
                                       clock=clock, platform=platform)
    return result


def observe_with_freshness(target, origin, deadline=None, cancelled=None, *,
                           fetch=None, verify_listener=None, resolve=None,
                           clock=time.monotonic, platform=sys.platform):
    """Return (classifier dict, absolute fresh-until time or None for UNKNOWN).

    ``origin`` and ``target`` must originate in trusted configuration, not task
    text. An optional absolute ``deadline`` uses the supplied clock's monotonic
    time base and can only shorten the standalone budget. ``cancelled`` is an
    optional threading.Event owned by the caller; this observer never sets it.
    Production callers leave ``fetch`` unset. This keyword is a trusted unit-test
    seam only: a custom callback takes host, port and path and must serve synthetic
    in-memory fixtures, never use real sockets or read actual runner data. Only
    that seam exercises the legacy resident slot classifier. Explicitly passing
    ``_fetch`` still uses the native, cold-only transport policy.
    Trusted test adapters share the deadline and cancellation-aware clock.
    ``verify_listener`` takes host and port and returns a
    (PID, creation token) tuple or None; ``resolve`` takes host, port and that
    owner tuple and returns (runner port, PID, creation token) or None. Supply
    both identity callbacks or neither: production uses raw FILETIME for both.
    Freshness lasts through the oldest decisive HTTP request start plus _MAX_AGE,
    capped by the effective deadline (which itself is exclusive).
    """
    global _WORKER
    try:
        started = clock()
        budget_deadline = started + _BUDGET
        if deadline is None:
            deadline = budget_deadline
        else:
            if not (type(deadline) is int or (type(deadline) is float and math.isfinite(deadline))):
                raise TimeoutError
            if not deadline > started:
                raise TimeoutError
            deadline = min(deadline, budget_deadline)
        if cancelled is not None and type(cancelled) is not threading.Event:
            raise TimeoutError
        stopped = threading.Event()

        def active_clock():
            now = clock()
            # Use the standard implementation, not an instance-supplied method.
            if stopped.is_set() or (cancelled is not None and threading.Event.is_set(cancelled) is not False):
                raise TimeoutError
            return now

        _remaining(deadline, active_clock)
        if platform != 'win32':
            return _unknown('unsupported_platform'), None
        endpoint = _endpoint(origin)
        if endpoint is None:
            return _unknown('invalid_origin'), None
        preflight = _checked(classify(target, None))
        if preflight['reason'] != 'invalid_residency_response':
            reason = 'invalid_target' if preflight['reason'] == 'invalid_target' else 'invalid_classification'
            return _unknown(reason), None
        if (verify_listener is None) != (resolve is None):
            return _unknown('invalid_identity_adapters'), None
        observation = []

        def run():
            try:
                result = _measure(target, *endpoint, fetch, verify_listener, resolve, deadline, active_clock)
                _remaining(deadline, active_clock)
                observation.append(result)
            except TimeoutError:
                observation.append((_unknown('observation_timeout'), ()))
            except Exception:
                observation.append((_unknown('observation_failed'), ()))
            finally:
                _IN_FLIGHT.release()

        # A synchronous Windows API call or handle cleanup cannot be interrupted.
        # Don't wait beyond the observation deadline; late work cannot start the
        # next probe or publish a usable classification to the caller.
        _remaining(deadline, active_clock)
        if not _IN_FLIGHT.acquire(blocking=False):
            return _unknown('observation_in_progress'), None
        try:
            if _WORKER is not None and _WORKER.is_alive():
                _IN_FLIGHT.release()
                return _unknown('observation_in_progress'), None
            _remaining(deadline, active_clock)
            worker = threading.Thread(target=run, daemon=True)
            _WORKER = worker
            worker.start()
        except Exception:
            _IN_FLIGHT.release()
            raise
        try:
            if cancelled is None:
                worker.join(_remaining(deadline, active_clock))
                if worker.is_alive():
                    raise TimeoutError
            else:
                # Poll only for external cancellation. Cap real waiting even if
                # an injected clock stands still during a blocked adapter.
                wait_until = time.monotonic() + _remaining(deadline, active_clock)
                while worker.is_alive():
                    worker.join(min(_CANCEL_POLL, _remaining(deadline, active_clock),
                                    _remaining(wait_until, time.monotonic)))
            now = active_clock()
            if not now < deadline:
                raise TimeoutError
            result, starts = observation[0]
            fresh_until = None
            if result['decision'] != 'UNKNOWN':
                if not starts or not _fresh(starts, now):
                    result = _unknown('stale_sample')
                else:
                    fresh_until = min(min(starts) + _MAX_AGE, deadline)
            now = active_clock()
            if not now < deadline:
                raise TimeoutError
            if fresh_until is not None and now > fresh_until:
                return _unknown('stale_sample'), None
            return result, fresh_until
        finally:
            stopped.set()
    except TimeoutError:
        return _unknown('observation_timeout'), None
    except Exception:
        return _unknown('observation_failed'), None
