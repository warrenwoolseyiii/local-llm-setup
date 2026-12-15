import os.path
import socket
import sys
import unittest
from importlib import import_module
from unittest.mock import Mock, patch

PLUGIN_PARENT = os.path.join(os.path.dirname(__file__), '..', 'coding-env-setup', 'hermes-setup')
try:
    from hermes_yaml import safe_load

    with patch.object(sys, 'path', [PLUGIN_PARENT, *sys.path]):
        evaluate_binding = import_module('busy_guard.binding').evaluate_binding
        collect_metadata = import_module('busy_guard.metadata').collect_metadata
except ModuleNotFoundError as exc:
    if exc.name not in {'hermes_yaml', 'ruamel', 'ruamel.yaml'}:
        raise
    raise unittest.SkipTest(f'Hermes YAML runtime unavailable: missing {exc.name}') from exc


SECRET = 'synthetic-credential-do-not-echo'
WINDOWS_KEYS = ('ProgramFiles(x86)', 'CommonProgramFiles(x86)', 'Synthetic Étiquette')
ORIGIN = 'http://127.0.0.1:19001'
CONFIG = b'''model:
  default: fixture:exact
  provider: custom
  api_mode: chat_completions
  base_url: http://127.0.0.1:19001/v1
'''
COPILOT = ('{"credential_pool":{"copilot":[{"token":"' + SECRET
           + '","base_url":"https://synthetic.invalid"}]}}').encode()
CLEAR = {
    'no_managed_scope': True,
    'no_external_secret_sources': True,
    'no_scoped_env_override': True,
    'no_custom_credential_pool_ambiguity': True,
    'no_managed_worker_or_frozen_config': True,
}


def collect(**overrides):
    inputs = dict(config_bytes=CONFIG, worker_env_bytes=b'', root_env_bytes=b'',
                  worker_auth_bytes=None, root_auth_bytes=COPILOT, process_env_keys=(),
                  managed_scope_absent=True, source_cache_clear=True,
                  frozen_scope_clear=True, parser=literal_parser, builtin_alias_names=frozenset())
    return collect_metadata(**dict(inputs, **overrides))


def literal_parser(tag, current_provider, *, custom_ids):
    assert current_provider == ''
    assert type(custom_ids) is set and not custom_ids
    return '', tag


class MetadataTests(unittest.TestCase):
    def assert_candidate(self, result):
        config, flags = result
        self.assertEqual(flags, CLEAR)
        self.assertTrue(all(type(flag) is bool for flag in flags.values()))
        self.assertEqual(evaluate_binding(config, flags, parser=literal_parser,
                                          builtin_alias_names=frozenset()), {
            'status': 'candidate', 'model': 'fixture:exact', 'origin': ORIGIN,
            'reason': 'local_snapshot',
        })
        return config

    def assert_unconfirmed(self, result, flag, reason):
        config, flags = result
        self.assertEqual(flags, dict(CLEAR, **{flag: False}))
        self.assertEqual(evaluate_binding(config, flags), {
            'status': 'unknown', 'model': None, 'origin': None, 'reason': reason,
        })
        for text in (SECRET, 'fixture:exact', ORIGIN):
            self.assertNotIn(text, repr(result))

    def assert_failure(self, result, reason):
        self.assertEqual(result, {'reason': reason})
        self.assertNotIn(SECRET, repr(result))
        self.assertEqual(evaluate_binding(None)['status'], 'unknown')

    def test_candidate_with_absent_fallback_and_unrelated_auth(self):
        result = collect(config_bytes=CONFIG + b'copilot_token: ' + SECRET.encode() + b'\n')
        self.assertEqual(set(self.assert_candidate(result)), {'model'})
        self.assertNotIn(SECRET, repr(result))
        self.assertNotIn('synthetic.invalid', repr(result))

    def test_collector_forwards_evidence_without_returning_it(self):
        parser = Mock(side_effect=literal_parser)
        result = collect(parser=parser, builtin_alias_names={'unrelated'})
        parser.assert_called_once_with('fixture:exact', '', custom_ids=set())
        self.assertEqual(set(self.assert_candidate(result)), {'model'})
        self.assertNotIn('unrelated', repr(result))

    def test_localhost_returns_only_redacted_failure_without_network(self):
        data = CONFIG.replace(b'127.0.0.1', b'localhost')
        data += b'copilot_token: ' + SECRET.encode() + b'\n'
        with (patch.object(socket, 'getaddrinfo', side_effect=AssertionError) as resolve,
              patch.object(socket.socket, 'connect', side_effect=AssertionError) as connect,
              patch.object(socket.socket, 'connect_ex', side_effect=AssertionError) as connect_ex):
            result = collect(config_bytes=data)
        for operation in (resolve, connect, connect_ex):
            operation.assert_not_called()
        self.assert_failure(result, 'invalid_base_url')
        for text in ('localhost', '/v1', 'fixture:exact'):
            self.assertNotIn(text, repr(result))

    def test_missing_bad_or_conflicting_evidence_returns_reason_only(self):
        qualified = CONFIG.replace(b'fixture:exact', b'openrouter:latest')
        for overrides, reason in (
                ({'parser': None}, 'route_parser_unconfirmed'),
                ({'parser': Mock(side_effect=RuntimeError(SECRET))}, 'route_parser_unconfirmed'),
                ({'parser': Mock(return_value=('', SECRET))}, 'route_parser_mismatch'),
                ({'config_bytes': qualified, 'parser': Mock(return_value=('openrouter', 'latest'))},
                 'route_parser_mismatch'),
                ({'builtin_alias_names': None}, 'builtin_aliases_unconfirmed'),
                ({'builtin_alias_names': {'short': SECRET}}, 'builtin_aliases_unconfirmed'),
                ({'builtin_alias_names': {'fixture:exact'}}, 'builtin_alias_collision'),
                ({'config_bytes': CONFIG + b'model_aliases: {fixture:exact: other:tag}\n'},
                 'model_alias_collision')):
            with self.subTest(reason=reason):
                result = collect(**overrides)
                self.assert_failure(result, reason)
                for text in ('fixture:exact', 'openrouter:latest', ORIGIN):
                    self.assertNotIn(text, repr(result))

    def test_candidate_ignores_known_route_inert_sections(self):
        sections = (
            ('_config_version', '"%s"'),
            ('_default_plugins_installed', '[%s]'),
            ('agent', '{token: %s}'),
            ('approvals', '{token: %s}'),
            ('delegation', '{token: %s}'),
            ('platform_toolsets', '[%s]'),
            ('plugins', '{token: %s}'),
        )
        sentinels = {key: f'{SECRET}-{key}' for key, _ in sections}
        result = collect(config_bytes=CONFIG + ''.join(
            f'{key}: {shape % sentinels[key]}\n' for key, shape in sections).encode())
        self.assertIsInstance(result, tuple)
        self.assertEqual(set(self.assert_candidate(result)), {'model'})
        for sentinel in sentinels.values():
            self.assertNotIn(sentinel, repr(result))

    def test_provider_sections_and_unknown_keys_remain_unconfirmed(self):
        for key in ('providers', 'custom_providers', 'new_config_field'):
            for value in (b'null', b'false', b'[]', b'{}', b'{token: ' + SECRET.encode() + b'}'):
                with self.subTest(key=key, value=value):
                    result = collect(config_bytes=CONFIG + key.encode() + b': ' + value + b'\n')
                    self.assert_failure(result, 'unconfirmed_config_fields')

    def test_empty_fallback_and_literal_aliases_omitted_after_validation(self):
        config = self.assert_candidate(collect(config_bytes=CONFIG + b'''
  aliases: {short: fixture:exact}
model_aliases: {other: fixture:exact}
fallback_providers: []
'''))
        self.assertEqual(set(config), {'model'})
        self.assertNotIn('aliases', config['model'])

    def test_candidate_omits_nonmatching_alias_names_and_targets(self):
        result = collect(config_bytes=CONFIG + (
            f'  aliases: {{nested-canary: {SECRET}-nested}}\n'
            f'model_aliases: {{top-canary: {SECRET}-top}}\n').encode())
        self.assertEqual(self.assert_candidate(result), {'model': {
            'default': 'fixture:exact', 'provider': 'custom',
            'api_mode': 'chat_completions', 'base_url': ORIGIN + '/v1',
        }})
        for text in (SECRET, 'nested-canary', 'top-canary'):
            self.assertNotIn(text, repr(result))

    def test_aliases_are_validated_in_both_locations_before_redaction(self):
        for field in ('  aliases', 'model_aliases'):
            for value, reason in (
                    (f'{{FIXTURE:EXACT: {SECRET}}}', 'model_alias_collision'),
                    (f'{{short: "{SECRET}?"}}', 'invalid_alias_map'),
                    (f'{{short: {SECRET}, SHORT: other:tag}}', 'invalid_alias_map')):
                with self.subTest(field=field, value=value):
                    self.assert_failure(collect(config_bytes=CONFIG + f'{field}: {value}\n'.encode()),
                                        reason)

    def test_empty_custom_lists_and_absent_auth_are_clear(self):
        self.assert_candidate(collect(worker_auth_bytes=b'{"credential_pool":{"custom":[],"custom:fixture":[]}}',
                                      root_auth_bytes=None))

    def test_custom_credential_pool_in_either_store(self):
        for field in ('worker_auth_bytes', 'root_auth_bytes'):
            for provider in ('custom', 'custom:fixture', 'CUSTOM:fixture'):
                for entries in ('["' + SECRET + '"]', '{}', 'null', 'false'):
                    with self.subTest(field=field, provider=provider):
                        auth = ('{"credential_pool":{"' + provider + '":' + entries + '}}').encode()
                        self.assert_unconfirmed(collect(**{field: auth}),
                                                'no_custom_credential_pool_ambiguity',
                                                'custom_credential_pool_unconfirmed')

    def test_malformed_auth_duplicate_json_and_unknown_auth(self):
        for field in ('worker_auth_bytes', 'root_auth_bytes'):
            for auth in (b'', b'[' + SECRET.encode(), b'null', b'{"credential_pool":null}',
                         b'{"credential_pool":{},"credential_pool":{}}',
                         b'{"other":{"token":1,"token":2}}', b'{"other":NaN}',
                         b'{"Credential_Pool":{}}', object()):
                with self.subTest(field=field):
                    self.assert_unconfirmed(collect(**{field: auth}),
                                            'no_custom_credential_pool_ambiguity',
                                            'custom_credential_pool_unconfirmed')

    def test_secret_config_presence_and_unconfirmed_cache(self):
        for overrides in ({'config_bytes': CONFIG + b'secrets: {sources: [' + SECRET.encode() + b']}\n'},
                          {'config_bytes': CONFIG + b'secret_sources: null\n'},
                          {'source_cache_clear': False}):
            self.assert_unconfirmed(collect(**overrides), 'no_external_secret_sources',
                                    'external_secret_sources_unconfirmed')

    def test_override_names_in_all_three_scopes(self):
        for key in ('CUSTOM_BASE_URL', 'OPENROUTER_BASE_URL', 'HERMES_INFERENCE_PROVIDER'):
            for field in ('worker_env_bytes', 'root_env_bytes', 'process_env_keys'):
                with self.subTest(key=key, field=field):
                    value = ((key.lower(),) if field == 'process_env_keys' else
                             (' export ' + key + ' = "' + SECRET + '" # comment\r\n').encode())
                    self.assert_unconfirmed(collect(**{field: value}), 'no_scoped_env_override',
                                            'scoped_env_override_unconfirmed')

    def test_proxy_key_presence_in_all_three_scopes_even_with_no_proxy(self):
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
            for key in (name, name.lower()):
                for no_proxy in (False, True):
                    keys = (key, 'NO_PROXY') if no_proxy else (key,)
                    with self.subTest(key=key, field='process_env_keys', no_proxy=no_proxy):
                        self.assert_unconfirmed(collect(process_env_keys=keys),
                                                'no_scoped_env_override', 'scoped_env_override_unconfirmed')
                    for field in ('worker_env_bytes', 'root_env_bytes'):
                        for value in ('', SECRET):
                            with self.subTest(key=key, field=field, no_proxy=no_proxy, empty=not value):
                                env = f'{key}={value}\n' + ('NO_PROXY=127.0.0.1\n' if no_proxy else '')
                                self.assert_unconfirmed(collect(**{field: env.encode()}),
                                                        'no_scoped_env_override', 'scoped_env_override_unconfirmed')

    def test_no_proxy_alone_is_harmless_and_not_retained(self):
        for key in ('NO_PROXY', 'no_proxy'):
            for field in ('worker_env_bytes', 'root_env_bytes', 'process_env_keys'):
                with self.subTest(key=key, field=field):
                    data = (key,) if field == 'process_env_keys' else f'{key}={SECRET}\n'.encode()
                    result = collect(**{field: data})
                    self.assert_candidate(result)
                    self.assertNotIn(key, repr(result))
                    self.assertNotIn(SECRET, repr(result))

    def test_config_selector_presence_in_all_three_scopes(self):
        for name in ('HERMES_IGNORE_USER_CONFIG', 'HERMES_CONFIG_BACKEND', 'HERMES_MANAGED_DIR'):
            for key in (name, name.lower()):
                with self.subTest(key=key, field='process_env_keys'):
                    self.assert_unconfirmed(collect(process_env_keys=(key,)),
                                            'no_scoped_env_override', 'scoped_env_override_unconfirmed')
                for field in ('worker_env_bytes', 'root_env_bytes'):
                    for value in ('', 'false', SECRET):
                        with self.subTest(key=key, field=field, empty=not value):
                            result = collect(**{field: f'{key}={value}\n'.encode()})
                            self.assert_unconfirmed(result, 'no_scoped_env_override',
                                                    'scoped_env_override_unconfirmed')

    def test_windows_process_names_allow_a_redacted_candidate(self):
        result = collect(process_env_keys=WINDOWS_KEYS)
        self.assert_candidate(result)
        for name in WINDOWS_KEYS:
            self.assertNotIn(name, repr(result))

    def test_windows_process_names_do_not_mask_case_insensitive_overrides(self):
        for name in ('HtTp_PrOxY', 'Hermes_Ignore_User_Config', 'Hermes_Config_Backend',
                     'Hermes_Managed_Dir'):
            for key in (name, name.upper(), name.lower()):
                with self.subTest(key=key):
                    self.assert_unconfirmed(collect(process_env_keys=(*WINDOWS_KEYS, key)),
                                            'no_scoped_env_override', 'scoped_env_override_unconfirmed')

    def test_malformed_process_names_and_custom_mapping_are_refused(self):
        for name in ('', 'BAD\x00KEY', 'BAD=KEY', 'BAD\tKEY', 'BAD\x7fKEY',
                     'BAD\x85KEY', 'X' * 32768, 1, type('Str', (str,), {})('KEY')):
            self.assert_unconfirmed(collect(process_env_keys=(name,)),
                                    'no_scoped_env_override', 'scoped_env_override_unconfirmed')
        forbidden = Mock(side_effect=AssertionError(SECRET))
        self.addCleanup(forbidden.assert_not_called)
        mapping = type('KeysOnlyTrap', (dict,), dict.fromkeys(
            ('__iter__', '__getitem__', 'get', 'items', 'keys', 'values'), forbidden))
        self.assert_unconfirmed(collect(process_env_keys=mapping.fromkeys(WINDOWS_KEYS, SECRET)),
                                'no_scoped_env_override', 'scoped_env_override_unconfirmed')

    def test_dotenv_only_checks_names_not_values_or_comments(self):
        result = collect(worker_env_bytes=b'# CUSTOM_BASE_URL\r\nTOKEN=OPENROUTER_BASE_URL\r\n'
                                          b"OTHER='" + SECRET.encode() + b" # data'\r\n")
        self.assert_candidate(result)
        self.assertNotIn(SECRET, repr(result))

    def test_malformed_dotenv_and_unknown_env_inputs(self):
        for env in (None, '', b'TOKEN', b'TOKEN="' + SECRET.encode(), b'TOKEN=\\\nCUSTOM_BASE_URL=x',
                    *(f'{name}=synthetic'.encode() for name in WINDOWS_KEYS), 'Étiquette=x'.encode(),
                    b'TOKEN=one\rCUSTOM_BASE_URL=x', b'TOKEN="x"junk', b'\xff'):
            for field in ('worker_env_bytes', 'root_env_bytes'):
                self.assert_unconfirmed(collect(**{field: env}), 'no_scoped_env_override',
                                        'scoped_env_override_unconfirmed')
        for keys in (None, 'CUSTOM_BASE_URL', {'TOKEN': SECRET}, ('TOKEN=value',), (1,)):
            self.assert_unconfirmed(collect(process_env_keys=keys), 'no_scoped_env_override',
                                    'scoped_env_override_unconfirmed')

    def test_managed_and_frozen_facts_and_strict_boolean_types(self):
        for field, flag, reason in (
                ('managed_scope_absent', 'no_managed_scope', 'managed_scope_unconfirmed'),
                ('frozen_scope_clear', 'no_managed_worker_or_frozen_config',
                 'managed_worker_or_frozen_config_unconfirmed')):
            self.assert_unconfirmed(collect(**{field: False}), flag, reason)
        for field in ('managed_scope_absent', 'source_cache_clear', 'frozen_scope_clear'):
            for value in (None, 1, 0, 'true', [], {}):
                with self.subTest(field=field, value=value):
                    self.assert_failure(collect(**{field: value}), 'invalid_confirmations')

    def test_missing_duplicate_unsafe_and_ambiguous_yaml(self):
        for config in (None, '', b'', b'\xff', b'null\n', b'[]\n',
                       b'model: [\n', CONFIG + b'model: {}\n',
                       CONFIG + b'  default: other:tag\n',
                       CONFIG + b'copilot_token: !!python/object/apply:builtins.str [' + SECRET.encode() + b']\n',
                       CONFIG + b'---\n{}\n'):
            self.assert_failure(collect(config_bytes=config), 'invalid_config')
        for config in (b'{}', b'model: null', b'model: []'):
            self.assert_failure(collect(config_bytes=config), 'invalid_model_config')

    def test_scanner_rejects_references_and_merges_before_construction(self):
        with patch('busy_guard.metadata.safe_load') as construct:
            for config in (CONFIG + b'copilot_token: &anchor literal\n',
                           CONFIG + b'copilot_token: *missing\n',
                           CONFIG + b'copilot_token: &anchor literal\nother: *anchor\n',
                           CONFIG + b'<<: {model: {}}\n',
                           CONFIG + b'copilot_token: {"<<": {model: {}}}\n',
                           CONFIG + b'copilot_token: { !!merge hidden: {model: {}} }\n',
                           CONFIG + b'copilot_token: { !<tag:yaml.org,2002:merge> hidden: {} }\n',
                           b'%TAG !m! tag:yaml.org,2002:\n---\n' + CONFIG
                           + b'copilot_token: { !m!merge hidden: {} }\n'):
                self.assert_failure(collect(config_bytes=config), 'invalid_config')
            construct.assert_not_called()

    def test_hermes_yaml_11_semantics(self):
        self.assertIs(safe_load('value: yes')['value'], True)
        self.assert_failure(collect(config_bytes=CONFIG + b'model_aliases: {yes: fixture:exact}\n'),
                            'invalid_alias_map')

    def test_conflicting_model_keys_preserved_as_redacted_presence(self):
        for key in ('model_name', 'model-name', 'default_model', 'model_id', 'model.default'):
            result = collect(config_bytes=CONFIG + key.encode() + b': ' + SECRET.encode() + b'\n')
            config, flags = result
            self.assertIn(key, config)
            self.assertEqual(evaluate_binding(config, flags)['reason'], 'ambiguous_model_fields')
            self.assertNotIn(SECRET, repr(result))

    def test_unsupported_routes_and_secret_bearing_fields_do_not_escape(self):
        for config, reason in (
                (CONFIG + b'  api_key: ' + SECRET.encode() + b'\n', 'ambiguous_model_fields'),
                (CONFIG + b'fallback_providers: [{api_key: ' + SECRET.encode() + b'}]\n',
                 'unsupported_fallback_providers'),
                (CONFIG + b'model_aliases: {x: "' + SECRET.encode() + b'/bad?"}\n', 'invalid_alias_map'),
                (CONFIG.replace(b'127.0.0.1:19001', b'user:' + SECRET.encode() + b'@localhost'),
                 'invalid_base_url'),
                (CONFIG + b'custom_providers: []\n', 'unconfirmed_config_fields')):
            self.assert_failure(collect(config_bytes=config), reason)

    def test_false_confirmation_does_not_hide_rejected_route_fields(self):
        config = CONFIG.replace(b'fixture:exact', SECRET.encode() + b':tag')
        config += b'  aliases: {x: "' + SECRET.encode() + b'/bad?"}\n'
        self.assert_failure(collect(config_bytes=config, managed_scope_absent=False),
                            'invalid_alias_map')

    def test_ambiguous_dotted_key_does_not_echo_user_controlled_suffix(self):
        result = collect(config_bytes=CONFIG + b'model.' + SECRET.encode() + b': data\n')
        config, flags = result
        self.assertEqual(evaluate_binding(config, flags)['reason'], 'ambiguous_model_fields')
        self.assertNotIn(SECRET, repr(result))
