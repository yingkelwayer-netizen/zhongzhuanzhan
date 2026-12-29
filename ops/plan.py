"""Print a reviewable manifest from the current production commit and worktree."""
import subprocess
from pathlib import Path

from receive import ALLOWED, parse_plan, require, spec


def generate(root, base):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=str(root))

    require(git('rev-parse', 'HEAD').decode().strip() == base, 'Use the current production base')
    rows = [base]
    for name in sorted(ALLOWED):
        path = root / name
        require(path.resolve(strict=True) == path and path.is_file(), 'Unsafe source')
        old = git('show', base + ':' + name)
        new = path.read_bytes()
        if old != new:
            rows.append('{} {} {} {} {}'.format(name, *spec(old), *spec(new)))
    raw = ('\n'.join(rows) + '\n').encode('ascii')
    parse_plan(raw)
    return raw


if __name__ == '__main__':
    import sys
    require(len(sys.argv) == 2, 'Usage: python -B ops/plan.py <production-commit>')
    sys.stdout.buffer.write(generate(Path.cwd().resolve(), sys.argv[1]))
