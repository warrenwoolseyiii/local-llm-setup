"""Pure, deterministic admission decision for busy-aware local-worker routing.

No network, I/O, inference, model loading, shell calls or global settings are
touched here: the caller samples Ollama `/api/ps`, `/api/tags` and llama-server
`/slots` and hands the raw payloads in. Display-oriented parsers are not reused
because they silently discard invalid entries, which is not safe for admission.
"""
from __future__ import annotations

import re

_DIGEST = re.compile(r'[0-9a-f]{64}', re.ASCII)


def _unknown(reason):
    return {'decision': 'UNKNOWN', 'reason': reason, 'active': None, 'total': None}


def _decide(decision, reason):
    return {'decision': decision, 'reason': reason, 'active': None, 'total': None}


def _model_id_ok(value):
    return (isinstance(value, str) and value.isprintable() and not value.startswith('-')
            and not any(c.isspace() for c in value) and bool(value))


def _cloud_suffixed(model_id):
    """Flag names that cannot establish local backing, without proving remoteness."""
    name = model_id.casefold().rsplit('/', 1)[-1]
    base = name.rpartition(':')[0]
    return name.endswith((':cloud', '-cloud')) or base.endswith('-cloud')


def _model_id(entry):
    """Use a single valid identity or two exactly matching identities."""
    if not isinstance(entry, dict):
        return None
    ident = None
    for key in ('name', 'model'):
        if key in entry:
            value = entry[key]
            if not _model_id_ok(value) or (ident is not None and ident != value):
                return None
            ident = value
    return ident


def _remote_status(entry):
    """Return True for a remote marker, False for none, None if malformed."""
    remote = False
    for key in ('remote_model', 'remote_host'):
        value = entry.get(key)
        if value is not None:
            if not isinstance(value, str):
                return None
            remote = remote or bool(value)
    return remote


def _ps_models(ps):
    """Return (resident names, None) for a valid non-remote response, else (None, reason)."""
    if not isinstance(ps, dict):
        return None, 'invalid_residency_response'
    models = ps.get('models')
    if not isinstance(models, list):
        return None, 'invalid_residency_response'
    names = []
    for entry in models:
        ident = _model_id(entry)
        if ident is None:
            return None, 'invalid_residency_response'
        remote = _remote_status(entry)
        if remote is None:
            return None, 'invalid_residency_response'
        if remote or _cloud_suffixed(ident):
            return None, 'remote_model_reported_resident'
        names.append(ident)
    return tuple(names), None


def _slots_valid(slots):
    """Every entry must be a mapping with a unique nonnegative int (not bool) id and
    an actual boolean is_processing; the list must be nonempty. No partial counts."""
    if not isinstance(slots, list) or not slots:
        return False
    seen = set()
    for slot in slots:
        if not isinstance(slot, dict) or type(slot.get('is_processing')) is not bool:
            return False
        sid = slot.get('id')
        if type(sid) is not int or sid < 0 or sid in seen:
            return False
        seen.add(sid)
    return True


def _slot_counts(slots):
    return (sum(1 for slot in slots if slot['is_processing']), len(slots))


def _local_backing(target, tags_payload):
    """Return the locally backed target row or an error for the catalog."""
    models = tags_payload.get('models') if isinstance(tags_payload, dict) else None
    if not isinstance(models, list):
        return None, 'installation_status_unknown'
    seen = set()
    backed = None
    for item in models:
        ident = _model_id(item)
        if ident is None or ident in seen:
            return None, 'installation_status_unknown'
        seen.add(ident)
        remote = _remote_status(item)
        if remote is None:
            return None, 'installation_status_unknown'
        if ident == target and not remote:
            size, details = item.get('size'), item.get('details')
            fmt = details.get('format') if isinstance(details, dict) else None
            if type(size) is int and size > 0 and isinstance(fmt, str) and fmt.strip():
                backed = item
    return (backed, None) if backed is not None else (None, 'target_not_installed')


def classify(target, ps, tags=None, slots=None):
    """Classify a local-worker delegation as CLEAR, BUSY or UNKNOWN.

    Both resident and cold-start decisions require a valid `/api/tags` sample
    confirming the exact local target. A resident target also requires matching
    native SHA-256 digests in `/api/ps` and `/api/tags`; even two absent digests
    do not establish identity. The caller verifies listener/runner ownership,
    freshness and `/slots` completeness; only slot structure is checked here.
    The result always has exactly the keys decision, reason, active, total; active
    and total are integers only for a structurally valid resident slot sample.
    """
    if not _model_id_ok(target) or _cloud_suffixed(target):
        return _unknown('invalid_target')

    names, ps_error = _ps_models(ps)
    if names is None:
        return _unknown(ps_error)

    if names and target not in names:
        # Selected model is not resident but other models are: coverage unknown.
        return _unknown('target_not_resident_other_model_reported')
    if len(names) > 1:
        # Several resident models make the Windows runner mapping ambiguous.
        return _unknown('other_model_also_resident')

    backing, backing_error = _local_backing(target, tags)
    if backing_error is not None:
        return _unknown(backing_error)

    if names:
        digest = ps['models'][0].get('digest')
        catalog_digest = backing.get('digest')
        if (type(digest) is not str or _DIGEST.fullmatch(digest) is None
                or type(catalog_digest) is not str or catalog_digest != digest):
            return _unknown('resident_digest_unverified')
        if not _slots_valid(slots):
            return _unknown('empty_slots' if isinstance(slots, list) and not slots else 'invalid_slots')
        active, total = _slot_counts(slots)
        if active == total:
            return {'decision': 'BUSY', 'reason': 'all_slots_occupied', 'active': active, 'total': total}
        return {'decision': 'CLEAR', 'reason': 'slot_available', 'active': active, 'total': total}

    return _decide('CLEAR', 'cold_start_no_models_reported')
