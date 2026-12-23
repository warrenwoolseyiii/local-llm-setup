import json
from pathlib import Path
import unittest

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'


class PrimerWorkflow(unittest.TestCase):
    def test_supervisor_is_delegate_only_with_mcp_routing(self):
        # Step 3: supervisor is delegate-only with MCP routing
        roles = json.loads((SETUP / 'roles.json').read_text(encoding='utf-8'))
        supervisor = roles['code-supervisor']['soul'].lower()
        for required in ('local_model_status', 'qwen-worker', 'cloud-worker',
                         'delegate_task', 'delegate-only', 'never implement'):
            self.assertIn(required, supervisor)
        self.assertNotIn('good fit', supervisor)
        self.assertNotIn('local worker', supervisor)

    def test_active_coordinator_guidance_uses_fit_based_worker_policy(self):
        # Step 3: routing rule replaced fit-based policy; check step-3 files only
        root = SETUP.parents[1]
        sources = {
            'project rules': (root / '.hermes.md').read_text(encoding='utf-8'),
            'intake': (SETUP / 'intake-rule.md').read_text(encoding='utf-8'),
        }
        routes = json.loads((SETUP / 'intake-routes.json').read_text(encoding='utf-8'))
        sources['route description'] = next(row['description'] for row in routes['profiles']
                                             if row['name'] == 'code-supervisor')
        for name, text in sources.items():
            with self.subTest(source=name):
                normalized = text.lower()
                self.assertIn('code-supervisor', normalized)
                self.assertIn('implementation', normalized)
                self.assertNotIn('have the supervisor try the local worker first', normalized)

    def test_coordinator_routes_are_explicit_and_do_not_route_back_to_default(self):
        path = SETUP / 'intake-routes.json'
        self.assertTrue(path.is_file(), 'missing intake profile allowlist')
        routes = json.loads(path.read_text(encoding='utf-8'))
        entries = routes['profiles']
        self.assertEqual({row['name'] for row in entries},
                         {'code-supervisor', 'architect', 'ask', 'debug'})
        self.assertEqual(len(entries), 4)
        self.assertTrue(all(row['description'].strip() for row in entries))
        self.assertTrue(all(row['name'] != 'default' for row in entries))
