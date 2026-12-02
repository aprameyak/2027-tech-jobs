#!/usr/bin/env python3

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scope_rules import is_out_of_scope_title
from scrape_jobs import is_auto_addable, is_candidate_title


class CandidateTitleTests(unittest.TestCase):
    def test_reentry_and_launchpad_quant_programs_are_out_of_scope(self):
        for title in (
            'Payments Product - United States - 2027 ReEntry Program',
            'Technology, Data and Product - United States - 2027 Re-Entry Program',
            '2027 Launchpad Quant Trading Program',
            'Software Engineering Returnship',
        ):
            self.assertTrue(is_out_of_scope_title(title), title)
            self.assertFalse(is_candidate_title(title), title)

    def test_similar_campus_titles_stay_in_scope(self):
        for title in (
            'Software Engineer, New Grad',
            'Launchpad Software Engineer Program - 2027 New Grad',
            'Quantitative Researcher, New Grad',
        ):
            self.assertFalse(is_out_of_scope_title(title), title)


    def test_campus_titles_with_a_domain_word_pass(self):
        for title in (
            'Supply Chain Data Science Intern',
            'Machine Learning Engineer Intern - E-Commerce Supply Chain & Logistics-LLM/Agent - PhD',
            '2026 Fall Applied Science Internship - Computer Vision - United States, PhD Student Science Recruiting',
            'Software Development Engineer Intern, Amazon University Talent Acquisition',
        ):
            self.assertTrue(is_candidate_title(title), title)

    def test_non_campus_titles_with_a_domain_word_still_fail(self):
        for title in (
            'Senior Data Analyst - People Analytics',
            'Cybersecurity Account Executive - Commercial',
            'Data Analyst, Talent Acquisition',
            'Technical Program Manager, Recruiting Technology',
        ):
            self.assertFalse(is_candidate_title(title), title)

    def test_hardware_and_embedded_stay_out(self):
        for title in (
            'Hardware Engineer Intern',
            'Embedded Software Intern',
            'Software Engineer New Grad - Hardware Tools and Methodology',
        ):
            self.assertFalse(is_candidate_title(title), title)

    def test_new_ai_keywords(self):
        for title in (
            'Forward Deployed Engineer, New Grad',
            'Deep Learning Research Intern',
            'LLM Post-training Engineer Intern - Research & Product',
            'Application Development Intern',
        ):
            self.assertTrue(is_candidate_title(title), title)
            self.assertTrue(is_auto_addable(title), title)

    def test_llm_keyword_does_not_match_fulfillment(self):
        for title in ('Fulfillment Specialist Intern', 'Fulfillment Buyer'):
            self.assertFalse(is_auto_addable(title), title)


if __name__ == '__main__':
    unittest.main()
