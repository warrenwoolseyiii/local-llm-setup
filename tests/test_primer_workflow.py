import json
from pathlib import Path
import unittest

SETUP = Path(__file__).resolve().parents[1] / 'coding-env-setup' / 'hermes-setup'


class PrimerWorkflow(unittest.TestCase):
    def test_designer_and_supervisor_have_distinct_handoffs(self):
        roles = json.loads((SETUP / 'roles.json').read_text(encoding='utf-8'))
        self.assertIn('designer', roles)
        self.assertIn('acceptance', roles['designer']['soul'].lower())
        supervisor = roles['code-supervisor']['soul'].lower()
        for required in ('local worker', 'good fit', 'directly', 'record',
                         'compile', 'flash', 'approval'):
            self.assertIn(required, supervisor)
        self.assertNotIn('give the local worker the first attempt at each bounded item', supervisor)
        self.assertNotIn('count a confirmed dispatch failure', supervisor)
        self.assertNotIn('only when absolutely necessary', supervisor)
        for required in ('pending or unknown outcomes', 'not count',
                         'reconcile partial writes', 'resolve ownership',
                         'independent supervisor verification'):
            self.assertIn(required, supervisor)

    def test_active_coordinator_guidance_uses_fit_based_worker_policy(self):
        root = SETUP.parents[1]
        sources = {
            'project rules': (root / '.hermes.md').read_text(encoding='utf-8'),
            'intake': (SETUP / 'intake-rule.md').read_text(encoding='utf-8'),
            'setup overview': (SETUP / 'README.md').read_text(encoding='utf-8'),
            'setup guide': (SETUP / 'developer-setup.md').read_text(encoding='utf-8'),
        }
        routes = json.loads((SETUP / 'intake-routes.json').read_text(encoding='utf-8'))
        sources['route description'] = next(row['description'] for row in routes['profiles']
                                            if row['name'] == 'code-supervisor')
        for name, text in sources.items():
            with self.subTest(source=name):
                normalized = text.lower()
                self.assertIn('good fit', normalized)
                self.assertNotIn('have the supervisor try the local worker first', normalized)
                self.assertNotIn('the supervisor tries bounded work with `local-coding-worker` first', normalized)

    def test_coordinator_routes_are_explicit_and_do_not_route_back_to_default(self):
        path = SETUP / 'intake-routes.json'
        self.assertTrue(path.is_file(), 'missing intake profile allowlist')
        routes = json.loads(path.read_text(encoding='utf-8'))
        entries = routes['profiles']
        self.assertEqual({row['name'] for row in entries}, {'designer', 'code-supervisor'})
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(row['description'].strip() for row in entries))
        self.assertTrue(all(row['name'] != 'default' for row in entries))
