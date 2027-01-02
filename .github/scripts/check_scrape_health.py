import json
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


def record_counts(path, counts):
    history = json.loads(path.read_text()) if path.exists() else {}
    for source, count in sorted(counts.items()):
        recent = (history.get(source, []) + [count])[-7:]
        history[source] = recent
        if len(recent) >= 3 and all(n < 0 for n in recent[-3:]):
            print(f'::warning::{source} failed on three consecutive attempts')
        elif recent[-3:] == [0, 0, 0] and any(n > 0 for n in recent[:-3]):
            print(f'::warning::{source} returned no candidates on three consecutive attempts')
    path.write_text(json.dumps(history, sort_keys=True, ensure_ascii=False, indent=2) + '\n')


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
