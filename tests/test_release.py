import io
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from ops import receive as r, publish as p


class Release(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {f: subprocess.check_output(['git', 'show', r.BASE + ':' + f])
                   for f in r.OLD}
        cls.packet = p.packet(Path.cwd())
        cls.new = r.parse_packet(io.BytesIO(cls.packet))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        work = Path(folder.name).resolve()
        self.root, self.state = work / 'site', work / 'state'
        for path in (self.root, self.state, self.root / 'assets', self.root / 'insights'):
            path.mkdir(mode=0o700)
        for f, data in self.old.items():
            (self.root / f).write_bytes(data)
        self.other = self.root / 'other.txt'
        self.other.write_bytes(b'unrelated')
        self.events = []

    def snapshot(self, expected):
        files = {f.relative_to(self.root).as_posix(): f.read_bytes()
                 for f in self.root.rglob('*') if f.is_file()}
        self.assertEqual(set(files), set(expected) | {'other.txt'})
        self.assertEqual(files['other.txt'], b'unrelated')
        for f in expected:
            self.assertEqual(r.spec(files[f]), r.spec(expected[f]), f)

    def request(self, mode='publish', data=None, reply=None):
        stream = io.BytesIO(self.packet if data is None else data)

        def respond(line):
            self.events.append(line)
            if reply:
                reply(line)
            elif line.startswith('ACTIVE '):
                self.snapshot(self.new)
                start = stream.tell()
                stream.write(('CONFIRM ' + line.split()[2] + '\n').encode())
                stream.seek(start)

        r.receive(self.root, self.state, mode, stream, respond)

    def test_exact_scope(self):
        self.assertEqual(r.BATCH, r.digest(Path('ops/release.txt').read_bytes()))
        self.assertEqual(r.SIZE, sum(map(len, self.new.values())))
        self.assertEqual(set(r.OLD), set(r.NEW))
        self.assertEqual(len({Path(f).name for f in r.ALLOWED}), len(r.ALLOWED))
        self.assertEqual({f: r.spec(d) for f, d in self.old.items()}, r.OLD)
        self.assertEqual({f: r.spec(d) for f, d in self.new.items()}, r.NEW)
        self.assertEqual(self.packet, ('STATIC2 ' + r.BATCH + '\n').encode() +
                         b''.join(self.new[f] for f in sorted(self.new)) + b'END\n')

    def test_reject_unapproved_manifest(self):
        base, row = r.MANIFEST.splitlines()[:2]
        name, size, sha, next_size, next_sha = row.split()
        for path in [b'../style.css', b'/style.css', b'ops/receive.py', b'.htaccess',
                     b'assets/../style.css', b'new.html', b'index.php', b'style.css\x00']:
            with self.assertRaises(RuntimeError):
                r.parse_plan(base + b'\n' + row.replace(name, path, 1) + b'\n')
        for line in [row + b'\n' + row, row.replace(size, b'9999999', 1),
                     row.replace(sha, next_sha), row.replace(next_sha, b'BAD'), b'']:
            with self.assertRaises(RuntimeError):
                r.parse_plan(base + b'\n' + line + b'\n')

    def test_new_batch_requires_no_program_change(self):
        raw = ('a' * 40 + '\n' + 'about.html 32 ' + '0' * 64 + ' 40 ' + '1' * 64 +
               '\nstyle.css 33 ' + '2' * 64 + ' 34 ' + '3' * 64 + '\n').encode()
        base, old, new = r.parse_plan(raw)
        self.assertEqual(sorted(new), ['about.html', 'style.css'])
        self.assertEqual(old['style.css'][0], 33)
        self.assertNotEqual(r.digest(raw), r.BATCH)

    def test_preflight_is_read_only_on_site(self):
        self.request('preflight')
        self.assertEqual(self.events, ['READY ' + r.BATCH])
        self.snapshot(self.old)
        self.assertFalse(list(self.state.iterdir()))

    def test_confirm_backup_and_replay(self):
        self.request()
        self.assertEqual(self.events[-1], 'CONFIRMED ' + r.BATCH)
        self.snapshot(self.new)
        job = self.state / self.events[0].split()[1]
        for f in self.old:
            self.assertEqual((job / Path(f).name / 'backup').read_bytes(), self.old[f])
        for mode in r.MODES:
            with self.assertRaises(RuntimeError):
                self.request(mode)
        self.snapshot(self.new)

    def test_bad_packets_and_commands(self):
        for mode in ('shell', 'rollback', 'publish foo', None):
            with self.assertRaises(RuntimeError):
                self.request(mode)
        for data in (b'', b'../index.html\n', self.packet[:-1], self.packet[:-50],
                     self.packet[:-4] + b'extraEND\n'):
            with self.assertRaises(RuntimeError):
                self.request(data=data)
        start = len(r.HEADER)
        for f in r.NAMES:
            bad = bytearray(self.packet)
            bad[start] ^= 1
            with self.assertRaises(RuntimeError):
                self.request(data=bad)
            start += r.NEW[f][0]
        self.assertFalse(self.events)
        self.assertFalse(list(self.state.iterdir()))
        self.snapshot(self.old)

    def test_drift_and_collision(self):
        for f in self.old:
            (self.root / f).write_bytes(b'x' * len(self.old[f]))
            with self.assertRaises(RuntimeError):
                self.request()
            (self.root / f).write_bytes(self.old[f])
        target = self.root / r.NAMES[0]
        target.rename(self.state / 'missing')
        with self.assertRaises(FileNotFoundError):
            self.request()
        self.assertFalse(self.events)

    def test_hardlink(self):
        os.link(self.root / r.NAMES[0], self.state / 'linked')
        with self.assertRaises(RuntimeError):
            self.request()
        self.snapshot(self.old)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux paths')
    def test_symlinked_directory(self):
        actual = self.root
        self.root = actual.parent / 'linked'
        self.root.symlink_to(actual, target_is_directory=True)
        with self.assertRaises(RuntimeError):
            self.request()
        self.root = actual
        self.snapshot(self.old)

    def test_backup_failure(self):
        with patch.object(r, 'stage', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.request()
        self.snapshot(self.old)

    def test_interrupt_after_each_switch(self):
        original = r.sync_dir
        for position in range(1, len(self.new) + 1):
            count = 0

            def fail_once(directory):
                nonlocal count
                if directory.resolve() in (self.root, self.root / 'assets', self.root / 'insights'):
                    count += 1
                    if count == position:
                        raise OSError('interrupted')
                original(directory)

            with self.subTest(position=position), patch.object(r, 'sync_dir', fail_once):
                with self.assertRaisesRegex(OSError, 'interrupted'):
                    self.request()
                self.snapshot(self.old)

    def test_lost_connection_or_bad_confirmation(self):
        def offline(line):
            self.snapshot(self.new)
            raise BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            self.request(reply=offline)
        self.snapshot(self.old)
        for extra in (b'', b'CONFIRM\n', b'CONFIRM incorrect\n'):
            with self.assertRaisesRegex(RuntimeError, 'No health'):
                self.request(data=self.packet + extra, reply=lambda _: None)
            self.snapshot(self.old)

    def test_external_change_preserved(self):
        def conflict(_):
            (self.root / r.NAMES[0]).write_bytes(b'foreign')
        with self.assertRaisesRegex(RuntimeError, 'Manual review'):
            self.request(reply=conflict)
        self.snapshot(dict(self.old, **{r.NAMES[0]: b'foreign'}))

    def test_failed_http_check_withholds_confirmation(self):
        class Channel:
            stdin = io.BytesIO()
            stdout = io.BytesIO(b'ACTIVE static-test ' + b'0' * 32 + b'\n')
        with patch.object(p, 'verify', side_effect=RuntimeError('HTTP mismatch')):
            with self.assertRaisesRegex(RuntimeError, 'HTTP mismatch'):
                p.transaction(Channel, 'publish', self.packet)
        self.assertTrue(Channel.stdin.getvalue() == self.packet)

    def test_http_status_and_bytes(self):
        f = r.NAMES[0]
        for data in (self.new[f] + b'301', self.old[f] + b'200', b'200'):
            with patch.object(subprocess, 'check_output', return_value=data):
                with self.assertRaises(RuntimeError):
                    p.probe(f, r.NEW)
        with patch.object(subprocess, 'check_output', return_value=b'404'):
            with self.assertRaises(RuntimeError):
                p.probe(r.ORDER[0], r.OLD)
            with self.assertRaises(RuntimeError):
                p.probe(r.ORDER[0], r.NEW)

    def test_window_requires_preflight_and_peer(self):
        with patch.object(r, 'peer_uid', return_value=42):
            with self.assertRaisesRegex(RuntimeError, 'Unexpected client'):
                r.serve(None, 43, self.root, self.state)
            a, b = socket.socketpair()
            with a, b:
                b.sendall(b'publish\n')
                with self.assertRaisesRegex(RuntimeError, 'Preflight required'):
                    r.serve(a, 42, self.root, self.state)
        self.snapshot(self.old)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux peer credentials')
    def test_linux_identity(self):
        a, b = socket.socketpair()
        with a, b:
            self.assertEqual(r.peer_uid(a), os.geteuid())

    def test_socket_handshake(self):
        for mode in r.MODES:
            with patch.object(r, 'peer_uid', return_value=42), ThreadPoolExecutor(1) as pool:
                a, b = socket.socketpair()
                with a, b, b.makefile('wb') as tx, b.makefile('rb') as rx:
                    a.settimeout(6)
                    b.settimeout(6)
                    future = pool.submit(r.serve, a, 42, self.root, self.state, mode == 'publish')
                    tx.write((mode + '\n').encode())
                    with patch.object(p, 'verify', side_effect=lambda expected: self.snapshot(self.new)):
                        p.transaction(type('Channel', (), dict(stdin=tx, stdout=rx)), mode, self.packet)
                    self.assertEqual(future.result(6), mode == 'publish')
        self.snapshot(self.new)
