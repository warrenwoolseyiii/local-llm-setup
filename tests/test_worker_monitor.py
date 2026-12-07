import sys
import unittest
import json
import tempfile
import sqlite3
import subprocess
from http.client import IncompleteRead
from contextlib import closing
from importlib import import_module
from unittest.mock import patch
from pathlib import Path

MONITOR = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
sys.path.insert(0, str(MONITOR))


class RunnerRates(unittest.TestCase):
    def test_prefill_is_not_decoding_and_disappearance_resets_rate(self):
        m = import_module('worker_rates')
        tracker = m.Rates()
        slot: dict = dict(id=0, id_task=4, is_processing=True, n_prompt_tokens=100,
                    n_prompt_tokens_cache=10, n_prompt_tokens_processed=60, next_token=[])
        row, = tracker.sample([slot], 1)
        self.assertEqual((row['phase'], row['prompt_done'], row['tps']), ('prefill', 70, None))
        slot['next_token'] = {'n_decoded': 9}
        self.assertIsNone(tracker.sample([slot], 2)[0]['tps'])
        tracker.sample([], 3)
        slot['next_token'] = {'n_decoded': 14}
        self.assertIsNone(tracker.sample([slot], 4)[0]['tps'])

    def test_rate_only_between_samples_of_same_decoding_task(self):
        m = import_module('worker_rates')
        tracker = m.Rates()

        def sample(t, task, n, active=True):
            slot = dict(id=0, id_task=task, is_processing=active,
                        n_prompt_tokens=100, n_prompt_tokens_processed=100,
                        next_token=[dict(n_decoded=n)])
            return tracker.sample([slot], t)[0]

        self.assertIsNone(sample(10, 7, 3)['tps'])
        self.assertEqual(sample(12, 7, 23)['tps'], 10.0)
        self.assertEqual(sample(14, 7, 23)['tps'], 0.0)
        self.assertIsNone(sample(16, 8, 41)['tps'])
        self.assertIsNone(sample(18, 8, 2)['tps'])
        self.assertEqual(sample(19, 8, 2, False)['phase'], 'idle')
        self.assertIsNone(sample(20, 8, 14)['tps'])


class Monitor(unittest.TestCase):
    def test_remote_client_uses_only_native_residency_endpoint(self):
        m = import_module('worker_monitor')
        requests = []
        def fake(url):
            requests.append(url)
            return {'models':[{'name':'chosen:tag','size_vram':1024**3}]}
        meter = m.Meter('https://approved-host.example:9443','chosen:tag','auto',fetch=fake)
        with patch.object(m,'windows_runner',side_effect=AssertionError('unexpected client-side runner lookup')):
            line = ' '.join(meter.lines(1,30))
        self.assertIn('loaded',line)
        self.assertIn('tok/s: n/a',line)
        self.assertEqual(requests,['https://approved-host.example:9443/api/ps'])

    def test_host_only_neither_reads_hermes_nor_shows_an_exchange(self):
        m = import_module('worker_monitor')
        from contextlib import redirect_stdout
        from io import StringIO
        out = StringIO()
        with patch.object(sys, 'argv',['watch_worker','--host-only','--model','chosen:tag','--once']), \
             patch.dict('os.environ',{'OLLAMA_BASE':''}), \
             patch.object(m,'read_worker_model', side_effect=AssertionError('profile read')), \
             patch.object(m,'discover',side_effect=AssertionError('transcript read')), \
             patch.object(m.Meter,'lines',return_value=['Ollama: reachable']), redirect_stdout(out):
            m.main()
        self.assertIn('chosen:tag', out.getvalue())
        self.assertNotIn('Hermes task:', out.getvalue())

    def test_profile_defaults_preserve_tag_and_remote_origin(self):
        m = import_module('worker_monitor')
        cfg = {'provider':'custom', 'default':'org/exact:rev-A', 'base_url':'https://node.example:9443/v1/'}
        with patch.object(m, 'read_worker_model', return_value=cfg):
            self.assertEqual(m.resolve_target(None, None), ('org/exact:rev-A', 'https://node.example:9443'))
        with patch.object(m, 'read_worker_model', side_effect=AssertionError('unexpected profile access')):
            self.assertEqual(m.resolve_target('other:tag','http://localhost:11434'),
                             ('other:tag','http://localhost:11434'))

    def test_incomplete_telemetry_never_means_stalled(self):
        m = import_module('worker_monitor')
        def partial(url):
            if url.endswith('/slots'):
                return [{'id': 0, 'is_processing': True, 'id_task': 7}]
            return {'models': [{'name': 'Q'}]}
        meter = m.Meter('http://localhost:11434', 'Q', 'http://127.0.0.1:8000', fetch=partial)
        meter.lines(0, 30)
        self.assertNotIn('possible stall', str(meter.lines(40, 30)))
        def truncated(url):
            raise IncompleteRead(b'')
        meter.fetch = truncated
        self.assertIn('unavailable', str(meter.lines(41, 30)))

    def test_quiet_counter_and_recovery(self):
        m = import_module('worker_monitor')
        data = [{'id': 0, 'id_task': 7, 'is_processing': True, 'next_token': [{'n_decoded': 4}]}]
        def fetch(url):
            if url.endswith('/api/ps'):
                return {'models': [{'name': 'Q'}]}
            if not data:
                raise TimeoutError()
            return data
        meter = m.Meter('http://localhost:11434', 'Q', 'http://127.0.0.1:8000', fetch=fetch)
        frame = lambda at: '\n'.join(meter.lines(at, 30))
        self.assertIn('tok/s: n/a', frame(1))
        self.assertIn('possible stall', frame(32))
        data[0]['next_token'][0]['n_decoded'] += 10
        self.assertIn('tok/s: 5.0', frame(34))
        data.clear()
        self.assertIn('runner unavailable', frame(36))
        data.append({'id': 0, 'id_task': 7, 'is_processing': True, 'next_token': {'n_decoded': 77}})
        self.assertIn('tok/s: n/a', frame(40))

    def test_repo_launcher_works_outside_checkout(self):
        launch = MONITOR.parents[1] / 'watch_worker.py'
        with tempfile.TemporaryDirectory() as tmp:
            run = subprocess.run([sys.executable, str(launch), '--home', tmp, '--list',
                                  '--model','team:a','--ollama-base','http://localhost:11434'],
                                 cwd=tmp, text=True, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn('No matching recorded worker tasks', run.stdout)

    def test_auto_view_ignores_old_tasks(self):
        m = import_module('worker_monitor')
        from types import SimpleNamespace
        from io import StringIO
        argv = ['monitor','--since','120','--list','--model','a:tag','--ollama-base','http://localhost:11434']
        rows = [SimpleNamespace(key='old',started=110,status='completed'), SimpleNamespace(key='new',started=121,status='running')]
        with patch.object(sys,'argv',argv), patch.object(m,'discover',return_value=(rows,[])), patch('sys.stdout',new_callable=StringIO) as out:
            m.main()
            self.assertNotIn('old',out.getvalue())
            self.assertIn('new',out.getvalue())

    def test_api_status_does_not_imply_generation(self):
        m = import_module('worker_monitor')
        def ps(url):
            self.assertEqual(url, 'http://localhost:11434/api/ps')
            return {'models': [dict(name='Q', size_vram=1024**3)]}
        meter = m.Meter('http://localhost:11434', 'Q', 'off', fetch=ps)
        text = '\n'.join(meter.lines(10, 30))
        self.assertIn('loaded', text)
        self.assertIn('1.0 GiB', text)
        self.assertIn('tok/s: n/a', text)
        self.assertNotIn('decoding', text)

    def test_runner_origin_is_loopback_only(self):
        m = import_module('worker_monitor')
        for url in ('http://example.org:9000', 'http://user@localhost:9000',
                    'http://localhost:9000/slots', 'file:///etc/hosts'):
            with self.assertRaises(ValueError):
                m.origin(url, runner=True)


class WorkerTasks(unittest.TestCase):
    def test_missing_log_does_not_hide_sibling(self):
        m = import_module('worker_tasks')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            d = home / 'cache/delegation/live/deleg_a'
            d.mkdir(parents=True)
            tasks = [dict(index=i, model='Q') for i in [0, 1]]
            (d / 'manifest.json').write_text(json.dumps(dict(started='2026-01-02 10:00:00',tasks=tasks)))
            (d / 'task-1.log').touch()
            rows, errors = m.discover(home, 'Q')
            self.assertTrue(errors)
            self.assertEqual([r.key for r in rows], ['default/deleg_a/1'])

    def test_direct_worker_not_labeled_as_supervised(self):
        m = import_module('worker_tasks')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db = home / 'profiles/local-coding-worker/state.db'
            db.parent.mkdir(parents=True)
            with closing(sqlite3.connect(db)) as c:
                c.executescript('''CREATE TABLE sessions (id, model, source, started_at, ended_at,
                    last_activity_at, end_reason, parent_session_id, output_tokens);
                    CREATE TABLE messages (id, session_id, role, content, timestamp, tool_name);
                    INSERT INTO sessions VALUES ('abc','m','oneshot',100,110,109,'cli_close',NULL,50);
                    INSERT INTO messages VALUES (1,'abc','user','Test links',101,NULL),
                        (2,'abc','system','PRIVATE',102,NULL),(3,'abc','assistant','OK',109,NULL);''')
            rows, errors = m.discover(home, 'm')
            self.assertFalse(errors)
            self.assertEqual(len(rows), 1)
            phase, lines = m.describe(rows[0], True)
            self.assertIn('closed', phase)
            self.assertEqual(lines, ['Caller -> worker: Test links', 'Worker -> caller: OK'])
            self.assertEqual(m.describe(rows[0], False)[1], [])

    def test_scoped_live_transcript(self):
        m = import_module('worker_tasks')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            d = home / 'profiles/code-supervisor/cache/delegation/live/deleg_a'
            d.mkdir(parents=True)
            manifest = dict(started='2026-01-02 10:00:00', model='worker-model', tasks=[
                dict(index=0, status='running', goal='Step 2/4: verify links', log='../wrong')])
            (d / 'manifest.json').write_text(json.dumps(manifest))
            log = d / 'task-0.log'
            log.write_text('10:00:00 user     | kickoff: Step 2/4: verify links\n'
                           '10:00:01 think    | PRIVATE\n'
                           '10:00:02 tool     | -> link_check(PRIVATE)\n')
            rows, errors = m.discover(home, 'worker-model')
            self.assertFalse(errors)
            self.assertEqual(len(rows), 1)
            self.assertEqual(m.discover(home, 'other-model')[0], [])
            hidden = m.describe(rows[0], False)
            self.assertIn('Step 2/4', str(hidden))
            self.assertIn('link_check', str(hidden))
            self.assertNotIn('verify links', str(hidden))
            with log.open('a') as f:
                f.write('10:00:03 assistant| Links OK\n10:00:04 final    | end status=completed\n')
            shown = m.describe(rows[0], True)
            self.assertIn('Supervisor -> worker', str(shown))
            self.assertIn('verify links', str(shown))
            self.assertIn('Worker -> supervisor', str(shown))
            self.assertIn('Links OK', str(shown))
            self.assertIn('completed', str(shown))
            self.assertNotIn('PRIVATE', str(shown))
