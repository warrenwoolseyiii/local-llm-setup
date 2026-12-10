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
        for required in ('three failed attempts', 'same', 'take over', 'compile', 'flash', 'approval'):
            self.assertIn(required, supervisor)
        self.assertNotIn('only when absolutely necessary', supervisor)

    def test_coordinator_routes_are_explicit_and_do_not_route_back_to_default(self):
        path = SETUP / 'intake-routes.json'
        self.assertTrue(path.is_file(), 'missing intake profile allowlist')
        routes = json.loads(path.read_text(encoding='utf-8'))
        entries = routes['profiles']
        self.assertEqual({row['name'] for row in entries}, {'designer', 'code-supervisor'})
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(row['description'].strip() for row in entries))
        self.assertTrue(all(row['name'] != 'default' for row in entries))
