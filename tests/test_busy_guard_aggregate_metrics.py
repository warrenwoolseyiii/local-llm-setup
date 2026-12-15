from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import unittest


MODULE = (Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
          / 'busy_guard' / 'aggregate_metrics.py')
classify_aggregate = runpy.run_path(str(MODULE))['classify_aggregate']
BUILD = 'synthetic build'
PROCESSING = b'llamacpp:requests_processing'
DEFERRED = b'llamacpp:requests_deferred'
UNKNOWN = {'decision': 'UNKNOWN', 'reason': 'aggregate_unverified',
           'active': None, 'total': None}


def props(total=1, **fields):
    return json.dumps(dict({'is_sleeping': False, 'endpoint_metrics': True,
                            'total_slots': total, 'build_info': BUILD}, **fields)).encode()


def gauge(name):
    return b'# TYPE ' + name + b' gauge\n'


def metrics(active=b'0', deferred=b'0'):
    return (gauge(PROCESSING) + PROCESSING + b' ' + active + b'\n'
            + gauge(DEFERRED) + DEFERRED + b' ' + deferred + b'\n')


def classify(before=None, sample=None, after=None, *, expected_build=BUILD):
    return classify_aggregate(props() if before is None else before,
                              metrics() if sample is None else sample,
                              props() if after is None else after,
                              expected_build=expected_build)


def clear(active, total):
    return {'decision': 'CLEAR', 'reason': 'slot_available', 'active': active, 'total': total}


def busy(active, total):
    return {'decision': 'BUSY', 'reason': 'all_slots_occupied', 'active': active, 'total': total}


class AggregateMetricsTests(unittest.TestCase):
    def test_idle_single_slot_is_clear(self):
        self.assertEqual(classify(), clear(0, 1))

    def test_full_single_slot_is_busy(self):
        self.assertEqual(classify(sample=metrics(b'1')), busy(1, 1))

    def test_processing_counter_cannot_report_clear(self):
        sample = metrics().replace(gauge(PROCESSING), b'# TYPE ' + PROCESSING + b' counter\n')
        self.assertEqual(classify(sample=sample), UNKNOWN)

    def test_processing_counter_cannot_report_busy(self):
        sample = metrics(b'1').replace(gauge(PROCESSING), b'# TYPE ' + PROCESSING + b' counter\n')
        self.assertEqual(classify(sample=sample), UNKNOWN)

    def test_requires_type_for_each_target(self):
        for name in (PROCESSING, DEFERRED):
            with self.subTest(metric=name):
                self.assertEqual(classify(sample=metrics().replace(gauge(name), b'')), UNKNOWN)

    def test_rejects_duplicate_and_conflicting_types_for_each_target(self):
        for name in (PROCESSING, DEFERRED):
            declaration = gauge(name)
            counter = b'# TYPE ' + name + b' counter\n'
            for case, lines in (('duplicate', declaration + declaration),
                                ('gauge-first', declaration + counter),
                                ('counter-first', counter + declaration),
                                ('counter-only', counter)):
                with self.subTest(metric=name, case=case):
                    self.assertEqual(classify(sample=metrics().replace(declaration, lines)), UNKNOWN)

    def test_rejects_malformed_target_types_even_with_a_valid_declaration(self):
        for name in (PROCESSING, DEFERRED):
            declaration = gauge(name)
            for malformed in (b'# TYPE ' + name + b'{a="x"} gauge\n',
                              b'# TYPE ' + name + b' gauge extra\n',
                              b'# TYPE ' + name + b'\n',
                              b'# TYPE  ' + name + b' gauge\n',
                              b'# TYPE\t' + name + b' gauge\n',
                              b'# TYPE ' + name + b'\tgauge\n',
                              b'# TYPE ' + name + b'\xc2\xa0gauge\n',
                              b'#TYPE ' + name + b' gauge\n',
                              b'# TYPE' + name + b' gauge\n',
                              b'# type ' + name + b' gauge\n',
                              b' ' + declaration, declaration.rstrip(b'\n') + b' \n'):
                for case, lines in (('only', malformed),
                                    ('malformed-first', malformed + declaration),
                                    ('malformed-last', declaration + malformed)):
                    with self.subTest(metric=name, malformed=malformed, case=case):
                        self.assertEqual(classify(sample=metrics().replace(declaration, lines)), UNKNOWN)

    def test_metrics_reject_crlf_and_bare_cr(self):
        for ending in (b'\r\n', b'\r'):
            with self.subTest(ending=ending):
                self.assertEqual(classify(sample=metrics().replace(b'\n', ending)), UNKNOWN)
                self.assertEqual(classify(sample=metrics() + b'# comment' + ending), UNKNOWN)

    def test_free_slot_is_clear_even_with_deferred_work(self):
        self.assertEqual(classify(props(2), metrics(b'1', b'7'), props(2)), clear(1, 2))

    def test_all_slots_occupied_is_busy(self):
        self.assertEqual(classify(props(2), metrics(b'2'), props(2)), busy(2, 2))

    def test_props_require_matching_awake_enabled_brackets(self):
        for bad in (b'null', b'[]', b'{}', b'broken', props(2), props(is_sleeping=True),
                    props(is_sleeping=0), props(endpoint_metrics=False),
                    props(endpoint_metrics=1)):
            with self.subTest(case=bad):
                self.assertEqual((classify(before=bad), classify(after=bad)), (UNKNOWN, UNKNOWN))

    def test_build_must_match_trusted_printable_bounded_value(self):
        self.assertEqual(classify(after=props(build_info='other')), UNKNOWN)
        self.assertEqual(classify(expected_build='other'), UNKNOWN)
        for bad in (None, b'bytes', '', '  ', 'line\nbreak', '\ud800', 'é' * 65):
            with self.subTest(case=bad):
                data = props(build_info=bad if type(bad) is str else BUILD)
                self.assertEqual(classify(data, metrics(), data, expected_build=bad), UNKNOWN)
        limit = 'é' * 64
        data = props(build_info=limit)
        self.assertEqual(classify(data, metrics(), data, expected_build=limit), clear(0, 1))

    def test_total_is_a_positive_exact_int32(self):
        for bad in (0, -1, True, 1.0, '1', 2147483648):
            with self.subTest(total=bad):
                self.assertEqual(classify(props(bad), metrics(), props(bad)), UNKNOWN)

    def test_requires_exactly_one_of_each_unlabeled_gauge(self):
        for i, bad in enumerate((b'', PROCESSING + b' 0', DEFERRED + b' 0',
                                 metrics() + PROCESSING + b' 0\n',
                                 metrics() + DEFERRED + b' 0\n',
                                 metrics().replace(PROCESSING + b' 0', PROCESSING + b'{a="x"} 0'),
                                 metrics().replace(DEFERRED + b' 0', DEFERRED + b'{} 0'),
                                 metrics() + PROCESSING + b'{a="x"} 0\n',
                                 metrics().replace(b'0\n', b'0 123\n', 1),
                                 metrics().replace(b'0\n', b'0 garbage\n', 1),
                                 metrics().replace(b' 0', b'\v0', 1),
                                 metrics() + b'invalid-name 5\n',
                                 metrics() + b'other unparseable\n')):
            with self.subTest(case=i):
                self.assertEqual(classify(sample=bad), UNKNOWN)

    def test_rejects_conflicting_duplicate_target_samples_in_both_orders(self):
        for name in (PROCESSING, DEFERRED):
            zero, one = name + b' 0\n', name + b' 1\n'
            for samples in (zero + one, one + zero):
                with self.subTest(metric=name, samples=samples):
                    self.assertEqual(classify(sample=metrics().replace(zero, samples)), UNKNOWN)

    def test_scientific_notation_and_comments_and_other_samples(self):
        sample = (b'# HELP llamacpp:requests_processing Number of requests processing.\n'
                  b'# An extra comment about # TYPE llamacpp:requests_deferred counter\n'
                  b'# TYPE llamacpp:requests_processing_extra counter\n'
                  b'other_metric{kind="a b"} -1.25e-2\n\n'
                  + metrics(b'100e-2 \t', b'+.2E1'))
        self.assertEqual(classify(props(2), sample, props(2)), clear(1, 2))

    def test_count_values_are_bounded_exact_nonnegative_integers(self):
        invalid = (b'-1', b'True', b'NaN', b'Inf', b'+Inf', b'-Infinity', b'0.1',
                   b'1.00000000000000001', b'2_0', b'0x0', b'2147483648',
                   b'0e100000000', b'0' * 100, b'2e-999999', b'')
        for i, bad in enumerate(invalid):
            with self.subTest(case=i):
                self.assertEqual(classify(sample=metrics(bad)), UNKNOWN)
                self.assertEqual(classify(sample=metrics(deferred=bad)), UNKNOWN)
        self.assertEqual(classify(sample=metrics(b'2')), UNKNOWN)
        maximum = props(2147483647)
        self.assertEqual(classify(maximum, metrics(b'2.147483647e9', b'2147483647'), maximum),
                         busy(2147483647, 2147483647))

    def test_canaries_never_escape_success_or_failure(self):
        canaries = ('SYNTHETIC_IGNORED_KEY', 'SYNTHETIC_CONNECT_CODE',
                    'SYNTHETIC_MODEL_PATH', 'SYNTHETIC_IGNORED_LINE')
        key, code, path, line = canaries
        before = props(connect_code=code, **{key: {'model': path}})
        after = props(model=path)
        sample = b'# ' + line.encode() + b'\n' + metrics()
        bad_type = sample + b'# TYPE ' + PROCESSING + b' gauge ' + line.encode() + b'\n'
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr), self.assertNoLogs(level='DEBUG'):
            results = (classify(before, sample, after),
                       classify(before, sample + line.encode(), after),
                       classify(before, bad_type, after),
                       classify(before[:-1], sample, after))
        self.assertEqual(results, (clear(0, 1), UNKNOWN, UNKNOWN, UNKNOWN))
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))
        for canary in canaries:
            self.assertNotIn(canary, repr(results))

    def test_props_require_strict_utf8_and_complete_json(self):
        invalid = (props().decode().encode('utf-16'), b'\xef\xbb\xbf' + props(),
                   props()[:-1], props() + b'{}', props()[:-1] + b', "ignored":"\xff"}',
                   props()[:-1] + b', "ignored":"\x00"}')
        for i, bad in enumerate(invalid):
            with self.subTest(case=i):
                self.assertEqual((classify(before=bad), classify(after=bad)), (UNKNOWN, UNKNOWN))
        self.assertEqual(classify(sample=metrics() + b'# \xff\n'), UNKNOWN)

    def test_duplicate_keys_are_refused_at_all_depths(self):
        for i, extra in enumerate((b', "total_slots":1}',
                                   b', "extra":{"a":0,"\\u0061":1}}',
                                   b', "extra":[{"a":1,"a":1}]}')):
            bad = props()[:-1] + extra
            with self.subTest(case=i):
                self.assertEqual((classify(before=bad), classify(after=bad)), (UNKNOWN, UNKNOWN))

    def test_json_nonfinite_constants_are_refused_even_when_ignored(self):
        for i, token in enumerate((b'NaN', b'Infinity', b'-Infinity')):
            bad = props()[:-1] + b', "extra":[{"ignored":' + token + b'}]}'
            with self.subTest(case=i):
                self.assertEqual((classify(before=bad), classify(after=bad)), (UNKNOWN, UNKNOWN))

    def test_only_exact_bytes_are_admitted(self):
        class BytesSubclass(bytes):
            pass

        for convert in (bytearray, BytesSubclass):
            with self.subTest(case=convert.__name__):
                self.assertEqual(classify(before=convert(props())), UNKNOWN)
                self.assertEqual(classify(after=convert(props())), UNKNOWN)
                self.assertEqual(classify(sample=convert(metrics())), UNKNOWN)
        self.assertEqual(classify(before=props().decode()), UNKNOWN)
        self.assertEqual(classify(sample=memoryview(metrics())), UNKNOWN)

    def test_one_mebibyte_limit_is_inclusive_for_each_body(self):
        limit = 1024 * 1024
        data = props().ljust(limit, b' ')
        sample = metrics().ljust(limit, b' ')
        self.assertEqual(classify(data, sample, data), clear(0, 1))
        for where in ('before', 'sample', 'after'):
            with self.subTest(where=where):
                oversized = (sample if where == 'sample' else data) + b' '
                self.assertEqual(classify(**{where: oversized}), UNKNOWN)

    def test_json_depth_and_large_ignored_number_are_bounded(self):
        prefix = props()[:-1] + b', "extra":'
        # A long JSON integer in an ignored field need not be converted to int.
        large = prefix + b'9' * 100_000 + b'}'
        self.assertEqual(classify(before=large), clear(0, 1))
        large_total = props().replace(b'"total_slots": 1', b'"total_slots": ' + b'9' * 100_000)
        self.assertEqual(classify(before=large_total), UNKNOWN)
        for depth, expected in ((127, clear(0, 1)), (128, UNKNOWN), (10_000, UNKNOWN)):
            # The root object counts as a level; brackets inside a quoted value do not.
            data = prefix + b'[' * depth + b'"' + b'[' * 500 + b'"' + b']' * depth + b'}'
            with self.subTest(depth=depth):
                self.assertEqual(classify(before=data), expected)

    def test_large_metrics_lines_do_not_amplify_numeric_or_label_work(self):
        limit = 1024 * 1024
        base = metrics()
        self.assertEqual(classify(sample=metrics(b'0' * (limit - len(base) + 1))), UNKNOWN)
        prefix = metrics() + b'other{label="'
        suffix = b'\\n\\""} 0\n'
        label = b'x' * (limit - len(prefix) - len(suffix))
        self.assertEqual(classify(sample=prefix + label + suffix), clear(0, 1))
        self.assertEqual(classify(sample=prefix + label + b'\\q"} 0\n'), UNKNOWN)
