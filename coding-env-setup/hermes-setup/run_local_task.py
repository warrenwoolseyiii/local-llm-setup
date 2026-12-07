"""Run one Hermes worker brief and display its read-only popup or terminal monitor."""
import argparse
import json
import shutil
import subprocess
import sys
import time
from http.client import HTTPException
from pathlib import Path

from configure_worker import local_tags
from worker_monitor import get_json, resolve_target, view_options
from worker_profile import WORKER, worker_config


def run_monitored(job, watcher, brief=None):
    # The monitor owns neither stdin (the brief may come from a pipe) nor the job.
    view = None
    try:
        view = subprocess.Popen(watcher, stdin=subprocess.DEVNULL, stdout=sys.stderr)
    except OSError as exc:
        print(f'Monitor unavailable ({exc}); continuing without it.', file=sys.stderr)
    try:
        result = subprocess.run(job, input=brief, stdout=subprocess.PIPE, check=False)
    finally:
        if view is not None:
            if view.poll() is None:
                view.terminate()
            view.wait()
    if result.stdout:
        sys.stdout.buffer.write(result.stdout)
        sys.stdout.buffer.flush()
    return result.returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    view_options(p)
    p.add_argument('--query-file', required=True, help='brief file path, or - for stdin')
    p.add_argument('--supervised', action='store_true', help='use the configured code-supervisor -> worker route')
    args = p.parse_args()
    exe = shutil.which('hermes')
    if not exe:
        p.error('Hermes is not on PATH')
    try:
        tag, base = resolve_target(None, None)
        if tag not in local_tags(get_json(base + '/api/tags')):
            raise ValueError('the selected worker tag is not installed locally at its configured origin')
        if json.loads(worker_config('get', 'fallback_providers', '--json')):
            raise ValueError('worker has fallback providers; review before using local-only mode')
        profile = 'code-supervisor' if args.supervised else WORKER
        # No tool grants, profile mutation, implicit retries or changes to approvals.
        if args.query_file != '-' and not Path(args.query_file).is_file():
            p.error('brief file does not exist')
        source, brief = args.query_file, None
        if args.supervised:
            raw = sys.stdin.buffer.read() if source == '-' else Path(source).read_bytes()
            if not raw.strip():
                p.error('empty supervised brief')
            brief = b'Progress monitor owned by caller; do not launch another watcher.\n\n' + raw
            source = '-'
        job = [exe, '-p', profile, 'chat', '--oneshot', '-Q', '--query-file', source]
        watcher = [sys.executable, '-u', str(Path(__file__).with_name('worker_monitor.py')),
                   '--model', tag, '--ollama-base', base, '--since', str(int(time.time()))]
        if args.view:
            watcher.append('--' + args.view)
        return run_monitored(job, watcher, brief)
    except (OSError, ValueError, HTTPException) as exc:
        p.error(str(exc))


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
