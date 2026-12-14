#!/usr/bin/env python3
"""Install the maintained operator source; refuse to replace active controllers."""
import fcntl
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time


def install_locked(home, source):
    root = home / '.local/state/codex-computations'
    for path in root.glob('*/state.json'):
        with (path.parent / 'lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f'Active delivery: {path}') from error
            if json.loads(path.read_text())['phase'] in ('pending', 'running', 'finished'):
                raise RuntimeError(f'Active computation: {path}; install after it finishes')
    names = ('computation.py', 'notify_exit.py', 'test_computation.py',
             'test_notify_exit.py', 'test_install.py', 'README.md', 'AGENTS.md', 'install.py')
    for name in names:
        if not (source / name).is_file():
            raise RuntimeError(f'Missing maintained source: {name}')
    launcher = home / '.local/bin/codex-computation'
    if launcher.exists() and not launcher.is_symlink():
        raise RuntimeError(f'Refusing to overwrite {launcher}')
    target = home / '.local/share/codex-operator'
    instructions = home / '.codex/AGENTS.md'
    if instructions.exists() and not instructions.is_symlink():
        raise RuntimeError('Merge existing global AGENTS.md before installing; it will not be overwritten')
    # Install outside any checkout. Worktree cleanup cannot remove the runtime.
    if target.is_symlink():
        target.unlink()
    target.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy2(source / name, target / name)
    (target / 'computation.py').chmod(0o755)
    for link, dest in ((home / '.local/bin/codex-computation', target / 'computation.py'),
                       (instructions, target / 'AGENTS.md')):
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            link.unlink()
        elif link.exists():
            raise RuntimeError(f'Refusing to overwrite {link}')
        link.symlink_to(dest)
    root.mkdir(parents=True, exist_ok=True)
    plist = home / 'Library/LaunchAgents/com.johnweathers.codex-computations.plist'
    plist.parent.mkdir(parents=True, exist_ok=True)
    label = 'com.johnweathers.codex-computations'
    domain = f'gui/{os.getuid()}'
    subprocess.run(['launchctl', 'bootout', domain + '/' + label],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    plist.write_bytes(plistlib.dumps(dict(Label=label,
        ProgramArguments=[sys.executable, str(target / 'computation.py'), 'serve'],
        RunAtLoad=True, KeepAlive=True,
        StandardOutPath=str(root / 'service.log'), StandardErrorPath=str(root / 'service.err'))))
    # launchd can finish bootout asynchronously. This bounded local retry
    # never submits model work and cannot interrupt a registered computation.
    for attempt in range(50):
        result = subprocess.run(['launchctl', 'bootstrap', domain, str(plist)], capture_output=True, text=True)
        if result.returncode == 0:
            break
        time.sleep(.1)
    else:
        raise RuntimeError('Cannot start computation service: ' + result.stderr)
    print('Installed operator source, global instructions and user service. Run the idle-chat smoke.')


def install(home, source):
    root = home / '.local/state/codex-computations'
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        install_locked(home, source)


if __name__ == '__main__':
    install(Path.home(), Path(__file__).resolve().parent)
