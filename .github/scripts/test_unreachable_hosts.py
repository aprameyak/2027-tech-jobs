import unittest
from unittest.mock import patch

import requests

import scrape_jobs


class UnreachableHostTests(unittest.TestCase):
    def calls(self, scraper, *args):
        with patch.object(scrape_jobs.requests, 'get', side_effect=requests.ConnectionError) as get:
            self.assertEqual(scraper(*args), [])
        return get.call_count

    def test_icims_stops_after_first_failure(self):
        self.assertEqual(self.calls(scrape_jobs.scrape_icims, 'Acme', 'careers-acme.icims.com'), 1)

    def test_oracle_stops_after_first_failure(self):
        self.assertEqual(self.calls(scrape_jobs.scrape_oracle, 'Acme', 'acme.example.com', 'CX'), 1)

    def test_avature_stops_after_first_failure(self):
        self.assertEqual(self.calls(scrape_jobs.scrape_avature, 'Acme', 'acme'), 1)


if __name__ == '__main__':
    unittest.main()
