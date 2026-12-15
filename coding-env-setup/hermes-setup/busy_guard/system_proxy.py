"""Point-in-time check of the current CPython/HTTPX Windows registry proxy route.

This does not cover every proxy mechanism or future Hermes behavior. Proxy
names in the environment are independently rejected by metadata/runtime_context.
Run inside the admission daemon: native calls can outlast the cooperative budget.
"""
import sys
from importlib.machinery import BuiltinImporter

from .file_snapshot import _Budget, _Unavailable


_INTERNET_SETTINGS = r'Software\Microsoft\Windows\CurrentVersion\Internet Settings'
# The predefined HKCU handle may be exposed as signed or unsigned.
_HKCU = (-0x7fffffff, 0x80000001, 0xffffffff80000001)


def _load_winreg():
    # Use the CPython built-in explicitly, not a sys.path module or resolver
    # supplied by task input. Tests replace this module's importer reference.
    spec = BuiltinImporter.find_spec('winreg')
    if spec is None:
        raise _Unavailable
    registry = BuiltinImporter.create_module(spec)
    if registry is None:
        raise _Unavailable
    BuiltinImporter.exec_module(registry)
    return registry


def _close(budget, close_key, handle):
    # A failed pre-check must suppress admission, but must not prevent release.
    try:
        budget.check()
    finally:
        try:
            if close_key(handle) is not None:
                raise _Unavailable
        finally:
            budget.check()


def system_proxy_absent(deadline, cancelled):
    """Return True only for proven Windows HKCU ProxyEnable absence or DWORD zero."""
    if sys.platform != 'win32':
        return False
    try:
        budget = _Budget(deadline, cancelled)
        registry = budget.call(_load_winreg)
        open_key, query_value, close_key = registry.OpenKey, registry.QueryValueEx, registry.CloseKey
        root, access, dword = registry.HKEY_CURRENT_USER, registry.KEY_QUERY_VALUE, registry.REG_DWORD
        if (not all(callable(op) for op in (open_key, query_value, close_key))
                or type(root) is not int or root not in _HKCU
                or type(access) is not int or access != 1  # KEY_QUERY_VALUE only
                or type(dword) is not int or dword != 4):
            return False

        handle = None
        try:
            budget.check()
            try:
                # Retain the handle before checking the post-open budget.
                handle = open_key(root, _INTERNET_SETTINGS, 0, access)
            except FileNotFoundError as error:
                return type(error) is FileNotFoundError
            finally:
                budget.check()
            if not handle:
                return False

            budget.check()
            try:
                result = query_value(handle, 'ProxyEnable')
            except FileNotFoundError as error:
                return type(error) is FileNotFoundError
            finally:
                budget.check()
            if type(result) is not tuple or len(result) != 2:
                return False
            value, kind = result
            return type(kind) is int and kind == dword and type(value) is int and value == 0
        finally:
            if handle is not None:
                _close(budget, close_key, handle)
    except Exception:
        return False
