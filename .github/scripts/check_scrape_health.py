import re
import sys
from pathlib import Path

MAX_FAIL_RATIO = 0.10


def check(log):
    problems = []
    for m in re.finditer(r'sources ok=(\d+) empty=(\d+) fail=(\d+)(?: skipped_budget=\d+)? total=(\d+)', log):
        fail, total = int(m.group(3)), int(m.group(4))
        if total and fail / total > MAX_FAIL_RATIO:
            problems.append(f'{fail}/{total} sources failed')
    return problems


def main():
    if len(sys.argv) < 2 or not Path(sys.argv[1]).exists():
        print('scrape log not found')
        sys.exit(1)
    problems = check(Path(sys.argv[1]).read_text())
    for p in problems:
        print(f'UNHEALTHY {p}')
    if problems:
        sys.exit(1)
    print('Sources healthy')


if __name__ == '__main__':
    main()
