"""Verify captured turn authority before entering the bounded file snapshot.

The repo-only plugin's admission daemon calls this adapter, not turn capture.
This wiring does not install the plugin or grant permission to read live
profiles. Directory, FileBackend and system proxy checks are point-in-time
evidence: Hermes can still re-resolve the route later. The checks do not
reserve it or make the observations atomic.
"""

from contextlib import ExitStack
from weakref import ReferenceType

from . import file_snapshot
from .binding import _builtin_alias_keys, _unknown
from .identity import _canonical_drive_path, evaluate_caller_lineage
from .metadata import _process_env_clear
from .runtime_context import _RuntimeContext, _home


_SUPERVISOR = 'code-supervisor'
_WORKER = 'local-coding-worker'
_RUN_ELSEWHERE = 'profiles_run_elsewhere'


def _context_clear(ctx):
    return (type(ctx) is _RuntimeContext and ctx.active_agent is not None
            and type(ctx.delegated_child) is bool and ctx.detached is False
            and ctx.in_process is True and ctx.host_isolated is False
            and ctx.backend_clear is True and ctx.source_cache_clear is True
            and ctx.frozen_scope_clear is True
            and all(_canonical_drive_path(home) for home in (
                ctx.process_home, ctx.routing_home, ctx.effective_home, ctx.scoped_home))
            and type(ctx.environment_keys) is tuple and _process_env_clear(ctx.environment_keys))


def _homes_match(ctx, root, supervisor):
    if ctx.effective_home != supervisor or ctx.scoped_home != supervisor:
        return False
    if ctx.delegated_child:
        return ctx.routing_home == root and ctx.process_home in (root, supervisor)
    return ctx.routing_home == ctx.process_home == supervisor


def _exact_lineage_homes(ctx, root, supervisor):
    # The lineage predicate compares canonical spellings caselessly. Here the
    # actual handle names are known, so refuse even case aliases in live stamps.
    agent = ctx.active_agent
    if not ctx.delegated_child:
        return _home(agent.persistence.scope.profile_dir) == supervisor
    ref = agent._delegate_parent_ref
    if type(ref) is not ReferenceType or _home(agent._delegate_profile_home) != supervisor:
        return False
    parent = ref()
    return parent is not None and _home(parent.persistence.scope.profile_dir) == root


def _verify_directories(root, supervisor, worker, budget, lifetime):
    ops = budget.call(file_snapshot._Windows)
    drive = root[:3]
    handle = budget.call(ops.drive, drive, budget, lifetime)
    volume = file_snapshot._verified(ops, handle, drive, True, budget).identity[0]

    def descend(parent, component, expected):
        child = budget.call(ops.open, parent, component, True, budget, lifetime)
        if file_snapshot._verified(ops, child, expected, True, budget).identity[0] != volume:
            raise file_snapshot._Unavailable
        return child

    expected = drive
    for component in root[3:].split('\\'):
        expected += ('' if expected == drive else '\\') + component
        handle = descend(handle, component, expected)
    profiles = descend(handle, 'profiles', root + r'\profiles')
    descend(profiles, _SUPERVISOR, supervisor)
    descend(profiles, _WORKER, worker)

    # A single no-follow relative open. The native non-directory open returns
    # None only on NAME_NOT_FOUND / NO_SUCH_FILE; a directory, denied open or
    # ambiguous status cannot prove absence. Never stamp or read the marker.
    with ExitStack() as marker_lifetime:
        if budget.call(ops.open, handle, _RUN_ELSEWHERE, False, budget, marker_lifetime) is not None:
            raise file_snapshot._Unavailable


def verify_runtime_authority(ctx, *, get_root=None, managed_scope_absent=None,
                             system_proxy_absent=None, parser=None, builtin_alias_names=None,
                             deadline=None, cancelled=None):
    """Bridge a trusted capture to the trusted file snapshot or redacted unknown.

    The dependencies must come from trusted runtime code, never task data.
    ``get_root(home=...)`` is the installed Hermes default-root getter;
    ``parser`` and alias keys come from already-loaded Hermes state. The
    independent ``managed_scope_absent(deadline=..., cancelled=...)`` must
    return literal True only if a bounded no-follow stat of core's current
    ``_DEFAULT_MANAGED_DIR`` proves FileNotFound and no selector is in effect.
    Presence (including a link), invalid state, or uncertain access is not
    absence. In particular, a nullable get_managed_dir result is not proof.
    After directory, scope and lineage proof, ``system_proxy_absent`` must
    return literal True for the current Windows CPython/HTTPX registry route
    before the snapshot may open any profile leaves.
    The callbacks are run under the shared budget; the surrounding daemon
    owns hard timeout and in-flight cleanup.
    """
    try:
        budget = file_snapshot._Budget(deadline, cancelled)
        if (not budget.call(_context_clear, ctx) or not callable(get_root)
                or not callable(managed_scope_absent) or not callable(parser)):
            raise file_snapshot._Unavailable
        aliases = budget.call(_builtin_alias_keys, builtin_alias_names)
        if aliases is None:
            raise file_snapshot._Unavailable

        root = _home(budget.call(get_root, home=ctx.routing_home))
        if not _canonical_drive_path(root) or len(root) == 3:
            raise file_snapshot._Unavailable
        supervisor = root + '\\profiles\\' + _SUPERVISOR
        worker = root + '\\profiles\\' + _WORKER
        if (not _canonical_drive_path(supervisor) or not _canonical_drive_path(worker)
                or not _homes_match(ctx, root, supervisor)):
            raise file_snapshot._Unavailable

        with ExitStack() as lifetime:
            budget.call(_verify_directories, root, supervisor, worker, budget, lifetime)
            if budget.call(managed_scope_absent, deadline=deadline, cancelled=cancelled) is not True:
                raise file_snapshot._Unavailable
            if not budget.call(_exact_lineage_homes, ctx, root, supervisor):
                raise file_snapshot._Unavailable
            if budget.call(
                evaluate_caller_lineage, active_agent=ctx.active_agent,
                supervisor_home=supervisor, coordinator_home=root,
                process_home=ctx.process_home, effective_home=ctx.effective_home,
                conflicting_override=False, conflicting_secret_scope=False,
                paths_verified=True, scope_verified=True, local_windows=True,
                delegated_child=ctx.delegated_child, detached=ctx.detached,
                in_process=ctx.in_process, host_isolated=ctx.host_isolated,
            ) is not True:
                raise file_snapshot._Unavailable
            try:
                proxy_clear = callable(system_proxy_absent) and budget.call(
                    system_proxy_absent, deadline=deadline, cancelled=cancelled,
                ) is True
            except Exception:
                proxy_clear = False
            if proxy_clear:
                result = budget.call(
                    file_snapshot.capture_binding, root=root, worker=worker, managed_scope_absent=True,
                    source_cache_clear=ctx.source_cache_clear, frozen_scope_clear=ctx.frozen_scope_clear,
                    process_env_keys=ctx.environment_keys, parser=parser, builtin_alias_names=aliases,
                    deadline=deadline, cancelled=cancelled,
                )
            else:
                # Reuse the auditable binding refusal without opening any leaves.
                # The final budget check still takes precedence on cancellation.
                result = _unknown('file_snapshot_unconfirmed')
        budget.check()
        return result
    except Exception:
        # Never stringify or log a path, runtime object or callback error.
        return _unknown('runtime_authority_unconfirmed')
