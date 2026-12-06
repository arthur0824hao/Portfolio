#!/usr/bin/env python3
"""Implementation of the existing sole wag-standalone-tick-loop entrypoint."""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import signal
import socket
import tempfile
import time


def atomic(path, value):
    fd, name = tempfile.mkstemp(prefix='wag-loop.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run(root, interval, once=False):
    host = socket.gethostname().split('.')[0].lower()
    authority = root / '.bh/config/wag-control-active-host'
    def authorized():
        try:
            return not authority.is_symlink() and authority.read_text().strip() == host
        except OSError:
            return False
    if not authorized():
        raise ValueError('WAG_LOOP_REFUSED control-host-policy')
    state = root / '.bh/sentinel-state'
    local = state / 'wag-thread' / host
    local.mkdir(parents=True, exist_ok=True)
    log = root / '.bh/sentinel-log'
    log.mkdir(parents=True, exist_ok=True)
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with (state / 'wag-standalone-tick-loop.lock').open('a') as outer, (local / 'loop.lock').open('a') as inner:
        fcntl.flock(outer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(inner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        spec = importlib.util.spec_from_file_location(
            'wag_driver_governor', root / '.bh/Workbench/wag-lib/thread-governor.py')
        governor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(governor)
        def emit(status):
            atomic(state / 'wag-standalone-tick-loop.json', dict(schema='bh/wag-thread-driver/v1',
                epoch=time.time(), status=status, pid=os.getpid(), host=host, interval=interval, command='wag.sh tick'))
        emit('running')
        try:
            while authorized() and not stopping:
                # The sole resident holds both original loop locks throughout the
                # same in-process governor tick, including its native adapter.
                try:
                    governor.tick(root)
                except (OSError, ValueError, TypeError) as exc:
                    with (log / 'wag-standalone-tick-loop.log').open('a') as output:
                        output.write(f'WAG_TICK_ERROR_CUSTODY_RETAINED {type(exc).__name__}: {exc}\n')
                emit('running')
                if once:
                    break
                for _ in range(interval):
                    if stopping or not authorized():
                        break
                    time.sleep(1)
        finally:
            emit('stopped')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true', help='one existing-driver tick; for service timer only, not a second consumer')
    args = parser.parse_args()
    root = Path(os.environ.get('WAG_STANDALONE_WORK_ROOT') or os.environ.get('WORK_ROOT') or Path(__file__).resolve().parents[2])
    interval = int(os.environ.get('WAG_STANDALONE_INTERVAL', '5'))
    if not 1 <= interval <= 60:
        parser.error('interval must be 1..60')
    try:
        return run(root, interval, args.once)
    except (OSError, ValueError) as exc:
        parser.exit(2, str(exc) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
