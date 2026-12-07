import sys
import subprocess
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
sys.path.insert(0, str(SETUP))


class ModelSelection(unittest.TestCase):
    def test_supervisor_sees_monitor_ownership_not_another_launch_request(self):
        runner = import_module('run_local_task')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'my brief.txt'; path.write_bytes(b'Original brief.')
            with patch.object(sys,'argv',['run_local_task','--supervised','--query-file',str(path)]), \
                 patch.object(runner.shutil,'which',return_value='hermes'), \
                 patch.object(runner,'resolve_target',return_value=('test:tag','http://localhost:11434')), \
                 patch.object(runner,'worker_config',return_value='[]'), patch.object(runner,'get_json',return_value={}), \
                 patch.object(runner,'local_tags',return_value=['test:tag']), patch.object(runner,'run_monitored',return_value=0) as run:
                self.assertEqual(runner.main(),0)
                job, _, brief = run.call_args.args
                self.assertEqual(job[-1],'-')
                self.assertIn(b'monitor owned by caller',brief)
                self.assertTrue(brief.endswith(b'Original brief.'))

    def test_setup_prompt_can_apply_model_without_touching_coordinator(self):
        setup = import_module('configure_worker')
        catalog = {'models':[{'name':'team/chosen:rev','size':17,'details':{'format':'gguf'}}]}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp); cfg = home/'profiles'/'local-coding-worker'/'config.yaml'
            cfg.parent.mkdir(parents=True); cfg.touch()
            with patch.object(setup,'get_json',return_value=catalog), patch.object(setup,'worker_config',return_value=str(cfg)), \
                 patch.object(setup,'apply_selection') as apply, redirect_stdout(StringIO()), \
                 patch('builtins.input',side_effect=['1','yes','']):
                self.assertEqual(setup.main(['--ollama-base','https://team.example:9443']),0)
                apply.assert_called_once_with('https://team.example:9443','team/chosen:rev')
                self.assertFalse((home/'SOUL.md').exists())

    def test_rule_install_is_additive_repeatable_and_refuses_a_conflict(self):
        setup = import_module('configure_worker')
        with tempfile.TemporaryDirectory() as tmp:
            soul = Path(tmp) / 'SOUL.md'
            original = b'Existing owner instructions.\r\n'
            soul.write_bytes(original)
            self.assertTrue(setup.install_rule(soul))
            installed = soul.read_bytes()
            self.assertTrue(installed.startswith(original))
            self.assertIn(b'watch_worker.py --since',installed)
            self.assertFalse(setup.install_rule(soul))
            self.assertEqual(soul.read_bytes(),installed)
            modified = installed.replace(b'watch_worker.py',b'another_watcher.py')
            soul.write_bytes(modified)
            with self.assertRaises(ValueError):
                setup.install_rule(soul)
            self.assertEqual(soul.read_bytes(),modified)

    def test_cli_watcher_runs_alongside_job_and_preserves_exit_code(self):
        runner = import_module('run_local_task')
        with tempfile.TemporaryDirectory() as tmp:
            signal = str(Path(tmp) / 'opened')
            watcher = [sys.executable,'-c','import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(20)',signal]
            job = [sys.executable,'-c','import sys,time,pathlib; p=pathlib.Path(sys.argv[1]); end=time.monotonic()+3\nwhile not p.exists() and time.monotonic()<end: time.sleep(.02)\nsys.exit(17 if p.exists() else 2)',signal]
            with patch.object(runner.subprocess,'Popen', wraps=subprocess.Popen) as spawn:
                self.assertEqual(runner.run_monitored(job, watcher), 17)
                self.assertEqual(spawn.call_args_list[0].args[0],watcher)

    def test_confirmed_selection_writes_only_worker_keys_and_reads_back(self):
        setup = import_module('configure_worker')
        state = {'default':'old:tag','base_url':'http://localhost:11434/v1','provider':'custom','api_mode':'chat_completions'}
        calls = []
        def cli(*args):
            calls.append(args)
            if args[0] == 'set':
                state[args[1].removeprefix('model.')] = args[2]
            return '[]'
        with patch.object(setup, 'worker_config', side_effect=cli), \
             patch.object(setup, 'read_worker_model', side_effect=lambda: dict(state)):
            setup.apply_selection('https://team.example:8443', 'team/new:tag')
        self.assertEqual(state['base_url'], 'https://team.example:8443/v1')
        self.assertEqual(state['default'], 'team/new:tag')
        self.assertEqual({a[1] for a in calls if a[0]=='set'}, {'model.default','model.base_url'})

    def test_only_exact_installed_local_tags(self):
        setup = import_module('configure_worker')
        result = setup.local_tags({'models': [
            {'name': 'team/a:small', 'size': 42, 'details': {'format': 'gguf'}},
            {'name': 'team/a:small', 'size': 42, 'details': {'format': 'gguf'}},
            {'name': 'b:other', 'size': 7, 'details': {'format': 'safetensors'}},
            {'name': 'x:cloud', 'size': 42, 'details': {'format': 'gguf'}},
            {'name': 'remote', 'remote_model': 'x', 'size': 42}, {'name': 'no-weights'}, None]})
        self.assertEqual(result, ['b:other', 'team/a:small'])
        self.assertEqual(setup.choose_tag(result, '2'), 'team/a:small')
        self.assertEqual(setup.choose_tag(result, 'b:other'), 'b:other')
        for bad in ['', ' b:other', 'b', '0', '-1', '3']:
            with self.assertRaises(ValueError):
                setup.choose_tag(result, bad)
