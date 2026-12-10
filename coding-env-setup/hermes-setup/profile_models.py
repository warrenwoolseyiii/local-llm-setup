"""Print the repository's Hermes profile/model assignments. Does not apply settings."""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

REFERENCE = Path(__file__).with_name('model-manifest.json')
FIELDS = ('service', 'provider', 'model', 'api_mode')


def load_assignments(path):
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
        raise ValueError('expected manifest version 1')
    profiles, bindings = data.get('profiles'), data.get('bindings')
    if not isinstance(profiles, dict) or not profiles or not isinstance(bindings, dict):
        raise ValueError('expected profiles and bindings objects')
    for key, row in bindings.items():
        if (not isinstance(row, dict) or set(row) != set(FIELDS) or
                not all(isinstance(v, str) and v.strip() and v.isprintable() for v in row.values())):
            raise ValueError(f'invalid binding {key!r}: expected {", ".join(FIELDS)}')
    result = {}
    for profile, key in profiles.items():
        if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', profile):
            raise ValueError(f'invalid profile name {profile!r}')
        if not isinstance(key, str) or key not in bindings:
            raise ValueError(f'{profile}: unknown binding {key!r}')
        result[profile] = bindings[key]
    return result


def check_live(rows):
    exe = shutil.which('hermes')
    if not exe:
        raise ValueError('Hermes CLI not found; omit --check for an offline listing')
    passed = True
    for profile, row in rows.items():
        differences = []
        for field, key in [('provider', 'model.provider'), ('model', 'model.default'), ('api_mode', 'model.api_mode')]:
            try:
                result = subprocess.run([exe, '-p', profile, 'config', 'get', key, '--json'],
                                        capture_output=True, encoding='utf-8', check=True, timeout=30)
                value = json.loads(result.stdout)
            except (OSError, ValueError, subprocess.SubprocessError):
                differences.append(f'{key}: could not read')
                continue
            if value != row[field]:
                differences.append(f'{key}: expected {row[field]!r}, got {value!r}')
        passed = passed and not differences
        print(f'{profile}: ' + ('; '.join(differences) or 'OK'))
    return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', nargs='?', help='one profile (default: list all)')
    parser.add_argument('--manifest', type=Path, default=REFERENCE, help='use another assignment file')
    parser.add_argument('--check', action='store_true', help='compare provider, model and API mode to local Hermes settings')
    args = parser.parse_args(argv)
    try:
        rows = load_assignments(args.manifest)
        if args.profile is not None:
            if args.profile not in rows:
                raise ValueError(f'no assignment for {args.profile!r}')
            rows = {args.profile: rows[args.profile]}
        if args.check:
            return check_live(rows)
        print('\t'.join(('profile', *FIELDS)))
        for profile, row in rows.items():
            print('\t'.join((profile, *(row[field] for field in FIELDS))))
    except (OSError, ValueError) as exc:
        parser.exit(1, f'Manifest: {exc}\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
