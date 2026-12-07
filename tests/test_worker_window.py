import sys
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'
sys.path.insert(0, str(SETUP))


class WindowTelemetry(unittest.TestCase):
    def test_numeric_decode_value_clears_on_idle_or_outage(self):
        m = import_module('worker_monitor')
        slot: dict = dict(id=0, id_task=2, is_processing=True, next_token={'n_decoded': 12})
        def telemetry(url):
            return {'models':[{'name':'m'}]} if url.endswith('/api/ps') else [slot]
        meter = m.Meter('http://localhost:11434','m','http://localhost:1234',fetch=telemetry)
        meter.lines(0,30)
        self.assertIsNone(meter.decode_tps)
        slot['next_token']['n_decoded'] = 32
        meter.lines(2,30)
        self.assertEqual(meter.decode_tps,10.0)
        slot['is_processing'] = False
        meter.lines(4,30)
        self.assertIsNone(meter.decode_tps)
        meter.fetch = lambda url: {'models':[]}
        meter.lines(6,30)
        self.assertIsNone(meter.decode_tps)

    def test_device_samples_keep_zero_and_drop_unavailable(self):
        gpu = import_module('worker_gpu')
        data = '0, NVIDIA RTX 5080, 0\n1, "Example, GPU", 99\n2, no stats, [N/A]\n3, broken, 101\n'
        self.assertEqual(gpu.parse_gpus(data), [(0, 'NVIDIA RTX 5080', 0), (1, 'Example, GPU', 99)])
        self.assertEqual(gpu.parse_gpus(''), [])

    def test_remote_target_never_probes_client_gpu(self):
        gpu = import_module('worker_gpu')
        with patch.object(gpu.subprocess,'run',side_effect=AssertionError('client GPU was read')):
            self.assertEqual(gpu.sample_gpus(False), [])

    def test_popup_shares_task_privacy_and_model_with_terminal(self):
        from types import SimpleNamespace
        m = import_module('worker_monitor')
        args = SimpleNamespace(model='chosen:tag',home=Path('.'),host_only=False,task='parent/job/0',since=None,exchange=False,quiet_after=30)
        meter = m.Meter('http://localhost:11434','chosen:tag','off',fetch=lambda url:{'models':[]})
        task = SimpleNamespace(started=0,updated=0,key=args.task,status='completed')
        with patch.object(m,'discover',return_value=([task],[])), patch.object(m,'describe',return_value=('completed',[])) as read:
            frame = m.snapshot(args,meter)
        read.assert_called_once_with(task,False)
        self.assertIn('Step: completed',frame.events)
        self.assertIsNone(frame.rate)
        self.assertEqual(frame.model,'chosen:tag')


class PopupTests(unittest.TestCase):
    def test_opt_in_pins_visible_task_and_hiding_invalidates_inflight_text(self):
        ui = import_module('worker_window')
        scope = ui.TextScope(False, None)
        original = scope.request()
        scope.choose(True, 'local-coding-worker/session-one')
        visible = scope.request()
        self.assertEqual(visible[1:],(True,'local-coding-worker/session-one'))
        self.assertNotEqual(original[0],visible[0])
        scope.choose(False,None)
        hidden = scope.request()
        self.assertNotEqual(visible[0],hidden[0])
        self.assertEqual(hidden[1:],(False,None))

    def test_auto_uses_window_only_for_local_interactive_desktop(self):
        m = import_module('worker_monitor')
        self.assertTrue(m.use_window(None,True,{},'win32'))
        self.assertFalse(m.use_window(None,True,{'SSH_CONNECTION':'yes'},'win32'))
        self.assertFalse(m.use_window(None,False,{},'win32'))
        self.assertFalse(m.use_window(None,True,{},'linux'))
        self.assertFalse(m.use_window('terminal',True,{},'win32'))
        self.assertTrue(m.use_window('window',False,{},'win32'))

    def test_real_widgets_refresh_without_repeating_log_or_retaining_stale_metrics(self):
        from types import SimpleNamespace
        ui = import_module('worker_window')
        try:
            import tkinter as tk
        except ImportError:
            self.skipTest('Tk not installed')
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        view = ui.Dashboard(root,'team/model:rev',True,False,False)
        frame = SimpleNamespace(stamp='12:01:02',rate=42.25,phases=('decoding',),key='fixture/0',
                                telemetry=['Ollama: selected model loaded'],events=['Step: checking'],freshness='')
        view.render(frame,[(0,'NVIDIA test',0)])
        view.render(frame,[(0,'NVIDIA test',86)])
        self.assertIn('42.',view.rate.value.get())
        self.assertIn('86',view.gpu.value.get())
        self.assertEqual(view.model_label.cget('text'),'team/model:rev')
        self.assertEqual(view.log.get('1.0','end').count('Step: checking'),1)
        view.toggle.invoke()
        self.assertEqual(view.scope.request()[1:],(True,'fixture/0'))
        frame.events = ['Worker -> caller: fixture reply']
        view.render(frame,[])
        self.assertIn('fixture reply',view.log.get('1.0','end'))
        view.toggle.invoke()
        self.assertNotIn('fixture reply',view.log.get('1.0','end'))
        frame.rate = None
        view.render(frame,[])
        self.assertEqual(view.gpu.value.get(),'n/a')
        self.assertEqual(view.rate.value.get(),'n/a')
