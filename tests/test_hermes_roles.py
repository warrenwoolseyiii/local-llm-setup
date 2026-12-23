"""Step 3 role definitions: roles.json, intake-routes.json, intake-rule.md, .hermes.md."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HERMES_DIR = ROOT / 'coding-env-setup' / 'hermes-setup'

EXPECTED_ROLES = {'architect', 'ask', 'debug', 'code-supervisor', 'qwen-worker', 'cloud-worker'}
EXPECTED_ROUTES = {'code-supervisor', 'architect', 'ask', 'debug'}
REMOVED_ROLES = {'designer', 'systems-architect', 'mechanical-fea', 'pcb-specialist', 'project-ops', 'local-coding-worker'}


def load_roles():
    return json.loads((HERMES_DIR / 'roles.json').read_text(encoding='utf-8'))


def load_routes():
    return json.loads((HERMES_DIR / 'intake-routes.json').read_text(encoding='utf-8'))


def load_text(path):
    return (ROOT / path).read_text(encoding='utf-8')


class TestRoleSet(unittest.TestCase):
    def test_role_set_exact(self):
        roles = load_roles()
        self.assertEqual(set(roles.keys()), EXPECTED_ROLES)

    def test_intake_routes_targets_exact(self):
        routes = load_routes()
        names = {p['name'] for p in routes['profiles']}
        self.assertEqual(names, EXPECTED_ROUTES)


class TestRemovedRolesAbsent(unittest.TestCase):
    """Removed role names must not appear in any of the four files."""

    def _check(self, path):
        text = load_text(path)
        for name in REMOVED_ROLES:
            self.assertNotIn(name, text, f"'{name}' found in {path}")

    def test_roles_json(self):
        self._check('coding-env-setup/hermes-setup/roles.json')

    def test_intake_routes_json(self):
        self._check('coding-env-setup/hermes-setup/intake-routes.json')

    def test_intake_rule_md(self):
        self._check('coding-env-setup/hermes-setup/intake-rule.md')

    def test_hermes_md(self):
        self._check('.hermes.md')


class TestSupervisorSoul(unittest.TestCase):
    def setUp(self):
        self.soul = load_roles()['code-supervisor']['soul']

    def test_contains_local_model_status(self):
        self.assertIn('local_model_status', self.soul)

    def test_contains_qwen_worker(self):
        self.assertIn('qwen-worker', self.soul)

    def test_contains_cloud_worker(self):
        self.assertIn('cloud-worker', self.soul)

    def test_contains_local_model_prefix(self):
        self.assertIn('LOCAL_MODEL_', self.soul)

    def test_contains_423(self):
        self.assertIn('423', self.soul)

    def test_contains_available(self):
        self.assertIn('available', self.soul)


class TestRoutingRule(unittest.TestCase):
    def test_intake_rule_routes_implementation_to_supervisor(self):
        text = load_text('coding-env-setup/hermes-setup/intake-rule.md')
        self.assertIn('code-supervisor', text)
        self.assertIn('implementation', text.lower())

    def test_intake_rule_honors_named_profile(self):
        text = load_text('coding-env-setup/hermes-setup/intake-rule.md')
        self.assertIn('explicitly names', text)

    def test_hermes_md_routes_implementation_to_supervisor(self):
        text = load_text('.hermes.md')
        self.assertIn('code-supervisor', text)
        self.assertIn('implementation', text.lower())

    def test_hermes_md_honors_named_profile(self):
        text = load_text('.hermes.md')
        self.assertIn('explicitly names', text)


class TestWorkerSouls(unittest.TestCase):
    def _check_worker(self, name):
        soul = load_roles()[name]['soul']
        self.assertIn('Do NOT delegate', soul)
        self.assertIn('delegate_task', soul)
        self.assertIn('local_model_status', soul)
        self.assertIn("supervisor's job", soul)

    def test_qwen_worker(self):
        self._check_worker('qwen-worker')

    def test_cloud_worker(self):
        self._check_worker('cloud-worker')


class TestToolsets(unittest.TestCase):
    def test_superset_of_workers(self):
        roles = load_roles()
        sup = set(roles['code-supervisor']['toolsets'])
        for worker in ('qwen-worker', 'cloud-worker'):
            w = set(roles[worker]['toolsets'])
            self.assertTrue(w.issubset(sup), f"{worker} toolsets {w} not subset of supervisor {sup}")

    def test_workers_have_file_and_terminal(self):
        roles = load_roles()
        for worker in ('qwen-worker', 'cloud-worker'):
            ts = set(roles[worker]['toolsets'])
            self.assertTrue({'file', 'terminal'}.issubset(ts), f"{worker} missing file/terminal: {ts}")

    def test_supervisor_has_delegation(self):
        roles = load_roles()
        self.assertIn('delegation', roles['code-supervisor']['toolsets'])

    def test_workers_no_delegation(self):
        roles = load_roles()
        for worker in ('qwen-worker', 'cloud-worker'):
            self.assertNotIn('delegation', roles[worker]['toolsets'])


class TestAskNoApprovalsDeny(unittest.TestCase):
    def test_ask_has_no_approvals_deny(self):
        roles = load_roles()
        self.assertNotIn('approvals_deny', roles['ask'])

    def test_ask_note_mentions_file_and_write(self):
        roles = load_roles()
        note = roles['ask']['note']
        self.assertIn('file', note)
        self.assertIn('write', note)


class TestMcpTool(unittest.TestCase):
    def test_default_and_supervisor_declare_mcp_workers_never(self):
        roles = load_roles()
        manifest = json.loads((HERMES_DIR / 'model-manifest.json').read_text(encoding='utf-8'))
        declared = {n for n, p in manifest['mcp']['profiles'].items() if p['declares_mcp']}
        self.assertEqual(declared, {'default', 'code-supervisor'})
        self.assertTrue(manifest['mcp']['profiles']['default']['inherit_mcp_toolsets'])
        self.assertFalse(manifest['mcp']['profiles']['code-supervisor']['inherit_mcp_toolsets'])
        for name, role in roles.items():
            if name == 'code-supervisor':
                self.assertIn('mcp_tools', role)
                self.assertIn('local_model_status', role['mcp_tools'])
                self.assertIs(role['inherit_mcp_toolsets'], False)
            else:
                self.assertNotIn('mcp_tools', role, f"{name} should not declare mcp_tools")
                self.assertNotIn(name, declared)

    def test_intake_rule_forbids_default_calling_status(self):
        rule = load_text('coding-env-setup/hermes-setup/intake-rule.md')
        self.assertIn('Do not call `local_model_status`', rule)
        self.assertNotIn('watch_worker', rule)


if __name__ == '__main__':
    unittest.main()
