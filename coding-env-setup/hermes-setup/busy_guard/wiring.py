"""Repo-only assessment for an already-selected local-worker edge.

The repo-only plugin wrapper calls this synchronously; it is not installed.
A decision is point-in-time admission evidence, not a reservation: Hermes
may re-resolve the route later.
The loaded-state contracts below are specific to current Hermes v1.0 source;
shape checks do not prove compatibility with future core changes.
"""

import sys
from types import FunctionType

from .admission import AdmissionCoordinator, _candidate
from .audit import write_audit as _write_audit
from .binding import _TAG, _builtin_alias_keys, _unknown
from .file_snapshot import _Budget, _Unavailable
from .identity import _canonical_drive_path
from .managed_absence import managed_absent as _managed_absent
from .probe import observe_with_freshness as _observe
from .runtime_authority import verify_runtime_authority as _verify
from .runtime_context import _RuntimeContext, _home, _module_attrs
from .runtime_context import capture_runtime_context as _capture
from .system_proxy import system_proxy_absent as _system_proxy_absent


def _loaded_modules():
    return sys.modules


def _binding_evidence(modules):
    models = _module_attrs(modules, 'hermes_cli.models')
    names = models['_KNOWN_PROVIDER_NAMES']
    if type(models['parse_model_input']) is not FunctionType or type(names) is not set:
        raise _Unavailable
    names = frozenset(names)
    if (any(type(name) is not str or not name or name.strip() != name for name in names)
            or not {'custom', 'openrouter'} <= names):
        raise _Unavailable

    aliases = _module_attrs(modules, 'hermes_cli.model_switch')['_BUILTIN_DIRECT_ALIASES']
    if type(aliases) is not dict:
        raise _Unavailable
    keys = tuple(aliases)  # Keys only; don't resolve or retain values.
    if any(type(key) is not str for key in keys):
        raise _Unavailable
    keys = _builtin_alias_keys(frozenset(keys))
    if keys is None:
        raise _Unavailable

    def unchanged_tag(tag, current_provider, *, custom_ids):
        # models.py:840–868: on this restricted input, qualification is just
        # lowercased prefix membership. The evaluator only compares ('', tag).
        # Don't call the real parser/normalizer: alias lookup may load plugins.
        if (type(tag) is not str or _TAG.fullmatch(tag) is None
                or type(current_provider) is not str or current_provider != ''
                or type(custom_ids) is not set or custom_ids):
            raise ValueError('unsupported parser evidence input')
        prefix, _, suffix = tag.partition(':')
        return ('qualified', suffix) if prefix.lower() in names else ('', tag)

    return unchanged_tag, keys


def assess_local_worker():
    """Return the coordinator's redacted decision, without accepting task input."""
    ctx = None
    audit_root = None

    def capture_identity():
        nonlocal ctx
        captured = _capture()  # Called synchronously by the coordinator, in the live turn.
        if type(captured) is _RuntimeContext:
            ctx = captured
        return ctx is not None

    def metadata(deadline, cancelled):
        nonlocal audit_root
        budget = _Budget(deadline, cancelled)
        captured = ctx
        if captured is None:
            raise _Unavailable
        modules = budget.call(_loaded_modules)
        get_root = _module_attrs(modules, 'hermes_constants')['get_default_hermes_root']
        if type(get_root) is not FunctionType:
            raise _Unavailable
        parser, alias_names = budget.call(_binding_evidence, modules)
        root = None

        def frozen_root(*, home):
            nonlocal root
            if home != captured.routing_home:
                raise _Unavailable
            if root is None:
                resolved = _home(budget.call(get_root, home=captured.routing_home))
                if not _canonical_drive_path(resolved) or len(resolved) == 3:
                    raise _Unavailable
                root = resolved
            return root

        def managed_scope_absent(*, deadline, cancelled):
            # Runtime capture rejects selector presence; authority independently
            # validates its captured key tuple before calling this closure.
            if any(key.upper() == 'HERMES_MANAGED_DIR' for key in captured.environment_keys):
                return False
            return _managed_absent(selector_absent=True, deadline=deadline, cancelled=cancelled)

        result = budget.call(
            _verify, captured, get_root=frozen_root, managed_scope_absent=managed_scope_absent,
            system_proxy_absent=_system_proxy_absent,
            parser=parser, builtin_alias_names=alias_names, deadline=deadline, cancelled=cancelled,
        )
        # A binding refusal (including an unverified system proxy) is returned
        # only after root, scope and lineage proof, so it can be audited there.
        if root is not None and (_candidate(result) is not None
                                 or result == _unknown('file_snapshot_unconfirmed')):
            audit_root = root
        return result

    def append(record, deadline, cancelled):
        if audit_root is None:
            return False
        return _write_audit(record, root=audit_root, deadline=deadline, cancelled=cancelled)

    return AdmissionCoordinator(capture_identity=capture_identity, metadata=metadata,
                                observe=_observe, audit=append).assess()
