"""Private, one-shot adapter to the installed Hermes profile-route resolver.

This supports a routed sibling with an explicitly custom provider on the file
backend. Do not turn it into a general provider diagnostic: Hermes' auto and
cloud resolver branches can install plugins or refresh unrelated credentials.
"""
import hashlib
import hmac
import io
import json
import logging
import os
import runpy
import site
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from pathlib import Path
from types import SimpleNamespace


# Besides Hermes' own scoped globals, preserve the OS paths required to find
# the same Hermes root, Python runtime and existing worker secret helpers.
_OS_ENV = frozenset('SYSTEMROOT WINDIR COMSPEC PATHEXT USERPROFILE HOMEDRIVE HOMEPATH '
                    'APPDATA LOCALAPPDATA TMP TEMP LC_CTYPE XDG_CONFIG_HOME XDG_DATA_HOME '
                    'XDG_CACHE_HOME XDG_STATE_HOME XDG_RUNTIME_DIR HERMES_CONFIG_BACKEND'.split())
_TERMINAL_PRIVATE_SUFFIXES = ('_TOKEN', '_KEY', '_PASSWORD', '_SECRET', '_DOCKER_ENV', '_DOCKER_EXTRA_ARGS')
_FIELDS = ('model', 'provider', 'base_url', 'api_mode')


def cached_sources_digest(worker):
    from hermes_cli.env_loader import get_secret_source_values

    sources = get_secret_source_values(worker)  # cache only; never hydrate here
    if type(sources) is not dict or any(type(k) is not str or type(v) is not str for k, v in sources.items()):
        raise ValueError('unsupported secret source snapshot')
    if not sources:
        return None
    canonical = json.dumps(sources, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8', errors='surrogatepass')).hexdigest()


def resolver_env(environ):
    from agent.secret_scope import _is_global_env

    if environ.get('HERMES_CONFIG_BACKEND', '').strip().lower() not in ('', 'file'):
        raise ValueError('unsupported config backend')
    env = {}
    for key in environ:
        upper = key.upper()
        # Hermes treats all terminal settings as global, but these are not needed for routing.
        if upper.startswith('TERMINAL_') and upper.endswith(_TERMINAL_PRIVATE_SUFFIXES):
            continue
        if upper in _OS_ENV or _is_global_env(key):
            env[key] = environ[key]
    return env


def _local_model(model, http):
    from hermes_cli.models import parse_model_input

    return http.model_id(model) and not parse_model_input(model, '', custom_ids=set())[0]


def binding_target(binding, http, *, allow_fallbacks=False):
    if (not isinstance(binding, dict) or binding.keys() != {*_FIELDS, 'has_fallbacks'}
            or binding['provider'] != 'custom' or binding['api_mode'] != 'chat_completions'
            or type(binding['has_fallbacks']) is not bool
            or (binding['has_fallbacks'] and not allow_fallbacks) or not _local_model(binding['model'], http)):
        raise ValueError('unsupported effective route')
    http.endpoint(binding['base_url'])
    return binding['model'], binding['base_url']


class _UnsafeRoute(BaseException):
    """Bypass core's recover-and-continue handlers and exception formatting."""


@contextmanager
def _guard(module, name, wrap):
    original = getattr(module, name)
    setattr(module, name, wrap(original))
    try:
        yield
    finally:
        setattr(module, name, original)


def _refuse(*args, **kwargs):
    raise _UnsafeRoute()


def _snapshot_worker(worker, http, *, expected_sources_digest=None):
    from agent.custom_entry_pool import builtin_pool_address
    from agent.subagents import routes
    from hermes_cli import auth, runtime_provider as runtime
    from hermes_cli.config_read_errors import FailedConfigRead
    from hermes_cli.left_core_migration.locks import installs_held
    from providers import get_provider_profile
    from providers.base import ProviderProfile

    def check_generic_profile(key):
        profile = get_provider_profile(key)
        if profile is not None and (
                profile.name != 'custom' or profile.auth_type != 'api_key'
                or profile.refresh_credential is not None or profile.single_use_refresh_token
                or type(profile).prepare_pool_entry is not ProviderProfile.prepare_pool_entry
                or type(profile).seed_pool_credentials is not ProviderProfile.seed_pool_credentials):
            raise _UnsafeRoute()

    def check_model_request(original):
        def checked(config):
            model = config.get('model')
            if isinstance(config, FailedConfigRead) or not isinstance(model, dict):
                raise _UnsafeRoute()
            raw = model.get('default') or model.get('model')
            if str(model.get('provider') or '').strip().lower() != 'custom' or not _local_model(raw, http):
                raise _UnsafeRoute()
            fallback = config.get('fallback_providers')
            if fallback is not None and not isinstance(fallback, list):
                raise _UnsafeRoute()
            request = original(config)
            if '/' in raw and request['target_model'] != raw:
                raise _UnsafeRoute()  # a configured provider/model qualifier, not a local namespace
            return request
        return checked

    def check_runtime(original):
        def checked(**request):
            if not _local_model(request['target_model'], http) or request.get('requested') not in (None, '', 'custom'):
                raise _UnsafeRoute()
            explicit = request.get('explicit_base_url')
            if explicit:
                http.endpoint(explicit)
            try:
                # No alias may turn the literal custom provider into an auto/cloud
                # auth lookup. The real runtime still owns endpoint/pool precedence.
                if auth._plugin_aliases().get('custom', 'custom') != 'custom':
                    raise _UnsafeRoute()
                check_generic_profile('custom')
                return original(**request)
            except Exception:
                raise _UnsafeRoute() from None  # _profile_route formats resolver exceptions
        return checked

    def only_custom(original):
        def checked(*args, **kwargs):
            provider = original(*args, **kwargs)
            if provider != 'custom':
                raise _UnsafeRoute()
            return provider
        return checked

    def check_pool(original):
        def checked(key):
            # Custom entries can share a pool slug with an unrelated OAuth provider.
            # Refuse before loading/selecting from such a pool; don't skip its rung.
            if key != 'custom' and builtin_pool_address(key) is not None:
                raise _UnsafeRoute()
            # Unregistered pools and pools using the generic custom profile are
            # fine, including `custom:<name>`. Refuse any refresh or seeding hook.
            check_generic_profile(key)
            return original(key)
        return checked

    with ExitStack() as stack:
        # Hermes uses this diagnostic guard itself; recover_for_provider would
        # otherwise try IMPLICIT recovery even on the literal 'custom' route.
        stack.enter_context(installs_held())
        stack.enter_context(_guard(routes, '_profile_model_request', check_model_request))
        stack.enter_context(_guard(runtime, 'resolve_runtime_provider', check_runtime))
        stack.enter_context(_guard(runtime, 'resolve_requested_provider', only_custom))
        stack.enter_context(_guard(runtime, 'resolve_provider', only_custom))
        stack.enter_context(_guard(runtime, 'load_pool', check_pool))
        stack.enter_context(_guard(runtime, '_auto_detect_local_model', lambda _: _refuse))
        route = routes._profile_route(worker)
    # Compare only after Hermes has hydrated/bound the worker during its normal
    # route resolution. A cold parent cannot check drift on later re-resolution.
    actual = cached_sources_digest(worker)
    if expected_sources_digest is not None and (
            actual is None or not hmac.compare_digest(expected_sources_digest, actual)):
        raise _UnsafeRoute()
    # TaskRoute.creds may contain callable secrets, headers and request overrides.
    # Extract only the binding and fallback presence. Never repr/serialize the route.
    binding = {key: route.creds[key] for key in _FIELDS}
    binding['has_fallbacks'] = bool(route.routing_cfg['fallback_providers'])
    del route
    # A supported local route with fallbacks may be present in the tiny protocol,
    # but the parent must refuse it rather than probing only its primary.
    binding_target(binding, http, allow_fallbacks=True)
    return binding


def _snapshot(context, http):
    import hermes_constants as hc
    from hermes_cli import config_backend

    # Let the normal bootstrap see the launch home, but never open a non-file
    # backend (even if a cold subprocess selects a different deployment).
    def file_only(original):
        def checked(kind):
            if kind != 'file':
                raise _UnsafeRoute()
            return original(kind)
        return checked

    with _guard(config_backend, '_backend_for', file_only):
        config_backend.get_config_backend()
        from agent.runtime_scope import bind_state, scope_for_profile
        from agent.subagents import routes
        from agent.secret_scope import set_multiplex_context, reset_multiplex_context

        supervisor, process, routing = (Path(context[k]) for k in ('supervisor_home', 'process_home', 'routing_home'))
        key = hc.hermes_home_key
        if (not all(path.is_absolute() for path in (supervisor, process, routing))
                or key(process) != key(hc.get_process_hermes_home())):
            raise _UnsafeRoute()
        root = hc.get_default_hermes_root(home=supervisor)
        if supervisor.name.lower() != 'code-supervisor' or key(supervisor) != key(root / 'profiles/code-supervisor'):
            raise _UnsafeRoute()
        hc.pin_process_hermes_home(routing)
        with ExitStack() as stack:
            stack.callback(hc.pin_process_hermes_home, None)
            if context['bound_scope']:
                # The worker switch replaces this mapping. Do not resolve or
                # export *any* supervisor credentials just to reconstruct it.
                stack.enter_context(bind_state(scope_for_profile(supervisor), secrets={},
                                               hydrate_secrets=False, terminal=False))
            else:
                stack.callback(hc.reset_hermes_home_override, hc.set_hermes_home_override(supervisor))
            if key(supervisor) != key(routing):
                stack.callback(reset_multiplex_context, set_multiplex_context(True))
            worker = routes._profile_home('local-coding-worker')
            expected = root.resolve() / 'profiles/local-coding-worker'
            if (worker.resolve() != expected or not worker.is_dir()
                    or key(worker) in (key(supervisor), key(process), key(routing))):
                raise _UnsafeRoute()
            return _snapshot_worker(worker, http, expected_sources_digest=context.get('sources_digest'))


def _committed_environment(core):
    # PM's read-only selector has no legacy-venv fallback. Restrict its result
    # to the ordinary managed Windows generation layout, not a sealed payload.
    if sys.platform != 'win32':
        raise _UnsafeRoute()
    sources = {'pm': core / 'pm/__init__.py', 'pm.environments': core / 'pm/environments.py',
               'hermes_constants': core / 'hermes_constants.py'}
    for name, source in sources.items():
        if source.resolve(strict=True) != source or (
                name in sys.modules and Path(sys.modules[name].__file__ or '').resolve() != source):
            raise _UnsafeRoute()

    from pm import environments as pm

    if Path(pm.__file__ or '').resolve() != sources['pm.environments'] or pm.named_install_state_dir() is not None:
        raise _UnsafeRoute()
    venv = pm.committed_venv(core)
    if not isinstance(venv, Path) or not venv.is_absolute():
        raise _UnsafeRoute()
    state = pm.install_state_dir(core).resolve(strict=True)
    venv = venv.resolve(strict=True)
    relative = venv.relative_to(state)
    if len(relative.parts) != 3 or relative.parts[0] != 'environments' or venv.name != 'venv':
        raise _UnsafeRoute()
    packages = pm.site_packages(venv)
    if packages != venv / 'Lib/site-packages' or packages.resolve(strict=True) != packages or not packages.is_dir():
        raise _UnsafeRoute()
    return venv, packages, _directory_identity(venv), _directory_identity(packages)


def _directory_identity(path):
    info = path.stat()
    if not info.st_ino:
        raise _UnsafeRoute()
    return info.st_dev, info.st_ino


def _check_import_provenance(core, venv, packages):
    # Do not repair sys.path or evict cached modules. The ordinary Windows
    # interpreter has only these runtime search roots before site processing.
    base = Path(sys.base_prefix).resolve(strict=True)
    stdlib = (base / 'Lib', base / 'DLLs', base / f'python{sys.version_info.major}{sys.version_info.minor}.zip')
    search_roots = {base, core, *stdlib}
    base_site = base / 'Lib/site-packages'
    # Standalone Windows Python can ship its own pip. Leave that standard
    # search entry alone only if it cannot supply an alternate Hermes SDK.
    if base_site in map(Path, sys.path) and base_site.resolve(strict=True) == base_site:
        for child in base_site.iterdir():
            if child.resolve(strict=True) != child:
                break
            if child.name == 'README.txt' and child.is_file():
                continue
            if child.is_dir() and (child.name == 'pip' or
                                   (child.name.startswith('pip-') and child.suffix == '.dist-info')):
                continue
            break
        else:
            search_roots.add(base_site)
    if venv is not None:
        search_roots.add(venv)

    def trusted(path, *, search):
        path = Path(path)
        if not path.is_absolute():
            return False
        path = path.resolve()
        if packages is not None and path.is_relative_to(packages):
            return True
        if search:
            return path in search_roots
        return any(
            path.is_relative_to(root) and not {'site-packages', 'dist-packages'}.intersection(
                part.lower() for part in path.relative_to(root).parts)
            for root in (core, *stdlib))

    for entry in sys.path:
        if not trusted(entry, search=True):
            raise _UnsafeRoute()
    for name, module in tuple(sys.modules.items()):
        if name == '__main__':
            continue  # the helper script itself is not an import candidate
        info = vars(module) if module is not None else {}
        origin = getattr(info.get('__spec__'), 'origin', None)
        if origin in ('built-in', 'frozen'):
            continue
        filename = info.get('__file__') or origin
        if filename is not None:
            if trusted(filename, search=False):
                continue
        elif info.get('__path__') and all(trusted(entry, search=False) for entry in info['__path__']):
            continue
        raise _UnsafeRoute()


class _RejectSiteError(io.TextIOBase):
    def write(self, s, /) -> int:
        # site.addsitedir can report a failed .pth and continue. Refuse rather
        # than accepting a partially attached environment; retain no text.
        raise _UnsafeRoute()


def _attach_dependencies(core, venv, packages):
    from pm.environments import venv_python_version

    cfg = venv / 'pyvenv.cfg'
    if cfg.resolve(strict=True) != cfg or not cfg.is_file():
        raise _UnsafeRoute()
    settings = {}
    for line in cfg.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip():
            continue
        key, sep, value = line.partition('=')
        key = key.strip().lower()
        if not sep or not key or key in settings:
            raise _UnsafeRoute()
        settings[key] = value.strip()
    home = Path(settings.get('home', ''))
    executable = Path(sys.executable)
    base = Path(getattr(sys, '_base_executable', None) or sys.executable)
    # Ordinary PM venvs use this very base binary (not merely a Python of
    # the same version). That also binds the architecture and build ABI.
    if (settings.get('hermes-pm-built') != 'true'
            or settings.get('implementation', '').lower() != sys.implementation.name
            or venv_python_version(venv) != sys.version_info[:2]
            or not base.is_absolute() or not home.is_absolute() or not home.samefile(base.parent)
            or not (home / base.name).samefile(base)):
        raise _UnsafeRoute()
    version_fields = [settings[key] for key in ('version', 'version_info') if key in settings]
    if not version_fields or any(tuple(map(int, value.split('.')[:2])) != sys.version_info[:2]
                                 for value in version_fields):
        raise _UnsafeRoute()
    if 'base-executable' in settings:
        recorded_base = Path(settings['base-executable'])
        if not recorded_base.is_absolute() or not recorded_base.samefile(base):
            raise _UnsafeRoute()
    prefix = Path(sys.prefix).resolve(strict=True)
    if prefix == venv:
        _check_import_provenance(core, venv, packages)
        if not executable.samefile(venv / 'Scripts/python.exe') or not any(
                Path(entry).resolve() == packages for entry in sys.path if entry):
            raise _UnsafeRoute()
        return  # site startup already processed this environment's .pth files
    if prefix != Path(sys.base_prefix).resolve(strict=True) or not executable.samefile(base):
        raise _UnsafeRoute()
    _check_import_provenance(core, None, None)
    try:
        with redirect_stderr(_RejectSiteError()):
            site.addsitedir(str(packages))
    except SystemExit:
        raise _UnsafeRoute() from None
    _check_import_provenance(core, None, packages)


def main():
    # Save the protocol channel, then silence imports, native/helper output and
    # logging. Never use a resolver traceback, stdout or stderr as a result.
    with os.fdopen(os.dup(sys.stdout.fileno()), 'wb') as protocol, open(os.devnull, 'wb') as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
        os.dup2(sink.fileno(), sys.stderr.fileno())
        logging.disable(sys.maxsize)
        try:
            core = Path(sys.argv[1])
            if not core.is_absolute() or not (core / 'hermes_constants.py').is_file():
                raise _UnsafeRoute()
            core = core.resolve(strict=True)
            sys.path.insert(0, str(core))  # trusted path taken from the parent's loaded Hermes module
            environment = _committed_environment(core)
            _attach_dependencies(core, *environment[:2])
            context = json.loads(sys.stdin.buffer.read(8193))
            http = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name('probe_http.py'))))
            result = _snapshot(context, http)
            # Detect observed publication changes, not a reservation or proof
            # of the dependencies attached to the long-lived parent process.
            if _committed_environment(core) != environment:
                raise _UnsafeRoute()
            protocol.write(json.dumps(result, ensure_ascii=True).encode('ascii') + b'\n')
        except (_UnsafeRoute, Exception):
            return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
