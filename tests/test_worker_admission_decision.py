import sys
import unittest
from importlib import import_module
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
sys.path.insert(0, str(SETUP))
DIGEST = 'a' * 64
CLOUD_LOOKING_IDS = (
    'fixture-cloud', 'fixture-cloud:latest', 'fixture-cloud:tag',
    'fixture:cloud', 'fixture:tag-cloud',
    'Fixture-CLOUD:Latest', 'Fixture:CLOUD', 'Fixture:Tag-CLOUD',
)
LOCAL_LOOKING_IDS = ('qwen:tag', 'cloudy-model', 'fixture:cloudy', 'fixture-cloudish:tag')


def slots(*flags):
    return [{'id': i, 'is_processing': flag} for i, flag in enumerate(flags)]


class AdmissionDecision(unittest.TestCase):
    def setUp(self):
        self.m = import_module('busy_guard.decision')

    def check(self, target, ps, tags=None, slots=None):
        result = self.m.classify(target, ps, tags=tags, slots=slots)
        self.assertEqual(sorted(result), ['active', 'decision', 'reason', 'total'])
        return result

    def known(self, *names):
        return {'models': [{'name': name, 'digest': DIGEST} for name in names]}

    def local_tags(self, *names):
        return {'models': [{'name': name, 'digest': DIGEST, 'size': 10,
                            'details': {'format': 'gguf'}} for name in names]}

    def assert_unknown(self, result):
        self.assertEqual((result['decision'], result['active'], result['total']),
                         ('UNKNOWN', None, None))

    def test_invalid_target_values_are_unknown(self):
        for bad in (None, '', ' ', 'a b', 'x\ty', 5, ['t'], {'t': 1}):
            result = self.check(bad, self.known('t'), tags=self.local_tags('t'), slots=slots())
            self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                             ('UNKNOWN', 'invalid_target', None, None))

    def test_capacity_cases(self):
        cases = [
            (slots(False), 'CLEAR', 'slot_available', 0, 1),
            (slots(True), 'BUSY', 'all_slots_occupied', 1, 1),
            (slots(True, False), 'CLEAR', 'slot_available', 1, 2),
            (slots(True, True), 'BUSY', 'all_slots_occupied', 2, 2),
        ]
        for sample, decision, reason, active, total in cases:
            result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=sample)
            self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                             (decision, reason, active, total))
            self.assertIsInstance(result['active'], int)
            self.assertNotIsInstance(result['active'], bool)
            self.assertIsInstance(result['total'], int)

    def test_resident_requires_two_valid_matching_digests(self):
        valid = 'a' * 64
        for ps_digest, tags_digest in (({}, {}), ({'digest': valid}, {}), ({}, {'digest': valid}),
                                       ({'digest': valid}, {'digest': 'b' * 64}),
                                       ({'digest': 'x' * 64}, {'digest': 'x' * 64}),
                                       ({'digest': None}, {'digest': None})):
            for flag in (False, True):
                with self.subTest(ps_digest=ps_digest, tags_digest=tags_digest, flag=flag):
                    ps = {'models': [{'name': 'm', **ps_digest}]}
                    tags = self.local_tags('m')
                    del tags['models'][0]['digest']
                    tags['models'][0].update(tags_digest)
                    self.assert_unknown(self.check('m', ps, tags=tags, slots=slots(flag)))

    def test_active_count_ignores_phase_and_counters(self):
        sample = [
            {'id': 0, 'is_processing': True, 'phase': 'idle', 'id_task': 9, 'next_token': []},
            {'id': 1, 'is_processing': False, 'n_prompt_tokens_processed': 7, 'n_prompt_tokens': 9},
            {'id': 2, 'is_processing': True, 'next_token': [{'n_decoded': 3}], 'id_task': 4},
        ]
        result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=sample)
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('CLEAR', 'slot_available', 2, 3))

    def test_empty_slots_is_unknown(self):
        result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=[])
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'empty_slots', None, None))

    def test_missing_slots_for_resident_target_is_unknown(self):
        result = self.check('m', self.known('m'), tags=self.local_tags('m'))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_non_list_slots_is_unknown(self):
        result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots={'id': 0})
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_duplicate_slot_ids_are_unknown_without_partial_counts(self):
        sample = [{'id': 0, 'is_processing': True}, {'id': 0, 'is_processing': False}, {'id': 1, 'is_processing': False}]
        result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=sample)
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_bool_as_slot_id_is_unknown(self):
        result = self.check('m', self.known('m'), tags=self.local_tags('m'),
                            slots=[{'id': True, 'is_processing': True}])
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_negative_slot_id_is_unknown(self):
        result = self.check('m', self.known('m'), tags=self.local_tags('m'),
                            slots=[{'id': -1, 'is_processing': True}])
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_missing_or_invalid_is_processing_is_unknown(self):
        for bad in (
            [{'id': 1}],
            [{'id': 1, 'is_processing': 'yes'}],
            [{'id': 1, 'is_processing': 1}],
            [{'id': 1, 'is_processing': 0}],
            [{'id': 1, 'is_processing': None}],
            ['junk'],
        ):
            result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=bad)
            self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                             ('UNKNOWN', 'invalid_slots', None, None), bad)

    def test_mixed_valid_and_invalid_slots_are_unknown(self):
        sample = [{'id': 0, 'is_processing': False}, None, {'id': 1, 'is_processing': True}]
        result = self.check('m', self.known('m'), tags=self.local_tags('m'), slots=sample)
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'invalid_slots', None, None))

    def test_other_model_resident_is_unknown_even_with_slots(self):
        result = self.check('m', self.known('m', 'other'), tags=self.local_tags('m'), slots=slots(False))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'other_model_also_resident', None, None))

    def test_model_key_field_identifies_residency(self):
        result = self.check('m', {'models': [{'model': 'm', 'digest': DIGEST}]},
                            tags=self.local_tags('m'), slots=slots(True))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('BUSY', 'all_slots_occupied', 1, 1))

    def test_conflicting_ps_identifiers_are_unknown_at_any_capacity(self):
        for flag in (False, True):
            for other in ('other', 'm:latest', 'M'):
                with self.subTest(flag=flag, other=other):
                    ps = {'models': [{'name': 'm', 'model': other}]}
                    self.assert_unknown(self.check('m', ps, tags=self.local_tags('m'), slots=slots(flag)))

    def test_invalid_present_ps_identifiers_are_unknown(self):
        for entry in ({'name': 7, 'model': 'm'}, {'name': 'm', 'model': None},
                      {'name': 'm', 'model': ''}, {'name': 'm', 'model': 'bad id'}):
            with self.subTest(entry=entry):
                self.assert_unknown(self.check('m', {'models': [entry]},
                                               tags=self.local_tags('m'), slots=slots(False)))

    def test_matching_ps_identifiers_and_local_tags_allow_resident_target(self):
        ps = {'models': [{'name': 'm', 'model': 'm', 'digest': DIGEST,
                          'remote_model': None, 'remote_host': ''}]}
        result = self.check('m', ps, tags=self.local_tags('m'), slots=slots(False))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('CLEAR', 'slot_available', 0, 1))

    def test_cloud_suffix_checks_base_and_tag_without_matching_incidental_cloud(self):
        for target in CLOUD_LOOKING_IDS:
            with self.subTest(target=target):
                self.assertTrue(self.m._cloud_suffixed(target))
        for target in LOCAL_LOOKING_IDS:
            with self.subTest(target=target):
                self.assertFalse(self.m._cloud_suffixed(target))

    def test_cloud_looking_targets_are_unknown_even_with_local_catalog_evidence(self):
        for target in CLOUD_LOOKING_IDS:
            tags = self.local_tags(target)
            for ps, sample in ((self.known(), None), (self.known(target), slots(False)),
                               (self.known(target), slots(True))):
                with self.subTest(target=target, ps=ps, slots=sample):
                    result = self.check(target, ps, tags=tags, slots=sample)
                    self.assert_unknown(result)
                    self.assertEqual(result['reason'], 'invalid_target')

    def test_regular_literal_targets_still_allow_cold_and_resident_decisions(self):
        for target in LOCAL_LOOKING_IDS:
            tags = self.local_tags(target)
            for ps, sample, expected in (
                (self.known(), None, ('CLEAR', 'cold_start_no_models_reported', None, None)),
                (self.known(target), slots(False), ('CLEAR', 'slot_available', 0, 1)),
                (self.known(target), slots(True), ('BUSY', 'all_slots_occupied', 1, 1)),
            ):
                with self.subTest(target=target, ps=ps, slots=sample):
                    result = self.check(target, ps, tags=tags, slots=sample)
                    self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                                     expected)

    def test_ps_remote_markers_and_malformed_remote_metadata_are_unknown(self):
        for key in ('remote_model', 'remote_host'):
            for value in ('remote', ' ', False, 0, [], {}):
                with self.subTest(key=key, value=value):
                    ps = {'models': [{'name': 'm', key: value}]}
                    self.assert_unknown(self.check('m', ps, tags=self.local_tags('m'), slots=slots(True)))

    def test_resident_target_requires_valid_confirming_tags(self):
        remote = self.local_tags('m')
        remote['models'][0]['remote_host'] = 'host'
        for tags in (None, {}, {'models': {}}, self.local_tags(), self.local_tags('m:latest'), remote):
            with self.subTest(tags=tags):
                self.assert_unknown(self.check('m', self.known('m'), tags=tags, slots=slots(False)))

    def test_malformed_ps_responses_are_unknown_never_empty(self):
        for bad in (None, 'nope', {}, {'models': 'x'}, {'models': 5}, {'models': {'a': 1}},
                   {'other': []}, {'models': [None]}, {'models': [1]}, {'models': [{'size': 3}]},
                   {'models': [{'name': ''}]}, {'models': [{'name': 7}]}, {'models': [{'name': ''}, {'model': ''}]}):
            result = self.check('m', bad, tags=self.local_tags('m'), slots=slots())
            self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                             ('UNKNOWN', 'invalid_residency_response', None, None), bad)

    def test_target_not_resident_with_other_resident_is_unknown(self):
        result = self.check('m', self.known('other', 'third'), tags=self.local_tags('m'), slots=slots(False))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'target_not_resident_other_model_reported', None, None))

    def test_tags_do_not_override_other_resident_model(self):
        result = self.check('m', self.known('other'), tags=self.local_tags('m'), slots=slots(False))
        self.assertEqual((result['decision'], result['reason']),
                         ('UNKNOWN', 'target_not_resident_other_model_reported'))

    def test_cold_start_when_target_locally_installed_and_nothing_resident(self):
        result = self.check('m', self.known(), tags=self.local_tags('m', 'n'))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('CLEAR', 'cold_start_no_models_reported', None, None))

    def test_cold_start_requires_exact_tag(self):
        result = self.check('m', self.known(), tags=self.local_tags('m:other', 'n'))
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'target_not_installed', None, None))

    def test_cold_start_missing_tags_is_unknown(self):
        result = self.check('m', self.known(), slots=slots())
        self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                         ('UNKNOWN', 'installation_status_unknown', None, None))

    def test_cold_start_malformed_tags_is_unknown(self):
        for bad in (None, 'x', {}, {'models': 'x'}, {'models': 3}, {'nope': []}, {'models': {'m': 1}}):
            result = self.check('m', self.known(), tags=bad)
            self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                             ('UNKNOWN', 'installation_status_unknown', None, None), bad)

    def test_cold_start_remote_or_cloud_entries_never_clear(self):
        rows = [
            {'name': 'm', 'size': 9, 'details': {'format': 'gguf'}, 'remote_model': 'm'},
            {'name': 'm', 'size': 9, 'details': {'format': 'gguf'}, 'remote_host': 'h'},
            {'name': 'm:cloud', 'size': 9, 'details': {'format': 'gguf'}},
            {'name': 'm-cloud', 'size': 9, 'details': {'format': 'gguf'}},
            {'name': 'm', 'size': -4, 'details': {'format': 'gguf'}},
            {'name': 'm', 'size': True, 'details': {'format': 'gguf'}},
            {'name': 'm', 'size': 9, 'details': {}},
            {'name': 'm', 'size': 9, 'details': {'format': '   '}},
            {'name': 'm', 'size': 9, 'details': 'gguf'},
        ]
        for row in rows:
            with self.subTest(row=row):
                result = self.check('m', self.known(), tags={'models': [row]})
                self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                                 ('UNKNOWN', 'target_not_installed', None, None))

    def test_malformed_tag_rows_invalidate_an_otherwise_local_sample(self):
        for bad in (None, 'junk', {}, {'name': 1}, {'name': 'n', 'model': None},
                    {'name': 'n', 'model': 'other'}, {'name': 'n', 'remote_model': False},
                    {'model': 'n', 'remote_host': []}):
            for ps in (self.known(), self.known('m')):
                with self.subTest(bad=bad, ps=ps):
                    tags = self.local_tags('m')
                    tags['models'].append(bad)
                    self.assert_unknown(self.check('m', ps, tags=tags, slots=slots(False)))

    def test_conflicting_or_malformed_target_tag_fields_are_unknown(self):
        for fields in ({'model': 'm:latest'}, {'model': 7}, {'remote_model': 0}, {'remote_host': {}}):
            with self.subTest(fields=fields):
                tags = self.local_tags('m')
                tags['models'][0].update(fields)
                self.assert_unknown(self.check('m', self.known(), tags=tags))

    def test_duplicate_tag_identities_are_unknown(self):
        for first, duplicate in (('m', {'model': 'm', 'size': 10, 'details': {'format': 'gguf'}}),
                                 ('m', {'model': 'm', 'remote_host': 'host'}),
                                 ('n', {'model': 'n', 'remote_host': 'host'})):
            tags = self.local_tags('m') if first == 'm' else self.local_tags('m', first)
            for rows in (tags['models'] + [duplicate], [duplicate] + tags['models']):
                for ps in (self.known(), self.known('m')):
                    with self.subTest(rows=rows, ps=ps):
                        self.assert_unknown(self.check('m', ps, tags={'models': rows}, slots=slots(True)))

    def test_valid_remote_tags_do_not_disqualify_a_distinct_local_target(self):
        for target_identity in ({'model': 'm'}, {'name': 'm', 'model': 'm'}):
            with self.subTest(target_identity=target_identity):
                tags = {'models': [
                    {'name': 'm:cloud', 'remote_host': 'host'},
                    {**target_identity, 'size': 10, 'details': {'format': 'gguf'},
                     'remote_model': '', 'remote_host': None},
                ]}
                result = self.check('m', self.known(), tags=tags)
                self.assertEqual((result['decision'], result['reason'], result['active'], result['total']),
                                 ('CLEAR', 'cold_start_no_models_reported', None, None))

    def test_result_is_deterministic_and_inputs_not_mutated(self):
        ps = self.known('m')
        tags = self.local_tags('m')
        sample = slots(True, False)
        first = self.check('m', ps, tags=tags, slots=sample)
        second = self.check('m', ps, tags=tags, slots=sample)
        self.assertEqual(first, second)
        self.assertEqual(ps, self.known('m'))
        self.assertEqual(sample, slots(True, False))
        self.assertEqual(tags, self.local_tags('m'))

    def test_unknown_never_reports_partial_counts(self):
        for ps in (None, self.known('m', 'other'), self.known('other')):
            result = self.check('m', ps, tags=self.local_tags('m'), slots=slots(True, False))
            self.assertIsNone(result['active'])
            self.assertIsNone(result['total'])


if __name__ == '__main__':
    unittest.main()
