"""Read-only Hermes/Ollama sidecar. Run with --help; Ctrl+C stops only this view."""
import argparse
from copy import copy
import json
import math
import os
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from worker_tasks import clean, describe, discover
from worker_profile import read_worker_model

LOOPBACK = {'localhost', '127.0.0.1', '::1'}


def origin(value, runner=False):
    if not isinstance(value, str) or not value or not value.isprintable() or any(c.isspace() for c in value):
        raise ValueError('expected a bare HTTP(S) origin')
    p = urlsplit(value)
    if (p.scheme not in ('http', 'https') or not p.hostname or p.username is not None
            or p.password is not None or p.path not in ('', '/') or p.query or p.fragment
            or (runner and p.hostname not in LOOPBACK) or p.port == 0):
        raise ValueError('expected a bare HTTP(S) origin (loopback only for a runner), no credentials')
    return value.rstrip('/')


def resolve_target(model, base):
    if model is None or base is None:
        cfg = read_worker_model()
        if cfg.get('provider') != 'custom':
            raise ValueError('configure the Ollama worker first, or specify both --model and --ollama-base')
        if model is None:
            model = cfg.get('default')
        if base is None:
            base = (cfg.get('base_url') or '').rstrip('/').removesuffix('/v1')
    if not isinstance(model, str) or not model or not model.isprintable() or any(c.isspace() for c in model):
        raise ValueError('missing or invalid worker model tag')
    return model, origin(base)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Never forward local telemetry probes through an ambient HTTP proxy or a redirect.
_HTTP = build_opener(ProxyHandler({}), NoRedirect())


def get_json(url):
    with _HTTP.open(url, timeout=2) as response:
        raw = response.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('response too large')
    return json.loads(raw)


def windows_runner(port):
    """Resolve one loopback llama-server child of the Ollama listener; no port scan."""
    if os.name != 'nt':
        return None
    script = f'$owners = @(Get-NetTCPConnection -State Listen -LocalPort {int(port)} -ErrorAction Stop).OwningProcess; ' + (
        '$ollama = @(Get-Process ollama -ErrorAction SilentlyContinue | Where-Object { $_.Id -in $owners }).Id; '
        '$children = @(Get-CimInstance Win32_Process -Filter "Name = \'llama-server.exe\'" | '
        'Where-Object { $_.ParentProcessId -in $ollama }); '
        'if ($children.Count -eq 1) { Get-NetTCPConnection -State Listen -OwningProcess $children[0].ProcessId | '
        'Where-Object LocalAddress -eq "127.0.0.1" | Select-Object -ExpandProperty LocalPort }')
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, timeout=7, check=False,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    port_text = result.stdout.strip()
    if result.returncode == 0 and port_text.isdigit() and 0 < int(port_text) < 65536:
        return f'http://127.0.0.1:{int(port_text)}'
    return None


class Meter:
    def __init__(self, base, model, runner, fetch=get_json):
        self.base, self.model, self.runner = base, model, runner
        self.fetch = fetch
        self.runner_base = None
        self.next_lookup = 0
        self.reset()

    def reset(self):
        self.rates = None
        self.activity = {}
        self.decode_tps = None
        self.phases = ()

    def lines(self, now, quiet):
        self.decode_tps = None
        self.phases = ()
        try:
            models = self.fetch(self.base + '/api/ps')['models']
            if not isinstance(models, list):
                raise ValueError('models not a list')
            match = next((x for x in models if self.model in (x.get('name'), x.get('model'))), None)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.reset()
            return [f'Ollama: unavailable ({type(exc).__name__}) | tok/s: n/a']
        if match is None:
            self.reset()
            self.runner_base, self.next_lookup = None, 0
            return ['Ollama: reachable; selected model not loaded | tok/s: n/a']
        vram = match.get('size_vram')
        info = f' | {vram / 1024**3:.1f} GiB VRAM' if type(vram) is int and vram >= 0 else ''
        out = ['Ollama: selected model loaded' + info]
        if self.runner == 'off' or (self.runner == 'auto' and
                (urlsplit(self.base).hostname not in LOOPBACK or os.name != 'nt' or len(models) != 1)):
            self.reset()
            return out + ['Live decode tok/s: n/a (no unambiguous local runner telemetry)']
        stamp = time.monotonic() if now is None else now
        try:
            if self.runner == 'auto' and stamp >= self.next_lookup:
                self.next_lookup = stamp + 30
                base = windows_runner(urlsplit(self.base).port or (443 if self.base.startswith('https:') else 80))
                if base != self.runner_base:
                    self.reset()
                self.runner_base = base
            base = self.runner_base if self.runner == 'auto' else self.runner
            if not base:
                return out + ['Live decode tok/s: n/a (runner not found)']
            slots = self.fetch(base + '/slots')
            if not isinstance(slots, list):
                raise ValueError('unsupported slots')
            if self.rates is None:
                from worker_rates import Rates
                self.rates = Rates()
            stamp = time.monotonic() if now is None else now
            rows = self.rates.sample(slots, stamp)
        except (OSError, HTTPException, ValueError, TypeError, subprocess.SubprocessError) as exc:
            self.reset()
            return out + [f'Live decode tok/s: n/a (runner unavailable: {type(exc).__name__})']
        activity = {}
        for row in rows:
            key = row['id'], row['task']
            phase = row['phase']
            signal = phase, row['decoded'], row['prompt_done']
            old, since = self.activity.get(key, (None, stamp))
            since = since if old == signal else stamp
            activity[key] = signal, since
            speed = row['tps']
            line = f"Runner slot {row['id']} (host-wide): {phase} | decode tok/s: "
            line += 'n/a' if speed is None else f'{speed:.1f}'
            if phase == 'prefill':
                line += f" | prompt {row['prompt_done']}/{row['prompt_total']} tokens"
            elif phase == 'decoding':
                line += f" | {row['decoded']} decoded"
            if phase == 'waiting' and row['decoded'] is None and row['prompt_done'] is None:
                line += ' | progress counters unavailable'
            if phase in ('decoding', 'prefill') and row['task'] is not None and stamp - since >= quiet:
                line += f' | counters unchanged for {stamp-since:.0f}s; possible stall'
            out.append(line)
        self.activity = activity
        self.phases = tuple(sorted({r['phase'] for r in rows}))
        active = [r['tps'] for r in rows if r['phase'] == 'decoding']
        if active and all(x is not None for x in active):
            self.decode_tps = sum(active)
        return out if rows else out + ['Live decode tok/s: n/a (no usable slots)']


def default_home():
    env = os.getenv('HERMES_HOME')
    path = (Path(env) if env else Path(os.getenv('LOCALAPPDATA') or Path.home() / 'AppData/Local') / 'hermes'
            if os.name == 'nt' else Path.home() / '.hermes')
    return path.parent.parent if path.parent.name == 'profiles' else path


@dataclass
class Snapshot:
    model: str
    stamp: str
    telemetry: list
    rate: Optional[float]
    phases: tuple
    events: list
    freshness: str
    privacy: str
    key: Optional[str]

    def terminal_lines(self):
        return [s for s in [f'LOCAL WORKER  |  {self.model}  |  {self.stamp}', *self.telemetry,
                            *self.events, self.freshness, self.privacy] if s]


def selected_tasks(args):
    tasks, errors = ([], []) if args.host_only else discover(args.home, args.model)
    if args.since is not None:
        tasks = [t for t in tasks if t.started >= args.since]
    return tasks, errors


def snapshot(args, meter):
    telemetry = meter.lines(None, args.quiet_after)
    tasks, errors = selected_tasks(args)
    task = next((t for t in tasks if not args.task or t.key == args.task), None)
    events, freshness = [], ''
    if args.since is not None and not args.task and not args.host_only:
        events.append('Following latest matching task on this client; use --task ID when jobs overlap.')
    if task:
        try:
            phase, lines = describe(task, args.exchange)
            age = max(0, time.time() - task.updated)
            events.extend([f'Hermes task: {clean(task.key)}', f'Step: {phase}', *lines])
            freshness = f'Last task event {age:.0f}s ago'
            if task.status in ('running', 'session open', 'queued') and age >= args.quiet_after:
                events.append('Quiet transcript; buffered output or a tool wait is not proof of a stall.')
        except (OSError, sqlite3.Error) as exc:
            events.append(f'Task detail unavailable ({type(exc).__name__}); retrying on refresh.')
    elif not args.host_only:
        events.append('No matching recorded worker task' + (' for that ID.' if args.task else ' yet.'))
    privacy = '' if args.exchange or args.host_only else 'Exchange hidden; use --exchange to show brief and reply excerpts.'
    return Snapshot(clean(args.model), datetime.now().strftime('%H:%M:%S'), telemetry, meter.decode_tps,
                    meter.phases, events + errors[:3], freshness, privacy, task.key if task else None)


def view_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--window', dest='view', action='store_const', const='window', help='open a small native monitor window (Tk); fall back to text if unavailable')
    group.add_argument('--terminal', dest='view', action='store_const', const='terminal', help='keep the live view in the terminal instead of a popup')


def use_window(view, tty, env, platform):
    if view is not None:
        return view == 'window'
    return bool(tty and not any(env.get(k) for k in ('SSH_TTY','SSH_CLIENT','SSH_CONNECTION','CI'))
                and (platform in ('win32','darwin') or env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    view_options(p)
    p.add_argument('--home', type=Path, default=default_home(), help='base Hermes home containing profiles/')
    p.add_argument('--model', help='exact tag (default: local-coding-worker profile)')
    p.add_argument('--ollama-base', help='native origin (default: worker profile; loopback in host-only mode)')
    p.add_argument('--runner', default='auto', help='auto (local Windows), off, or explicit local llama-server origin')
    p.add_argument('--task', help='pin an exact ID from --list instead of following the latest task')
    p.add_argument('--since', nargs='?', const=int(time.time()), type=int, metavar='UNIX_TIME',
                   help='only show tasks started since launch (or the supplied epoch second)')
    p.add_argument('--host-only', action='store_true', help='host telemetry only; requires --model, never reads Hermes tasks')
    p.add_argument('--list', action='store_true', help='list available matching tasks and exit')
    p.add_argument('--exchange', action='store_true', help='show potentially confidential brief/reply excerpts')
    p.add_argument('--once', action='store_true', help='one snapshot; a decode rate needs two samples')
    p.add_argument('--interval', type=float, default=2, help='refresh interval in seconds (minimum 1)')
    p.add_argument('--quiet-after', type=int, default=30, help='seconds without observable activity before warning')
    args = p.parse_args()
    try:
        if args.host_only:
            if not args.model or args.task or args.list or args.exchange:
                raise ValueError('--host-only requires --model and cannot show tasks or exchanges')
            args.ollama_base = args.ollama_base or 'http://localhost:11434'
        args.model, base = resolve_target(args.model, args.ollama_base)
        runner = args.runner if args.runner in ('auto', 'off') else origin(args.runner, runner=True)
        if runner not in ('auto', 'off') and urlsplit(base).hostname not in LOOPBACK:
            raise ValueError('cannot pair a remote Ollama with a local runner')
        if not math.isfinite(args.interval) or args.interval < 1 or args.quiet_after < 1:
            raise ValueError('interval and quiet-after must be at least one second')
    except ValueError as exc:
        p.error(str(exc))
    meter = Meter(base, args.model, runner)
    if args.list:
        tasks, errors = selected_tasks(args)
        for task in tasks:
            print(f'{datetime.fromtimestamp(task.started):%Y-%m-%d %H:%M:%S}  {clean(task.key)}  {task.status}')
        if not tasks:
            print('No matching recorded worker tasks.')
        for error in errors:
            print(error, file=sys.stderr)
        return
    if not args.once and use_window(args.view, bool(sys.stdout and sys.stdout.isatty()), os.environ, sys.platform):
        from worker_window import show_window
        def sample(exchange, task):
            options = copy(args)
            options.exchange, options.task = exchange, task
            return snapshot(options, meter)
        if show_window(args, urlsplit(base).hostname in LOOPBACK, sample):
            return
        print('Window unavailable (no Tk or graphical display); using terminal view.', file=sys.stderr)
    while True:
        frame = snapshot(args, meter)
        if sys.stdout.isatty() and not args.once:
            print('\033[2J\033[H', end='')
        print('\n'.join(frame.terminal_lines()), flush=True)
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
