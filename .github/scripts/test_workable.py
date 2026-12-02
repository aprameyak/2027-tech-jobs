#!/usr/bin/env python3

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scrape_jobs


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


JOBS = {
    'jobs': [
        {
            'title': 'Software Engineer Intern',
            'shortcode': 'AAA111',
            'telecommuting': False,
            'country': 'United States',
            'city': 'Arlington',
            'state': 'Virginia',
            'locations': [
                {'country': 'United States', 'countryCode': 'US', 'city': 'Arlington', 'region': 'Virginia'},
            ],
        },
        {
            'title': 'Data Scientist Intern',
            'shortcode': 'BBB222',
            'telecommuting': True,
            'country': 'United States',
            'city': '',
            'state': '',
            'locations': [
                {'country': 'United States', 'countryCode': 'US', 'city': '', 'region': ''},
            ],
        },
        {
            'title': 'Software Engineer Intern',
            'shortcode': 'CCC333',
            'telecommuting': False,
            'country': 'Germany',
            'city': 'Berlin',
            'state': '',
            'locations': [
                {'country': 'Germany', 'countryCode': 'DE', 'city': 'Berlin', 'region': ''},
            ],
        },
    ],
}


class WorkableTests(unittest.TestCase):
    def test_reads_locations_list_and_telecommuting(self):
        with mock.patch.object(scrape_jobs.requests, 'get', return_value=FakeResponse(JOBS)):
            jobs = scrape_jobs.scrape_workable('Acme', 'acme')
        by_id = {j['id']: j for j in jobs}
        self.assertEqual(set(by_id), {'workable_acme_AAA111', 'workable_acme_BBB222'})
        self.assertEqual(by_id['workable_acme_AAA111']['location'], 'Arlington, Virginia')
        self.assertEqual(by_id['workable_acme_BBB222']['location'], 'Remote (US)')


if __name__ == '__main__':
    unittest.main()
