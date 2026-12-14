#!/usr/bin/env python3
"""Durable local computation launcher and one-shot Codex completion delivery."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

from notify_exit import settle_group

ROOT = Path(os.environ.get('CODEX_COMPUTATIONS', Path.home() / '.local/state/codex-computations'))
SERVICE = 'com.johnweathers.codex-computations'


def save(path, data):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w') as stream:
        json.dump(data, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    descriptor = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def job_path(name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}', name):
        raise ValueError('Use a short job ID containing letters, digits, dots, underscores or hyphens')
    return ROOT / name


@contextlib.contextmanager
def locked(folder, blocking=False):
    with (folder / 'lock').open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def dispatch(folder):
    """One worker owns the lock through execution and the single queue attempt."""
    try:
        with locked(folder):
            path = folder / 'state.json'
            state = json.loads(path.read_text())
            if state['phase'] in ('accepted', 'uncertain', 'acknowledged'):
                return
            if state['phase'] == 'running':
                # The previous worker lost its lock without committing an outcome.
                # Its command might have external effects. Never run it twice.
                state.update(phase='finished', outcome='interrupted', returncode=None,
                             detail='Controller stopped; execution status is unknown. The recorded child may still run. Reconcile effects before resuming; never kill a PID without verifying its identity.')
                save(path, state)
            if state['phase'] == 'pending':
                state.update(phase='running', started=time.time())
                save(path, state)
                env = dict(os.environ, **state['environment'], CODEX_COMPUTATION_ID=state['id'])
                child = None
                def stop(signum, frame):
                    if child is not None:
                        try:
                            os.killpg(child.pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    raise InterruptedError(f'Controller signal {signum}')
                for sig in (signal.SIGTERM, signal.SIGINT):
                    signal.signal(sig, stop)
                try:
                    with (folder / 'command.log').open('ab') as log:
                        child = subprocess.Popen(state['command'], cwd=state['cwd'], env=env,
                                                 stdout=log, stderr=subprocess.STDOUT,
                                                 start_new_session=True)
                        state.update(child_pid=child.pid, child_started=time.time())
                        save(path, state)
                        code = child.wait()
                    state.update(outcome='success' if code == 0 else
                                 ('interrupted' if code < 0 else 'failure'), returncode=code)
                except BaseException as error:
                    state.update(outcome='interrupted', detail=str(error), returncode=None)
                finally:
                    for sig in (signal.SIGTERM, signal.SIGINT):
                        signal.signal(sig, signal.SIG_IGN)
                    if child is not None:
                        try:
                            if child.poll() is None:
                                try:
                                    child.wait(timeout=2)
                                except subprocess.TimeoutExpired:
                                    try:
                                        os.killpg(child.pid, signal.SIGKILL)
                                    except ProcessLookupError:
                                        pass
                                    child.wait(timeout=5)
                            state.update(settle_group(child.pid))
                            if state['residual_group_detected'] or not state['process_group_settled']:
                                state['outcome'] = 'interrupted'
                        except Exception as error:
                            state.update(outcome='interrupted', cleanup_error=repr(error),
                                         process_group_settled=False)
                    state.update(phase='finished', finished=time.time())
                    save(path, state)
            # Commit the attempt BEFORE sending. A crash or timeout can leave an
            # accepted message. A restart must not submit another model prompt.
            state.update(phase='uncertain', delivery_started=time.time())
            save(path, state)
            prompt = (f"Computation {state['id']} finished with {state['outcome']}. "
                      f"Read {path} and {folder / 'command.log'}. "
                      f"Acknowledge this callback with ~/.local/bin/codex-computation ack {state['id']}. "
                      f"Checkpoint: {state['checkpoint']}. {state['message']}")
            try:
                result = subprocess.run([state['codex'], 'queue', '--thread', state['thread'],
                                         '--message', prompt, '--resume'],
                                        capture_output=True, text=True, timeout=30)
                (folder / 'delivery.stdout').write_text(result.stdout)
                (folder / 'delivery.stderr').write_text(result.stderr)
                state.update(queue_returncode=result.returncode, phase='accepted' if result.returncode == 0 else 'uncertain')
            except Exception as error:
                state['delivery_error'] = str(error)
            save(path, state)
    except BlockingIOError:
        return


def alert_undelivered(folder):
    """One desktop alert after unacknowledged delivery; never another model call."""
    try:
        with locked(folder):
            path = folder / 'state.json'
            state = json.loads(path.read_text())
            if state['phase'] not in ('accepted', 'uncertain') or state.get('alerted'):
                return
            if time.time() - state['delivery_started'] < 120:
                return
            state['alerted'] = time.time()
            save(path, state)  # At most one alert, including an alert-process crash.
            subprocess.run(['osascript', '-e',
                'display notification "A computation callback needs reconciliation. Open Codex and inspect ~/.local/state/codex-computations." with title "Codex computation delivery"'],
                capture_output=True, timeout=10)
    except (BlockingIOError, subprocess.SubprocessError, OSError):
        pass


def launch(args):
    thread = args.thread or os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID')
    if not thread:
        raise ValueError('An originating chat UUID is required')
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        raise ValueError('Supply a command after --')
    codex = shutil.which('codex')
    if not codex:
        raise ValueError('Codex CLI is unavailable')
    subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{SERVICE}'],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    folder = job_path(args.id)
    folder.mkdir()  # Exclusive identity prevents duplicate command execution.
    state = dict(id=args.id, thread=thread, command=command, cwd=os.getcwd(), codex=codex,
                 checkpoint=args.checkpoint, message=args.message, phase='pending',
                 environment={k: v for k, v in os.environ.items()
                              if k in ('PATH', 'VIRTUAL_ENV', 'PYTHONPATH', 'CLOUDSDK_CONFIG')})
    save(folder / 'state.json', state)
    print(json.dumps(dict(id=args.id, armed=True, state=str(folder / 'state.json'))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    run = sub.add_parser('launch')
    run.add_argument('--id', required=True)
    run.add_argument('--thread')
    run.add_argument('--checkpoint', required=True)
    run.add_argument('--message', default='Inspect the results and continue the authorized task.')
    run.add_argument('command', nargs=argparse.REMAINDER)
    sub.add_parser('serve')
    worker = sub.add_parser('worker')
    worker.add_argument('id')
    ack = sub.add_parser('ack')
    ack.add_argument('id')
    recover = sub.add_parser('recover', help='requeue only after confirming no queued or consumed callback')
    recover.add_argument('id')
    recover.add_argument('--confirmed-absent', action='store_true', required=True)
    status = sub.add_parser('status')
    status.add_argument('id')
    args = parser.parse_args()
    if args.action == 'launch':
        ROOT.mkdir(parents=True, exist_ok=True)
        with locked(ROOT, blocking=True):
            launch(args)
    elif args.action == 'serve':
        ROOT.mkdir(parents=True, exist_ok=True)
        children = {}
        while True:
            for path in ROOT.glob('*/state.json'):
                name = path.parent.name
                prior = children.get(name)
                if prior is not None and prior.poll() is None:
                    continue
                children.pop(name, None)
                try:
                    phase = json.loads(path.read_text())['phase']
                except (ValueError, KeyError, OSError) as error:
                    print(f'Cannot read {path}: {error}', file=sys.stderr, flush=True)
                    continue
                if phase in ('accepted', 'uncertain'):
                    alert_undelivered(path.parent)
                if phase in ('pending', 'running', 'finished'):
                    children[name] = subprocess.Popen([sys.executable, __file__, 'worker', name])
            time.sleep(2)  # Deterministic service housekeeping, zero model requests.
    elif args.action == 'worker':
        dispatch(job_path(args.id))
    elif args.action == 'ack':
        folder = job_path(args.id)
        with locked(folder, blocking=True):
            path = folder / 'state.json'
            state = json.loads(path.read_text())
            thread = os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID')
            if thread != state['thread']:
                raise ValueError('Only the originating chat can acknowledge delivery')
            if state['phase'] not in ('accepted', 'uncertain', 'acknowledged'):
                raise ValueError('No callback has been attempted')
            state.update(phase='acknowledged', acknowledged=time.time())
            save(path, state)
    elif args.action == 'recover':
        folder = job_path(args.id)
        with locked(ROOT, blocking=True), locked(folder, blocking=True):
            path = folder / 'state.json'
            state = json.loads(path.read_text())
            if state['phase'] not in ('accepted', 'uncertain'):
                raise ValueError('Only unacknowledged delivery can be reconciled')
            if (os.environ.get('CODEX_THREAD_ID') or os.environ.get('CODEX_SESSION_ID')) != state['thread']:
                raise ValueError('Reconcile in the originating chat')
            save(folder / ('delivery-history-' + str(time.time_ns()) + '.json'), state)
            state.update(phase='finished', reconciled=time.time())
            state.pop('alerted', None)
            save(path, state)
    else:
        print((job_path(args.id) / 'state.json').read_text())


if __name__ == '__main__':
    main()
