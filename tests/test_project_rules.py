"""Exercise the distributor against disposable projects, never user profiles."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / 'coding-env-setup' / 'project_rules.py'
FILES = {'.hermes.md', '.roomodes', '.github/copilot-instructions.md',
         '.roo/rules/10-engineering.md', '.roo/rules-orchestrator/10-route-implementation-to-code-supervisor.md'}


class ProjectRulesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name)

    def invoke(self, *args, ok=True):
        r = subprocess.run([sys.executable, str(INSTALLER), '--project', str(self.project), *args], capture_output=True, text=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r

    def test_explicit_apply_idempotent_and_cleanup(self):
        self.invoke()
        self.assertEqual(list(self.project.iterdir()), [])
        self.invoke('--apply')
        for f in FILES:
            self.assertEqual((self.project / f).read_bytes(), (ROOT / f).read_bytes())
        self.invoke('--apply')
        own = self.project / '.roo' / 'personal.md'
        own.write_text('mine')
        self.invoke('--remove')
        self.assertTrue(all(not (self.project / f).exists() for f in FILES))
        self.assertEqual(own.read_text(), 'mine')

    def test_conflict_prevents_partial_install(self):
        custom = self.project / '.roomodes'
        custom.write_text('customModes: []')
        self.invoke('--apply', ok=False)
        self.assertEqual(list(self.project.iterdir()), [custom])

    def test_existing_identical_and_modified_files_are_preserved(self):
        existing = self.project / '.hermes.md'
        existing.write_bytes((ROOT / '.hermes.md').read_bytes())
        self.invoke('--apply')
        modified = self.project / '.github/copilot-instructions.md'
        modified.write_text('user changes')
        self.invoke('--remove')
        self.assertTrue(existing.exists())
        self.assertEqual(modified.read_text(), 'user changes')
        self.assertFalse((self.project / '.roomodes').exists())

    def test_non_directory_ancestor_refuses_before_writing(self):
        blocker = self.project / '.github'
        blocker.write_text('owned by project')
        self.invoke('--apply', ok=False)
        self.assertEqual(list(self.project.iterdir()), [blocker])

    def test_receipt_write_failure_rolls_back_only_new_files(self):
        import runpy
        from unittest.mock import patch
        run = runpy.run_path(str(INSTALLER))['run']
        keep = self.project / '.hermes.md'
        keep.write_bytes((ROOT / keep.name).read_bytes())
        with patch.object(Path, 'replace', side_effect=OSError('receipt write failed')):
            with self.assertRaises(OSError):
                run(self.project, apply=True)
        self.assertEqual([p for p in self.project.rglob('*') if p.is_file()], [keep])

    def test_shadowed_fallback_rules_are_not_silently_disabled(self):
        for name in ('AGENTS.md', '.roorules', '.roorules-orchestrator', '.cursor/rules/local.mdc'):
            with self.subTest(name=name):
                f = self.project / name
                f.parent.mkdir(exist_ok=True, parents=True)
                f.write_text('custom policy')
                self.assertIn('merge', self.invoke('--apply', ok=False).stderr.lower())
                self.assertFalse((self.project / '.hermes.md').exists())
                f.unlink()

    def test_project_root_link_refused(self):
        link = self.project / 'linked'
        with tempfile.TemporaryDirectory() as external:
            try:
                link.symlink_to(external, target_is_directory=True)
            except OSError:
                if os.name != 'nt': raise
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), external], check=True, capture_output=True)
            self.project = link
            self.invoke('--apply', ok=False)
            self.assertEqual(list(Path(external).iterdir()), [])

    def test_linked_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as external:
            try:
                (self.project / '.github').symlink_to(external, target_is_directory=True)
            except OSError:
                if os.name != 'nt': raise
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.project / '.github'), external], check=True, capture_output=True)
            self.invoke('--apply', ok=False)
            self.assertEqual(list(Path(external).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
