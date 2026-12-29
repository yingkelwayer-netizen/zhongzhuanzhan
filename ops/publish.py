"""Transmit the approved static changes, never a path, script or archive."""
import os
import re
import runpy
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Isolated mode excludes the script directory; load the sibling by absolute path.
pins = runpy.run_path(str(Path(__file__).resolve().with_name('receive.py')))
NAMES, OLD, NEW = pins['NAMES'], pins['OLD'], pins['NEW']
BATCH, HEADER = pins['BATCH'], pins['HEADER']
check = pins['require']


def packet(root):
    result = bytearray(HEADER)
    for name in NAMES:
        path = root / name
        check(path.resolve(strict=True) == path and path.is_file(), 'Invalid source')
        data = path.read_bytes()
        check(pins['spec'](data) == NEW[name], 'Not approved: ' + name)
        result.extend(data)
    return bytes(result) + b'END\n'


def probe(name, expected):
    url = 'https://zonghuin.com/' + ('' if name == 'index.html' else name)
    result = subprocess.check_output([
        'curl', '-q', '-sS', '--max-time', '12', '--max-filesize', '1048576',
        '-H', 'Cache-Control: no-cache', '-w', '%{http_code}', url], timeout=15)
    check(result[-3:] == b'200' and pins['spec'](result[:-3]) == expected[name],
          'HTTP status or digest mismatch: ' + name)
    return name + ' ' + result[-3:].decode() + ' ' + pins['digest'](result[:-3])


def verify(expected):
    with ThreadPoolExecutor(max_workers=4) as pool:
        for line in pool.map(lambda f: probe(f, expected), NAMES):
            print(line, flush=True)


def transaction(proc, mode, data):
    proc.stdin.write(data)
    proc.stdin.flush()
    line = proc.stdout.readline(160)
    if mode == 'preflight':
        check(line == ('READY ' + BATCH + '\n').encode(), 'Preflight failed')
        return
    match = re.fullmatch(rb'ACTIVE (static-[a-zA-Z0-9_-]+) ([a-f0-9]{32})\n', line)
    check(match, 'Activation refused')
    print('Backup:', match[1].decode(), flush=True)
    verify(NEW)
    proc.stdin.write(b'CONFIRM ' + match[2] + b'\n')
    proc.stdin.flush()
    check(proc.stdout.readline(100) == ('CONFIRMED ' + BATCH + '\n').encode(),
          'Confirmation not acknowledged; inspect live state before retrying')


def main():
    mode = os.environ['MODE']
    check(mode in pins['MODES'], 'Invalid operation')
    data = packet(Path.cwd())
    check(os.environ['DIGEST'] == pins['digest'](data), 'Build packet mismatch')
    key = os.environ.pop('DEPLOY_KEY').strip()
    host = os.environ.pop('HOST_KEY').strip()
    port = os.environ.pop('SSH_PORT').strip()
    check(re.fullmatch(r'[1-9][0-9]{0,4}', port) and int(port) <= 65535, 'Invalid SSH port')
    check(key.startswith('-----BEGIN OPENSSH PRIVATE KEY-----') and
          re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]+=*', host), 'Missing or invalid credentials')
    # Never pass deployment credentials to curl or ssh in their environment.
    verify(OLD)
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as folder:
        identity = Path(folder) / 'key'
        hosts = Path(folder) / 'known_hosts'
        identity.write_text(key + '\n')
        hostname = 'zonghuin.com' if port == '22' else '[zonghuin.com]:' + port
        hosts.write_text(hostname + ' ' + host + '\n')
        ssh = ['ssh', '-F', '/dev/null', '-T', '-p', port, '-i', str(identity),
               '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
               '-o', 'StrictHostKeyChecking=yes', '-o', 'HostKeyAlgorithms=ssh-ed25519',
               '-o', 'GlobalKnownHostsFile=/dev/null', '-o', 'UserKnownHostsFile=' + str(hosts),
               '-o', 'ConnectTimeout=12', '-o', 'ServerAliveInterval=10',
               '-o', 'ServerAliveCountMax=3', 'zhpublish@zonghuin.com', mode]
        try:
            with subprocess.Popen(ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
                try:
                    transaction(proc, mode, data)
                finally:
                    proc.stdin.close()
                check(proc.wait(timeout=25) == 0, 'SSH command failed')
        except Exception:
            # Closing stdin without CONFIRM requests rollback even on a failed HTTP check.
            if mode == 'publish':
                try:
                    verify(OLD)
                except Exception:
                    print('Rollback not verified. Inspect live files and backup; do not retry.')
            raise
    verify(NEW if mode == 'publish' else OLD)


def check_scope(staged=False):
    def git(*args):
        return subprocess.check_output(['git', *args])

    base = pins['BASE']
    parent = git('rev-parse', 'HEAD') if staged else git('show', '-s', '--format=%P', 'HEAD')
    check(parent.decode().strip() == base, 'Unexpected parent')
    args = ['--cached', base] if staged else [base, 'HEAD']
    changes = git('diff', '--no-renames', '--name-only', '-z', *args)
    changed = set(changes.decode().split('\0')[:-1])
    support = {
        'ops/release.txt', 'ops/plan.py', 'build.js', 'articles.json', 'config.json',
        'tests/about-output.test.js', 'tests/seo-output.test.js',
        '.github/workflows/deploy.yml', 'ops/receive.py', 'ops/publish.py',
        'tests/test_release.py', 'tests/deploy-workflow.test.js'}
    check(set(NAMES) | {'ops/release.txt'} <= changed <= set(NAMES) | support,
          'Unexpected release scope')
    ref = '' if staged else 'HEAD'
    for name in changed:
        entry = git('ls-files', '--stage', '--', name) if staged else git('ls-tree', ref, '--', name)
        check(entry.startswith(b'100644 '), 'Not a regular file: ' + name)
    check(git('show', ref + ':ops/release.txt') == pins['MANIFEST'], 'Uncommitted plan')
    for name in NAMES:
        check(pins['spec'](git('show', base + ':' + name)) == OLD[name], 'Baseline mismatch: ' + name)
        check(pins['spec'](git('show', ref + ':' + name)) == NEW[name], 'Target mismatch: ' + name)


if __name__ == '__main__':
    if sys.argv[1:] == ['--digest']:
        print(pins['digest'](packet(Path.cwd())))
    elif sys.argv[1:] in (['--check-scope'], ['--check-scope', '--staged']):
        check_scope('--staged' in sys.argv)
    else:
        check(len(sys.argv) == 1, 'Unexpected arguments')
        main()
