"""One externally pinned manifest per window. The forced SSH command is only a relay, never a writer."""
import hashlib
import os
from contextlib import contextmanager
import signal
import socket
import stat
import struct
import sys
import tempfile
from pathlib import Path

ROOT = Path('/www/wwwroot/zhongzhuanzhan')
STATE = Path('/www/zonghuin-static')
PLAN = Path(__file__).resolve().with_name('release.txt')
# Existing static resources only. New paths require a separate review.
ALLOWED = frozenset("""
about.html
assets/beijing-skyline.webp
assets/beijing-turret.webp
contact.html
index.html
insights.html
insights/add-shareholder-as-enforcement-debtor.html
insights/company-debt-shareholder-liability.html
insights/evidence-for-adding-shareholder.html
insights/resume-enforcement-after-termination.html
insights/shareholder-capital-contribution-acceleration.html
privacy.html
services.html
style.css
""".split())


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def parse_plan(raw):
    import re
    require(0 < len(raw) <= 8192 and raw.endswith(b'\n'), 'Invalid plan length')
    base, *rows = raw[:-1].decode('ascii').split('\n')
    require(re.fullmatch('[0-9a-f]{40}', base) and rows, 'Invalid baseline')
    old, new = {}, {}
    previous = ''
    for row in rows:
        parts = row.split(' ')
        require(len(parts) == 5, 'Invalid row')
        f, before, old_sha, after, new_sha = parts
        require(f in ALLOWED and f > previous, 'Unexpected or duplicate path')
        require(all(re.fullmatch('[1-9][0-9]{0,6}', n) and int(n) <= 1048576
                    for n in (before, after)), 'Invalid size')
        require(old_sha != new_sha and all(re.fullmatch('[0-9a-f]{64}', sha)
                                          for sha in (old_sha, new_sha)), 'Invalid hash')
        old[f], new[f] = (int(before), old_sha), (int(after), new_sha)
        previous = f
    require(sum(n for n, _ in new.values()) <= 4194304, 'Batch too large')
    return base, old, new


def load_plan(path):
    if path.parent == Path('/var/lib/zhpublish'):
        for p in (path.parent, path):
            info = p.lstat()
            require(p.resolve(strict=True) == p and info.st_uid == 0
                    and not info.st_mode & 0o022, 'Untrusted plan')
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'Invalid plan file')
    return path.read_bytes()


MANIFEST = load_plan(PLAN)
BASE, OLD, NEW = parse_plan(MANIFEST)
BATCH = digest(MANIFEST)
NAMES = sorted(NEW)
ORDER = sorted(NAMES, key=lambda f: (f == 'index.html', f != 'style.css'))
HEADER = ('STATIC2 ' + BATCH + '\n').encode('ascii')
SIZE = sum(size for size, sha in NEW.values())
MODES = ('preflight', 'publish')


def spec(data):
    return len(data), digest(data)


def read_file(path, expected):
    """Never follow a leaf symlink, open a device, or read unbounded data."""
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and info.st_size == expected[0], 'Unsafe file or size: ' + path.name)
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
             | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(os.open(str(path), flags), 'rb') as src:
        require(os.path.samestat(info, os.fstat(src.fileno())), 'File changed')
        data = src.read(expected[0] + 1)
    require(spec(data) == expected, 'Unexpected content: ' + path.name)
    return data


def sync_dir(path):
    if os.name == 'posix':
        fd = os.open(str(path), os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def stage(path, data):
    with path.open('xb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    read_file(path, spec(data))


@contextmanager
def locations(root, state):
    """Pin directory inodes on Linux, including across a parent rename."""
    from contextlib import ExitStack
    with ExitStack() as stack:
        dirs = {}
        for directory in [root] + sorted({(root / f).parent for f in NAMES} - {root}):
            require(directory.resolve(strict=True) == directory and directory.is_dir()
                    and directory.stat().st_dev == state.stat().st_dev
                    and os.access(str(directory), os.W_OK | os.X_OK), 'Unsafe target directory')
            if sys.platform.startswith('linux'):
                parent = dirs.get(directory.parent, directory.parent)
                fd = os.open(str(parent / directory.name), os.O_DIRECTORY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                pinned = Path('/proc/self/fd') / str(fd)
                require(pinned.resolve(strict=True) == directory, 'Directory changed')
                dirs[directory] = pinned
            else:
                dirs[directory] = directory
        yield {f: dirs[(root / f).parent] / Path(f).name for f in NAMES}


def check_files(paths, expected):
    for f in NAMES:
        read_file(paths[f], expected[f])


def parse_packet(stream):
    require(stream.read(len(HEADER)) == HEADER, 'Wrong release')
    data = {}
    for f in NAMES:
        data[f] = stream.read(NEW[f][0])
        require(spec(data[f]) == NEW[f], 'Rejected bytes: ' + f)
    require(stream.read(4) == b'END\n', 'Bad framing')
    return data


def prepare(paths, job, data):
    for f in NAMES:
        slot = job / paths[f].name
        slot.mkdir()
        old = read_file(paths[f], OLD[f])
        stage(slot / 'backup', old)
        stage(slot / 'restore', old)
        info = paths[f].lstat()
        if os.name == 'posix' and os.geteuid() == 0:
            os.chown(str(slot / 'restore'), info.st_uid, info.st_gid)
        (slot / 'restore').chmod(info.st_mode & 0o777)
        stage(slot / 'next', data[f])
        (slot / 'next').chmod(0o644)
        sync_dir(slot)
    stage(job / 'manifest', MANIFEST)
    sync_dir(job)
    sync_dir(job.parent)


def activate(paths, job):
    for f in ORDER:
        target = paths[f]
        candidate = job / target.name / 'next'
        read_file(target, OLD[f])
        read_file(candidate, NEW[f])
        os.replace(candidate, target)
        sync_dir(target.parent)
        read_file(target, NEW[f])


def recover(paths, job):
    """Restore only the batch's own known bytes. Preserve unexpected external edits."""
    errors = []
    for f in reversed(ORDER):
        target = paths[f]
        slot = job / target.name
        try:
            try:
                read_file(target, OLD[f])
                continue
            except (OSError, RuntimeError):
                pass
            read_file(target, NEW[f])
            require(not (slot / 'next').exists(), 'Unowned change')
            read_file(slot / 'restore', OLD[f])
            os.replace(slot / 'restore', target)
            sync_dir(target.parent)
            read_file(target, OLD[f])
        except (OSError, RuntimeError):
            errors.append(f)
    require(not errors, 'Manual review needed; backups kept: ' + ', '.join(errors))
    check_files(paths, OLD)


def receive(root, state, mode, stream, reply):
    """Called by a single-use, local administrator-controlled window, not by SSH."""
    require(mode in MODES, 'Invalid operation')
    require(state.resolve(strict=True) == state and state.is_dir()
            and root not in state.parents and state != root, 'Unsafe state')
    if os.name == 'posix':
        require(state.stat().st_uid == os.geteuid() and not state.stat().st_mode & 0o077,
                'Private state required')
    with locations(root, state) as paths:
        check_files(paths, OLD)
        data = parse_packet(stream)
        if mode == 'preflight':
            with tempfile.TemporaryFile(dir=str(state)) as probe:
                probe.write(b''.join(data[f] for f in NAMES))
                probe.flush()
                os.fsync(probe.fileno())
            reply('READY ' + BATCH)
            return
        job = Path(tempfile.mkdtemp(prefix='static-', dir=str(state)))
        prepare(paths, job, data)
        check_files(paths, OLD)
        confirmed = False
        try:
            activate(paths, job)
            check_files(paths, NEW)
            nonce = os.urandom(16).hex()
            reply('ACTIVE ' + job.name + ' ' + nonce)
            require(stream.readline(64) == ('CONFIRM ' + nonce + '\n').encode('ascii'),
                    'No health confirmation')
            check_files(paths, NEW)
            confirmed = True
        finally:
            if not confirmed:
                if os.name == 'posix' and state == STATE:
                    signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGALRM, signal.SIGHUP,
                                                              signal.SIGINT, signal.SIGTERM])
                recover(paths, job)
        reply('CONFIRMED ' + BATCH)


SOCKET = '/var/lib/zhpublish/static.sock'


def peer_uid(conn):
    creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
    return struct.unpack('3i', creds)[1]


def relay(mode):
    """ForceCommand: fixed Unix socket only. Never accepts program names or paths."""
    require(mode in MODES, 'Invalid operation')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.connect(SOCKET)
        require(peer_uid(conn) == 0, 'Untrusted receiver')
        conn.sendall((mode + '\n').encode('ascii'))
        source = sys.stdin.buffer
        packet = source.read(len(HEADER) + SIZE + 4)
        require(len(packet) == len(HEADER) + SIZE + 4, 'Incomplete packet')
        conn.sendall(packet)
        with conn.makefile('rb') as reader:
            line = reader.readline(160)
            require(line.endswith(b'\n'), 'No server response')
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            if mode == 'publish':
                conn.sendall(source.readline(64))
                conn.shutdown(socket.SHUT_WR)
                sys.stdout.buffer.write(reader.readline(100))
                sys.stdout.buffer.flush()


def serve(conn, uid, root, state, ready=False):
    require(peer_uid(conn) == uid, 'Unexpected client')
    with conn.makefile('rb') as stream:
        mode = stream.readline(16)
        require(mode in (b'preflight\n', b'publish\n'), 'Invalid mode')
        require(ready or mode == b'preflight\n', 'Preflight required in this window')
        receive(root, state, mode.decode('ascii').strip(), stream,
                lambda line: conn.sendall((line + '\n').encode('ascii')))
    return mode == b'publish\n'


def window(uid):
    """Run locally once under supervision. No daemon, sudo rule or account ACL."""
    import fcntl
    require(os.geteuid() == 0 and uid != 0, 'Local administrator required')
    for d in (Path('/www'), Path('/var/lib/zhpublish')):
        require(d.resolve(strict=True) == d and d.stat().st_uid == 0
                and not d.stat().st_mode & 0o022, 'Untrusted maintenance path')
    STATE.mkdir(mode=0o700, exist_ok=True)
    require(STATE.resolve(strict=True) == STATE and STATE.stat().st_uid == 0
            and not STATE.stat().st_mode & 0o077, 'Unsafe backup directory')
    with (STATE / 'window.lock').open('a') as lock, socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM) as server:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        server.bind(SOCKET)
        try:
            os.chmod(SOCKET, 0o600)
            os.chown(SOCKET, uid, -1)
            server.listen(1)
            print('WINDOW READY', BATCH, flush=True)
            # Overall limit includes idle time, preflight and public checks.
            signal.alarm(900)
            for attempt in range(4):
                conn, _address = server.accept()
                with conn:
                    conn.settimeout(120)
                    if serve(conn, uid, ROOT, STATE, ready=attempt > 0):
                        return
        finally:
            os.unlink(SOCKET)


def main():
    import pwd
    uid = pwd.getpwnam('zhpublish').pw_uid
    os.umask(0o077)

    def interrupt(*_):
        raise TimeoutError('Receiver interrupted')

    for sig in (signal.SIGALRM, signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupt)
    if sys.argv[1:] == ['--window', BATCH] and 'SSH_ORIGINAL_COMMAND' not in os.environ:
        window(uid)
    else:
        require(len(sys.argv) == 1 and os.geteuid() == uid != 0, 'Dedicated account required')
        signal.alarm(150)
        relay(os.environ.get('SSH_ORIGINAL_COMMAND'))


if __name__ == '__main__':
    main()
