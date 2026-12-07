"""Choose an installed Ollama tag for the existing local-coding-worker profile."""
import argparse
import json
import os
import sys
from http.client import HTTPException
from pathlib import Path

from worker_monitor import get_json, origin
from worker_profile import WORKER, read_worker_model, worker_config

HERE = Path(__file__).resolve().parent


def local_tags(payload):
    models = payload.get('models') if isinstance(payload, dict) else None
    if not isinstance(models, list):
        raise ValueError('invalid Ollama /api/tags response')
    names = set()
    for item in models:
        if not isinstance(item, dict):
            continue
        name, size, details = item.get('name'), item.get('size'), item.get('details')
        if (not isinstance(name, str) or not name or not name.isprintable()
                or any(c.isspace() for c in name) or name.startswith('-')
                or name.lower().endswith((':cloud', '-cloud'))
                or item.get('remote_model') or item.get('remote_host')
                or type(size) is not int or size <= 0 or not isinstance(details, dict)):
            continue
        fmt = details.get('format')
        if isinstance(fmt, str) and fmt.strip():
            names.add(name)
    return sorted(names)


def choose_tag(tags, answer):
    if isinstance(answer, str):
        if answer in tags:
            return answer
        if answer.isascii() and answer.isdecimal():
            n = int(answer)
            if 1 <= n <= len(tags):
                return tags[n - 1]
    raise ValueError('choose a listed number or an exact installed tag; nothing selected')


def apply_selection(base, tag):
    before = read_worker_model()
    if json.loads(worker_config('get', 'fallback_providers', '--json')):
        raise ValueError('worker has fallback providers; review them before configuring local-only inference')
    wanted = {'base_url': base + '/v1', 'default': tag, 'api_mode': 'chat_completions', 'provider': 'custom'}
    changed = []
    try:
        for key, value in wanted.items():
            if before.get(key) != value:
                worker_config('set', 'model.' + key, value)
                changed.append(key)
        verified = read_worker_model()
        if any(verified.get(k) != v for k, v in wanted.items()):
            raise ValueError('effective worker profile does not match the confirmed selection')
    except ValueError as exc:
        raise ValueError(f'{exc}; settings already written: {", ".join(changed) or "none"}. Inspect the worker before retrying.') from exc


def monitor_rule():
    return (HERE / 'monitor-rule.md').read_text(encoding='utf-8').replace('CHECKOUT_PATH', str(HERE.parents[1]))


def install_rule(path):
    """Append only; preserve existing bytes. A moved or edited block needs manual merging."""
    if path.resolve() != path.absolute() or path.is_symlink():
        raise ValueError('linked coordinator rule path; merge --print-monitor-rule manually')
    rule = monitor_rule().strip()
    first, last = rule.splitlines()[0], rule.splitlines()[-1]
    with path.open('r+b' if path.exists() else 'x+b') as f:
        opened = os.fstat(f.fileno())
        if (opened.st_nlink != 1 or path.resolve() != path.absolute()
                or not os.path.samestat(path.lstat(), opened)):
            raise ValueError('linked rule file; merge manually')
        original = f.read()
        text = original.decode('utf-8-sig').replace('\r\n', '\n')
        if '\x00' in text:
            raise ValueError('existing SOUL.md is not plain UTF-8; merge manually')
        if first in text or last in text:
            if text.count(first) == text.count(last) == 1 and rule in text:
                return False
            raise ValueError('existing monitor block differs; merge --print-monitor-rule manually')
        addition = ('\n\n' if original else '') + rule + '\n'
        f.write(addition.encode('utf-8'))
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ollama-base', help='approved native Ollama origin, without /v1')
    parser.add_argument('--preview', action='store_true', help='prompt and show the selection without changing any profile')
    parser.add_argument('--print-monitor-rule', action='store_true', help='print coordinator instructions with this checkout path, then exit')
    args = parser.parse_args(argv)
    if args.print_monitor_rule:
        print(monitor_rule())
        return 0
    try:
        base = args.ollama_base
        if base is None:
            default = os.getenv('OLLAMA_BASE') or 'http://localhost:11434'
            base = input(f'Approved Ollama origin (local or private shared host) [{default}]: ') or default
        base = origin(base)
        tags = local_tags(get_json(base + '/api/tags'))
        if not tags:
            raise ValueError('no eligible locally installed models at that origin; nothing pulled or changed')
        print('Installed local models at', base)
        for i, tag in enumerate(tags, 1):
            print(f'  {i}. {tag}')
        selected = choose_tag(tags, input('Which model should Hermes use? Enter a number or exact tag: '))
        print(f'{WORKER}: {selected} at {base}/v1')
        if args.preview or input('Apply to this worker only? [y/N] ').lower() not in ('y', 'yes'):
            print('No profile changes.')
            return 0
        path = Path(worker_config('path'))
        if not path.is_file() or path.parent.name != WORKER:
            raise ValueError(f'create and restrict the named {WORKER} profile first')
        apply_selection(base, selected)
        print('Verified worker settings.')
        # The worker profile path is already verified. Only offer the sibling default home.
        if path.parent.parent.name != 'profiles':
            print('Custom profile layout: merge --print-monitor-rule manually in the default coordinator.')
            return 0
        soul = path.parent.parent.parent / 'SOUL.md'
        try:
            consent = input(f'Enable automatic Desktop monitoring by appending the coordinator rule to {soul}? [y/N] ')
        except EOFError:
            consent = 'n'
        if consent.lower() in ('y', 'yes'):
            print('Monitor rule installed.' if install_rule(soul) else 'Monitor rule already installed.')
        print('Start a fresh Hermes session. No worker tool permissions were changed.')
    except (OSError, EOFError, HTTPException, ValueError, KeyboardInterrupt) as exc:
        print(f'Setup stopped: {exc or "cancelled"}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
