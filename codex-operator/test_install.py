import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import install


class InstallTests(unittest.TestCase):
    def test_running_job_and_inflight_delivery_prevent_replacement(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            job = home / '.local/state/codex-computations/job'
            job.mkdir(parents=True)
            path = job / 'state.json'
            path.write_text(json.dumps(dict(phase='running')))
            with self.assertRaisesRegex(RuntimeError, 'Active computation'):
                install.install(home, Path(__file__).parent)
            path.write_text(json.dumps(dict(phase='uncertain')))
            with (job / 'lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaisesRegex(RuntimeError, 'Active delivery'):
                    install.install(home, Path(__file__).parent)

    def test_unrelated_global_instructions_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            path = home / '.codex/AGENTS.md'
            path.parent.mkdir()
            path.write_text('existing instructions')
            with self.assertRaisesRegex(RuntimeError, 'Merge existing global'):
                install.install(home, Path(__file__).parent)
            self.assertEqual(path.read_text(), 'existing instructions')

    def test_install_is_independent_of_source_worktree(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(install.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            home = Path(folder)
            source = Path(__file__).parent
            install.install(home, source)
            target = home / '.local/share/codex-operator'
            self.assertFalse(target.is_symlink())
            self.assertEqual((home / '.local/bin/codex-computation').resolve(), (target / 'computation.py').resolve())
            self.assertEqual((home / '.codex/AGENTS.md').read_text(), (source / 'AGENTS.md').read_text())
            install.install(home, source)


if __name__ == '__main__':
    unittest.main()
