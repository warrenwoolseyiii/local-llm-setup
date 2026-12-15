import os.path
import sys
import unittest
from contextlib import nullcontext
from importlib import import_module
from types import MappingProxyType
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..',
                                'coding-env-setup', 'hermes-setup'))

AdmissionCoordinator = import_module('busy_guard.admission').AdmissionCoordinator
evaluate_raw_binding = import_module('busy_guard.binding').evaluate_binding
_endpoint = import_module('busy_guard.probe')._endpoint


TAG = 'fixture:exact'
ORIGIN = 'http://127.0.0.1:19001'
CLEAR = {
    'no_managed_scope': True,
    'no_external_secret_sources': True,
    'no_scoped_env_override': True,
    'no_custom_credential_pool_ambiguity': True,
    'no_managed_worker_or_frozen_config': True,
}


def literal_parser(tag, current_provider, *, custom_ids):
    assert current_provider == ''
    assert type(custom_ids) is set and not custom_ids
    return '', tag


def evaluate_binding(raw, metadata=None, *, parser=literal_parser, builtin_alias_names=frozenset()):
    return evaluate_raw_binding(raw, metadata, parser=parser, builtin_alias_names=builtin_alias_names)


def config(**fields):
    return {'model': {'default': TAG, 'provider': 'custom',
                      'api_mode': 'chat_completions', 'base_url': ORIGIN + '/v1',
                      **fields}}


class BindingTests(unittest.TestCase):
    def assert_unknown(self, result, reason):
        self.assertEqual(result, {'status': 'unknown', 'model': None,
                                  'origin': None, 'reason': reason})

    def assert_candidate(self, result, tag=TAG, origin=ORIGIN):
        self.assertEqual(result, {'status': 'candidate', 'model': tag,
                                  'origin': origin, 'reason': 'local_snapshot'})

    def test_explicit_local_candidate_from_read_only_mappings(self):
        raw = config()
        raw['model'] = MappingProxyType(raw['model'])
        self.assert_candidate(evaluate_binding(MappingProxyType(raw), MappingProxyType(CLEAR)))

    def test_alternate_exact_tag_port_and_loopback_hosts(self):
        for origin in ('http://127.0.0.1:29002', 'http://127.0.0.1',
                       'http://[::1]:65535', 'http://[::1]'):
            with self.subTest(origin=origin):
                tag = 'Other.Model_2:Q4_K-M'
                self.assert_candidate(evaluate_binding(config(default=tag, base_url=origin + '/v1'),
                                                      CLEAR), tag, origin)

    def test_localhost_cannot_admit_across_distinct_loopback_listeners(self):
        localhost = 'http://localhost:19001'
        # The observer pins localhost to IPv4; a child client can choose IPv6.
        self.assertEqual(_endpoint(localhost), ('127.0.0.1', 19001))
        self.assertEqual(_endpoint('http://localhost'), ('127.0.0.1', 80))
        ipv4 = Mock(return_value=(dict(decision='CLEAR', reason='slot_available', active=0, total=1), 2.0))
        ipv6 = Mock()
        listeners = {('127.0.0.1', 19001): ipv4, ('::1', 19001): ipv6}
        observed = Mock(side_effect=lambda tag, origin, *_: listeners[_endpoint(origin)](tag))
        raw = config(base_url=localhost + '/v1')
        binding = evaluate_binding(raw, CLEAR)
        result = AdmissionCoordinator(capture_identity=lambda: True, metadata=lambda *_: binding,
                                      observe=observed, audit=lambda *_: True, clock=lambda: 1.0).assess()
        if result['decision'] == 'CLEAR':
            listeners[('::1', 19001)]('synthetic-task-payload')
        self.assertEqual((result['decision'], result['reason']), ('UNKNOWN', 'binding_unavailable'))
        observed.assert_not_called()
        ipv4.assert_not_called()
        ipv6.assert_not_called()
        self.assert_unknown(binding, 'invalid_base_url')
        self.assert_unknown(evaluate_binding(config(base_url='http://localhost/v1'), CLEAR),
                            'invalid_base_url')

    def test_missing_and_malformed_metadata(self):
        self.assert_unknown(evaluate_binding(config()), 'invalid_metadata')
        for key in CLEAR:
            missing = dict(CLEAR)
            del missing[key]
            with self.subTest(missing=key):
                self.assert_unknown(evaluate_binding(config(), missing), 'invalid_metadata')
            for value in (None, 1, 0, 'true', [], {}):
                with self.subTest(key=key, value=value):
                    self.assert_unknown(evaluate_binding(config(), dict(CLEAR, **{key: value})),
                                        'invalid_metadata')
        for metadata in (True, [], dict(CLEAR, unsupported_flag=True)):
            with self.subTest(metadata=metadata):
                self.assert_unknown(evaluate_binding(config(), metadata), 'invalid_metadata')

    def test_every_metadata_confirmation_is_required(self):
        for key, reason in (
                ('no_managed_scope', 'managed_scope_unconfirmed'),
                ('no_external_secret_sources', 'external_secret_sources_unconfirmed'),
                ('no_scoped_env_override', 'scoped_env_override_unconfirmed'),
                ('no_custom_credential_pool_ambiguity', 'custom_credential_pool_unconfirmed'),
                ('no_managed_worker_or_frozen_config', 'managed_worker_or_frozen_config_unconfirmed')):
            with self.subTest(key=key):
                self.assert_unknown(evaluate_binding(config(), dict(CLEAR, **{key: False})), reason)

    def test_alias_collision_in_either_scope(self):
        for key in (TAG, TAG.upper()):
            for raw in (dict(config(), model_aliases={key: 'other:tag', 'short': TAG}),
                        config(aliases={key: 'other:tag', 'short': TAG})):
                with self.subTest(raw=raw):
                    self.assert_unknown(evaluate_binding(raw, CLEAR), 'model_alias_collision')

    def test_missing_or_unavailable_parser_evidence(self):
        self.assert_unknown(evaluate_raw_binding(config(), CLEAR), 'route_parser_unconfirmed')
        for parser in (None, '', object()):
            with self.subTest(parser=parser):
                self.assert_unknown(evaluate_binding(config(), CLEAR, parser=parser),
                                    'route_parser_unconfirmed')

    def test_parser_receives_literal_tag_and_explicit_empty_custom_ids(self):
        tag = 'Fixture:Exact'
        parser = Mock(side_effect=literal_parser)
        self.assert_candidate(evaluate_binding(config(default=tag), CLEAR, parser=parser), tag)
        parser.assert_called_once_with(tag, '', custom_ids=set())

    def test_qualified_or_rewritten_parser_output_is_redacted(self):
        secret = 'synthetic-parser-secret'
        for tag, parsed in (('openrouter:latest', ('openrouter', 'latest')),
                            ('GLM:Fake', ('zai', 'Fake')),
                            ('custom:fake', ('custom', 'fake')),
                            (TAG, ('custom', TAG)), (TAG, ('', TAG.upper())),
                            (TAG, ('', secret))):
            with self.subTest(tag=tag, parsed=parsed):
                parser = Mock(return_value=parsed)
                result = evaluate_binding(config(default=tag), CLEAR, parser=parser)
                parser.assert_called_once_with(tag, '', custom_ids=set())
                self.assert_unknown(result, 'route_parser_mismatch')
                for text in (tag, ORIGIN, secret):
                    self.assertNotIn(text, repr(result))

    def test_malformed_or_throwing_parser_is_redacted(self):
        secret = 'synthetic-parser-secret'
        for parser in (Mock(side_effect=RuntimeError(secret)), Mock(return_value=None),
                       Mock(return_value=['', TAG]), Mock(return_value=('',)),
                       Mock(return_value=('', TAG, secret)), Mock(return_value=(None, TAG)),
                       Mock(return_value=('', 1))):
            with self.subTest(parser=parser):
                result = evaluate_binding(config(), CLEAR, parser=parser)
                self.assert_unknown(result, 'route_parser_unconfirmed')
                for text in (TAG, ORIGIN, secret):
                    self.assertNotIn(text, repr(result))

    def test_built_in_alias_collision_and_nonmatching_names(self):
        for tag, key in ((TAG, TAG), ('Fixture:Exact', TAG), ('Fixture:Exact', 'Fixture:Exact')):
            with self.subTest(tag=tag, key=key):
                self.assert_unknown(evaluate_binding(config(default=tag), CLEAR,
                                                     builtin_alias_names=frozenset({key})),
                                    'builtin_alias_collision')
        self.assert_candidate(evaluate_binding(config(), CLEAR, builtin_alias_names={'other:tag'}))

    def test_inaccessible_or_malformed_built_in_alias_names(self):
        self.assert_unknown(evaluate_raw_binding(config(), CLEAR, parser=literal_parser),
                            'builtin_aliases_unconfirmed')
        for names in (None, [], {'short': 'synthetic-secret'}, 'short', frozenset({1}),
                      {'${DYNAMIC}'}, {''}, {'short', 'SHORT'}):
            with self.subTest(names=names):
                self.assert_unknown(evaluate_binding(config(), CLEAR, builtin_alias_names=names),
                                    'builtin_aliases_unconfirmed')

    def test_installed_hermes_parser_with_synthetic_inputs(self):
        try:
            catalog = import_module('hermes_cli.models_catalog_static')
        except ModuleNotFoundError as exc:
            if exc.name == 'hermes_cli':
                self.skipTest('Hermes parser runtime unavailable')
            if exc.name != 'hermes_cli.models_catalog_static':
                raise
            catalog = None
        aliases = getattr(catalog, '_PROVIDER_ALIASES', None)
        # Recent Hermes versions consult the bound profile's provider registry
        # on import and for non-alias provider names, independently of custom_ids.
        plugin_aliases = (patch.object(type(aliases), '_plugin_aliases', return_value={})
                          if hasattr(type(aliases), '_plugin_aliases') else nullcontext())
        with plugin_aliases:
            try:
                parser = import_module('hermes_cli.models').parse_model_input
            except ModuleNotFoundError as exc:
                if exc.name in {'hermes_cli', 'hermes_cli.models'}:
                    self.skipTest('Hermes parser runtime unavailable')
                raise
            for tag, expected in ((TAG, ('', TAG)), ('Fixture:Exact', ('', 'Fixture:Exact')),
                                  ('openrouter:latest', ('openrouter', 'latest')),
                                  ('OpenRouter:Latest', ('openrouter', 'Latest')),
                                  ('glm:fake', ('zai', 'fake')), ('FW:Fake', ('fireworks', 'Fake')),
                                  ('custom:fake', ('custom', 'fake')),
                                  ('Custom:Fake', ('custom', 'Fake'))):
                with self.subTest(tag=tag):
                    self.assertEqual(parser(tag, '', custom_ids=set()), expected)
                    result = evaluate_binding(config(default=tag), CLEAR, parser=parser)
                    if expected == ('', tag):
                        self.assert_candidate(result, tag)
                    else:
                        self.assert_unknown(result, 'route_parser_mismatch')

    def test_empty_and_unrelated_literal_aliases(self):
        raw = dict(config(aliases={'short': TAG}), model_aliases={})
        self.assert_candidate(evaluate_binding(raw, CLEAR))
        raw['model_aliases']['alternate'] = 'another/provider:tag'
        self.assert_candidate(evaluate_binding(raw, CLEAR))

    def test_malformed_or_dynamic_alias_map_in_either_scope(self):
        for aliases in (None, [], 'alias', {1: TAG}, {'': TAG}, {'${ALIAS}': TAG},
                        {'other': ''}, {'other': ['other:tag']}, {'other': '${TAG}'},
                        {'short': TAG, 'SHORT': 'other:tag'}):
            for raw in (dict(config(), model_aliases=aliases), config(aliases=aliases)):
                with self.subTest(raw=raw):
                    self.assert_unknown(evaluate_binding(raw, CLEAR), 'invalid_alias_map')

    def test_requires_explicit_exact_provider_and_transport(self):
        for field, values in (
                ('provider', ('copilot', 'ollama', 'Custom', '${PROVIDER}', None, True)),
                ('api_mode', ('responses', 'Chat_Completions', '${MODE}', None, 1))):
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assert_unknown(evaluate_binding(config(**{field: value}), CLEAR),
                                        'unsupported_provider_or_transport')
            raw = config()
            del raw['model'][field]
            self.assert_unknown(evaluate_binding(raw, CLEAR), 'unsupported_provider_or_transport')

    def test_alternate_names_and_flattened_model_fields_are_ambiguous(self):
        for key in ('model', 'name', 'model_name', 'model-name', 'default_model', 'model_id'):
            for value in ('other:tag', TAG, None):
                with self.subTest(key=key, value=value):
                    self.assert_unknown(evaluate_binding(config(**{key: value}), CLEAR),
                                        'ambiguous_model_fields')
        for key in ('model_name', 'model-name', 'default_model', 'model_id', 'model.default',
                    'model.provider', 'model.base_url'):
            with self.subTest(key=key):
                self.assert_unknown(evaluate_binding(dict(config(), **{key: 'other:tag'}), CLEAR),
                                    'ambiguous_model_fields')

    def test_absent_or_exact_empty_list_fallback_only(self):
        self.assert_candidate(evaluate_binding(config(), CLEAR))
        self.assert_candidate(evaluate_binding(dict(config(), fallback_providers=[]), CLEAR))
        for value in ([{'provider': 'copilot'}], ['custom'], None, (), {}, '', False):
            with self.subTest(value=value):
                self.assert_unknown(evaluate_binding(dict(config(), fallback_providers=value), CLEAR),
                                    'unsupported_fallback_providers')

    def test_malformed_config_and_model(self):
        for raw in (None, [], 'fixture:exact', {1: TAG}):
            with self.subTest(raw=raw):
                self.assert_unknown(evaluate_binding(raw, CLEAR), 'invalid_config')
        for raw in ({}, {'model': TAG}, {'model': None}, {'model': []}, {'model': {1: TAG}}):
            with self.subTest(raw=raw):
                self.assert_unknown(evaluate_binding(raw, CLEAR), 'invalid_model_config')
        raw = config()
        del raw['model']['default']
        self.assert_unknown(evaluate_binding(raw, CLEAR), 'invalid_model_tag')

    def test_nonliteral_unqualified_or_cloud_tags_rejected(self):
        parser = Mock(side_effect=AssertionError('invalid tag must not reach parser'))
        for tag in ('fixture', ':tag', 'fixture:', 'custom:fixture:tag', 'ollama/fixture:tag',
                    'fixture:ta/g', 'fixture:ta\\g', 'fixture:tag\n', 'fixture :tag',
                    'fixture:\u00a0tag', 'fixture:${TAG}', '${MODEL}:tag', 'fixture:%TAG%',
                    'fixture:{{tag}}', 'fixture:tag@custom', 'fixture:cloud', 'fixture:Q4-CLOUD',
                    'fixture-cloud', False, None):
            with self.subTest(tag=tag):
                self.assert_unknown(evaluate_binding(config(default=tag), CLEAR, parser=parser),
                                    'invalid_model_tag')
        parser.assert_not_called()

    def test_endpoint_parser_rejects_unsafe_or_nonbare_urls(self):
        for url in (ORIGIN, ORIGIN + '/v1/', ORIGIN + '/v1/v1', ORIGIN + '//v1',
                    ORIGIN + '/prefix/v1', ORIGIN + '/?route=/v1', ORIGIN + '/#route=/v1',
                    ORIGIN + '/v1?q=secret', ORIGIN + '/v1#secret', ORIGIN + '/%76%31',
                    ORIGIN + '/v1\n', 'http://user:pass@localhost/v1', 'https://localhost/v1',
                    'http://localhost.evil.invalid/v1', 'http://localhost:0/v1',
                    'http://localhost:65536/v1', 'http://localhost:019001/v1',
                    'http://[::1%25zone]/v1', 'http://127.0.0.2/v1',
                    'http://127.1/v1', 'http://127.0.0.1:019001/v1', 'http://[::1]:65536/v1',
                    'http://[0:0:0:0:0:0:0:1]/v1', 'http://[::ffff:127.0.0.1]/v1',
                    'http://2130706433/v1', 'http://${HOST}/v1', 'http://localhost:${PORT}/v1',
                    '${BASE}/v1', None, 19001):
            with self.subTest(url=url):
                self.assert_unknown(evaluate_binding(config(base_url=url), CLEAR), 'invalid_base_url')

    def test_unrelated_copilot_credentials_ignored_and_unknowns_never_echo_inputs(self):
        secret = 'synthetic-secret-do-not-echo'
        unsafe_url = 'http://user:' + secret + '@localhost/v1'
        raw = dict(config(), providers={'copilot': {'api_key': secret}}, copilot_token=secret)
        self.assert_candidate(evaluate_binding(raw, CLEAR))
        result = evaluate_binding(dict(raw, **config(base_url=unsafe_url)), CLEAR)
        self.assert_unknown(result, 'invalid_base_url')
        for text in (secret, unsafe_url, TAG, 'localhost'):
            self.assertNotIn(text, repr(result))
