import unittest
from unittest import mock

import check_links


class LinkStatusTest(unittest.TestCase):
    def check(self, status):
        response = mock.Mock(status_code=status, text='')
        with mock.patch.object(check_links.requests, 'get', return_value=response):
            return check_links.check_http_and_content('https://example.com/job')

    def test_server_errors_and_rate_limits_are_not_dead(self):
        for status in (401, 403, 408, 429, 500, 502, 503):
            self.assertIsNone(self.check(status), status)

    def test_missing_pages_are_dead(self):
        for status in (404, 410):
            self.assertFalse(self.check(status), status)

    def test_ok_page_is_alive(self):
        self.assertTrue(self.check(200))


class WorkdayTruncationTest(unittest.TestCase):
    def test_bare_job_path_is_truncated(self):
        self.assertTrue(check_links.is_truncated_workday_url(
            'https://mtb.wd5.myworkdayjobs.com/en-US/Campus/job/'))

    def test_missing_requisition_id_is_truncated(self):
        self.assertTrue(check_links.is_truncated_workday_url(
            'https://mtb.wd5.myworkdayjobs.com/en-US/Campus/job/Buffalo-NY/XMLNAME-Cloud-Platform-Engineering'))

    def test_complete_url_with_requisition_id_is_not_truncated(self):
        self.assertFalse(check_links.is_truncated_workday_url(
            'https://mtb.wd5.myworkdayjobs.com/en-US/Campus/job/Buffalo-NY/'
            'XMLNAME-2027-Technology-Development-Program_R93194?utm_source=aprameyak'))

    def test_non_workday_url_is_never_truncated(self):
        self.assertFalse(check_links.is_truncated_workday_url('https://jobs.lever.co/cologix/abc123'))


if __name__ == '__main__':
    unittest.main()
