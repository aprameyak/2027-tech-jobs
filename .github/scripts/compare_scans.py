"""Compare two listing snapshots without contacting any source or modifying data."""

import argparse
import json
from collections import Counter
from pathlib import Path


def records(path):
    data = json.loads(path.read_text())
    fields = ['company', 'role', 'type', 'season', 'location', 'sponsorship', 'citizenship']
    return Counter(
        (row['url'], *(row.get(field) for field in fields))
        for row in data
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('after', type=Path)
    args = parser.parse_args()
    before, after = records(args.before), records(args.after)
    for label, delta in [('removed', before - after), ('added', after - before)]:
        print(f'{label}: {sum(delta.values())}')
        for row, count in delta.items():
            print(count, json.dumps(row, ensure_ascii=False))
