"""Read compact Hermes handoffs. Never open paths supplied by a manifest."""
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class Task:
    key: str
    path: Path
    started: float
    updated: float
    status: str
    goal: str
    caller: str
    session: str = ''


def clean(value, limit=320):
    # Flatten newlines and discard terminal controls, including ESC and bidi overrides.
    return ' '.join(''.join(c if c.isprintable() else ' ' for c in str(value)).split())[:limit]


def open_db(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.25))


def discover(home, model):
    tasks, errors = [], []
    for owner, root in [('default', home), ('code-supervisor', home / 'profiles/code-supervisor')]:
        live = root / 'cache/delegation/live'
        try:
            manifests = list(live.glob('deleg_*/manifest.json'))
        except OSError:
            errors.append(f'{owner}: delegation cache unavailable')
            continue
        for path in manifests:
            try:
                with path.open(encoding='utf-8-sig') as f:
                    data = json.loads(f.read(262144))
                started = datetime.fromisoformat(data['started']).timestamp()
                entries = data['tasks']
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    tag = entry.get('model') or (data.get('model') if len(entries) == 1 else None)
                    index = entry.get('index')
                    if tag != model or type(index) is not int or index < 0:
                        continue
                    log = path.with_name(f'task-{index}.log')
                    try:
                        updated = log.stat().st_mtime
                    except OSError:
                        errors.append(f'{owner}/{clean(path.parent.name)}/{index}: log unavailable')
                        continue
                    tasks.append(Task(f'{owner}/{path.parent.name}/{index}', log, started,
                                      updated, clean(entry.get('status') or 'unknown'),
                                      clean(entry.get('goal') or '', 500),
                                      'Supervisor' if owner == 'code-supervisor' else 'Parent'))
            except (OSError, ValueError, OverflowError, KeyError, TypeError, AttributeError):
                errors.append(f'{owner}/{clean(path.parent.name)}: manifest/log unavailable')
    db = home / 'profiles/local-coding-worker/state.db'
    if db.is_file():
        try:
            with open_db(db) as conn:
                for sid, start, end, activity, reason in conn.execute('''
                    SELECT id, started_at, ended_at, last_activity_at, end_reason FROM sessions
                    WHERE model=? AND parent_session_id IS NULL ORDER BY started_at DESC LIMIT 20
                ''', (model,)):
                    try:
                        updated = end or activity or start
                        datetime.fromtimestamp(start)
                        datetime.fromtimestamp(updated)
                    except (ValueError, TypeError, OSError, OverflowError):
                        errors.append('local-coding-worker: invalid session timestamps')
                        continue
                    status = f'session closed ({clean(reason or "unknown")})' if end else 'session open'
                    tasks.append(Task(f'local-coding-worker/{sid}', db, start, updated,
                                      status, '', 'Caller', sid))
        except (OSError, sqlite3.Error) as exc:
            errors.append(f'local-coding-worker: session store unavailable ({type(exc).__name__})')
    return sorted(tasks, key=lambda x: x.started, reverse=True), errors


_EVENT = re.compile(r'^([\d:]{8})\s+(\w+)\s*\|\s?(.*)$')
_STEP = re.compile(r'\bstep\s+\d+\s*(?:/|of)\s*\d+\b', re.I)


def describe(task, exchange):
    if task.session:
        with open_db(task.path) as conn:
            rows = conn.execute('''SELECT role, tool_name FROM messages WHERE session_id=?
                                   ORDER BY id DESC LIMIT 1''', (task.session,)).fetchone()
            phase = task.status
            if phase == 'session open':
                phase += ' | ' + ({'user': 'awaiting worker reply', 'assistant': 'worker replied',
                                   'tool': 'tool returned'}.get(rows[0] if rows else '', 'awaiting activity'))
            lines = []
            if exchange:
                for role, text in reversed(conn.execute('''SELECT role,substr(content,1,500) FROM messages
                    WHERE session_id=? AND role IN ('user','assistant') AND length(content)>0
                    ORDER BY id DESC LIMIT 6''', (task.session,)).fetchall()):
                    label = 'Caller -> worker' if role == 'user' else 'Worker -> caller'
                    lines.append(f'{label}: {clean(text)}')
        return phase, lines
    phase = 'awaiting worker activity'
    status = task.status
    lines = []
    goal = task.goal
    with task.path.open('rb') as f:
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 32768))
        tail = f.read(32768).decode('utf-8', 'replace')
    for line in tail.splitlines():
        event = _EVENT.match(line)
        if not event:
            continue
        at, kind, text = event.groups()
        if kind == 'start':
            phase = 'worker started; awaiting output'
        elif kind == 'tool':
            match = re.match(r'->\s*([\w.:-]+)', text)
            phase = 'using ' + (match[1] if match else 'tool')
        elif kind == 'result':
            phase = 'tool returned; awaiting next action'
        elif kind == 'think':
            phase = 'model processing'
        elif kind == 'assistant':
            phase = 'worker responding'
            if exchange:
                lines.append(f'{at} Worker -> {task.caller.lower()}: {clean(text)}')
        elif kind == 'final':
            match = re.match(r'(?:end )?status=([\w-]+)', text)
            if match:
                status = match[1]
                if exchange and 'summary: ' in text:
                    lines.append(f'{at} Worker -> {task.caller.lower()} (handoff): {clean(text.partition("summary: ")[2])}')
    step = _STEP.search(goal)
    heading = (step[0] + ' | ' if step else '') + (phase if status in ('running', 'queued') else status)
    if exchange:
        lines = [f'{task.caller} -> worker: {goal}', *lines[-4:]]
    return heading, lines
