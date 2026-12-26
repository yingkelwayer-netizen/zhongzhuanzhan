"""Install outside the web root, owned by root, as an SSH forced command."""
import hashlib
import os
import signal
import sys
import tempfile
from pathlib import Path

ROOT = Path('/www/wwwroot/zhongzhuanzhan')
STATE = Path('/www/zonghuin-release')
PAGE = 'insights/resume-enforcement-after-termination.html'
OLD = 'd362d8fcfff8ed65f156cd5fdc83abbc913f6ed069a0e7da8cefbba79ae23519'
NEW = '530ce67f5bde106dbac80abd6c0182564fe05105914144835689d1ec9c90d743'
HOME = '43690d1f198a09cb6866951741fcdc218f2fa9d79502828915af7aa8815a102a'
LIST = 'bc2972bfb2152d9d1a66fb79cb4ed3a2360c6712444be8a803aaf9cbc60a0f74'


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def stage(state, data):
    with tempfile.NamedTemporaryFile(dir=state, delete=False) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
    return Path(tmp.name)


def receive(root, state, mode, stream, reply):
    require(mode in ('preflight', 'publish'), 'Invalid operation')
    page = root / PAGE
    for path in (root, state, page, root / 'index.html', root / 'insights.html'):
        require(path.resolve(strict=True) == path, 'Unexpected link')
    require(state.stat().st_dev == page.parent.stat().st_dev, 'Different filesystems')
    require(os.access(page.parent, os.W_OK), 'Cannot switch file')
    require(page.is_file() and page.stat().st_nlink == 1, 'Invalid target')
    require(digest((root / 'index.html').read_bytes()) == HOME, 'Homepage drift')
    require(digest((root / 'insights.html').read_bytes()) == LIST, 'List drift')
    old = page.read_bytes()
    require(digest(old) == OLD, 'Unexpected deployed version')
    if mode == 'preflight':
        with tempfile.TemporaryFile(dir=state) as probe:
            probe.write(old)
            probe.flush()
            os.fsync(probe.fileno())
        reply('READY')
        return

    size = int(stream.readline(12))
    require(0 < size <= 65536, 'Invalid length')
    data = stream.read(size)
    require(len(data) == size and digest(data) == NEW, 'Unapproved bytes')
    backup = stage(state, old)
    require(backup.read_bytes() == old, 'Backup mismatch')
    # Prepare the restore file before activation, including under disk pressure.
    restore = stage(state, old)
    candidate = stage(state, data)
    for path in (candidate, restore):
        path.chmod(0o644)
    require(page.read_bytes() == old and candidate.read_bytes() == data
            and restore.read_bytes() == old, 'Concurrent modification')
    confirmed = False
    try:
        os.replace(candidate, page)
        require(page.read_bytes() == data, 'Activation mismatch')
        reply('ACTIVE ' + backup.name)
        require(stream.readline(16) == b'CONFIRM\n', 'No health confirmation')
        require(page.read_bytes() == data, 'Unexpected active file')
        confirmed = True
    finally:
        if not confirmed and page.read_bytes() != old:
            require(page.read_bytes() == data, 'External change; preserve backup')
            os.replace(restore, page)
            require(page.read_bytes() == old, 'Restore failed')
    reply('CONFIRMED')


def main():
    import fcntl
    import pwd
    require(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == 'zhpublish',
            'Dedicated account required')
    require(STATE.resolve(strict=True) == STATE and STATE.stat().st_uid == os.geteuid()
            and STATE.stat().st_mode & 0o077 == 0, 'Private state directory required')
    os.umask(0o077)

    def interrupt(*_):
        raise TimeoutError('Publisher disconnected or timed out')

    for sig in (signal.SIGALRM, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, interrupt)
    signal.alarm(150)
    with (STATE / 'publish.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        receive(ROOT, STATE, os.environ.get('SSH_ORIGINAL_COMMAND'),
                sys.stdin.buffer, lambda msg: print(msg, flush=True))


if __name__ == '__main__':
    main()
