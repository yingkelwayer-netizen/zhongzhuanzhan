import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ops import receive as r, publish as p


class Release(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.page = self.root / r.PAGE
        self.page.parent.mkdir()
        self.page.write_bytes(b'old')
        for name in ('index.html', 'insights.html'):
            (self.root / name).write_bytes(Path(name).read_bytes())
        self.assertEqual((p.OLD, p.NEW, p.PAGE), (r.OLD, r.NEW, r.PAGE))
        self.assertIn(r.digest(Path(p.PAGE).read_bytes()), (r.OLD, r.NEW))
        pins = patch.multiple(r, OLD=r.digest(b'old'), NEW=r.digest(b'new'))
        pins.start()
        self.addCleanup(pins.stop)
        self.replies = []

    def run_request(self, request=b'3\nnew\n', mode='publish'):
        r.receive(self.root, self.state, mode, io.BytesIO(request), self.replies.append)

    def test_preflight(self):
        self.run_request(b'', 'preflight')
        self.assertEqual(self.replies, ['READY'])
        self.assertEqual(self.page.read_bytes(), b'old')

    def test_confirm_and_backup(self):
        self.run_request(b'3\nnewCONFIRM\n')
        self.assertEqual(self.page.read_bytes(), b'new')
        self.assertEqual(self.replies[-1], 'CONFIRMED')
        self.assertEqual((self.state / self.replies[0].split()[1]).read_bytes(), b'old')
        with self.assertRaises(RuntimeError):
            self.run_request(b'3\nnewCONFIRM\n')

    def test_reject_before_activation(self):
        for bad in (b'3\nbad', b'3\nne', b'99999999\n'):
            with self.assertRaises(RuntimeError):
                self.run_request(bad)
        with self.assertRaises(RuntimeError):
            self.run_request(b'', 'shell')
        (self.root / 'index.html').write_bytes(b'drift')
        with self.assertRaises(RuntimeError):
            self.run_request(b'3\nnewCONFIRM\n')
        self.assertEqual(self.replies, [])
        self.assertEqual(self.page.read_bytes(), b'old')

    def test_disconnect_or_rejection(self):
        for end in (b'', b'FAIL\n'):
            with self.assertRaisesRegex(RuntimeError, 'No health'):
                self.run_request(b'3\nnew' + end)
            self.assertEqual(self.page.read_bytes(), b'old')
            self.assertTrue(self.replies[-1].startswith('ACTIVE '))

    def test_lost_connection_during_activation(self):
        def offline(_):
            self.assertEqual(self.page.read_bytes(), b'new')
            raise BrokenPipeError()
        with self.assertRaises(BrokenPipeError):
            r.receive(self.root, self.state, 'publish', io.BytesIO(b'3\nnew'), offline)
        self.assertEqual(self.page.read_bytes(), b'old')

    def test_failed_http_check_withholds_confirmation(self):
        class Channel:
            stdin = io.BytesIO()
            stdout = io.BytesIO(b'ACTIVE tmpbackup\n')
        with patch.object(p, 'verify', side_effect=RuntimeError('HTTP 500')):
            with self.assertRaisesRegex(RuntimeError, 'HTTP 500'):
                p.transaction(Channel, 'publish', b'new')
        self.assertEqual(Channel.stdin.getvalue(), b'3\nnew')
