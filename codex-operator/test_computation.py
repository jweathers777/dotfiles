import json
import os
from pathlib import Path
import subprocess
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import computation


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.fake = self.folder / 'codex'
        self.calls = self.folder / 'calls'
        self.fake.write_text('#!' + sys.executable + '\nimport sys\nfrom pathlib import Path\nwith Path(' + repr(str(self.calls)) + ').open("a") as f: f.write(repr(sys.argv[1:])+"\\n")\n')
        self.fake.chmod(0o755)
        self.state = dict(id='sample', phase='pending', thread='origin-chat',
                          command=[sys.executable, '-c', 'print(42)'],
                          codex=str(self.fake), cwd=str(self.folder), environment={},
                          checkpoint=str(self.folder / 'result'), message='Analyze results')
        computation.save(self.folder / 'state.json', self.state)

    def tearDown(self):
        self.temp.cleanup()

    def read(self):
        return json.loads((self.folder / 'state.json').read_text())

    def test_completion_and_duplicate_dispatch(self):
        computation.dispatch(self.folder)
        computation.dispatch(self.folder)
        self.assertEqual(self.read()['phase'], 'accepted')
        calls = self.calls.read_text().splitlines()
        self.assertEqual(len(calls), 1)
        self.assertIn('origin-chat', calls[0])
        self.assertIn('--resume', calls[0])
        self.assertEqual((self.folder / 'command.log').read_text().strip(), '42')

    def test_failure_is_delivered(self):
        self.state['command'] = [sys.executable, '-c', 'raise SystemExit(7)']
        computation.save(self.folder / 'state.json', self.state)
        computation.dispatch(self.folder)
        self.assertEqual(self.read()['outcome'], 'failure')
        self.assertEqual(self.read()['returncode'], 7)
        self.assertTrue(self.calls.exists())

    def test_crash_recovery_does_not_repeat_command(self):
        self.state['phase'] = 'running'
        computation.save(self.folder / 'state.json', self.state)
        computation.dispatch(self.folder)
        self.assertEqual(self.read()['outcome'], 'interrupted')
        self.assertFalse((self.folder / 'command.log').exists())
        self.assertTrue(self.calls.exists())

    def test_uncertain_delivery_does_not_retry(self):
        with patch.object(computation.subprocess, 'run', side_effect=subprocess.TimeoutExpired('queue', 30)):
            computation.dispatch(self.folder)
        self.assertEqual(self.read()['phase'], 'uncertain')
        computation.dispatch(self.folder)
        self.assertFalse(self.calls.exists())

    def test_failed_resume_is_not_acknowledged(self):
        with patch.object(computation.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'queued', 'warning: failed resume')):
            computation.dispatch(self.folder)
        self.assertEqual(self.read()['phase'], 'accepted')
        self.assertNotIn('acknowledged', self.read())

    def test_quiet_work_and_routine_transition_make_no_requests(self):
        # Two preapproved phases execute inside one command. A file releases the
        # second phase, so the test observes a quiet interval deterministically.
        gate = self.folder / 'release'
        first = self.folder / 'phase-one'
        self.state['command'] = [sys.executable, '-c',
            'from pathlib import Path; import time; '
            f'Path({str(first)!r}).write_text("done")\n'
            f'while not Path({str(gate)!r}).exists(): time.sleep(.01)\n'
            'print("phase two complete")']
        computation.save(self.folder / 'state.json', self.state)
        worker = subprocess.Popen([sys.executable, '-c',
            f'from pathlib import Path; import computation; computation.dispatch(Path({str(self.folder)!r}))'],
            cwd=Path(computation.__file__).parent)
        try:
            deadline = time.monotonic() + 5
            while not first.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(first.exists())
            self.assertFalse(self.calls.exists())
            gate.touch()
            self.assertEqual(worker.wait(timeout=5), 0)
            self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()

    def start_worker(self):
        return subprocess.Popen([sys.executable, '-c',
            f'from pathlib import Path; import computation; computation.dispatch(Path({str(self.folder)!r}))'],
            cwd=Path(computation.__file__).parent)

    def until_file(self, path):
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(path.exists())

    def test_ack_waits_for_inflight_delivery(self):
        gate = self.folder / 'release'
        self.fake.write_text('#!' + sys.executable + '\nimport time\nfrom pathlib import Path\n'
            + f'Path({str(self.calls)!r}).touch()\n'
            + f'while not Path({str(gate)!r}).exists(): time.sleep(.01)\n')
        worker = self.start_worker()
        ack = None
        try:
            self.until_file(self.calls)
            env = dict(os.environ, CODEX_THREAD_ID='origin-chat', CODEX_COMPUTATIONS=str(self.folder.parent))
            ack = subprocess.Popen([sys.executable, computation.__file__, 'ack', self.folder.name], env=env)
            time.sleep(.05)
            self.assertIsNone(ack.poll())
            gate.touch()
            self.assertEqual(worker.wait(timeout=5), 0)
            self.assertEqual(ack.wait(timeout=5), 0)
            self.assertEqual(self.read()['phase'], 'acknowledged')
        finally:
            gate.touch()
            for process in (worker, ack):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.wait()

    def test_interruption_reports_once_and_settles_own_child(self):
        started = self.folder / 'started'
        self.state['command'] = [sys.executable, '-c',
            f'from pathlib import Path; import time; Path({str(started)!r}).touch(); time.sleep(60)']
        computation.save(self.folder / 'state.json', self.state)
        worker = self.start_worker()
        try:
            self.until_file(started)
            worker.send_signal(signal.SIGTERM)
            self.assertEqual(worker.wait(timeout=10), 0)
            state = self.read()
            self.assertEqual(state['outcome'], 'interrupted')
            self.assertTrue(state['process_group_settled'])
            self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()

    def test_cleanup_error_still_delivers_outcome(self):
        with patch.object(computation, 'settle_group', side_effect=OSError('cleanup error')):
            computation.dispatch(self.folder)
        self.assertEqual(self.read()['outcome'], 'interrupted')
        self.assertIn('cleanup_error', self.read())
        self.assertTrue(self.calls.exists())

    def test_unavailable_chat_does_not_repeat_requests(self):
        with patch.object(computation.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', 'not found')) as queue:
            computation.dispatch(self.folder)
            computation.dispatch(self.folder)
        self.assertEqual(queue.call_count, 1)
        self.assertEqual(self.read()['phase'], 'uncertain')
        self.assertEqual((self.folder / 'command.log').read_text().strip(), '42')

    def test_unacknowledged_delivery_alerts_once_without_model(self):
        self.state.update(phase='accepted', delivery_started=0)
        computation.save(self.folder / 'state.json', self.state)
        with patch.object(computation.subprocess, 'run') as alert:
            computation.alert_undelivered(self.folder)
            computation.alert_undelivered(self.folder)
        self.assertEqual(alert.call_count, 1)
        self.assertEqual(alert.call_args.args[0][0], 'osascript')

    def test_duplicate_launch_rejected_before_execution(self):
        args = type('Args', (), dict(id=self.folder.name, thread='origin-chat',
            command=['true'], checkpoint='checkpoint', message='done'))()
        with patch.object(computation, 'ROOT', self.folder.parent), \
                patch.object(computation.shutil, 'which', return_value=str(self.fake)), \
                patch.object(computation.subprocess, 'run'):
            with self.assertRaises(FileExistsError):
                computation.launch(args)
        self.assertFalse(self.calls.exists())



if __name__ == '__main__':
    unittest.main()
