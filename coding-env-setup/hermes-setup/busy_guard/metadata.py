"""Convert caller-supplied bytes and facts into a redacted binding snapshot.

This module does not read profiles, files, or ambient environment variables.
A candidate is not a guarantee of how Hermes will resolve a route.
"""
import json
import re
import warnings

from hermes_yaml import safe_load
from ruamel.yaml import YAML
from ruamel.yaml.tokens import AliasToken, AnchorToken, DirectiveToken, ScalarToken, TagToken

from .binding import _ALTERNATE_NAMES, _CONFIRMATIONS, _MODEL_KEYS, evaluate_binding
from .runtime_context import _valid_process_env_name


_SECRET_CONFIG = frozenset({'secrets', 'secret_sources'})
_ROUTE_CONFIG = frozenset({'model', 'model_aliases', 'fallback_providers'})
# Allow these exact top-level names without copying their values into the snapshot.
_IGNORED_CONFIG = frozenset({
    '_config_version', '_default_plugins_installed', 'agent', 'approvals',
    'copilot_token', 'delegation', 'platform_toolsets', 'plugins',
})
_DOTTED_FIELDS = frozenset('model.' + key for key in _MODEL_KEYS)
# Key presence alone cannot establish a direct transport or local config.
# In particular, NO_PROXY cannot establish a bypass without its value.
_OVERRIDE_NAMES = frozenset({
    'CUSTOM_BASE_URL', 'OPENROUTER_BASE_URL', 'HERMES_INFERENCE_PROVIDER',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY',
    'HERMES_IGNORE_USER_CONFIG', 'HERMES_CONFIG_BACKEND', 'HERMES_MANAGED_DIR',
})
_ENV_NAME = r'[A-Za-z_][A-Za-z0-9_]*'
_ENV_LINE = re.compile(rf'[ \t]*(?:export[ \t]+)?({_ENV_NAME})[ \t]*=(.*)')
_ENV_VALUE = re.compile(r'''[ \t]*(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')[ \t]*(?:#.*)?''')
_ENV_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]')


def _string_dict(value):
    return type(value) is dict and all(type(key) is str for key in value)


def _load_config(data):
    if type(data) is not bytes:
        return None
    try:
        # Parser diagnostics may include source excerpts. Do not emit them.
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            text = data.decode('utf-8-sig')
            scanner = YAML(typ='safe', pure=True)
            scanner.version = (1, 1)
            for token in scanner.scan(text):
                if isinstance(token, (AnchorToken, AliasToken)):
                    return None
                if isinstance(token, ScalarToken) and token.value == '<<':
                    return None
                if isinstance(token, TagToken) and token.value[1] in (
                        'merge', 'tag:yaml.org,2002:merge'):
                    return None
                # Custom handles could disguise an explicit merge tag.
                if isinstance(token, DirectiveToken) and token.name == 'TAG':
                    return None
            return safe_load(text)
    except Exception:
        return None


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError


def _auth_clear(data):
    if data is None:  # Explicitly absent store, not an unreadable snapshot.
        return True
    if type(data) is not bytes:
        return False
    try:
        auth = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return False
    if not _string_dict(auth) or any(key.casefold() == 'credential_pool' and
                                     key != 'credential_pool' for key in auth):
        return False
    pool = auth.get('credential_pool', {})
    return _string_dict(pool) and all(
        type(entries) is list and not entries
        for key, entries in pool.items()
        if key.casefold() == 'custom' or key.casefold().startswith('custom:')
    )


def _dotenv_clear(data):
    if type(data) is not bytes:
        return False
    try:
        text = data.decode('utf-8-sig').replace('\r\n', '\n')
    except UnicodeError:
        return False
    if _ENV_CONTROL.search(text):
        return False
    # Accept only unambiguous single-line assignments. Never expand, retain,
    # or classify values; inspect quoting only to validate line boundaries.
    for line in text.split('\n'):
        stripped = line.lstrip(' \t')
        if not stripped or stripped.startswith('#'):
            continue
        match = _ENV_LINE.fullmatch(line)
        if not match or match[1].upper() in _OVERRIDE_NAMES:
            return False
        value = match[2].lstrip(' \t')
        if value.startswith(('"', "'")):
            if not _ENV_VALUE.fullmatch(value):
                return False
        elif not value.startswith('#'):
            value = re.split(r'[ \t]+#', value, maxsplit=1)[0]
            if any(char in value for char in ('\\', '"', "'")):
                return False
    return True


def _process_env_clear(keys):
    return type(keys) in (tuple, list, set, frozenset) and all(
        _valid_process_env_name(key) and key.upper() not in _OVERRIDE_NAMES
        for key in keys
    )


def _route_snapshot(config, *, parser, builtin_alias_names):
    """Keep only validated route literals or fixed, value-free conflict markers."""
    if not _string_dict(config):
        return {'reason': 'invalid_config'}
    model = config.get('model')
    if not _string_dict(model):
        return {'reason': 'invalid_model_config'}
    if model.keys() - _MODEL_KEYS:
        return {'reason': 'ambiguous_model_fields'}
    conflicts = {key: None for key in config.keys() & (_ALTERNATE_NAMES | _DOTTED_FIELDS)}
    if any(key.startswith('model.') and key not in _DOTTED_FIELDS for key in config):
        # Never copy an arbitrary dotted key: its suffix can contain a secret.
        conflicts['model.default'] = None
    if any(key not in _ROUTE_CONFIG | _SECRET_CONFIG | _IGNORED_CONFIG | _ALTERNATE_NAMES
           and not key.startswith('model.') for key in config):
        return {'reason': 'unconfirmed_config_fields'}
    if conflicts:
        return {'model': {}, **conflicts}
    route_input = {key: config[key] for key in _ROUTE_CONFIG if key in config}
    # Validate independently of caller confirmations. A false confirmation can
    # short-circuit evaluation before a malformed (possibly secret) field.
    result = evaluate_binding(route_input, dict.fromkeys(_CONFIRMATIONS, True),
                              parser=parser, builtin_alias_names=builtin_alias_names)
    if result['status'] != 'candidate':
        return {'reason': result['reason']}
    # Alias maps and fallbacks have been checked; neither is needed to
    # re-evaluate the selected route. Alias names and targets may be sensitive.
    return {'model': {key: model[key] for key in ('default', 'provider', 'api_mode', 'base_url')}}


def collect_metadata(*, config_bytes, worker_env_bytes, root_env_bytes,
                     worker_auth_bytes, root_auth_bytes, process_env_keys,
                     managed_scope_absent, source_cache_clear, frozen_scope_clear,
                     parser=None, builtin_alias_names=None):
    """Return ``(snapshot, confirmations)`` or a reason-only failure mapping.

    Confirmations must be literal booleans. Empty dotenv files are ``b''``;
    unknown dotenv files fail closed. An absent auth store is ``None``.
    Trusted parser and built-in alias keys are forwarded to ``evaluate_binding``
    and not retained. Route literals are omitted if any confirmation fails.
    """
    if any(type(fact) is not bool for fact in
           (managed_scope_absent, source_cache_clear, frozen_scope_clear)):
        return {'reason': 'invalid_confirmations'}
    config = _load_config(config_bytes)
    snapshot = _route_snapshot(config, parser=parser, builtin_alias_names=builtin_alias_names)
    if 'reason' in snapshot:
        return snapshot
    confirmations = {
        'no_managed_scope': managed_scope_absent,
        'no_external_secret_sources': source_cache_clear and not (_SECRET_CONFIG & config.keys()),
        'no_scoped_env_override': (_dotenv_clear(worker_env_bytes) and _dotenv_clear(root_env_bytes)
                                   and _process_env_clear(process_env_keys)),
        'no_custom_credential_pool_ambiguity': (_auth_clear(worker_auth_bytes)
                                                and _auth_clear(root_auth_bytes)),
        'no_managed_worker_or_frozen_config': frozen_scope_clear,
    }
    return (snapshot if all(confirmations.values()) else {}), confirmations
