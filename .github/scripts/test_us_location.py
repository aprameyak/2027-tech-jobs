#!/usr/bin/env python3

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scrape_jobs import is_us_location, location_from_structured


class UsLocationTests(unittest.TestCase):
    def test_city_abbreviations_and_metros_are_us(self):
        for loc in (
            'SF', 'sf', 'NY', 'NYC', 'LA', 'DC', 'Washington, D.C.', 'Bay Area',
            'SF Bay Area', 'San Francisco Bay Area', 'Greater Boston', 'US',
            'NYC / Remote', 'NYC Office', 'SF Office',
        ):
            self.assertTrue(is_us_location(loc), loc)

    def test_bare_us_cities_and_decorated_headquarters_are_us(self):
        for loc in (
            'Sunnyvale', 'San Mateo', 'San Jose', 'Santa Clara', 'Emeryville HQ',
            'Sunnyvale, California - HQ', 'HQ - Sunnyvale (Office)', 'San Mateo HQ',
            'Pittsburgh', 'Brooklyn', 'Plano',
        ):
            self.assertTrue(is_us_location(loc), loc)

    def test_remote_filler_is_us(self):
        for loc in ('Remote - Multiple Locations', 'Remote', 'Remote (US)', 'US - Remote'):
            self.assertTrue(is_us_location(loc), loc)

    def test_non_us_places_stay_rejected(self):
        for loc in (
            'London', 'Dublin, Ireland', 'Singapore', 'Tel Aviv', 'Japan', 'Paris',
            'Hong Kong', 'Bangalore, India', 'Berlin', 'Sydney', 'Remote, Global',
            'Europe', 'Home based - EMEA', 'Cambridge, UK', 'London / Berlin',
            'London; Dublin', 'Hybrid', 'In-Office', 'Remote | London',
        ):
            self.assertFalse(is_us_location(loc), loc)

    def test_multi_location_with_a_us_office_is_us(self):
        for loc in (
            'New York, NY; London, UK',
            'San Francisco, CA | London, UK',
            'Amsterdam; Chicago; London; New York',
        ):
            self.assertTrue(is_us_location(loc), loc)

    def test_empty_and_explicit_non_us_marker_are_rejected(self):
        for loc in ('', '   ', None, 'Plano [non-us:CA]'):
            self.assertFalse(is_us_location(loc), loc)

    def test_city_and_state_abbreviations_are_us(self):
        for loc in ('Austin, TX', 'Seattle, WA', 'Boston, MA, USA'):
            self.assertTrue(is_us_location(loc), loc)

    def test_remote_outside_north_america_is_rejected(self):
        for loc in ('Remote - India', 'Remote, UK', 'Remote (Germany)'):
            self.assertFalse(is_us_location(loc), loc)

    def test_structured_country_wins(self):
        self.assertTrue(is_us_location(location_from_structured('Hybrid', 'United States')))
        self.assertTrue(is_us_location(location_from_structured('Somewhere', 'US')))
        self.assertTrue(is_us_location(location_from_structured('Plano', 'United States', 'Texas', 'Plano')))
        for country in ('AZ', 'IN', 'CO', 'MD', 'DE', 'Germany', 'India'):
            self.assertFalse(is_us_location(location_from_structured('Baku', country)), country)
        self.assertFalse(is_us_location(location_from_structured('Darmstadt, DE', 'Germany')))


if __name__ == '__main__':
    unittest.main()
