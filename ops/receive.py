"""One reviewed batch. The forced SSH command is only a relay, never a writer."""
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
STATE = Path('/www/zonghuin-white-dc76a280')
BASE = 'a91f413842c156235e6c24c72d5377b524fbbb24'
BATCH = 'dc76a2806c9fa3a40f0433096b10417c569575ad4d41bda00db84741cb8ec87d'
MANIFEST = b"""M about.html 14265 9333d8e33b1a102c1a61769fd9695caaaa554002f240162d0c16c5eae1de1f75
A assets/beijing-skyline.webp 151108 12ac70e77c8aff39fe500dc2dbf2c2126f91ccc81f5dc17355530b8d5b0b3492
A assets/beijing-turret.webp 259104 0dfbaba9d91155fcfee48659015dbb23b2343afd17fe64d0b4f2ea1d3ee0ac42
M contact.html 14160 fa88a5e12e8ac941ed04c5c2156c91831252490c914cf264dc02c74d1d4899fa
M index.html 21857 96f44494c04f4b88c61291e38d5ede27c2f9083f5cbcf458aa2cf28df6c4076e
M insights.html 16527 4db16c556d80fe8270de173be9832bee41865cda79edcbdecb4f1cce8320e326
M insights/add-shareholder-as-enforcement-debtor.html 23853 a10010c9b248fadf23ae5f9934670a337fef5e6c0abfbf77477b61ba5556d366
M insights/company-debt-shareholder-liability.html 25428 4c4599985c93c77cdd94d9e00a3263e060e7fc2b3f050fe4eae81fc3143a2ac2
M insights/evidence-for-adding-shareholder.html 24421 a3a4a00eb71af3827fa29dceb9763cbcb96f17a15ed6159a6c4882c23551960e
M insights/resume-enforcement-after-termination.html 24739 2fe095f7889d0ce393961b590096e1917bc1e388d39e372fc823082ac1b9d613
M insights/shareholder-capital-contribution-acceleration.html 24899 51a7b4f9bdf53b1adc14956b69797a3e1c18088fc94fa3f45dde12981de7e787
M privacy.html 14933 f9d57f0ce54459bf8db52d1f6de8a9611e346afb6797c5f0a191ef956ee911a9
M services.html 15753 fbc4810b8095a8ea1fc61563789a677cdfd3c5747fda316394dae20e43f4d9b6
M style.css 32306 4383183b15cdf651cdb41e19174369b58197329a66ffe1ddb4b2911bce4fb888
"""
BEFORE = """about.html 14235 81a17715586f42d8c4ba64ff8217002d91e6ea5753fac582128f93248d3f3487
contact.html 13858 9cae78f273665402ed20b428450c72db227a90a68044d6c071f208b947680a4c
index.html 21857 43690d1f198a09cb6866951741fcdc218f2fa9d79502828915af7aa8815a102a
insights.html 16154 bc2972bfb2152d9d1a66fb79cb4ed3a2360c6712444be8a803aaf9cbc60a0f74
insights/add-shareholder-as-enforcement-debtor.html 20951 b5e46cd9405fe88d8a9b486848424e4bbcd8cc050fa7b2cc97c82c60ff443f9c
insights/company-debt-shareholder-liability.html 22502 585b635b7316f7fa38bbcf6ec4c3f42bd560f1415ba7cca210edbeec5753ad26
insights/evidence-for-adding-shareholder.html 21422 e478dadafbec6f05c2dc6c721c374c5b8b5fef0921d66761510c82584e4a41b0
insights/resume-enforcement-after-termination.html 21734 530ce67f5bde106dbac80abd6c0182564fe05105914144835689d1ec9c90d743
insights/shareholder-capital-contribution-acceleration.html 21976 74e7feb23339df5ac0b6bb11fab60b80e9b2e8b1e3eec9113285bb53eee6caab
privacy.html 12187 d420963150cff1e0aee9ab52be7de50854393d240228512754ca9637c8a18f30
services.html 15448 3152438a0ab8096c9af98a526a5cdf48ab6b1ababc78c705102972fea369710a
style.css 28496 12a7abb321c8a36bf9ff79123d4840335a9182aac669b767468e942b274250e8
"""


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


require(digest(MANIFEST) == BATCH, 'Manifest drift')
NEW = {f: (int(size), sha) for _, f, size, sha in
       (line.split() for line in MANIFEST.decode('ascii').splitlines())}
OLD = {f: (int(size), sha) for f, size, sha in
       (line.split() for line in BEFORE.splitlines())}
NAMES = sorted(NEW)
require(len(NEW) == 14 and len(OLD) == 12 and all(
    (op == 'M') == (f in OLD) for op, f, *_ in
    (line.split() for line in MANIFEST.decode('ascii').splitlines())), 'Invalid baseline')
# Install both images first, homepage last. Incoming bytes are in manifest order.
ORDER = sorted(NAMES, key=lambda f: (f in OLD, f == 'index.html', f != 'style.css'))
HEADER = ('WHITE1 ' + BATCH + '\n').encode('ascii')
SIZE = sum(size for size, sha in NEW.values())
MODES = ('preflight', 'publish')


def spec(data):
    return len(data), digest(data)


def read_file(path, expected):
    """Never follow a leaf symlink, open a device, or read unbounded data."""
    if expected is None:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        raise RuntimeError('Expected absent: ' + path.name)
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
        for directory in (root, root / 'assets', root / 'insights'):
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
        read_file(paths[f], expected.get(f))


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
        if f in OLD:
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
        read_file(target, OLD.get(f))
        read_file(candidate, NEW[f])
        if f in OLD:
            os.replace(candidate, target)
        else:
            # Exclusive creation: do not overwrite a new file that appeared mid-run.
            os.link(str(candidate), str(target))
            candidate.unlink()
        sync_dir(target.parent)
        read_file(target, NEW[f])


def recover(paths, job):
    """Restore only the batch's own known bytes. Preserve unexpected external edits."""
    errors = []
    for f in reversed(ORDER):
        target = paths[f]
        slot = job / target.name
        try:
            if f not in OLD and (slot / 'next').exists() and target.exists():
                if not target.is_symlink() and os.path.samefile(str(slot / 'next'), str(target)):
                    (slot / 'next').unlink()
            try:
                read_file(target, OLD.get(f))
                continue
            except (OSError, RuntimeError):
                pass
            read_file(target, NEW[f])
            require(not (slot / 'next').exists(), 'Unowned change')
            if f in OLD:
                read_file(slot / 'restore', OLD[f])
                os.replace(slot / 'restore', target)
            else:
                os.replace(target, slot / 'withdrawn')
            sync_dir(target.parent)
            read_file(target, OLD.get(f))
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
        job = Path(tempfile.mkdtemp(prefix='white-', dir=str(state)))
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


SOCKET = '/var/lib/zhpublish/white-dc76a280.sock'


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
    if sys.argv[1:] == ['--window'] and 'SSH_ORIGINAL_COMMAND' not in os.environ:
        window(uid)
    else:
        require(len(sys.argv) == 1 and os.geteuid() == uid != 0, 'Dedicated account required')
        signal.alarm(150)
        relay(os.environ.get('SSH_ORIGINAL_COMMAND'))


if __name__ == '__main__':
    main()
