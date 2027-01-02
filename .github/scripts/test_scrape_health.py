import unittest

from check_scrape_health import check


class CheckTest(unittest.TestCase):
    def test_healthy(self):
        log = 'Pass 1 complete: 50 candidate job(s) to classify (sources ok=69 empty=15 fail=0 total=84)'
        self.assertEqual(check(log), [])

    def test_with_skipped_budget(self):
        log = 'Pass 1 complete: 9 candidate job(s) to classify (sources ok=74 empty=1350 fail=0 skipped_budget=81 total=532)'
        self.assertEqual(check(log), [])

    def test_many_failures(self):
        log = 'Pass 1 complete: 5 candidate job(s) to classify (sources ok=60 empty=10 fail=30 total=100)'
        self.assertEqual(check(log), ['30/100 sources failed'])

    def test_no_summary_line(self):
        self.assertEqual(check('nothing here'), [])

    def test_history_counts_only_attempted_sources(self):
        import json
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from check_scrape_health import record_counts

        with TemporaryDirectory() as directory:
            path = Path(directory) / 'counts.json'
            record_counts(path, {'quiet': 5})
            for n in range(9):
                record_counts(path, {'busy': n})
            record_counts(path, {'quiet': 0, 'unavailable': -1})
            self.assertEqual(json.loads(path.read_text()), {
                'busy': list(range(2, 9)), 'quiet': [5, 0], 'unavailable': [-1],
            })


if __name__ == '__main__':
    unittest.main()
