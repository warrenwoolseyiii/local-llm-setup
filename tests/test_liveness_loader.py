"""Real Hermes loader, real installed advanced-delegation source, synthetic home and routes."""
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.test_liveness_backend import BACKEND, PLUGIN, WORKER, sandbox

class LoaderTests(unittest.TestCase):
    def test_real_loader_wraps_real_scoped_provider_and_missing_backends_close(self):
        override = os.environ.get('LIVENESS_TEST_ADVANCED_DELEGATION')
        if not override or not (Path(override) / 'profile_routes.py').is_file():
            self.skipTest('Set LIVENESS_TEST_ADVANCED_DELEGATION to installed advanced-delegation source')
        advanced = Path(override).resolve()
        stack, home = sandbox(self)
        from agent import delegation_registry
        from agent.subagents import routes
        from hermes_cli.plugins import PluginManager
        from hermes_cli.plugins_manifest import parse_manifest_file

        settings = {'backend': BACKEND, 'backends': {'profile_routes': {
            'profiles': [{'name': WORKER, 'description': 'synthetic'}, {'name': 'other'}], 'default': WORKER,
        }}}
        config = {'plugins': {'isolation': 'in_process'}, 'delegation': settings}
        stack.enter_context(patch('hermes_cli.config.load_config_readonly', return_value=config))
        stack.enter_context(patch('hermes_cli.config.load_config', return_value=config))
        # Keep the loader's version gate but replace the installed version query (which runs git).
        stack.enter_context(patch('hermes_cli.plugins_manifest.running_hermes_version', return_value='0.22.5'))
        # No discovery beyond the two synthetic plugin entries, including on registry's missing-backend path.
        stack.enter_context(patch('hermes_cli.plugins.discover_plugins', return_value=None))
        manager = PluginManager(scope_key=str(home), owner_home=home)
        stack.callback(manager.unload)
        for source in (PLUGIN, advanced):
            target = home / 'plugins' / source.name
            target.mkdir(parents=True)
            for name in ('plugin.yaml', '__init__.py'):
                shutil.copyfile(source / name, target / name)
            if source == advanced:
                for name in ('model_map.py', 'profile_routes.py', 'cli.py', 'slash.py', 'store.py',
                             'skills/model-routing/SKILL.md'):
                    (target / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source / name, target / name)
            else:
                for name in ('probe_http.py', 'route_snapshot.py'):
                    shutil.copyfile(source / name, target / name)
            manifest = parse_manifest_file(target / 'plugin.yaml', target, 'user', '')
            assert manifest is not None
            manager._load_plugin(manifest)
            loaded = manager._plugins[source.name]
            self.assertTrue(loaded.enabled, loaded.error)
            if source == PLUGIN:
                wrapper = loaded.module
                missing_base, error = routes.resolve_task_routes([{'goal': 'synthetic'}], settings, None)
                self.assertIsNone(error)
                self.assertIn('LOCAL_WORKER_LIVENESS_REFUSED reason=base_route_unavailable', missing_base[0].error or '')

        active = routes._active_provider(settings)
        base = getattr(delegation_registry, 'get_provider')('profile_routes')
        self.assertIsNotNone(base)
        self.assertIn('advanced_delegation', base.__class__.__module__)
        self.assertEqual(routes.schema_extension(settings), routes.schema_extension({**settings, 'backend': 'profile_routes'}))
        declared = routes._declared_parameters(active, settings)
        with patch.object(wrapper, '_worker_config', return_value=('model:tag', 'http://localhost')), \
             patch.object(wrapper, '_probe', return_value='RESPONSIVE') as probe:
            self.assertEqual(routes._route_one(active, declared, 0, {'goal': 'synthetic'}, settings),
                             {'profile': WORKER, 'label': WORKER})
            self.assertEqual(routes._route_one(active, declared, 1, {'goal': 'synthetic', 'profile': 'other'}, settings),
                             {'profile': 'other', 'label': 'other'})
            probe.assert_called_once()
        self.assertTrue(manager.unload(PLUGIN.name))
        with patch.object(routes, '_route_to_task_route', side_effect=AssertionError('late dispatch')):
            result, error = routes.resolve_task_routes([{'goal': 'synthetic'}], settings, None)
        self.assertEqual(result, [])
        self.assertIn("Delegation backend 'local_worker_liveness' is not installed", error or '')
        self.assertIn('No subagent was started.', error or '')
