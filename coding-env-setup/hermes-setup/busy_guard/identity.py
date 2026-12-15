"""Pure caller-lineage check for trusted, caller-supplied runtime evidence."""

import ntpath
import re
from _thread import LockType, RLock
from inspect import getattr_static
from pathlib import PureWindowsPath, WindowsPath
from typing import TypeGuard
from weakref import ReferenceType


_MISSING = object()
_DRIVE_ROOT = re.compile(r'[A-Z]:\\')
_INVALID_COMPONENT = re.compile(r'[\x00-\x1f<>:"/|?*]')
_DEVICE = re.compile(r'CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]')
_MAX_ACTIVE_CHILDREN = 1024


def _canonical_drive_path(value) -> TypeGuard[str]:
    # Only a lexical gate: locality, canonical casing, aliases, and reparse
    # points must be checked independently by the runtime adapter.
    if type(value) is not str or len(value) > 32767 or not _DRIVE_ROOT.match(value):
        return False
    if len(value) == 3:
        return True
    return all(
        0 < len(part) <= 255 and not part.endswith(('.', ' '))
        and not _INVALID_COMPONENT.search(part)
        and not _DEVICE.fullmatch(part.partition('.')[0].rstrip(' ').upper())
        for part in value[3:].split('\\')
    )


def _same_home(left: str, right: str) -> bool:
    # Both spellings have already passed the lexical gate.
    return ntpath.normcase(left) == ntpath.normcase(right)


def _matches_home(value, verified_home):
    # Exact pathlib classes only; never invoke conversion on subclasses or
    # arbitrary PathLike values.
    if type(value) is WindowsPath or type(value) is PureWindowsPath:
        value = str(value)
    return _canonical_drive_path(value) and _same_home(value, verified_home)


def _absent_stamp(agent, name):
    try:
        return getattr(agent, name) is None
    except AttributeError:
        # A present descriptor with a failed read is not evidence of absence.
        return getattr_static(agent, name, _MISSING) is _MISSING


def _is_clean_root(agent):
    depth = agent._delegate_depth
    return (type(depth) is int and depth == 0 and agent.side_agent is False
            and _absent_stamp(agent, '_subagent_id')
            and _absent_stamp(agent, '_delegate_parent_ref'))


def _is_registered_child(parent, active_agent):
    lock = parent._active_children_lock
    if type(lock) is RLock:
        # A recursive acquire by the owner would succeed even when held.
        if lock._is_owned():
            return False
    elif type(lock) is not LockType:
        return False
    if lock.acquire(False) is not True:
        return False
    try:
        children = parent._active_children
        return (type(children) is list and len(children) <= _MAX_ACTIVE_CHILDREN
                and any(child is active_agent for child in children))
    finally:
        lock.release()


def evaluate_caller_lineage(*, active_agent=None, effective_home=None, supervisor_home=None,
                            coordinator_home=None, process_home=None, in_process=None,
                            local_windows=None, paths_verified=None, scope_verified=None,
                            host_isolated=None, conflicting_override=None,
                            conflicting_secret_scope=None, detached=None, delegated_child=None):
    """Return a strict bool for the direct or coordinator-routed supervisor.

    An adapter must supply trusted live runtime objects (not task data) and
    independent path/reparse and scope verification for this snapshot. Home
    arguments must be exact strings; internal profile stamps may also be exact
    WindowsPath or PureWindowsPath objects. Spellings must pass the lexical
    drive-path gate (uppercase drive, backslashes) before caseless comparison.
    This predicate identifies lineage only; it does not authorize any action.
    """
    try:
        if (in_process is not True or local_windows is not True or paths_verified is not True
                or scope_verified is not True or host_isolated is not False
                or conflicting_override is not False or conflicting_secret_scope is not False
                or detached is not False or type(delegated_child) is not bool or active_agent is None):
            return False
        if not (_canonical_drive_path(effective_home) and _canonical_drive_path(supervisor_home)
                and _canonical_drive_path(coordinator_home) and _canonical_drive_path(process_home)):
            return False
        if (_same_home(supervisor_home, coordinator_home)
                # Retain conservative refusal of ambiguous casefold collisions.
                or supervisor_home.casefold() == coordinator_home.casefold()
                or not _same_home(effective_home, supervisor_home)):
            return False

        depth = active_agent._delegate_depth
        if type(depth) is not int:
            return False
        if depth == 0 and delegated_child is False:
            return (_same_home(process_home, supervisor_home) and _is_clean_root(active_agent)
                    and _matches_home(active_agent.persistence.scope.profile_dir, supervisor_home))
        if depth != 1 or delegated_child is not True:
            return False
        if not (_same_home(process_home, coordinator_home) or _same_home(process_home, supervisor_home)):
            return False

        role = active_agent._delegate_role
        child_id = active_agent._subagent_id
        if (type(role) is not str or role != 'orchestrator'
                or type(child_id) is not str or len(child_id) > 32767 or not child_id.strip()
                or not _matches_home(active_agent._delegate_profile_home, supervisor_home)):
            return False
        parent_ref = active_agent._delegate_parent_ref
        if type(parent_ref) is not ReferenceType:
            return False
        parent = parent_ref()
        # Child persistence and launch home are not the routed profile stamp.
        return (parent is not None and parent is not active_agent and _is_clean_root(parent)
                and _matches_home(parent.persistence.scope.profile_dir, coordinator_home)
                and _is_registered_child(parent, active_agent))
    except Exception:
        return False
