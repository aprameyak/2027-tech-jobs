import unittest
from unittest import mock

import check_links


class LinkStatusTest(unittest.TestCase):
    def check(self, status):
        response = mock.Mock(status_code=status, text='')
        with mock.patch.object(check_links.requests, 'get', return_value=response):
            return check_links.check_http_and_content('https://example.com/job')

    def test_server_errors_and_rate_limits_are_not_dead(self):
        for status in (429, 500, 502, 503):
            self.assertIsNone(self.check(status), status)

    def test_missing_pages_are_dead(self):
        for status in (403, 404, 410):
            self.assertFalse(self.check(status), status)

    def test_ok_page_is_alive(self):
        self.assertTrue(self.check(200))


if __name__ == '__main__':
    unittest.main()
