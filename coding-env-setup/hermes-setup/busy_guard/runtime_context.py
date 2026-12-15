"""Capture caller-local Hermes facts without resolving identity or reading config.

A capture is not admission evidence by itself. It does not establish verified
canonical Windows paths, fixed volumes, managed-scope absence, the
run-elsewhere marker, model parser/alias evidence or a user-authorized snapshot
and audit. None of those confirmations may default to True. Resolve profile
roots and verify paths/scopes in a later bounded step before evaluating lineage.
Verify the managed layer on the bounded daemon before any source file read.
Do not pass this record as the literal bool that admission currently expects.
"""

import os
import re
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from os import _Environ
from pathlib import PureWindowsPath, WindowsPath
from types import ModuleType


_HOST_ENV_KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_PROCESS_ENV_FORBIDDEN = re.compile(r'[=\x00-\x1f\x7f-\x9f]')
_MAX_PROCESS_ENV_NAME = 32767
_CONFIG_BACKEND_MODULE = 'hermes_cli.config_backend'
# Keep the selector/route names aligned with metadata._OVERRIDE_NAMES without
# importing the metadata parser (and its YAML dependencies) in the caller.
_OVERRIDE_NAMES = frozenset({
    'CUSTOM_BASE_URL', 'OPENROUTER_BASE_URL', 'HERMES_INFERENCE_PROVIDER',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'FTP_PROXY',
    'HERMES_IGNORE_USER_CONFIG', 'HERMES_CONFIG_BACKEND', 'HERMES_MANAGED_DIR',
})


@dataclass(frozen=True, slots=True, repr=False, eq=False)
class _RuntimeContext:
    active_agent: object
    process_home: str
    routing_home: str
    effective_home: str
    scoped_home: str
    delegated_child: bool
    detached: bool
    in_process: bool
    host_isolated: bool
    backend_clear: bool  # File-backend selection only; not managed-scope absence.
    frozen_scope_clear: bool
    source_cache_clear: bool  # No cached source names; not source configuration evidence.
    environment_keys: tuple[str, ...]

    def __repr__(self):
        return '<_RuntimeContext redacted>'


def _valid_process_env_name(name):
    # Process names are not dotenv identifiers: ordinary Windows names can
    # contain spaces, punctuation and Unicode. Inspect only the name itself.
    return (type(name) is str and 0 < len(name) <= _MAX_PROCESS_ENV_NAME
            and _PROCESS_ENV_FORBIDDEN.search(name) is None)


def _module_attrs(modules, name):
    module = modules[name]
    if type(module) is not ModuleType:
        raise TypeError
    # Do not let a lazy module __getattr__ import a missing API.
    return vars(module)


def _context_value(var):
    if type(var) is not ContextVar:
        raise TypeError
    return var.get()


def _home(value):
    # Pathlib's exact Windows classes have in-memory string conversion. Do not
    # coerce arbitrary PathLike values or normalize spelling as path evidence.
    if type(value) is WindowsPath or type(value) is PureWindowsPath:
        value = str(value)
    if type(value) is str and 0 < len(value) <= 32767 and value.strip() and '\x00' not in value:
        return value
    raise ValueError


def _file_backend_selected(backend):
    # Hermes v1.0 config_backend.py:318,326,379-398. The caller has already
    # ruled out the environment selector. Don't call get_config_backend(): its
    # other branches can bootstrap or load configuration.
    if backend['_BOOTSTRAPPED'] is not True or backend['_BOOTSTRAP_OWNER'] is not None:
        return False
    cls = type(backend['_FILE_BACKEND'])
    if cls is not backend['FileBackend']:
        return False
    # Read built-in class metadata without invoking metaclass hooks or letting
    # a descriptor on a foreign class impersonate the module name.
    attrs = type.__dict__['__dict__'].__get__(cls)
    module_name = attrs.get('__module__')
    return (type(module_name) is str and module_name == _CONFIG_BACKEND_MODULE
            and type.__dict__['__name__'].__get__(cls) == 'FileBackend')


def _capture_loaded_context(modules, *, environment_keys):
    """Use already-loaded Hermes state and explicitly trusted in-memory getters.

    ``environment_keys`` must return only key names, never mapping items.
    """
    try:
        host = _module_attrs(modules, 'hermes_cli.plugin_isolation')['HOST_PROCESS_ENV']
        if type(host) is not str or _HOST_ENV_KEY.fullmatch(host) is None:
            return None
        blocked_names = _OVERRIDE_NAMES | {host.upper()}
        keys = tuple(environment_keys())
        if any(not _valid_process_env_name(key)
               or key.upper() in blocked_names for key in keys):
            return None

        backend = _module_attrs(modules, _CONFIG_BACKEND_MODULE)
        if not _file_backend_selected(backend):
            return None

        facade = _module_attrs(modules, 'agent.turn_facade')
        fork_origin = _context_value(facade['_FORK_ORIGIN'])
        if type(fork_origin) is not str or fork_origin != '':
            return None
        runtime = _module_attrs(modules, 'hermes_cli.runtime_provider')
        if _context_value(runtime['_FROZEN_RUNTIME_CONFIG']) is not None:
            return None

        lifecycle = _module_attrs(modules, 'agent.subagent_lifecycle')
        active = lifecycle['get_active_subagent_parent']()
        if active is None:
            return None
        delegation = _module_attrs(modules, 'agent.delegation_context')
        child = delegation['is_delegated_child_context']()
        if type(child) is not bool:
            return None
        depth = active._delegate_depth
        if type(depth) is not int or depth != (1 if child else 0):
            return None

        policy = _module_attrs(modules, 'agent.safe_worker_policy')
        if policy['_current_policy']() is not None:
            return None
        loader = _module_attrs(modules, 'hermes_cli.env_loader')
        provenance = loader['source_supplied_names']()
        if type(provenance) is not tuple or provenance:
            return None

        constants = _module_attrs(modules, 'hermes_constants')
        process = _home(constants['get_process_hermes_home']())
        routing = _home(constants['get_routing_process_hermes_home']())
        override = constants['get_hermes_home_override']()
        effective = process if override is None else _home(override)
        secrets = _module_attrs(modules, 'agent.secret_scope')
        scope_stamp = secrets['current_secret_scope_home']()
        if scope_stamp is None and not child and override is None and process == routing == effective:
            scoped = process
        else:
            scoped = _home(scope_stamp)
        # Require exact spelling agreement where the runtime facts must name
        # the same home. Even equivalent aliases/casing are unconfirmed here.
        if scoped != effective:
            return None
        if child:
            # Child persistence may be the coordinator's. The routed stamp
            # is the child's own home; parent ownership is verified later.
            if process not in (routing, effective) or _home(active._delegate_profile_home) != effective:
                return None
        elif process != routing or process != effective or _home(active.persistence.scope.profile_dir) != effective:
            return None

        return _RuntimeContext(
            active_agent=active, process_home=process, routing_home=routing,
            effective_home=effective, scoped_home=scoped, delegated_child=child,
            detached=False, in_process=True, host_isolated=False, backend_clear=True,
            frozen_scope_clear=True, source_cache_clear=True, environment_keys=keys,
        )
    except Exception:
        # Do not retain, stringify, log or return callback diagnostics.
        return None


def capture_runtime_context():
    """Attempt capture using already-loaded Hermes subsystems and env names only."""
    environment = os.environ
    if type(environment) is not _Environ:
        return None
    # The standard environment iterator decodes names, not values. Do not
    # ask a replacement mapping (or an instance's overridden keys) to run.
    return _capture_loaded_context(sys.modules,
                                   environment_keys=lambda: _Environ.__iter__(environment))
