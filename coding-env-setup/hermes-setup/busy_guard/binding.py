"""Evaluate a worker binding snapshot, not the route Hermes will actually use.

The caller supplies raw config data, sanitized confirmations, and trusted
parser and alias-name evidence. This module neither collects metadata nor
resolves a profile. Hermes can re-resolve the worker after this check.
"""
import re
from collections.abc import Mapping
from typing import TypeGuard

from .decision import _cloud_suffixed
from .probe import _endpoint


_PART = r'[A-Za-z0-9][A-Za-z0-9_.-]*'
_TAG = re.compile(rf'{_PART}:{_PART}')
_ALIAS_KEY = re.compile(rf'{_PART}(?::{_PART})?')
_ALIAS_TARGET = re.compile(rf'{_PART}(?:/{_PART})*(?::{_PART})?')
_MODEL_KEYS = frozenset({'default', 'provider', 'api_mode', 'base_url', 'aliases'})
_ALTERNATE_NAMES = frozenset({'model_name', 'model-name', 'default_model', 'model_id'})
_CONFIRMATIONS = {
    'no_managed_scope': 'managed_scope_unconfirmed',
    'no_external_secret_sources': 'external_secret_sources_unconfirmed',
    'no_scoped_env_override': 'scoped_env_override_unconfirmed',
    'no_custom_credential_pool_ambiguity': 'custom_credential_pool_unconfirmed',
    'no_managed_worker_or_frozen_config': 'managed_worker_or_frozen_config_unconfirmed',
}


def _unknown(reason):
    return {'status': 'unknown', 'model': None, 'origin': None, 'reason': reason}


def _string_keys(value: object) -> TypeGuard[Mapping[str, object]]:
    return isinstance(value, Mapping) and all(type(key) is str for key in value)


def _literal(pattern: re.Pattern[str], value: object) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _alias_names(aliases):
    # Only simple, literal alias-to-model mappings are supported. Do not try
    # to resolve aliases, including case variants or ambiguous duplicate keys.
    if not _string_keys(aliases):
        return None
    names = set()
    for key, value in aliases.items():
        if not _literal(_ALIAS_KEY, key) or not _literal(_ALIAS_TARGET, value):
            return None
        name = key.lower()
        if name in names:
            return None
        names.add(name)
    return names


def _builtin_alias_keys(names):
    # Accept only a materialized keys-only snapshot, not a mapping or an
    # arbitrary iterator. An explicit empty set is different from no evidence.
    if type(names) not in (set, frozenset):
        return None
    keys = frozenset(names)
    if any(not _literal(_ALIAS_KEY, key) for key in keys):
        return None
    if len({key.lower() for key in keys}) != len(keys):
        return None
    return keys


def evaluate_binding(raw_config, metadata=None, *, parser=None, builtin_alias_names=None):
    """Return a candidate or a redacted unknown using caller-supplied evidence.

    ``metadata`` must explicitly confirm all five ``no_*`` flags in
    ``_CONFIRMATIONS`` with actual booleans. False means not confirmed clear
    (including an unknown state). The pool flag concerns the custom route,
    not unrelated providers; the environment flag includes CUSTOM_BASE_URL.
    Only the literal model fields in ``_MODEL_KEYS`` are supported. Unrelated
    top-level provider credentials are not inspected.

    The caller must supply the running Hermes ``parse_model_input`` and a set
    or frozenset of keys only from its ``_BUILTIN_DIRECT_ALIASES``. Supply None
    when either source is unavailable. Neither is looked up here.
    """
    if (not _string_keys(metadata) or set(metadata) != _CONFIRMATIONS.keys()
            or any(type(metadata[key]) is not bool for key in _CONFIRMATIONS)):
        return _unknown('invalid_metadata')
    for key, reason in _CONFIRMATIONS.items():
        if not metadata[key]:
            return _unknown(reason)

    if not _string_keys(raw_config):
        return _unknown('invalid_config')
    model = raw_config.get('model')
    if not _string_keys(model):
        return _unknown('invalid_model_config')
    if (any(key not in _MODEL_KEYS for key in model)
            or any(key in _ALTERNATE_NAMES or key.startswith('model.') for key in raw_config)):
        return _unknown('ambiguous_model_fields')
    if 'fallback_providers' in raw_config:
        fallbacks = raw_config['fallback_providers']
        if type(fallbacks) is not list or fallbacks:
            return _unknown('unsupported_fallback_providers')

    provider, transport = model.get('provider'), model.get('api_mode')
    if (type(provider) is not str or provider != 'custom'
            or type(transport) is not str or transport != 'chat_completions'):
        return _unknown('unsupported_provider_or_transport')
    tag = model.get('default')
    if type(tag) is not str or _TAG.fullmatch(tag) is None or _cloud_suffixed(tag):
        return _unknown('invalid_model_tag')

    for scope, key in ((raw_config, 'model_aliases'), (model, 'aliases')):
        if key in scope:
            aliases = _alias_names(scope[key])
            if aliases is None:
                return _unknown('invalid_alias_map')
            if tag.lower() in aliases:
                return _unknown('model_alias_collision')

    base_url = model.get('base_url')
    if type(base_url) is not str or not base_url.endswith('/v1'):
        return _unknown('invalid_base_url')
    origin = base_url[:-3]
    # The observer pins localhost to IPv4, but Hermes can resolve it to IPv6.
    # Require a numeric host here; _endpoint validates the full origin syntax.
    if (not origin.startswith(('http://127.0.0.1', 'http://[::1]'))
            or _endpoint(origin) is None):
        return _unknown('invalid_base_url')

    if not callable(parser):
        return _unknown('route_parser_unconfirmed')
    alias_keys = _builtin_alias_keys(builtin_alias_names)
    if alias_keys is None:
        return _unknown('builtin_aliases_unconfirmed')
    # Startup also checks the lowercased input against the raw alias keys.
    if tag in alias_keys or tag.lower() in alias_keys:
        return _unknown('builtin_alias_collision')
    try:
        parsed = parser(tag, '', custom_ids=set())
    except Exception:
        return _unknown('route_parser_unconfirmed')
    if type(parsed) is not tuple or len(parsed) != 2 or any(type(part) is not str for part in parsed):
        return _unknown('route_parser_unconfirmed')
    if parsed != ('', tag):
        return _unknown('route_parser_mismatch')
    return {'status': 'candidate', 'model': tag, 'origin': origin, 'reason': 'local_snapshot'}
