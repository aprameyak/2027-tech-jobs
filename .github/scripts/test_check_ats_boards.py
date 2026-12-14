#!/usr/bin/env python3

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_ats_boards


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


UKG_ENTRY = {'name': 'Acme', 'host': 'acme.ukg.net', 'tenant': 't1', 'board': 'b1'}
BAMBOO_ENTRY = {'name': 'Acme', 'slug': 'acme'}


class CheckUkgTests(unittest.TestCase):
    def test_ok_with_total_count(self):
        resp = FakeResponse(200, {'totalCount': 5})
        with mock.patch('check_ats_boards.requests.post', return_value=resp):
            name, ok, detail = check_ats_boards.check_ukg(UKG_ENTRY)
        self.assertTrue(ok)
        self.assertEqual(detail, 'total=5')

    def test_soft_404_missing_total_count(self):
        resp = FakeResponse(200, {'message': 'not found'})
        with mock.patch('check_ats_boards.requests.post', return_value=resp), \
             mock.patch('check_ats_boards.time.sleep'):
            name, ok, detail = check_ats_boards.check_ukg(UKG_ENTRY)
        self.assertFalse(ok)
        self.assertIn('soft 404', detail)

    def test_hard_404_is_a_failure(self):
        resp = FakeResponse(404, None)
        with mock.patch('check_ats_boards.requests.post', return_value=resp):
            name, ok, detail = check_ats_boards.check_ukg(UKG_ENTRY)
        self.assertFalse(ok)
        self.assertEqual(detail, 'HTTP 404')


class CheckBambooTests(unittest.TestCase):
    def test_ok_with_jobs(self):
        resp = FakeResponse(200, {'result': [{'id': 1}]})
        with mock.patch('check_ats_boards.requests.get', return_value=resp):
            name, ok, detail = check_ats_boards.check_bamboo(BAMBOO_ENTRY)
        self.assertTrue(ok)
        self.assertEqual(detail, 'jobs=1')

    def test_zero_jobs_is_not_a_failure(self):
        resp = FakeResponse(200, {'result': []})
        with mock.patch('check_ats_boards.requests.get', return_value=resp):
            name, ok, detail = check_ats_boards.check_bamboo(BAMBOO_ENTRY)
        self.assertTrue(ok)
        self.assertEqual(detail, 'jobs=0')

    def test_soft_404_missing_result_key(self):
        resp = FakeResponse(200, {'error': 'board disabled'})
        with mock.patch('check_ats_boards.requests.get', return_value=resp):
            name, ok, detail = check_ats_boards.check_bamboo(BAMBOO_ENTRY)
        self.assertFalse(ok)
        self.assertIn('soft 404', detail)

    def test_hard_404_is_a_failure(self):
        resp = FakeResponse(404, None)
        with mock.patch('check_ats_boards.requests.get', return_value=resp):
            name, ok, detail = check_ats_boards.check_bamboo(BAMBOO_ENTRY)
        self.assertFalse(ok)
        self.assertEqual(detail, 'HTTP 404')

    def test_non_json_body_does_not_crash(self):
        def raise_json():
            raise ValueError('not json')

        resp = FakeResponse(200, None)
        resp.json = raise_json
        with mock.patch('check_ats_boards.requests.get', return_value=resp):
            name, ok, detail = check_ats_boards.check_bamboo(BAMBOO_ENTRY)
        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
