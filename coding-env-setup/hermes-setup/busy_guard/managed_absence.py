"""Check only the already-loaded Hermes v1.0 Windows managed default.

This is best-effort point-in-time evidence for the process current drive. It
neither reserves the path nor guarantees later CWD, selector, drive mapping,
or managed-path stability, and does not establish physical backing. Run it in
the admission daemon: a native call can block past the cooperative deadline.
"""

import os
import sys
from contextlib import ExitStack
from pathlib import WindowsPath
from types import ModuleType

from .file_snapshot import _Budget, _Unavailable, _Windows, _verified
from .identity import _canonical_drive_path

_MODULE = 'hermes_cli.managed_scope'
_DEFAULT = r'\etc\hermes'
# Exact _Windows._open_name statuses for a directory open, not Win32 errors.
_MISSING = (('0xc0000034',), ('0xc000000f',))  # OBJECT_NAME_NOT_FOUND / NO_SUCH_FILE

# Private seams; the public entry point takes no path or resolver from callers.
_getcwd = os.getcwd
_abspath = os.path.abspath
_native = _Windows


def _loaded_modules():
    return sys.modules


def _loaded_default():
    module = _loaded_modules()[_MODULE]
    if type(module) is not ModuleType:
        raise _Unavailable
    # Do not import core or use dynamic module attribute access.
    attrs = vars(module)
    name = attrs.get('__name__')
    default = attrs.get('_DEFAULT_MANAGED_DIR')
    if (type(name) is not str or name != _MODULE or type(default) is not WindowsPath
            or str(default) != _DEFAULT or default.parts != ('\\', 'etc', 'hermes')):
        raise _Unavailable
    return module, default


def _require_same_default(module, default):
    current_module, current_default = _loaded_default()
    if current_module is not module or current_default is not default:
        raise _Unavailable


def _resolve(default, budget):
    cwd = budget.call(_getcwd)
    if not _canonical_drive_path(cwd):
        raise _Unavailable
    path = budget.call(_abspath, str(default))
    # The rooted default has no drive; Windows supplies the process current
    # drive. Confirm that the two calls agree without guessing a profile drive.
    if not _canonical_drive_path(path) or path != cwd[:2] + _DEFAULT:
        raise _Unavailable
    return cwd, path


def _missing_directory(ops, path, budget, lifetime):
    drive = path[:3]
    handle = budget.call(ops.drive, drive, budget, lifetime)
    if not handle:
        raise _Unavailable
    root = _verified(ops, handle, drive, True, budget)
    expected = drive
    for component in path[3:].split('\\'):
        # Only this single-component open relative to a verified directory can
        # supply absence. Never interpret a drive/metadata/budget error as such.
        try:
            child = budget.call(ops.open, handle, component, True, budget, lifetime)
        except _Unavailable as error:
            if (type(error) is _Unavailable and len(error.args) == 1
                    and type(error.args[0]) is str and error.args in _MISSING):
                return True
            raise
        if not child:
            raise _Unavailable
        expected += ('' if expected == drive else '\\') + component
        stamp = _verified(ops, child, expected, True, budget)
        if stamp.identity[0] != root.identity[0]:
            raise _Unavailable
        handle = child
    return False


def managed_absent(*, selector_absent, deadline, cancelled):
    """Return a literal bool, without opening managed files or logging details.

    ``selector_absent`` must already be confirmed by the caller's environment
    key check. Ancestor handles are retained through the final resolution
    sample; only their unconditional cleanup may run after deadline/cancel.
    """
    if sys.platform != 'win32' or selector_absent is not True:
        return False
    try:
        budget = _Budget(deadline, cancelled)
        budget.check()
        module, default = _loaded_default()
        resolved = _resolve(default, budget)
        _require_same_default(module, default)
        _, path = resolved
        with ExitStack() as lifetime:
            ops = budget.call(_native)
            if not _missing_directory(ops, path, budget, lifetime):
                return False
            if _resolve(default, budget) != resolved:
                return False
        _require_same_default(module, default)
        budget.check()
        return True
    except Exception:
        return False
