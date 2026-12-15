"""Repo-only admission prototype for an already selected local-worker edge.

No production adapters are wired here. The observer contract is implemented
by probe.observe_with_freshness, not the public dict-only probe.observe.
A CLEAR is a budgeted snapshot, not a reservation or permission to launch.
"""

import math
import re
import secrets
import threading
import time

from .binding import _TAG, _cloud_suffixed, _endpoint
from .probe import _BUDGET, _MAX_AGE

_IN_FLIGHT = threading.Lock()
_WORKER = None  # Protected by _IN_FLIGHT; also covers Thread teardown.
_ATTEMPT_ID = re.compile(r'[0-9a-f]{32}')
_NO_ATTEMPT_ID = '0'  # Uncorrelated; never written to the audit sink.
_BINDING_KEYS = frozenset({'status', 'model', 'origin', 'reason'})
_OBSERVATION_KEYS = frozenset({'decision', 'reason', 'active', 'total'})
_UNKNOWN_OBSERVATIONS = frozenset({
    'admission_unavailable', 'invalid_target', 'invalid_residency_response',
    'remote_model_reported_resident', 'target_not_resident_other_model_reported',
    'other_model_also_resident', 'installation_status_unknown', 'target_not_installed',
    'resident_digest_unverified', 'empty_slots', 'invalid_slots', 'invalid_classification',
    'listener_unverified', 'runner_unverified', 'stale_sample', 'residency_changed',
    'slot_capacity_unverified', 'slot_privacy_unverified', 'unsupported_platform', 'invalid_origin',
    'observation_in_progress', 'observation_timeout', 'observation_failed',
})


class _Expired(Exception):
    pass


def _unknown(reason):
    return dict(decision='UNKNOWN', reason=reason, active=None, total=None)


def _valid_attempt_id(value):
    return type(value) is str and _ATTEMPT_ID.fullmatch(value) is not None


def _new_attempt_id():
    # Use OS entropy independently in each process; collisions are possible.
    try:
        value = secrets.token_hex(16)
    except Exception:
        return None
    return value if _valid_attempt_id(value) else None


def _has_shape(value, keys):
    return (type(value) is dict and len(value) == len(keys)
            and all(type(key) is str and key in keys for key in value))


def _candidate(value):
    if _has_shape(value, _BINDING_KEYS):
        status, model, origin, reason = (value[k] for k in ('status', 'model', 'origin', 'reason'))
        if (type(status) is str and status == 'candidate'
                and type(reason) is str and reason == 'local_snapshot'
                and type(model) is str and _TAG.fullmatch(model) is not None
                and not _cloud_suffixed(model) and _endpoint(origin) is not None):
            return model, origin
    return None


def _observation(value):
    if _has_shape(value, _OBSERVATION_KEYS):
        status, reason, active, total = (value[k] for k in ('decision', 'reason', 'active', 'total'))
        if type(status) is str and type(reason) is str:
            if active is None and total is None:
                if status == 'UNKNOWN' and reason in _UNKNOWN_OBSERVATIONS:
                    return _unknown(reason)
                if status == 'CLEAR' and reason == 'cold_start_no_models_reported':
                    return dict(decision=status, reason=reason, active=None, total=None)
            elif type(active) is int and type(total) is int and 0 <= active <= total and total > 0:
                if ((active < total and (status, reason) == ('CLEAR', 'slot_available'))
                        or (active == total and (status, reason) == ('BUSY', 'all_slots_occupied'))):
                    return dict(decision=status, reason=reason, active=active, total=total)
    return _unknown('invalid_observation')


def _evidence(value, now, deadline):
    invalid = _unknown('invalid_observation'), None
    if type(value) is not tuple or len(value) != 2:
        return invalid
    observed, fresh_until = value
    decision = _observation(observed)
    if decision['decision'] == 'UNKNOWN':
        return (decision, None) if fresh_until is None else invalid
    # Reject implausibly future timestamps as well as an expiry past the
    # assessment deadline. Range comparison also rejects NaN and infinities.
    if type(fresh_until) not in (int, float) or not -math.inf < fresh_until <= min(deadline, now + _MAX_AGE):
        return invalid
    if now > fresh_until:
        return _unknown('stale_sample'), None
    return decision, fresh_until


class AdmissionCoordinator:
    """Assess a local-worker edge through trusted constructor-injected adapters.

    ``capture_identity()`` runs synchronously in the calling thread, where it
    can read live ContextVars. It MUST be fast, nonblocking and in-memory and
    must return a literal bool (None means unavailable). Python cannot forcibly
    interrupt a blocking capture. Future identity wiring must preserve this
    contract: an expired capture does not authorize any further work.

    ``metadata(deadline, cancelled)`` returns a materialized, stable
    binding.evaluate_binding result, not raw config.
    ``observe(target, origin, deadline, cancelled)``
    returns an exact (probe dict, fresh_until) tuple. The inclusive expiry is
    derived from the oldest decisive sample on the shared monotonic clock,
    capped at the exclusive deadline; UNKNOWN must carry None. Range checks
    cannot authenticate a plausible timestamp from another clock.
    ``audit(record, deadline, cancelled)`` returns literal True only if it can
    confirm the write; logging is not a receipt.
    All three callbacks receive the original absolute deadline and the same
    threading.Event. They must check both cooperatively at entry and before
    and after each operation. The coordinator also checks at callback boundaries.
    These callbacks share a daemon and the process-wide guard. If staleness
    is first detected after daemon teardown, a correction can use a new daemon
    only if it can acquire the same guard, with the same deadline and Event.
    They must not derive evidence from task input or rediscover caller context
    inside the daemon. The clock must be safe to call from both threads, finite,
    nonblocking and monotonic; the deadline is in its units (seconds).

    The returned decision includes an opaque random attempt identifier (or
    '0' if unavailable) and whether a matching status/reason record was
    acknowledged in budget. A timed-out write might still complete, but is
    unconfirmed and cannot admit. Timing is best effort (e.g. Python scheduling
    and thread startup are not real-time).
    """

    def __init__(self, *, capture_identity=None, metadata=None, observe=None, audit=None,
                 clock=time.monotonic, budget=_BUDGET):
        if type(budget) not in (int, float) or not 0 < budget <= threading.TIMEOUT_MAX:
            raise ValueError('invalid assessment budget')
        self._capture = capture_identity
        self._metadata = metadata
        self._observe = observe
        self._audit = audit
        self._clock = clock
        self._budget = min(budget, _BUDGET)

    def assess(self):
        """Return a redacted decision; no task text, model or origin is accepted."""
        try:
            deadline = self._clock() + self._budget
        except Exception:
            deadline = None
        attempt_id = _new_attempt_id()

        def finish(decision, acknowledged=False):
            return dict(decision, attempt_id=attempt_id or _NO_ATTEMPT_ID,
                        audit_acknowledged=acknowledged)

        if deadline is None or attempt_id is None:
            return finish(_unknown('assessment_failed'))
        cancelled = threading.Event()
        outcome = None
        correcting = False

        def checked_now():
            now = self._clock()
            left = deadline - now
            if cancelled.is_set() or not (math.isfinite(left) and left > 0):
                raise _Expired
            return now

        def remaining():
            return deadline - checked_now()

        def invoke(callback, args, failure):
            remaining()
            try:
                value = callback(*args) if callback is not None else None
            except BaseException:
                # Callback exceptions (including thread exit) are redacted.
                value, error = None, failure
            else:
                error = None
            remaining()
            return value, error

        def measure():
            if identity_reason is not None:
                return _unknown(identity_reason), None
            snapshot, error = invoke(self._metadata, (deadline, cancelled), 'metadata_failed')
            if error is not None:
                return _unknown(error), None
            binding = _candidate(snapshot)
            if binding is None:
                return _unknown('binding_unavailable'), None
            if self._observe is None:
                return _unknown('admission_unavailable'), None
            observed, error = invoke(self._observe, (*binding, deadline, cancelled), 'observation_failed')
            return (_unknown(error), None) if error is not None else _evidence(observed, checked_now(), deadline)

        def write_audit(decision):
            record = dict(status=decision['decision'], reason=decision['reason'], attempt_id=attempt_id)
            ack, _ = invoke(self._audit, (record, deadline, cancelled), 'audit_failed')
            return ack is True

        def correct():
            nonlocal correcting, outcome
            correcting = True
            decision = _unknown('stale_sample')
            outcome = finish(decision, write_audit(decision)), None

        def run():
            nonlocal outcome
            decision, fresh_until = measure()
            if fresh_until is not None and checked_now() > fresh_until:
                decision, fresh_until = _unknown('stale_sample'), None
            acknowledged = write_audit(decision)
            now = checked_now()
            if not acknowledged:
                outcome = finish(_unknown('audit_failed')), None
            elif fresh_until is not None and now > fresh_until:
                correct()
            else:
                outcome = finish(decision, True), fresh_until

        def guarded(action):
            nonlocal outcome
            try:
                action()
            except _Expired:
                cancelled.set()
            except Exception:
                reason = 'stale_sample' if correcting else 'assessment_failed'
                outcome = finish(_unknown(reason)), None
            finally:
                # Last worker operation, never released by the caller on timeout.
                _IN_FLIGHT.release()

        def start_and_wait(action):
            global _WORKER
            remaining()
            if not _IN_FLIGHT.acquire(blocking=False):
                return False
            try:
                # The worker releases the mutex as its final action. Until its
                # Thread has terminated, even that release cannot allow overlap.
                if _WORKER is not None and _WORKER.is_alive():
                    _IN_FLIGHT.release()
                    return False
                remaining()
                thread = threading.Thread(target=lambda: guarded(action), daemon=True)
                _WORKER = thread
                thread.start()
            except Exception:
                _IN_FLIGHT.release()
                raise
            thread.join(remaining())
            if thread.is_alive():
                raise _Expired
            return True

        try:
            identity, identity_reason = invoke(self._capture, (), 'identity_unavailable')
            if identity_reason is None and identity is not True:
                identity_reason = ('identity_unavailable' if identity is None else
                                   'untrusted_caller' if identity is False else 'invalid_identity')
            if not start_and_wait(run):
                return finish(_unknown('assessment_in_progress'))
            now = checked_now()
            if outcome is None:
                return finish(_unknown('assessment_failed'))
            final, fresh_until = outcome
            if fresh_until is not None and now > fresh_until:
                correcting = True
                outcome = None  # The earlier acknowledgement is no longer publishable.
                if not start_and_wait(correct):
                    return finish(_unknown('stale_sample'))
                remaining()
                return outcome[0] if outcome is not None else finish(_unknown('stale_sample'))
            return final
        except _Expired:
            cancelled.set()
            return finish(_unknown('stale_sample' if correcting else 'assessment_timeout'))
        except Exception:
            cancelled.set()
            return finish(_unknown('stale_sample' if correcting else 'assessment_failed'))
