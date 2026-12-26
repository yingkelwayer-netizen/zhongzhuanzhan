"""Only send the approved HTML, never a command/script or a site archive."""
import hashlib
import os
import re
import subprocess
import tempfile
from pathlib import Path

PAGE = 'insights/resume-enforcement-after-termination.html'
OLD = 'd362d8fcfff8ed65f156cd5fdc83abbc913f6ed069a0e7da8cefbba79ae23519'
NEW = '530ce67f5bde106dbac80abd6c0182564fe05105914144835689d1ec9c90d743'


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def verify(expected):
    for name in (PAGE, 'index.html', 'insights.html'):
        url = 'https://zonghuin.com/' + ('' if name == 'index.html' else name)
        result = subprocess.check_output([
            'curl', '-q', '-fsS', '--max-time', '12', '--max-filesize', '1048576',
            '-H', 'Cache-Control: no-cache', '-w', '%{http_code}', url])
        wanted = expected if name == PAGE else hashlib.sha256(Path(name).read_bytes()).hexdigest()
        check(result[-3:] == b'200' and hashlib.sha256(result[:-3]).hexdigest() == wanted,
              'Live check failed: ' + name)
        print(name, '200', wanted, flush=True)


def transaction(proc, mode, data):
    if mode == 'preflight':
        check(proc.stdout.readline() == b'READY\n', 'Preflight failed')
        return
    proc.stdin.write(str(len(data)).encode() + b'\n' + data)
    proc.stdin.flush()
    result = proc.stdout.readline(128)
    check(re.fullmatch(rb'ACTIVE tmp[a-zA-Z0-9_-]+\n', result), 'Activation refused')
    print(result.decode().strip(), flush=True)
    verify(NEW)
    proc.stdin.write(b'CONFIRM\n')
    proc.stdin.flush()
    check(proc.stdout.readline() == b'CONFIRMED\n', 'Confirmation failed')


def main():
    mode = os.environ['MODE']
    check(mode in ('preflight', 'publish'), 'Invalid operation')
    key = os.environ.pop('DEPLOY_KEY').strip()
    host = os.environ.pop('HOST_KEY').strip()
    port = os.environ.pop('SSH_PORT').strip()
    check(re.fullmatch(r'[1-9][0-9]{0,4}', port) and int(port) <= 65535, 'Invalid SSH port')
    check(key.startswith('-----BEGIN OPENSSH PRIVATE KEY-----') and
          re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/]+=*', host), 'Missing or invalid credentials')
    data = Path(PAGE).read_bytes()
    if mode == 'publish':
        check(hashlib.sha256(data).hexdigest() == NEW, 'Not the approved article')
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
                verify(OLD)
            raise
    verify(NEW if mode == 'publish' else OLD)


if __name__ == '__main__':
    main()
