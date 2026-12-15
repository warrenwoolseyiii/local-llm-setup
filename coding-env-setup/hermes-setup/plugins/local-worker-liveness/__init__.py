"""Best-effort local liveness before Hermes builds a child.

No reservation: profile settings and Ollama load can change after the probe.
Mixed batches can start other children; retained continuations may bypass this hook.
Remote endpoints (including Tailscale) are intentionally outside this release.
Invalid residency denies the route; an unavailable or timed-out residency ends
the check without generation. Stopping our helper does not cancel server work.
"""
import json
import os
from collections.abc import Mapping
from pathlib import Path
import subprocess
import sys
import time

import hermes_constants
from agent import delegation_registry
from agent.delegation_provider import DelegationProvider, DelegationRouteError
from hermes_cli.plugin_isolation import HOST_PROCESS_ENV

from . import probe_http, route_snapshot

BASE = 'profile_routes'
WORKER = 'local-coding-worker'
SUPERVISOR = 'code-supervisor'
# Separate 15s total for route resolution, then 5s residency and 30/60s generation.
# Popen itself and terminating/reaping can add OS overhead to these wall budgets.
CONFIG_TIMEOUT = 15
HELPER = Path(probe_http.__file__).resolve()
CORE = Path(hermes_constants.__file__).resolve().parent
SNAPSHOT = Path(route_snapshot.__file__).resolve()


def _refusal(reason):
    return DelegationRouteError(f'LOCAL_WORKER_LIVENESS_REFUSED reason={reason} child_started=false')


def _supervisor_home():
    if os.environ.get(HOST_PROCESS_ENV):
        raise _refusal('unsupported_plugin_host')
    home = hermes_constants.get_hermes_home()
    expected = hermes_constants.get_default_hermes_root(home=home) / 'profiles' / SUPERVISOR
    if (not home.is_absolute() or home.name.lower() != SUPERVISOR
            or hermes_constants.hermes_home_key(home) != hermes_constants.hermes_home_key(expected)):
        raise _refusal('untrusted_scope')
    return home


def _communicate(argv, deadline, *, data=None, env, stderr):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(argv, 0)
    child = subprocess.Popen(argv, stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=stderr, env=env)
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(argv, 0)
        stdout, errors = child.communicate(data, timeout=remaining)
    except BaseException:
        # Do not signal a process group or Ollama. On Windows communicate uses reader threads;
        # only reap the process we own, never await output from an interrupted child.
        try:
            child.kill()
        finally:
            child.wait()
        raise
    if time.monotonic() >= deadline:
        raise subprocess.TimeoutExpired(argv, 0)
    return child.returncode, stdout, errors


def _worker_config(home):
    deadline = time.monotonic() + CONFIG_TIMEOUT
    from agent.session_client_env import bound_client_env
    from hermes_scope import current_scope

    scope = current_scope()
    runtime = sys.modules.get('hermes_cli.runtime_provider')
    process = hermes_constants.get_process_hermes_home()
    routing_home = hermes_constants.get_routing_process_hermes_home()
    expected_worker = home.parent / WORKER
    key = hermes_constants.hermes_home_key
    if (not Path(sys.executable).is_absolute() or (scope is not None and not scope.is_local)
            or bound_client_env() is not None
            or (runtime is not None and runtime._FROZEN_RUNTIME_CONFIG.get() is not None)
            or key(expected_worker) in (key(process), key(routing_home))):
        raise ValueError('unsupported route context')
    # Keep launch identity distinct from the effective supervisor, and let core bind the
    # worker's own scope. Never export the supervisor's bound mapping or shell credentials.
    env = route_snapshot.resolver_env(os.environ)
    context = {'supervisor_home': str(home), 'process_home': str(process),
               'routing_home': str(routing_home), 'bound_scope': scope is not None}
    # Read only this process's existing cache. With no cached sources, there is
    # nothing to pin: later Hermes re-resolution may hydrate or see different values.
    digest = route_snapshot.cached_sources_digest(expected_worker)
    if digest is not None:
        context['sources_digest'] = digest  # private stdin only, never the source values
    data = json.dumps(context).encode('ascii')
    argv = [sys.executable, '-I', '-B', '-Xutf8', str(SNAPSHOT), str(CORE)]
    rc, output, _ = _communicate(argv, deadline, data=data, env=env, stderr=subprocess.PIPE)
    if rc != 0 or len(output) > 2048:
        raise ValueError('route resolution unavailable')
    return route_snapshot.binding_target(json.loads(output), probe_http)


def _probe(model, endpoint):
    if not Path(sys.executable).is_absolute():
        raise ValueError('invalid launcher')
    argv = [sys.executable, '-I', '-S', '-B', str(HELPER)]
    env = {key: os.environ[key] for key in ('SystemRoot',) if key in os.environ}

    def run(operation, budget):
        data = json.dumps({'operation': operation, 'model': model, 'endpoint': endpoint}).encode('ascii')
        try:
            rc, output, _ = _communicate(argv, time.monotonic() + budget, data=data,
                                         env=env, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return b'TIMEOUT'
        return output.strip() if rc == 0 else b''

    residency = run('ps', probe_http.PS_TIMEOUT)
    if residency in (b'TIMEOUT', b'UNAVAILABLE'):
        return residency.decode('ascii')
    if residency not in (b'LOADED', b'COLD'):
        return 'UNKNOWN'
    budget = probe_http.WARM_TIMEOUT if residency == b'LOADED' else probe_http.COLD_TIMEOUT
    status = run('generate', budget)
    return {b'RESPONSIVE': 'RESPONSIVE', b'TIMEOUT': 'TIMEOUT',
            b'UNAVAILABLE': 'UNAVAILABLE'}.get(status, 'UNKNOWN')


class LocalWorkerLiveness(DelegationProvider):
    name = 'local_worker_liveness'
    display_name = 'Local worker liveness'

    def _base(self):
        base = getattr(delegation_registry, 'get_provider')(BASE)
        return base if base is not None and base is not self and base.name == BASE else None

    def _schema(self, method, fallback, config):
        try:
            base = self._base()
            if base is not None:
                return getattr(base, method)({**config, 'backend': BASE})
        except Exception:
            pass  # Don't hand core an exception that it would log with untrusted details.
        return fallback

    def task_parameters(self, config):
        return self._schema('task_parameters', {}, config)

    def description(self, config):
        return self._schema('description', '', config)

    @property
    def route_keys(self):
        try:
            base = self._base()
            return base.route_keys if base is not None else ()
        except Exception:
            return ()

    def route_task(self, task, config):
        try:
            home = _supervisor_home()
        except DelegationRouteError:
            raise
        except Exception:
            raise _refusal('untrusted_scope') from None
        try:
            base = self._base()
            if base is None or not base.is_available():
                route = None
            else:
                route = base.route_task(task, {**config, 'backend': BASE})
        except Exception:
            raise _refusal('base_route_failed') from None
        if base is None or route is None:
            raise _refusal('base_route_unavailable')
        if not isinstance(route, Mapping):
            raise _refusal('invalid_base_route')
        profile = route.get('profile')
        if not isinstance(profile, str) or not profile.strip():
            if not route and 'profile' not in task:
                settings = config.get('backends', {})
                settings = settings.get(BASE) if isinstance(settings, Mapping) else None
                if isinstance(settings, Mapping) and settings.get('default') in (None, ''):
                    return route  # profile_routes deliberately inherits the parent in this case
            raise _refusal('invalid_base_route')
        if profile.strip().lower() != WORKER:
            return route
        try:
            from agent.safe_worker_policy import worker_config_snapshot
            if worker_config_snapshot() is not None:
                raise ValueError('unsupported managed session')
            target = _worker_config(home)
        except Exception:
            raise _refusal('worker_configuration_or_policy') from None
        try:
            status = _probe(*target)
        except Exception:
            raise _refusal('probe_failed') from None
        if status == 'RESPONSIVE':
            return route
        if status in ('TIMEOUT', 'UNAVAILABLE'):
            raise DelegationRouteError(f'LOCAL_WORKER_LIVENESS decision={status} child_started=false '
                                       'reason=ollama_slow_or_unavailable')
        raise _refusal('probe_unknown')


def register(ctx):
    ctx.register_delegation_provider(LocalWorkerLiveness())
