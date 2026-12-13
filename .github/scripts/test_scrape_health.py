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


if __name__ == '__main__':
    unittest.main()
