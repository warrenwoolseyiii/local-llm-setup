"""Classify supplied runner snapshots in memory; no sampling or activation.

Both props snapshots must report awake; going asleep and waking between them
remains an accepted race, not an atomic observation. The accepted policy also
allows a free slot despite queued work. A matching build string authenticates
nothing: a future caller must independently verify process identity, trusted
local host, approved version/build, original deadline and freshness,
duplicate-free samples, slot-residency mapping, and operator consent to the
scrape's shared metric reset. Keep the entire props payload private and in memory.

Metrics use the pinned renderer's LF line endings; CRLF and bare CR are
unsupported and yield UNKNOWN. Each target requires exactly one canonical
``# TYPE <name> gauge`` declaration, with single ASCII spaces.
"""

import json
import re
from decimal import Decimal

_MAX_COUNT = 2**31 - 1
_MAX_BODY = 1024 * 1024
_MAX_JSON_DEPTH = 128
_JSON_STRUCTURE = re.compile(r'\\[\s\S]|["{}\[\]]')
_PROCESSING = 'llamacpp:requests_processing'
_DEFERRED = 'llamacpp:requests_deferred'
_GAUGE_TYPES = {name: f'# TYPE {name} gauge' for name in (_PROCESSING, _DEFERRED)}
_COMMENT = re.compile(r'[ \t]*#')
# Find attempted target declarations even when spacing, keyword case, or a
# suffix (such as labels) is wrong. Capture only one of the two fixed names.
_TARGET_TYPE = re.compile(rf'\s*(?i:TYPE)\s*({_PROCESSING}|{_DEFERRED})(?![A-Za-z0-9_:])')
_NAME = re.compile(r'[A-Za-z_:][A-Za-z0-9_:]*')
_LABEL_START = re.compile(r'[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*=[ \t]*"')
_LABEL_SPECIAL = re.compile(r'["\\\x00-\x1f\x7f]')
_LABEL_DELIMITER = re.compile(r'[ \t]*([,}])')
_LABEL_END = re.compile(r'[ \t]*}')
_CONTROL = re.compile(r'[\x00-\x08\x0a-\x1f\x7f]')
_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE]([+-]?[0-9]+))?')
_MAX_TOKEN = 64
_MAX_EXPONENT = 308


def _unknown():
    return {'decision': 'UNKNOWN', 'reason': 'aggregate_unverified',
            'active': None, 'total': None}


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(_token):
    raise ValueError


def _small_json_int(token):
    # Only a positive int32 can affect the decision. Avoid converting large
    # integers in any field, regardless of the interpreter's digit limit.
    return int(token) if len(token) <= 10 else None


def _ignore_json_fraction(_token):
    # The JSON scanner validates syntax. No fractional/exponent token can
    # satisfy the exact integer field, and ignored numbers need no conversion.
    return None


def _bound_json_depth(text):
    # An iterative precheck protects the recursive decoder. The decoder, not
    # this scan, validates syntax. Escapes and quoted brackets don't add depth.
    depth = 0
    quoted = False
    for match in _JSON_STRUCTURE.finditer(text):
        token = match[0]
        if token == '"':
            quoted = not quoted
        elif not quoted:
            if token in ('{', '['):
                depth += 1
                if depth > _MAX_JSON_DEPTH:
                    raise ValueError
            elif token in ('}', ']'):
                depth -= 1
                if depth < 0:
                    raise ValueError


def _awake_total(body, expected_build):
    text = body.decode('utf-8')
    _bound_json_depth(text)
    value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_reject_json_constant,
                       parse_int=_small_json_int, parse_float=_ignore_json_fraction)
    if (type(value) is not dict or value.get('is_sleeping') is not False
            or value.get('endpoint_metrics') is not True
            or value.get('build_info') != expected_build):
        return None
    total = value.get('total_slots')
    if type(total) is int and 0 < total <= _MAX_COUNT:
        return total
    return None


def _after_label_value(line, pos):
    while True:
        special = _LABEL_SPECIAL.search(line, pos)
        if not special:
            raise ValueError
        pos = special.end()
        if special[0] == '"':
            return pos
        if special[0] != '\\' or line[pos:pos + 1] not in ('"', '\\', 'n'):
            raise ValueError
        pos += 1


def _labels_end(line, pos):
    # Only unrelated samples can have labels. Advance an index, not copies of
    # the remaining line, and never capture the label values.
    seen = set()
    while True:
        end = _LABEL_END.match(line, pos)
        if end:
            return end.end()
        label = _LABEL_START.match(line, pos)
        if not label or label[1] in seen:
            raise ValueError
        seen.add(label[1])
        delimiter = _LABEL_DELIMITER.match(line, _after_label_value(line, label.end()))
        if not delimiter:
            raise ValueError
        pos = delimiter.end()
        if delimiter[1] == '}':
            return pos


def _number(token):
    match = _NUMBER.fullmatch(token) if len(token) <= _MAX_TOKEN else None
    if not match or (match[1] is not None and abs(int(match[1])) > _MAX_EXPONENT):
        raise ValueError
    return Decimal(token)


def _processing_count(body):
    if b'\r' in body:
        raise ValueError
    active = None
    have_deferred = False
    seen_types = set()
    for line in body.decode('utf-8').split('\n'):
        comment = _COMMENT.match(line)
        if comment:
            if _CONTROL.search(line):
                raise ValueError
            declaration = _TARGET_TYPE.match(line, comment.end())
            if declaration:
                name = declaration[1]
                if line != _GAUGE_TYPES[name] or name in seen_types:
                    raise ValueError
                seen_types.add(name)
            continue
        line = line.strip(' \t')
        if not line:
            continue
        metric = _NAME.match(line)
        if not metric:
            raise ValueError
        name, pos = metric[0], metric.end()
        target = name in _GAUGE_TYPES
        if line[pos:pos + 1] == '{':
            if target:
                raise ValueError
            pos = _labels_end(line, pos + 1)
        if pos == len(line) or line[pos] not in ' \t':
            raise ValueError
        value = _number(line[pos:].strip(' \t'))
        if not target:
            continue
        if not 0 <= value <= _MAX_COUNT or value != int(value):
            raise ValueError
        if name == _PROCESSING and active is None:
            active = int(value)
        elif name == _DEFERRED and not have_deferred:
            have_deferred = True
        else:
            raise ValueError
        # Retain only the fact that deferred was checked, not its value.
        del value
    if active is None or not have_deferred or len(seen_types) != len(_GAUGE_TYPES):
        raise ValueError
    return active


def classify_aggregate(before_bytes, metrics_bytes, after_bytes, *, expected_build):
    """Return a fixed decision/reason and only the active and total counts."""
    if any(type(body) is not bytes or len(body) > _MAX_BODY
           for body in (before_bytes, metrics_bytes, after_bytes)):
        return _unknown()
    if (type(expected_build) is not str or not 1 <= len(expected_build) <= 128
            or not expected_build.isprintable() or expected_build.strip() != expected_build
            or len(expected_build.encode('utf-8')) > 128):
        return _unknown()
    try:
        total = _awake_total(before_bytes, expected_build)
        if total is None or total != _awake_total(after_bytes, expected_build):
            return _unknown()
        active = _processing_count(metrics_bytes)
    except (ValueError, RecursionError):
        return _unknown()
    if active < total:
        return {'decision': 'CLEAR', 'reason': 'slot_available', 'active': active, 'total': total}
    if active == total:
        return {'decision': 'BUSY', 'reason': 'all_slots_occupied', 'active': active, 'total': total}
    return _unknown()
