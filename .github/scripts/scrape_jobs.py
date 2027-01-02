#!/usr/bin/env python3

import json
import os
import re
import subprocess
import threading
import time
import html as _html
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
import requests
import yaml
from pathlib import Path

from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class _CappedRetry(Retry):
    def get_retry_after(self, response):
        value = super().get_retry_after(response)
        return None if value is None else min(value, 10.0)


def _retry_policy():
    return _CappedRetry(
        total=4,
        connect=3,
        read=3,
        status=2,
        backoff_factor=1.0,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=None,
        respect_retry_after_header=True,
    )


def _workday_retry_policy():
    return Retry(
        total=2,
        connect=2,
        read=2,
        backoff_factor=0.4,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=None,
        respect_retry_after_header=False,
    )


_session = requests.Session()
_session.mount('http://', HTTPAdapter(max_retries=_retry_policy(), pool_maxsize=32))
_session.mount('https://', HTTPAdapter(max_retries=_retry_policy(), pool_maxsize=32))

_workday_session = requests.Session()
_workday_session.mount(
    'https://', HTTPAdapter(max_retries=_workday_retry_policy(), pool_maxsize=8)
)

_llm_session = requests.Session()
_llm_session.mount(
    'https://',
    HTTPAdapter(
        max_retries=_CappedRetry(
            total=2,
            connect=2,
            read=2,
            backoff_factor=0.5,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=None,
            respect_retry_after_header=True,
        ),
        pool_maxsize=4,
    ),
)

_workday_gate = threading.Lock()
_workday_global_next = 0.0
_workday_hosts = {}
_WORKDAY_GLOBAL_INTERVAL = 0.2
_WORKDAY_INTERVAL_START = 0.35
_WORKDAY_INTERVAL_MIN = 0.25
_WORKDAY_INTERVAL_MAX = 8.0

_llm_gate = threading.Lock()
_llm_next_ok = 0.0
_LLM_MIN_INTERVAL = float(os.environ.get('LLM_MIN_INTERVAL', '1.25'))


_WORKDAY_POST_ATTEMPTS = 2

def _workday_post(api_url, payload, headers, timeout=(8, 20)):
    global _workday_global_next
    host = api_url.split('://', 1)[-1].split('/', 1)[0].lower()
    last_resp = None
    for attempt in range(_WORKDAY_POST_ATTEMPTS):
        with _workday_gate:
            state = _workday_hosts.setdefault(host, [0.0, _WORKDAY_INTERVAL_START])
            now = time.monotonic()
            wait = max(0.0, state[0] - now, _workday_global_next - now)
            state[0] = now + wait + state[1]
            _workday_global_next = now + wait + _WORKDAY_GLOBAL_INTERVAL
        if wait > 0:
            if _workday_deadline is not None and time.monotonic() + wait >= _workday_deadline:
                return last_resp
            time.sleep(wait)
        try:
            resp = _workday_session.post(
                api_url, json=payload, headers=headers, timeout=timeout,
            )
        except Exception:
            with _workday_gate:
                state[0] = max(state[0], time.monotonic() + state[1])
            raise
        last_resp = resp
        if resp.status_code == 429:
            try:
                retry_after = float(resp.headers.get('Retry-After', ''))
            except (TypeError, ValueError):
                retry_after = 0.0
            pause = min(3.0, max(retry_after, 1.0))
            with _workday_gate:
                state[1] = min(_WORKDAY_INTERVAL_MAX, max(state[1] * 1.6, 1.0))
                state[0] = max(state[0], time.monotonic() + pause)
            if attempt == _WORKDAY_POST_ATTEMPTS - 1:
                return resp
            if _workday_deadline is not None and time.monotonic() + pause >= _workday_deadline:
                return resp
            continue
        if resp.status_code == 200:
            with _workday_gate:
                state[1] = max(_WORKDAY_INTERVAL_MIN, state[1] * 0.9)
        return resp
    return last_resp


def _request_with_timeout(*args, **kwargs):
    if 'timeout' not in kwargs:
        kwargs['timeout'] = (30, 60)
    return _session.request(*args, **kwargs)


def _get(url, params=None, **kwargs):
    return _request_with_timeout('get', url, params=params, **kwargs)


def _post(url, data=None, json=None, **kwargs):
    return _request_with_timeout('post', url, data=data, json=json, **kwargs)


requests.request = _request_with_timeout
requests.get = _get
requests.post = _post

import sys

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from grad_date import infer_grad_date
from normalize_locations import clean_location
from validate_listings import validate_entry
from scope_rules import (
    HARD_REJECT_SIGNALS,
    is_out_of_scope_title,
    is_campus_role_title,
    has_campus_marker,
)
from sponsorship_classifier import (
    build_sponsorship_prompt, extract_visa_snippets, html_to_text, parse_sponsorship_response,
)
from claude_board_prompts import build_classify_prompt, board_token_to_table, CLASSIFIER_VERSION

BOARD_GROUP = os.environ.get('BOARD_GROUP', '').strip()
WORKDAY_SHARD = int(os.environ.get('WORKDAY_SHARD', '0'))
WORKDAY_SHARD_COUNT = max(1, int(os.environ.get('WORKDAY_SHARD_COUNT', '1')))
WORKDAY_TIME_BUDGET_SEC = float(os.environ.get('WORKDAY_TIME_BUDGET_SEC', '2400'))
_workday_deadline = None

_seen_jobs_filename = f'seen_jobs_{BOARD_GROUP}.json' if BOARD_GROUP else 'seen_jobs.json'
if BOARD_GROUP == 'workday' and WORKDAY_SHARD_COUNT > 1:
    _seen_jobs_filename = f'seen_jobs_workday_{WORKDAY_SHARD}.json'
SEEN_JOBS_FILE = Path(f'.github/data/{_seen_jobs_filename}')
if BOARD_GROUP == 'workday' and WORKDAY_SHARD_COUNT > 1:
    PENDING_FILE = Path(f'.github/data/pending_workday_{WORKDAY_SHARD}.json')
elif BOARD_GROUP:
    PENDING_FILE = Path(f'.github/data/pending_{BOARD_GROUP}.json')
else:
    PENDING_FILE = None
TITLE_CACHE_FILE = Path('.github/data/title_classifications.json')
                                                                                     
CLAUDE_USAGE_FILE = (
    Path(f'.github/data/claude_usage_{BOARD_GROUP}.json')
    if BOARD_GROUP else Path('.github/data/claude_usage.json')
)
FOLLOWED_COMPANIES_FILE = Path('.github/data/followed_companies.json')

CLAUDE_MODEL = os.environ.get('GROQ_MODEL', 'qwen/qwen3.8-27b')
LLM_API_URL = os.environ.get(
    'LLM_API_URL', 'https://api.groq.com/openai/v1/chat/completions'
)
CLAUDE_BATCH_SIZE = int(os.environ.get('CLAUDE_BATCH_SIZE', '20'))
CLAUDE_MAX_CALLS_PER_RUN = int(os.environ.get('CLAUDE_MAX_CALLS_PER_RUN', '24'))
CLAUDE_MAX_CALLS_PER_DAY = int(os.environ.get('CLAUDE_MAX_CALLS_PER_DAY', '120'))
CLAUDE_MAX_TITLES_PER_RUN = int(os.environ.get('CLAUDE_MAX_TITLES_PER_RUN', '480'))
TITLE_PROMPT_MAX_LEN = 120
_claude_usage_dirty = False


class _LLMRateLimitError(Exception):
    pass


def _get_llm_api_key():
    return (
        os.environ.get('GROQ_API_KEY')
        or os.environ.get('ANTHROPIC_API_KEY')
        or ''
    ).strip() or None


def _llm_complete(prompt, max_tokens):
    global _llm_next_ok
    api_key = _get_llm_api_key()
    if not api_key:
        return None
    with _llm_gate:
        now = time.monotonic()
        wait = max(0.0, _llm_next_ok - now)
        _llm_next_ok = now + wait + _LLM_MIN_INTERVAL
    if wait > 0:
        time.sleep(wait)
    resp = _llm_session.post(
        LLM_API_URL,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'User-Agent': '2027-tech-jobs/1.0',
        },
        json={
            'model': CLAUDE_MODEL,
            'temperature': 0,
            'max_tokens': max_tokens,
            'messages': [
                {
                    'role': 'system',
                    'content': 'Respond with JSON only. No markdown fences.',
                },
                {'role': 'user', 'content': prompt},
            ],
        },
        timeout=90,
    )
    if resp.status_code == 429:
        retry_after = resp.headers.get('retry-after')
        try:
            extra = max(5.0, float(retry_after))
        except (TypeError, ValueError):
            extra = 15.0
        with _llm_gate:
            _llm_next_ok = max(_llm_next_ok, time.monotonic() + extra)
        raise _LLMRateLimitError(resp.text[:200])
    if resp.status_code >= 400:
        raise RuntimeError(f'LLM HTTP {resp.status_code}: {resp.text[:300]}')
    msg = resp.json()['choices'][0]['message']
    text = (msg.get('content') or '').strip()
    if not text:
        raise RuntimeError('LLM empty content')
    return text

MAX_WORKDAY_PAGES_PER_TERM = 2
WORKDAY_SEARCH_TERMS = (
    'intern', '2027', 'new grad',
)
MAX_ORACLE_PAGES_PER_TERM = 12
ORACLE_PAGE_SIZE = 50
ORACLE_SEARCH_TERMS = (
    '2027', 'Intern', 'Internship', 'Campus', 'Graduate', 'New Grad',
    'Analyst Program', 'co-op', 'university', 'entry level', 'early career',
)
SCRAPER_MAX_WORKERS = int(os.environ.get('SCRAPER_MAX_WORKERS', '12'))
WORKDAY_MAX_WORKERS = int(os.environ.get('WORKDAY_MAX_WORKERS', '2'))
ICIMS_CAMPUS_KEYWORDS = [
    '2027', 'Intern', 'Internship', 'New Grad', 'Campus',
    'Graduate', 'Student', 'Early Career', 'co-op', 'Associate',
]
MAX_ICIMS_PAGES = 5

_title_cache = None
_confidence_cache = {}
_add_cache = {}
_board_cache = {}
_version_cache = {}
_deferred_titles = set()
_claude_calls_today = 0
_claude_usage_date = None

DEFAULT_FOLLOWED_COMPANIES = [
    'Amazon',
    'Apple',
    'Bloomberg',
    'Capital One',
    'CoStar Group',
    'Databricks',
    'Google',
    'Meta',
    'Microsoft',
    'NVIDIA',
    'OpenAI',
    'Palantir',
    'Peraton',
    'Robinhood',
    'Salesforce',
    'SpaceX',
    'Stripe',
    'Tesla',
    'Waymo',
    'Wells Fargo',
]

BOUNDARY_KEYWORDS = [
    r'\bintern(?:ships?|s)?\b', r'\bco-op\b', r'\bcoop\b', r'\bjunior\b',
    r'\bphd\b', r'\bgraduate\b', r'\bms intern\b',
    r'\bstudent\b', r'\bcampus\b', r'\bfellows?\b',
]

SUBSTRING_KEYWORDS = [
    'new grad', 'new-grad', 'entry level', 'entry-level', 'early career', '2027',
    'university graduate', 'university grad', 'university recruit', 'university hire',
    'campus hire', 'college hire',
    'new hire', 'associate engineer', 'associate software', 'associate data',
    'research scientist', 'recent graduate', 'class of 2027',
    'summer 2026', 'fall 2026', 'spring 2026', 'winter 2026',
    'summer 2027', 'fall 2027', 'spring 2027',
    'phd early career', 'associate data scientist', 'associate product manager',
    ', associate', 'associate (',
    'engineering, associate', 'science, associate',
    'rotational', 'early talent', 'emerging talent', 'development program',
    'technology associate', 'technology analyst', 'technology intern',
]

TECH_KEYWORDS = [
    'software', 'developer', 'data', 'machine learning',
    'ml', 'ai ', ' ai', 'artificial intelligence',
    'quantitative', 'quant', 'infrastructure', 'devops', 'platform', 'backend',
    'frontend', 'front-end', 'back-end', 'fullstack', 'full-stack', 'mobile',
    'ios', 'android', 'cloud', 'security', 'cybersecurity', 'network', 'systems',
    'database', 'analytics', 'sre', 'reliability',
    'computer', 'computational', 'algorithm',
    'technical', 'scientist', 'fintech',
    'product manager', 'program manager', 'consultant', 'consulting',
    'digital', 'technology', 'technology associate', 'technology analyst',
    'information technology', 'information systems', 'business technology',
    'mis', 'informatics',
    'programmer', 'cyber', 'computing', 'technologist',
    ' llm', 'llm ', 'deep learning', 'reinforcement learning', 'nlp',
    'computer vision', 'natural language', 'generative ai', 'forward deployed',
    'application development', 'application developer', 'applications developer',
]

HIGH_CONFIDENCE_TECH_SIGNALS = [
    'software engineer', 'software developer', 'software development',
    'data engineer', 'data scientist', 'data analyst', 'data science',
    'machine learning', 'ml engineer', 'ai engineer',
    'devops', 'sre ', 'site reliability',
    'backend engineer', 'frontend engineer',
    'full-stack engineer', 'fullstack engineer', 'full stack engineer',
    'cloud engineer', 'platform engineer', 'infrastructure engineer',
    'cybersecurity', 'security engineer', 'security analyst',
    'mobile engineer', 'ios engineer', 'android engineer',
    'quantitative researcher', 'quantitative analyst', 'quantitative developer',
    'technology intern', 'technology associate', 'technology analyst',
    'information systems intern', 'information technology intern', 'mis intern',
    'software engineering intern', 'software engineer intern',
    'developer intern', 'sde intern', 'swe intern',
    'associate software', 'software engineering, associate', 'software engineer, associate',
]

_US_STATE_ABBRS = {
    'al', 'ak', 'az', 'ar', 'ca', 'co', 'ct', 'de', 'fl', 'ga', 'hi',
    'id', 'il', 'in', 'ia', 'ks', 'ky', 'la', 'me', 'md', 'ma', 'mi',
    'mn', 'ms', 'mo', 'mt', 'ne', 'nv', 'nh', 'nj', 'nm', 'ny', 'nc',
    'nd', 'oh', 'ok', 'or', 'pa', 'ri', 'sc', 'sd', 'tn', 'tx', 'ut',
    'vt', 'va', 'wa', 'wv', 'wi', 'wy', 'dc',
    'on', 'bc', 'qc', 'ab', 'mb', 'sk', 'ns', 'nb', 'nl', 'pe',
}

US_SIGNALS = [
    'united states', 'usa', 'u.s.a',
    'new york', 'san francisco', 'los angeles', 'seattle', 'boston',
    'chicago', 'austin', 'denver', 'atlanta', 'miami', 'dallas',
    'raleigh', 'washington d', 'menlo park', 'palo alto', 'mountain view',
    'redwood city', 'bellevue', 'portland',
    'toronto', 'vancouver', 'montreal', 'ottawa', 'calgary', 'canada',
]

NON_US_SIGNALS = [
    'london', 'united kingdom', ', uk', '(uk)', 'u.k.',
    'berlin', 'munich', 'frankfurt', 'germany',
    'paris', 'france',
    'amsterdam', 'netherlands',
    'dublin', 'ireland',
    'sydney', 'melbourne', 'australia',
    'singapore',
    'bangalore', 'hyderabad', 'india',
    'tokyo', 'japan',
    'beijing', 'shanghai', 'china',
    'tel aviv', 'israel',
    'mexico city', 'mexico',
    'brazil', 'sao paulo',
    'worldwide', 'global (non-us)',
    'cape town', 'south africa',
    'riyadh', 'saudi arabia',
    'costa rica',
]
_CITY_STATE_RE = re.compile(
    r"[A-Za-z.'\-]\s(?:" + '|'.join(sorted(a.upper() for a in _US_STATE_ABBRS)) + r")(?:\s*;|\s*$)"
)
_NON_US_COUNTRY_PREFIX = re.compile(
    r'(?:^|;\s*)(?:za|sa|cr|gb|de|fr|nl|ie|au|sg|in|jp|cn|il|mx|br),\s',
    re.I,
)

HEADERS = {'User-Agent': 'Mozilla/5.0 (compatible; job-scraper/1.0)'}

US_STATE_ABBRS = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID',
    'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY',
    'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC',
    'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT',
    'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV',
    'wisconsin': 'WI', 'wyoming': 'WY', 'district of columbia': 'DC',
}
CA_PROVINCE_ABBRS = {
    'alberta': 'AB', 'british columbia': 'BC', 'manitoba': 'MB',
    'new brunswick': 'NB', 'newfoundland': 'NL', 'nova scotia': 'NS',
    'northwest territories': 'NT', 'nunavut': 'NU', 'ontario': 'ON',
    'prince edward island': 'PE', 'quebec': 'QC', 'saskatchewan': 'SK', 'yukon': 'YT',
}

US_CITY_STATE = {
    'sunnyvale': 'CA', 'san mateo': 'CA', 'san jose': 'CA', 'santa clara': 'CA', 'cupertino': 'CA',
    'redwood city': 'CA', 'emeryville': 'CA', 'oakland': 'CA', 'south san francisco': 'CA',
    'fremont': 'CA', 'berkeley': 'CA', 'palo alto': 'CA', 'menlo park': 'CA', 'mountain view': 'CA',
    'los altos': 'CA', 'foster city': 'CA', 'burlingame': 'CA', 'milpitas': 'CA', 'santa monica': 'CA',
    'san diego': 'CA', 'irvine': 'CA', 'el segundo': 'CA', 'culver city': 'CA', 'pasadena': 'CA',
    'sacramento': 'CA', 'los angeles': 'CA', 'san francisco': 'CA', 'santa barbara': 'CA',
    'santa cruz': 'CA', 'san carlos': 'CA', 'newport beach': 'CA', 'costa mesa': 'CA', 'carlsbad': 'CA',
    'brooklyn': 'NY', 'new york city': 'NY', 'new york': 'NY', 'pittsburgh': 'PA', 'philadelphia': 'PA',
    'houston': 'TX', 'dallas': 'TX', 'plano': 'TX', 'irving': 'TX', 'frisco': 'TX', 'san antonio': 'TX',
    'austin': 'TX', 'raleigh': 'NC', 'durham': 'NC', 'charlotte': 'NC', 'cary': 'NC', 'nashville': 'TN',
    'memphis': 'TN', 'salt lake city': 'UT', 'lehi': 'UT', 'provo': 'UT', 'phoenix': 'AZ', 'tempe': 'AZ',
    'scottsdale': 'AZ', 'tucson': 'AZ', 'chandler': 'AZ', 'las vegas': 'NV', 'boulder': 'CO', 'denver': 'CO',
    'minneapolis': 'MN', 'saint paul': 'MN', 'st. paul': 'MN', 'detroit': 'MI', 'ann arbor': 'MI',
    'columbus': 'OH', 'cleveland': 'OH', 'cincinnati': 'OH', 'indianapolis': 'IN', 'madison': 'WI',
    'milwaukee': 'WI', 'kansas city': 'MO', 'st. louis': 'MO', 'saint louis': 'MO', 'orlando': 'FL',
    'tampa': 'FL', 'jacksonville': 'FL', 'miami': 'FL', 'fort lauderdale': 'FL', 'boca raton': 'FL',
    'baltimore': 'MD', 'bethesda': 'MD', 'rockville': 'MD', 'reston': 'VA', 'mclean': 'VA',
    'somerville': 'MA', 'waltham': 'MA', 'providence': 'RI', 'hartford': 'CT', 'stamford': 'CT',
    'new haven': 'CT', 'princeton': 'NJ', 'jersey city': 'NJ', 'hoboken': 'NJ', 'boston': 'MA',
    'seattle': 'WA', 'bellevue': 'WA', 'redmond': 'WA', 'kirkland': 'WA', 'portland': 'OR',
    'atlanta': 'GA', 'chicago': 'IL', 'honolulu': 'HI', 'boise': 'ID', 'albuquerque': 'NM',
    'omaha': 'NE', 'des moines': 'IA', 'louisville': 'KY', 'new orleans': 'LA', 'oklahoma city': 'OK',
    'tulsa': 'OK', 'huntsville': 'AL', 'wilmington': 'DE',
}
US_LOCATION_ALIASES = {
    'sf': 'San Francisco, CA', 'sfo': 'San Francisco, CA', 'sf bay area': 'San Francisco Bay Area',
    'bay area': 'San Francisco Bay Area', 'san francisco bay area': 'San Francisco Bay Area',
    'nyc': 'New York, NY', 'ny': 'New York, NY', 'new york city': 'New York, NY', 'la': 'Los Angeles, CA',
    'dc': 'Washington, DC', 'd.c.': 'Washington, DC', 'washington dc': 'Washington, DC',
    'washington d.c.': 'Washington, DC', 'washington, d.c.': 'Washington, DC', 'washington, dc': 'Washington, DC',
    'us': 'United States', 'u.s.': 'United States', 'u.s.a.': 'United States', 'usa': 'United States',
}
_LOCATION_DECORATION_RE = re.compile(
    r'\s*(?:[-–—,(]\s*)?\b(?:hq|headquarters|head office|main office|office)\b\)?\s*$|^\s*(?:hq|headquarters)\s*[-–—:]\s*',
    re.I,
)
_REMOTE_FILLER_RE = re.compile(
    r'\b(?:remote|multiple locations?|multi-?location|various(?: locations)?|anywhere|flexible|nationwide|home[- ]based|us|usa|u\.s\.a?\.?|united states)\b',
    re.I,
)
US_COUNTRY_NAMES = {'us', 'usa', 'u.s.', 'u.s.a.', 'united states', 'united states of america'}
CA_COUNTRY_NAMES = {'ca', 'can', 'canada'}

def normalize_location(location):
    if not location:
        return location

    CITY_DEFAULTS = {
        'ottawa': 'Ottawa, ON', 'toronto': 'Toronto, ON', 'montreal': 'Montreal, QC',
        'vancouver': 'Vancouver, BC', 'atlanta': 'Atlanta, GA', 'chicago': 'Chicago, IL',
        'boston': 'Boston, MA', 'seattle': 'Seattle, WA', 'austin': 'Austin, TX',
    }

    def _normalize_part(part):
        part = part.strip()
        if not part:
            return part
        pl = part.lower()
        if pl in ('remote', 'remote us', 'remote - us', 'remote usa'):
            return 'Remote (US)'
        if pl in ('remote canada', 'remote - canada'):
            return 'Remote (Canada)'

        m = re.match(r'^US,\s*([^,]+),\s*(.+)$', part, re.I)
        if m:
            region, city = m.group(1).strip(), m.group(2).strip()
            abbr = US_STATE_ABBRS.get(region.lower()) or CA_PROVINCE_ABBRS.get(region.lower())
            if abbr:
                return f'{city}, {abbr}'

                                    
        m = re.match(r'^US-([A-Z]{2})-(.+)$', part, re.I)
        if m:
            return f'{m.group(2).strip()}, {m.group(1).upper()}'

                                                                         
        m = re.match(r'^US-([A-Z]{2})\s+(.+)$', part, re.I)
        if m:
            city = re.split(r'\s+-\s+', m.group(2).strip(), maxsplit=1)[0].strip()
            return f'{city}, {m.group(1).upper()}'

        m = re.match(r'^(.+),\s*([^,]+),\s*USA$', part, re.I)
        if m:
            city, region = m.group(1).strip(), m.group(2).strip().lower()
            abbr = US_STATE_ABBRS.get(region)
            if abbr:
                return f'{city}, {abbr}'

        m = re.match(
            r'^(.+),\s*([A-Za-z]{2}),\s*(United States(?: of America)?|USA|Canada)$',
            part,
            re.I,
        )
        if m:
            return f'{m.group(1).strip()}, {m.group(2).upper()}'

        m = re.match(
            r'^(.+),\s*([^,]+),\s*(United States(?: of America)?|USA|Canada)$',
            part,
            re.I,
        )
        if m:
            city, region = m.group(1).strip(), m.group(2).strip().lower()
            abbr = US_STATE_ABBRS.get(region) or CA_PROVINCE_ABBRS.get(region)
            if abbr:
                return f'{city}, {abbr}'

        pieces = [p.strip() for p in part.split(',')]
        if len(pieces) == 2:
            city, region = pieces[0], pieces[1]
            abbr = US_STATE_ABBRS.get(region.lower()) or CA_PROVINCE_ABBRS.get(region.lower())
            if abbr:
                return f'{city}, {abbr}'

        if pl in CITY_DEFAULTS:
            return CITY_DEFAULTS[pl]
        if pl in US_LOCATION_ALIASES:
            return US_LOCATION_ALIASES[pl]
        stripped = _LOCATION_DECORATION_RE.sub('', part).strip(' -–—,')
        if stripped and stripped != part:
            return _normalize_part(stripped)
        if pl in US_CITY_STATE:
            return f'{part}, {US_CITY_STATE[pl]}'
        if _REMOTE_FILLER_RE.search(part) and not _REMOTE_FILLER_RE.sub('', part).strip(' -–—,/()&'):
            return 'Remote (US)'
        return part

    location = location.replace('•', ';')
    parts = [_normalize_part(p) for p in re.split(r'[;\n]', location) if p.strip()]
    return '; '.join(parts)

def load_title_cache():
    global _title_cache
    if _title_cache is None:
        try:
            if TITLE_CACHE_FILE.exists():
                with open(TITLE_CACHE_FILE) as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _title_cache = {}
                    for k, v in data.items():
                        if not isinstance(k, str):
                            continue
                        if is_out_of_scope_title(k):
                            _title_cache[k] = False
                            _confidence_cache[k] = 'high'
                            _add_cache[k] = False
                            _version_cache[k] = CLASSIFIER_VERSION
                            continue
                        if isinstance(v, dict):
                            _title_cache[k] = bool(v.get('is_tech', v.get('t', False)))
                            _confidence_cache[k] = v.get('confidence', v.get('c', 'medium'))
                            _version_cache[k] = str(v.get('v', ''))
                            if 'a' in v or 'add' in v:
                                _add_cache[k] = bool(v.get('a', v.get('add')))
                            b = v.get('b') or v.get('board')
                            table = board_token_to_table(b) if b and len(str(b)) <= 2 else None
                            if table is None and b in ('summer', 'offcycle', 'newgrad'):
                                table = b
                            if table:
                                _board_cache[k] = table
                            elif _title_cache[k] and _add_cache.get(k, True):
                                try:
                                    lt, season = infer_listing_type(k)
                                    _board_cache[k] = table_for_listing(lt, season)
                                except Exception:
                                    pass
                            if _version_cache[k] != CLASSIFIER_VERSION:
                                _confidence_cache[k] = 'stale'
                        else:
                            _title_cache[k] = bool(v)
                            _version_cache[k] = ''
                else:
                    print('  [Cache] Corrupt title cache — resetting')
                    _title_cache = {}
            else:
                _title_cache = {}
        except Exception as e:
            print(f'  [Cache] Failed to load title cache: {e} — resetting')
            _title_cache = {}
    return _title_cache

def save_title_cache():
    if _title_cache is not None:
        try:
            TITLE_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            out = {}
            for k, is_tech in _title_cache.items():
                entry = {
                    't': bool(is_tech),
                    'c': _confidence_cache.get(k, 'medium'),
                    'v': _version_cache.get(k, CLASSIFIER_VERSION),
                }
                if k in _add_cache:
                    entry['a'] = int(_add_cache[k])
                if k in _board_cache:
                    token = {'summer': 's', 'offcycle': 'o', 'newgrad': 'n'}.get(_board_cache[k])
                    if token:
                        entry['b'] = token
                out[k] = entry
            with open(TITLE_CACHE_FILE, 'w') as f:
                json.dump(out, f, indent=2)
        except Exception as e:
            print(f'  [Cache] Failed to save title cache: {e}')

def _read_usage_calls(path, today):
    try:
        if not path.exists():
            return 0
        with open(path) as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get('date') == today:
            return int(data.get('calls', 0))
    except Exception:
        return 0
    return 0

def _total_claude_calls_today(today=None):
                                                                                        
    today = today or datetime.now().strftime('%Y-%m-%d')
    data_dir = Path('.github/data')
    total = 0
    seen_paths = set()
    for path in [CLAUDE_USAGE_FILE, *sorted(data_dir.glob('claude_usage*.json'))]:
        resolved = str(path.resolve()) if path.exists() else str(path)
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        total += _read_usage_calls(path, today)
    return total

def load_claude_usage():
    global _claude_calls_today, _claude_usage_date
    today = datetime.now().strftime('%Y-%m-%d')
    _claude_usage_date = today
    _claude_calls_today = _read_usage_calls(CLAUDE_USAGE_FILE, today)

def save_claude_usage():
    global _claude_usage_dirty
    try:
        CLAUDE_USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = {'date': _claude_usage_date or datetime.now().strftime('%Y-%m-%d'),
                   'calls': _claude_calls_today}
        with open(CLAUDE_USAGE_FILE, 'w') as f:
            json.dump(payload, f)
        _claude_usage_dirty = False
    except Exception as e:
        print(f'  [Claude] Failed to save usage file: {e}')

_claude_calls_this_run = 0

def _get_claude_client():
    return _get_llm_api_key()

def _record_claude_call():
    global _claude_calls_today, _claude_calls_this_run, _claude_usage_dirty
    if _claude_usage_date != datetime.now().strftime('%Y-%m-%d'):
        load_claude_usage()
    _claude_calls_today += 1
    _claude_calls_this_run += 1
    _claude_usage_dirty = True


def _claude_budget_ok(need_calls=1):
    """True if another Claude API call is allowed under run/day caps."""
    if _claude_usage_date != datetime.now().strftime('%Y-%m-%d'):
        load_claude_usage()
    if _claude_calls_this_run + need_calls > CLAUDE_MAX_CALLS_PER_RUN:
        return False
    if _claude_calls_today + need_calls > CLAUDE_MAX_CALLS_PER_DAY:
        return False
    if _total_claude_calls_today() + need_calls > CLAUDE_MAX_CALLS_PER_DAY:
        return False
    return True

def _derive_add_decision(title, is_tech):
    if not is_tech or is_out_of_scope_title(title):
        return False
    return is_auto_addable(title)

def _clip_title(title, max_len=TITLE_PROMPT_MAX_LEN):
    """Clip long titles while keeping head+tail so near-duplicates stay distinct."""
    t = (title or '').strip()
    if len(t) <= max_len:
        return t
    keep = max_len - 1
    head = keep // 2
    tail = keep - head
    return t[:head] + '…' + t[-tail:]


def _as_flag(value, default=0):
    """Coerce Claude 0/1 / bool / '0'|'1' into an int flag."""
    if value is None:
        return int(default)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return 1 if value else 0
    s = str(value).strip().lower()
    if s in ('1', 'true', 'yes', 'y'):
        return 1
    if s in ('0', 'false', 'no', 'n', ''):
        return 0
    try:
        return 1 if float(s) else 0
    except Exception:
        return int(default)


def _normalize_claude_row(row):
    if not isinstance(row, dict):
        return None
    if 't' in row or 'c' in row or 'b' in row or 'a' in row:
        conf_map = {'h': 'high', 'm': 'medium', 'l': 'low'}
        c = str(row.get('c', 'm')).lower()
        b_raw = str(row.get('b', 'x')).lower().strip()
        return {
            'is_tech': bool(_as_flag(row.get('t', 0))),
            'confidence': conf_map.get(c, c if c in conf_map.values() else 'medium'),
            'a': _as_flag(row.get('a', 0)),
            'b': b_raw if b_raw in ('s', 'o', 'n', 'x') else 'x',
        }
    b_raw = str(row.get('board', row.get('b', 'x'))).lower().strip()
    if b_raw in ('summer', 'offcycle', 'newgrad'):
        b_raw = {'summer': 's', 'offcycle': 'o', 'newgrad': 'n'}[b_raw]
    a_val = row.get('a')
    return {
        'is_tech': bool(row.get('is_tech', False)),
        'confidence': row.get('confidence', 'medium'),
        'a': _as_flag(a_val) if a_val is not None else None,
        'b': b_raw if b_raw in ('s', 'o', 'n', 'x') else 'x',
    }


def _infer_board_bucket(title):
    """Pre-bucket a title so Claude gets a board-specific prompt."""
    listing_type, season = infer_listing_type(title)
    table = table_for_listing(listing_type, season)
    t = title.lower()
    has_intern = bool(re.search(r'\bintern(?:ships?|s)?\b|\bco-?ops?\b|\bfellows?\b|\bstudent\b', t))
    has_newgrad = bool(re.search(
        r'new\s*grad|new-grad|entry[- ]level|early[- ]career|university grad|college grad|'
        r'campus (?:hire|graduate|undergraduate)|\bgraduates?\b',
        t,
    ))
    if table == 'summer' and has_intern and 'co-op' not in t and 'coop' not in t:
        return 'summer'
    if table == 'offcycle' and (has_intern or 'co-op' in t or 'coop' in t):
        return 'offcycle'
    if table == 'newgrad' and has_newgrad and not has_intern:
        return 'newgrad'
    if has_intern and not has_newgrad:
        if re.search(r'\bfellows?\b|\bfellowship\b|\bstudent\b', t) and 'summer' not in t:
            return 'offcycle'
        return 'offcycle' if (season in OFFCYCLE_SEASONS or 'co-op' in t or 'coop' in t) else 'summer'
    if has_newgrad and not has_intern:
        return 'newgrad'
    return 'unknown'


def batch_classify_with_claude(titles, board='unknown'):
    if not titles:
        return {}
    if not _claude_budget_ok(1):
        print(
            f'  [Claude/{board}] Budget hit — skipping {len(titles)} title(s) '
            f'(run={_claude_calls_this_run}/{CLAUDE_MAX_CALLS_PER_RUN}, '
            f'day≈{_total_claude_calls_today()}/{CLAUDE_MAX_CALLS_PER_DAY})'
        )
        return {}

    if not _get_claude_client():
        return {}

    clipped = [_clip_title(t) for t in titles]
    n = len(clipped)
    prompt = build_classify_prompt(clipped, board=board)
    max_tokens = max(n * 40 + 400, 800)

    for attempt in range(4):
        try:
            text = _llm_complete(prompt, max_tokens)
            if text is None:
                return {}

            _record_claude_call()

            text = re.sub(r'^```(?:json)?\s*', '', text)
            text = re.sub(r'\s*```$', '', text)
            start, end = text.find('['), text.rfind(']')
            if start >= 0 and end > start:
                text = text[start:end + 1]
            raw = json.loads(text)

            if not isinstance(raw, list) or len(raw) != n:
                print(f'  [Claude/{board}] Expected {n} results, got '
                      f'{len(raw) if isinstance(raw, list) else type(raw).__name__}')
                if n > 8 and attempt < 3:
                    mid = n // 2
                    out = {}
                    out.update(batch_classify_with_claude(titles[:mid], board=board))
                    out.update(batch_classify_with_claude(titles[mid:], board=board))
                    return out
                return {}

            results = {}
            for i, row in enumerate(raw):
                norm = _normalize_claude_row(row)
                if norm is None:
                    continue
                if board != 'unknown' and norm.get('b') not in ('x', None):
                    expected = {'summer': 's', 'offcycle': 'o', 'newgrad': 'n'}[board]
                    if norm.get('a') and norm.get('is_tech'):
                        norm['b'] = expected
                if norm.get('a') is None:
                    del norm['a']
                else:
                    norm['a'] = int(norm['a'])
                results[titles[i].lower()] = norm
            return results

        except json.JSONDecodeError as e:
            print(f'  [Claude/{board}] JSON parse error: {e}')
            if n > 8 and attempt < 3:
                mid = n // 2
                out = {}
                out.update(batch_classify_with_claude(titles[:mid], board=board))
                out.update(batch_classify_with_claude(titles[mid:], board=board))
                return out
            return {}
        except _LLMRateLimitError:
            wait = min((2 ** attempt) * 8, 90)
            print(f'  [Claude/{board}] 429 rate limit — waiting {wait}s (attempt {attempt + 1}/4)')
            time.sleep(wait)
            continue
        except Exception as e:
            print(f'  [Claude/{board}] Error: {e}')
            if n > 8 and attempt < 2 and 'empty content' in str(e).lower():
                mid = n // 2
                out = {}
                out.update(batch_classify_with_claude(titles[:mid], board=board))
                out.update(batch_classify_with_claude(titles[mid:], board=board))
                return out
            return {}

    return {}


def classify_titles_batch(title_list):
    global _confidence_cache

    cache = load_title_cache()

    seen_lower = set()
    need_claude = []
    heuristic = 0

    for t in title_list:
        tl = t.lower()
        if tl in seen_lower:
            continue
        seen_lower.add(tl)

        if any(s in tl for s in HARD_REJECT_SIGNALS) or is_out_of_scope_title(t):
            cache[tl] = False
            _confidence_cache[tl] = 'high'
            _add_cache[tl] = False
            _board_cache[tl] = None
            _version_cache[tl] = CLASSIFIER_VERSION
            continue

        listing_type, season = infer_listing_type(t)
        table = table_for_listing(listing_type, season)
        clear_swe = any(s in tl for s in HIGH_CONFIDENCE_TECH_SIGNALS)
        campus_ok = is_campus_role_title(t, table=table) or (
            not re.search(r'\bintern(?:ships?|s)?\b|\bco-?ops?\b', tl)
            and is_campus_role_title(t, table='newgrad')
        )

        cache_fresh = (
            tl in cache
            and _version_cache.get(tl) == CLASSIFIER_VERSION
            and _confidence_cache.get(tl) != 'stale'
        )
        if cache_fresh:
            if tl not in _add_cache:
                _add_cache[tl] = _derive_add_decision(t, bool(cache[tl]))
            continue

        if clear_swe and campus_ok:
            cache[tl] = True
            _confidence_cache[tl] = 'high'
            _add_cache[tl] = is_auto_addable(t)
            _board_cache[tl] = table
            _version_cache[tl] = CLASSIFIER_VERSION
            heuristic += 1
            continue

        stale = tl in cache and (
            _version_cache.get(tl) != CLASSIFIER_VERSION
            or _confidence_cache.get(tl) == 'stale'
        )

        priority = 1 if stale else 0
        need_claude.append((priority, t))

    if not need_claude:
        print(f'  [Claude] No API needed (heuristic={heuristic})')
        return 0

    need_claude.sort(key=lambda x: x[0])
    titles_for_api = [t for _, t in need_claude]
    if len(titles_for_api) > CLAUDE_MAX_TITLES_PER_RUN:
        deferred = titles_for_api[CLAUDE_MAX_TITLES_PER_RUN:]
        titles_for_api = titles_for_api[:CLAUDE_MAX_TITLES_PER_RUN]
        print(
            f'  [Claude] Title cap: sending {len(titles_for_api)}, '
            f'deferring {len(deferred)} to a later run (no auto-add)'
        )
        for t in deferred:
            tl = t.lower()
            if tl not in cache:
                cache[tl] = False
            _confidence_cache[tl] = 'low'
            _add_cache[tl] = False
            _deferred_titles.add(tl)

    buckets = {'summer': [], 'offcycle': [], 'newgrad': [], 'unknown': []}
    for t in titles_for_api:
        buckets[_infer_board_bucket(t)].append(t)

    print(
        f'  [Claude] Classifying {len(titles_for_api)} title(s) with {CLASSIFIER_VERSION} '
        f'(budget run={CLAUDE_MAX_CALLS_PER_RUN} day={CLAUDE_MAX_CALLS_PER_DAY}): '
        + ', '.join(f'{k}={len(v)}' for k, v in buckets.items() if v)
    )

    classified = 0
    for board, titles in buckets.items():
        if not titles:
            continue
        for i in range(0, len(titles), CLAUDE_BATCH_SIZE):
            batch = titles[i:i + CLAUDE_BATCH_SIZE]
            if not _claude_budget_ok(1):
                print(f'  [Claude/{board}] Stopping early — budget exhausted')
                for title in batch + titles[i + CLAUDE_BATCH_SIZE:]:
                    tl = title.lower()
                    _confidence_cache[tl] = 'low'
                    _add_cache[tl] = False
                    _deferred_titles.add(tl)
                break
            results = batch_classify_with_claude(batch, board=board)
            for title in batch:
                tl = title.lower()
                result = results.get(tl)
                table_hint = board_token_to_table((result or {}).get('b')) or (
                    board if board != 'unknown' else None
                )
                if result is not None:
                    is_tech = bool(result.get('is_tech', False))
                    if is_out_of_scope_title(title):
                        is_tech = False
                    cache[tl] = is_tech
                    _confidence_cache[tl] = result.get('confidence', 'medium')
                    if table_hint:
                        _board_cache[tl] = table_hint
                    if is_out_of_scope_title(title) or result.get('b') == 'x':
                        _add_cache[tl] = False
                    elif 'a' in result:
                        _add_cache[tl] = bool(int(result.get('a', 0))) and is_tech
                    else:
                        _add_cache[tl] = _derive_add_decision(title, is_tech)
                    _version_cache[tl] = CLASSIFIER_VERSION
                else:
                    if tl not in cache:
                        cache[tl] = False
                    _confidence_cache[tl] = 'low'
                    _add_cache[tl] = False
                    _deferred_titles.add(tl)
                classified += 1

    return classified

def classify_sponsorship(jobs):
    todo = [j for j in jobs if j.get('visa_text')]
    max_jobs = int(os.environ.get('SPONSORSHIP_MAX_JOBS', '40'))
    if len(todo) > max_jobs:
        print(f'  [Claude/sponsorship] Limiting to {max_jobs}/{len(todo)} job(s)')
        todo = todo[:max_jobs]
    for i in range(0, len(todo), CLAUDE_BATCH_SIZE):
        chunk = todo[i:i + CLAUDE_BATCH_SIZE]
        if not _get_claude_client() or not _claude_budget_ok(1):
            return
        try:
            reply = _llm_complete(
                build_sponsorship_prompt([j['visa_text'] for j in chunk]),
                max(len(chunk) * 40 + 400, 800),
            )
            if reply is None:
                return
            _record_claude_call()
            parsed = parse_sponsorship_response(reply, len(chunk))
        except Exception as e:
            print(f'  [Claude/sponsorship] Error: {e}')
            return
        if parsed is None:
            print(f'  [Claude/sponsorship] Malformed response for {len(chunk)} job(s) — leaving Unknown '
                  f'(reply={reply[:120]!r}...{reply[-60:]!r})')
            continue
        for job, (sponsorship, citizenship) in zip(chunk, parsed):
            job['sponsorship'] = sponsorship
            if citizenship:
                job['citizenship'] = citizenship

def load_seen_jobs():
    seen = set()
    paths = [SEEN_JOBS_FILE]
    if BOARD_GROUP == 'workday':
        paths = sorted(Path('.github/data').glob('seen_jobs_workday*.json')) or paths
    for path in paths:
        if not path.exists():
            continue
        try:
            with open(path) as f:
                data = json.load(f)
            if isinstance(data, list):
                seen.update(data)
        except Exception as e:
            print(f'  [seen] skip {path.name}: {e}')
    return seen

def save_seen_jobs(seen):
    SEEN_JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_JOBS_FILE, 'w') as f:
        json.dump(sorted(list(seen)), f, indent=2)

def normalize_company_name(name):
    return re.sub(r'[^a-z0-9]+', '', name.strip().lower())

def load_followed_companies():
    try:
        if FOLLOWED_COMPANIES_FILE.exists():
            with open(FOLLOWED_COMPANIES_FILE) as f:
                data = json.load(f)
            if isinstance(data, list):
                loaded = {
                    normalize_company_name(c)
                    for c in data
                    if isinstance(c, str) and c.strip()
                }
                if loaded:
                    return loaded
            print('  [alerts] Invalid followed_companies.json, using defaults')
    except Exception as e:
        print(f'  [alerts] Failed to load followed companies file: {e}')
    return {normalize_company_name(c) for c in DEFAULT_FOLLOWED_COMPANIES}

def is_followed_company(company, followed_companies):
    return normalize_company_name(company) in followed_companies

def send_followed_company_webhook_alert(job):
    webhook_url = os.environ.get('PRIORITY_ALERT_WEBHOOK_URL', '').strip()
    if not webhook_url:
        return

    if 'discord.com/api/webhooks' in webhook_url:
        message = (
            '## 🚨 Followed Company Role Detected\n'
            f'**Company:** {job["company"]}\n'
            f'**Role:** {job["title"]}\n'
            f'**Location:** {job["location"]}\n'
            f'**Portal:** {job["board"]}\n'
            f'**Apply:** [Open listing]({job["url"]})'
        )
        payload = {'content': message}
    else:
        message = (
            f'Followed company role detected\n'
            f'Company: {job["company"]}\n'
            f'Role: {job["title"]}\n'
            f'Location: {job["location"]}\n'
            f'Portal: {job["board"]}\n'
            f'Apply: {job["url"]}'
        )
        payload = {'text': message}

    try:
        resp = requests.post(webhook_url, json=payload, timeout=(10, 30))
        if resp.status_code not in (200, 201, 202, 204):
            print(f'  [alerts] webhook failed ({resp.status_code}): {resp.text[:200]}')
    except Exception as e:
        print(f'  [alerts] webhook error: {e}')

def is_tech_title_keywords(title):
    t = title.lower()
    if is_out_of_scope_title(title):
        return False
    return any(kw in t for kw in TECH_KEYWORDS)

def classify_title(title, allow_claude=True):
    t = title.lower()

    if is_out_of_scope_title(title):
        return False, True

    cache = load_title_cache()
    if t in cache and _version_cache.get(t) == CLASSIFIER_VERSION:
        confidence = _confidence_cache.get(t, 'high')
        return cache[t], confidence != 'low'

    if allow_claude:
        if not _claude_budget_ok(1):
            pass
        else:
            try:
                board = _infer_board_bucket(title)
                results = batch_classify_with_claude([title], board=board)
                if results and t in results:
                    result = results[t]
                    is_tech = bool(result.get('is_tech', False))
                    if is_out_of_scope_title(title):
                        is_tech = False
                    confidence = result.get('confidence', 'medium')
                    cache[t] = is_tech
                    _confidence_cache[t] = confidence
                    if 'a' in result:
                        _add_cache[t] = bool(int(result.get('a', 0))) and is_tech
                    table = board_token_to_table(result.get('b'))
                    if table:
                        _board_cache[t] = table
                    if result.get('b') == 'x' or is_out_of_scope_title(title):
                        _add_cache[t] = False
                    _version_cache[t] = CLASSIFIER_VERSION
                    return is_tech, confidence != 'low'
            except Exception:
                pass

    is_tech = is_tech_title_keywords(title)
    return is_tech, True

def is_candidate_title(title):
    """Wide intake for campus / tech titles — Claude decides discipline."""
    t = title.lower()
    if is_out_of_scope_title(title):
        return False
    if any(s in t for s in HARD_REJECT_SIGNALS) and not has_campus_marker(title):
        return False
    if any(re.search(kw, t) for kw in BOUNDARY_KEYWORDS):
        return True
    if any(kw in t for kw in SUBSTRING_KEYWORDS):
        return True
    if any(kw in t for kw in TECH_KEYWORDS):
        return True
    return False

def is_us_location(location):
    if not location or location.strip() == '':
        return False

    location = normalize_location(location)
    segments = [normalize_location(x.strip()) for x in re.split(r'\s*;\s*|\s*\|\s*|\s+/\s+', location) if x.strip()]
    if len(segments) > 1:
        flags = [_is_us_segment(x) for x in segments]
        concrete = any(f and x.lower() not in ('remote (us)', 'remote') for f, x in zip(flags, segments))
        return concrete or all(flags)
    return _is_us_segment(location)

def _is_us_segment(location):
    loc = location.lower()

    if '[non-us:' in loc:
        return False

    if any(s in loc for s in NON_US_SIGNALS):
        return False
    if _NON_US_COUNTRY_PREFIX.search(loc):
        return False

    if loc.strip() in ('remote', 'remote (us)', 'us remote', 'remote - us',
                       'remote, us', 'remote, usa', 'work from home',
                       'remote (canada)', 'canada remote', 'remote, canada'):
        return True

    if any(s in loc for s in US_SIGNALS):
        return True

    if any(re.search(r',\s+' + abbr + r'(?:[^a-z]|$)', loc)
           for abbr in _US_STATE_ABBRS):
        return True

    if _CITY_STATE_RE.search(location):
        return True

    return False

def location_from_structured(location, country, region='', city=''):
    country_l = (country or '').strip().lower()
    if country_l and country_l not in US_COUNTRY_NAMES and country_l not in CA_COUNTRY_NAMES:
        return f'{location} [non-US:{country}]'
    if is_us_location(location):
        return location
    if country_l in US_COUNTRY_NAMES or country_l in CA_COUNTRY_NAMES:
        base = (location or city or '').strip()
        region_abbr = US_STATE_ABBRS.get((region or '').strip().lower()) or CA_PROVINCE_ABBRS.get((region or '').strip().lower())
        if city and region_abbr:
            return f'{city.strip()}, {region_abbr}'
        if base:
            suffix = 'Canada' if country_l in CA_COUNTRY_NAMES else 'USA'
            return normalize_location(f'{base}, {suffix}') if suffix == 'USA' else f'{base}, Canada'
        return 'Remote (US)' if country_l in US_COUNTRY_NAMES else 'Remote (Canada)'
    return location

OFFCYCLE_SEASONS = (
    'Co-op', 'Fall 2027', 'Spring 2027', 'Winter 2027',
    'Fall 2026', 'Spring 2026', 'Winter 2026', 'Summer 2026',
    'Summer 2028',
)

def infer_listing_type(title):
                                                                              
    t = title.lower()
    is_intern = bool(re.search(r'\bintern(?:ships?|s)?\b|\bco-?ops?\b', t))

    if any(kw in t for kw in ['co-op', 'coop', 'co op']):
        return 'Internship', 'Co-op'

    if not is_intern and any(kw in t for kw in [
        'new grad', 'new-grad', 'entry level', 'entry-level', 'early career',
        'university graduate', 'new college grad', 'college grad',
        'full-time', ' full time', 'campus undergraduate', 'campus graduate',
    ]):
        return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'

    if not is_intern:
        if re.search(r'\bgraduate (program|programme)\b', t) and any(
            k in t for k in (
                'technolog', 'developer', 'engineer', 'software', 'data',
                'quant', 'product', 'trading', 'analyst',
            )
        ):
            return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'
        if re.search(r'\banalyst program\b', t) and any(
            k in t for k in (
                'engineering', 'developer', 'data science', 'technolog',
                'trading', 'product', 'software', 'quant',
            )
        ):
            return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'
        if re.search(r'\bgraduate (quantitative|software|trader|developer|engineer|researcher)\b', t):
            return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'

    if any(kw in t for kw in ['fall 2027', 'autumn 2027']):
        return 'Internship', 'Fall 2027'
    if 'spring 2027' in t:
        return 'Internship', 'Spring 2027'
    if 'winter 2027' in t:
        return 'Internship', 'Winter 2027'
    if any(kw in t for kw in ['fall 2026', 'autumn 2026']):
        return 'Internship', 'Fall 2026'
    if 'spring 2026' in t:
        return 'Internship', 'Spring 2026'
    if 'winter 2026' in t:
        return 'Internship', 'Winter 2026'
    if 'summer 2026' in t:
        return 'Internship', 'Summer 2026'
    if 'summer 2028' in t or re.search(r'\b2028\s+summer\b', t):
        return 'Internship', 'Summer 2028'

    if not is_intern:
        if re.search(
            r'\bassociate\b.*\b(software|data|security|platform|devops|sre|product)\b'
            r'|\b(software|data|security|platform|devops|cyber)\b.*\bassociate\b'
            r'|\bjunior\b.*\b(software|engineer|developer|data)\b',
            t,
        ):
            return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'

    if re.search(r'research scientist', t):
        if is_intern:
            return 'Internship', 'Summer 2027'
        if any(kw in t for kw in ['new college grad', 'university grad', 'phd early career']):
            return 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'

    if is_intern:
        return 'Internship', 'Summer 2027'
    if re.search(
        r'summer analyst|technology intern|leadership rotation|undergraduate student|'
        r'junior (quantitative|software|developer)',
        t,
    ):
        return 'Internship', 'Summer 2027'

    return 'Internship', 'Summer 2027'

def _title_is_tech(title):
    tl = title.lower()
    cache = load_title_cache()
    if tl in cache:
        return bool(cache[tl])
    is_tech, _ = classify_title(title)
    return is_tech

def should_list_job(job):
    title = job['title']
    tl = title.lower()
    if is_out_of_scope_title(title):
        return False
    if not _title_is_tech(title):
        return False
    if tl in _add_cache:
        return _add_cache[tl]
    conf = _confidence_cache.get(tl, 'medium')
    if conf in ('low', 'stale'):
        return False
    if is_auto_addable(title) and conf in ('high', 'medium'):
        return True
    return False

def is_auto_addable(title):
    t = title.lower()

    if is_out_of_scope_title(title):
        return False

    if re.search(r'\b(senior|staff|principal|director)\b', t) and 'intern' not in t:
        if not re.search(
            r'member of technical staff|ml technical staff|new\s*grad|new-grad|'
            r'new college|entry[- ]level|early[- ]career|phd early',
            t,
        ):
            return False
    if re.search(r'\blead\b', t) and 'intern' not in t and 'leadership' not in t:
        return False

    listing_type, season = infer_listing_type(title)
    table = table_for_listing(listing_type, season)

    if (
        not re.search(r'\bintern(?:ships?|s)?\b|\bco-?ops?\b', t)
        and is_campus_role_title(title, 'newgrad')
        and not is_out_of_scope_title(title)
        and (
            any(kw in t for kw in TECH_KEYWORDS)
            or any(s in t for s in HIGH_CONFIDENCE_TECH_SIGNALS)
        )
    ):
        return True

    if not is_campus_role_title(title, table=table):
        return False
    if is_out_of_scope_title(title):
        return False
    if not (
        any(kw in t for kw in TECH_KEYWORDS)
        or any(s in t for s in HIGH_CONFIDENCE_TECH_SIGNALS)
    ):
        return False

    if table == 'newgrad' or listing_type == 'New Grad (Full-Time)':
        return True
    if season in OFFCYCLE_SEASONS:
        return True
    if re.search(r'\bintern(?:ships?|s)?\b', t):
        return True
    if re.search(
        r'summer analyst|technology intern|leadership rotation|undergraduate student|'
        r'junior (quantitative|software|developer)|\bstudent\b|\bfellows?\b',
        t,
    ):
        return True

    if re.search(r'research scientist', t) and 'intern' not in t and 'early career' not in t:
        return False

    return False

def table_for_listing(listing_type, season):
    if listing_type == 'New Grad (Full-Time)':
        return 'newgrad'
    if season in OFFCYCLE_SEASONS:
        return 'offcycle'
    return 'summer'

def infer_education_level(title):
    t = title.lower()
    if any(kw in t for kw in ['phd', 'ph.d', 'phd student', 'phd intern', 'phd research', 'phd early career']):
        return 'PhD'
    if any(kw in t for kw in ['master', 'ms ', 'm.s.', 'masters', 'meng', 'm.eng']):
        return 'Masters'
    return 'Undergrad'

_UTM_HOST_MARKERS = (
    'greenhouse.io', 'lever.co', 'ashbyhq.com', 'myworkdayjobs.com', 'workdaysite.com',
    'oraclecloud.com', 'smartrecruiters.com', 'icims.com', 'applytojob.com',
    'ultipro.com', 'ultipro.ca', 'rec.pro.ukg.net', 'bamboohr.com',
    'breezy.hr', 'jobs.dover.com', 'pinpointhq.com',
)
_UTM_STRIP = {
    'utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term', 'utm_id',
    'source', 'src', 'ref', 'referer', 'lever-source', 'lever-origin', 'gh_src',
}

def with_aprameyak_utm(url):
                                                                                   
    if not url:
        return url
    try:
        p = urlparse(url.strip())
        host = (p.netloc or '').lower()
        if not any(m in host for m in _UTM_HOST_MARKERS):
            return url
        params = {}
        for k, v in parse_qs(p.query, keep_blank_values=True).items():
            kl = k.lower()
            if kl in _UTM_STRIP:
                continue
                                                                         
            cleaned = [x for x in v if x not in ('', 'gh_src=', 'gh_src')]
            if kl == 't' and (not cleaned or all(str(x).startswith('gh_src') for x in cleaned)):
                continue
            if not cleaned and kl != 'gh_jid':
                continue
            params[k] = cleaned if cleaned else v
        params['utm_source'] = ['aprameyak']
        return urlunparse(p._replace(
            query=urlencode(sorted(params.items()), doseq=True),
            fragment='',
        ))
    except Exception:
        return url

def clean_job_text(job):
    return {
        **job,
        'title': ' '.join(_html.unescape(job['title']).split()),
        'company': ' '.join(_html.unescape(job['company']).split()),
    }


def build_entry(job):
    job = clean_job_text(job)
    listing_type, season = infer_listing_type(job['title'])
    education = infer_education_level(job['title'])
    location = normalize_location(job.get('location', ''))
    table = table_for_listing(listing_type, season)
    title_l = job['title'].lower()
    claude_table = _board_cache.get(title_l)
    if claude_table == 'summer' and season in ('Spring 2027', 'Winter 2027') and 'summer' not in title_l:
        claude_table = 'offcycle'
    if claude_table in ('summer', 'offcycle', 'newgrad'):
        table = claude_table
        if table == 'summer':
            listing_type, season = 'Internship', 'Summer 2027'
        elif table == 'offcycle':
            if season not in OFFCYCLE_SEASONS:
                if re.search(r'\bco-?op\b', title_l):
                    season = 'Co-op'
                elif 'fall' in title_l:
                    season = 'Fall 2026' if '2026' in title_l else 'Fall 2027'
                elif 'spring' in title_l:
                    season = 'Spring 2027'
                elif 'winter' in title_l:
                    season = 'Winter 2027'
                elif '2026' in title_l and 'summer' in title_l:
                    season = 'Summer 2026'
                elif '2028' in title_l and 'summer' in title_l:
                    season = 'Summer 2028'
                else:
                    season = 'Co-op'
            listing_type = 'Internship'
        else:
            listing_type, season = 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'
    citizenship = job.get('citizenship') or 'Unknown'
    if any(k in title_l for k in (
        'ts/sci', 'top secret', 'u.s. citizen', 'us citizen', 'us citizenship',
        'security clearance', 'with poly', 'w/poly', 'w poly',
    )):
        citizenship = 'Yes — U.S. citizenship required'
    entry = {
        'company': job['company'],
        'role': job['title'],
        'location': clean_location(location),
        'type': table,
        'season': season,
        'education': education,
        'url': with_aprameyak_utm(job['url']),
        'sponsorship': job.get('sponsorship', 'Unknown'),
        'citizenship': citizenship,
        'date_added': datetime.now().strftime('%Y-%m-%d'),
    }
    if table == 'newgrad':
        entry['grad_date'] = infer_grad_date(entry['role'], entry['url'])
                                                                   
    return entry

def add_job_directly(job, listings_file, rebuild=True):
    try:
        job = clean_job_text(job)
        listing_type, season = infer_listing_type(job['title'])
        education = infer_education_level(job['title'])
        location = normalize_location(job.get('location', ''))

        table = table_for_listing(listing_type, season)
        tl = job['title'].lower()
        claude_table = _board_cache.get(tl)
        if claude_table == 'summer' and season in ('Spring 2027', 'Winter 2027') and 'summer' not in tl:
            claude_table = 'offcycle'
        if claude_table in ('summer', 'offcycle', 'newgrad'):
            table = claude_table
            if table == 'summer':
                listing_type, season = 'Internship', 'Summer 2027'
            elif table == 'offcycle':
                if season not in OFFCYCLE_SEASONS:
                    if re.search(r'\bco-?op\b', tl):
                        season = 'Co-op'
                    elif 'fall' in tl:
                        season = 'Fall 2026' if '2026' in tl else 'Fall 2027'
                    elif 'spring' in tl:
                        season = 'Spring 2027'
                    elif 'winter' in tl:
                        season = 'Winter 2027'
                    elif '2026' in tl and 'summer' in tl:
                        season = 'Summer 2026'
                    elif '2028' in tl and 'summer' in tl:
                        season = 'Summer 2028'
                    else:
                        season = 'Co-op'
                listing_type = 'Internship'
            else:
                listing_type, season = 'New Grad (Full-Time)', '2027 (New Grad — no specific season)'

        entry = {
            'company': job['company'],
            'role': job['title'],
            'location': clean_location(location),
            'type': table,
            'season': season,
            'education': education,
            'url': with_aprameyak_utm(job['url']),
            'sponsorship': job.get('sponsorship', 'Unknown'),
            'citizenship': job.get('citizenship', 'Unknown'),
            'date_added': datetime.now().strftime('%Y-%m-%d'),
        }
        if table == 'newgrad':
            entry['grad_date'] = infer_grad_date(entry['role'], entry['url'])

        listings_path = listings_file
        if listings_path.exists():
            with open(listings_path) as f:
                listings = json.load(f)
        else:
            listings = []

        def _norm_url(u):
            if not u:
                return u
            u = u.split('?')[0].split('#')[0].rstrip('/')
            m = re.match(r'(https?://)([^/]+)(.*)', u)
            if m:
                scheme, host, path = m.groups()
                host = host.lower()
                if host.startswith('www.'):
                    host = host[4:]
                u = scheme + host + path
            u = re.sub(r'/application$', '', u)
            u = re.sub(r'(myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?[^/]+/job/', r'\1/job/', u)
            u = re.sub(r'(_(JR|REQ|R)\d+)-\d+$', r'\1', u, flags=re.I)
            return u

        existing_urls = {_norm_url(e.get('url', '')) for e in listings}
        if _norm_url(entry['url']) in existing_urls:
            print(f'  [direct] Skipping duplicate URL: {entry["url"]}')
            return

        listings.append(entry)
        tmp = listings_path.with_suffix('.tmp')
        with open(tmp, 'w') as f:
            json.dump(listings, f, indent=2, ensure_ascii=False)
            f.write('\n')
        tmp.replace(listings_path)
        print(f'  [direct] Added: {entry["company"]} — {entry["role"]}')

        if rebuild:
            result = subprocess.run(
                ['python3', '.github/scripts/rebuild_readme.py'],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                print(f'  [direct] rebuild_readme.py failed: {result.stderr[:200]}')
            else:
                print(f'  [direct] README rebuilt successfully')

    except Exception as e:
        print(f'  [direct] Failed to add "{job.get("title", "unknown")}": {e}')

def scrape_greenhouse(company, slug):
    url = f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true'
    try:
        resp = requests.get(url, timeout=(10, 30), headers=HEADERS)
        if resp.status_code != 200:
            print(f'  [{company}] Greenhouse HTTP {resp.status_code}')
            return []
        jobs = []
        for job in resp.json().get('jobs', []):
            title = job.get('title', '')
            location = job.get('location', {}).get('name', '')
            relevant = is_candidate_title(title)
            if relevant and is_us_location(location):
                jobs.append({
                    'id': f'greenhouse_{slug}_{job["id"]}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': job.get('absolute_url', ''),
                    'board': 'Greenhouse',
                    'visa_text': extract_visa_snippets(html_to_text(job.get('content', ''))),
                })
        return jobs
    except Exception as e:
        print(f'  [{company}] Greenhouse error: {e}')
        return []

def scrape_lever(company, slug):
    url = f'https://api.lever.co/v0/postings/{slug}?mode=json'
    try:
        resp = requests.get(url, timeout=(10, 30), headers=HEADERS)
        if resp.status_code == 404:
            resp = requests.get(
                f'https://api.eu.lever.co/v0/postings/{slug}?mode=json',
                timeout=(10, 30), headers=HEADERS,
            )
        if resp.status_code != 200:
            print(f'  [{company}] Lever HTTP {resp.status_code}')
            return []
        jobs = []
        for job in resp.json():
            title = job.get('text', '')
            location = job.get('categories', {}).get('location', '')
            location = location_from_structured(location, job.get('country', ''))
            relevant = is_candidate_title(title)
            if relevant and is_us_location(location):
                jobs.append({
                    'id': f'lever_{slug}_{job["id"]}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': job.get('hostedUrl', ''),
                    'board': 'Lever',
                    'visa_text': extract_visa_snippets(
                        (job.get('descriptionPlain') or '') + ' ' + (job.get('additionalPlain') or '')),
                })
        return jobs
    except Exception as e:
        print(f'  [{company}] Lever error: {e}')
        return []

def scrape_ashby(company, slug):
    url = f'https://api.ashbyhq.com/posting-api/job-board/{slug}'
    try:
        resp = requests.get(url, timeout=(10, 30), headers=HEADERS)
        if resp.status_code != 200:
            print(f'  [{company}] Ashby HTTP {resp.status_code}')
            return []
        jobs = []
        data = resp.json()
        postings = data.get('jobPostings') or data.get('jobs') or []
        for job in postings:
            title = job.get('title', '')
            location = job.get('locationName', '') or job.get('location', '')
            postal = (job.get('address') or {}).get('postalAddress') or {}
            location = location_from_structured(
                location,
                postal.get('addressCountry', ''),
                postal.get('addressRegion', ''),
                postal.get('addressLocality', ''),
            )
            relevant = is_candidate_title(title)
            if relevant and is_us_location(location):
                apply_url = (
                    job.get('jobPostingUrls', {}).get('Full', '')
                    or job.get('applyUrl', '')
                    or f'https://jobs.ashbyhq.com/{slug}/{job.get("id", "")}'
                )
                jobs.append({
                    'id': f'ashby_{slug}_{job["id"]}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': apply_url,
                    'board': 'Ashby',
                    'visa_text': extract_visa_snippets(
                        job.get('descriptionPlain') or html_to_text(job.get('descriptionHtml', ''))),
                })
        return jobs
    except Exception as e:
        print(f'  [{company}] Ashby error: {e}')
        return []

def scrape_smartrecruiters(company, identifier):
    url = f'https://api.smartrecruiters.com/v1/companies/{identifier}/postings'
    params = {'status': 'PUBLIC', 'limit': 100, 'offset': 0}
    jobs = []

    while True:
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=(10, 30))
            if resp.status_code != 200:
                print(f'  [{company}] SmartRecruiters HTTP {resp.status_code}')
                break
            data = resp.json()
            content = data.get('content', [])
            if not content:
                break
            for job in content:
                title = job.get('name', '')
                loc = job.get('location', {})
                country = loc.get('country', '').lower()
                remote = loc.get('remote', False)
                city = loc.get('city', '')
                region = loc.get('region', '')

                if not (country in ('us', 'ca') or remote):
                    continue

                if remote:
                    location = 'Remote'
                elif city and region:
                    location = f'{city}, {region}'
                elif city:
                    location = city
                else:
                    location = country.upper() if country else ''

                relevant = is_candidate_title(title)
                if relevant:
                    job_id = job.get('id', '')
                    jobs.append({
                        'id': f'smartrecruiters_{identifier}_{job_id}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': f'https://jobs.smartrecruiters.com/{identifier}/{job_id}',
                        'board': 'SmartRecruiters',
                        })

            total = data.get('totalFound', 0)
            params['offset'] += len(content)
            if params['offset'] >= total:
                break
        except Exception as e:
            print(f'  [{company}] SmartRecruiters error: {e}')
            break

    return jobs

def scrape_workable(company, slug):
    url = f'https://apply.workable.com/api/v1/widget/accounts/{slug}'
    try:
        resp = requests.get(url, headers=HEADERS, timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] Workable HTTP {resp.status_code}')
            return []
        jobs = []
        for job in resp.json().get('jobs', []):
            title = job.get('title', '')
            loc = job.get('location') or {}
            if not loc:
                places = [p for p in (job.get('locations') or []) if isinstance(p, dict)]
                loc = next(
                    (p for p in places if (p.get('countryCode') or '').upper() in ('US', 'CA')),
                    places[0] if places else {},
                )
            country = (
                loc.get('countryCode') or loc.get('country') or job.get('country') or ''
            ).lower()
            remote = bool(loc.get('remote') or job.get('telecommuting'))
            city = loc.get('city') or job.get('city') or ''
            region = loc.get('region') or job.get('state') or ''
            title_l = title.lower()

            if not country and not city:
                if re.search(r'\b(us|usa|united states|canada)\b.*\bremote\b|\bremote\b.*\b(us|usa|canada)\b', title_l):
                    remote = True
                    if 'canada' in title_l:
                        country = 'ca'
                    else:
                        country = 'us'
                elif re.search(r',\s*[A-Z]{2}\b', title):
                    country = 'us'

            if country and country not in ('us', 'ca', 'usa', 'united states', 'canada') and not remote:
                continue
            if not country and not remote:
                continue
            if re.search(r'\b(emea|europe|uk|london|india|apac|latam)\b', title_l) and not re.search(
                r'\b(us|usa|united states|canada)\b', title_l
            ):
                continue

            if remote and country in ('ca', 'canada'):
                location = 'Remote (Canada)'
            elif remote:
                location = 'Remote (US)'
            elif city and region:
                location = f'{city}, {region}'
            elif city:
                location = city
            elif country in ('us', 'usa', 'united states'):
                location = 'Remote (US)'
            elif country in ('ca', 'canada'):
                location = 'Remote (Canada)'
            else:
                location = country.upper() if country else ''

            relevant = is_candidate_title(title)
            if relevant and is_us_location(location):
                job_id = job.get('shortcode', job.get('id', ''))
                jobs.append({
                    'id': f'workable_{slug}_{job_id}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': f'https://apply.workable.com/{slug}/j/{job_id}/',
                    'board': 'Workable',
                })
        return jobs
    except Exception as e:
        print(f'  [{company}] Workable error: {e}')
        return []

def scrape_recruitee(company, slug):
    url = f'https://{slug}.recruitee.com/api/offers/'
    try:
        resp = requests.get(url, headers=HEADERS, timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] Recruitee HTTP {resp.status_code}')
            return []
        jobs = []
        for job in resp.json().get('offers', []):
            title = job.get('title', '')
            country = (job.get('country') or '').lower()
            remote = job.get('remote', False) or 'remote' in (job.get('location') or '').lower()
            city = job.get('city', '') or ''
            region = job.get('province', '') or ''

            if not (country in ('us', 'ca', 'united states', 'canada') or remote):
                continue

            if remote:
                location = 'Remote'
            elif city and region:
                location = f'{city}, {region}'
            elif city:
                location = city
            else:
                location = country.title() if country else ''

            relevant = is_candidate_title(title)
            if relevant:
                job_id = str(job.get('id', ''))
                careers_url = job.get('careers_url', f'https://{slug}.recruitee.com/o/{job.get("slug", job_id)}')
                jobs.append({
                    'id': f'recruitee_{slug}_{job_id}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': careers_url,
                    'board': 'Recruitee',
                })
        return jobs
    except Exception as e:
        print(f'  [{company}] Recruitee error: {e}')
        return []

def scrape_pinpoint(company, slug):
    url = f'https://{slug}.pinpointhq.com/postings.json'
    try:
        resp = requests.get(url, headers=HEADERS, timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] Pinpoint HTTP {resp.status_code}')
            return []
        jobs = []
        for job in resp.json().get('data', []):
            # New Pinpoint shape is flat; older boards used JSON:API attributes.
            attrs = job.get('attributes') if isinstance(job.get('attributes'), dict) else None
            if attrs:
                title = (attrs.get('job-title') or '').strip()
                workplace = (attrs.get('workplace-type') or '').lower()
                city = (attrs.get('city') or '').strip()
                region = (attrs.get('state-province') or '').strip()
                country = (attrs.get('country') or '').lower()
                apply_url = f'https://{slug}.pinpointhq.com/postings/{job.get("id", "")}'
            else:
                title = (job.get('title') or '').strip()
                workplace = (job.get('workplace_type') or '').lower()
                loc = job.get('location') if isinstance(job.get('location'), dict) else {}
                city = (loc.get('city') or '').strip()
                region = (loc.get('province') or '').strip()
                country = (loc.get('country') or job.get('country') or '').lower()
                if not country and (loc.get('name') or ''):
                    country = ''
                apply_url = (job.get('url') or '').strip() or (
                    f'https://{slug}.pinpointhq.com/postings/{job.get("id", "")}'
                )
                if not city and not region and loc.get('name'):
                    city = (loc.get('name') or '').strip()
                    region = ''

            remote = workplace == 'remote'
            if country and country not in (
                'united states', 'us', 'usa', 'u.s.', 'u.s.a.', 'canada', 'ca', ''
            ):
                if not remote:
                    continue

            if remote:
                location = 'Remote'
            elif city and region:
                location = normalize_location(f'{city}, {region}')
            elif city:
                location = normalize_location(city)
            else:
                location = ''

            if not title or not is_candidate_title(title):
                continue
            if not location or not is_us_location(location):
                continue
            job_id = str(job.get('id') or '').strip()
            if not job_id:
                continue
            jobs.append({
                'id': f'pinpoint_{slug}_{job_id}',
                'company': company,
                'title': title,
                'location': location,
                'url': apply_url,
                'board': 'Pinpoint',
            })
        return jobs
    except Exception as e:
        print(f'  [{company}] Pinpoint error: {e}')
        return []


def scrape_applytojob(company, slug):
    """JazzHR / ApplyToJob public openings list: https://{slug}.applytojob.com/apply"""
    slug = (slug or '').strip()
    if not slug:
        return []
    jobs = []
    try:
        resp = _get(f'https://{slug}.applytojob.com/apply', timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] ApplyToJob HTTP {resp.status_code}')
            return []
        seen = set()
        for m in re.finditer(
            r'href="(https://[^"]+\.applytojob\.com/apply/([A-Za-z0-9]+)/([^"]+))"',
            resp.text,
        ):
            url, jid, title_slug = m.group(1), m.group(2), m.group(3)
            if jid in seen:
                continue
            seen.add(jid)
            title = title_slug.replace('-', ' ').strip()
            after = resp.text[m.end():m.end() + 300]
            tm = re.search(r'>\s*([^<]{4,120}?)\s*<', after)
            if tm:
                cand = re.sub(r'\s+', ' ', tm.group(1)).strip()
                if cand and cand.lower() not in ('apply', 'view', 'read more'):
                    title = cand
            if not is_candidate_title(title):
                continue
            # Index pages rarely expose structured locations; these boards are US-focused.
            location = 'United States'
            jobs.append({
                'id': f'applytojob_{slug}_{jid}',
                'company': company,
                'title': title,
                'location': location,
                'url': url.split('?')[0],
                'board': 'ApplyToJob',
            })
    except Exception as e:
        print(f'  [{company}] ApplyToJob error: {e}')
    return jobs


def scrape_careers_portal(company, host):
    """Public /api/jobs JSON used by Garmin, JHU APL, and similar careers sites."""
    host = (host or '').strip().rstrip('/')
    if not host:
        return []
    if host.startswith('http'):
        host = host.split('://', 1)[1].split('/', 1)[0]
    base = f'https://{host}'
    jobs = []
    seen = set()
    # Empty keyword catches boards that ignore campus search terms (e.g. Planview).
    queries = ['', 'software', 'intern', 'internship', 'new grad', 'graduate', '2027', 'co-op', 'student']
    try:
        for keyword in queries:
            page = 1
            while page <= 20:
                params = {
                    'limit': 100,
                    'page': page,
                    'internal': 'false',
                    'sortBy': 'relevance',
                    'descending': 'false',
                }
                if keyword:
                    params['keywords'] = keyword
                resp = _get(
                    f'{base}/api/jobs',
                    params=params,
                    timeout=(10, 30),
                )
                if resp.status_code != 200:
                    print(f'  [{company}] careers portal HTTP {resp.status_code}')
                    break
                data = resp.json() or {}
                rows = data.get('jobs') or []
                if not rows:
                    break
                for row in rows:
                    payload = row.get('data') if isinstance(row, dict) else None
                    if not isinstance(payload, dict):
                        continue
                    slug = str(payload.get('slug') or payload.get('req_id') or '').strip()
                    title = (payload.get('title') or '').strip()
                    if not slug or slug in seen or not title:
                        continue
                    seen.add(slug)
                    country = (payload.get('country') or payload.get('country_code') or '').strip()
                    city = (payload.get('city') or '').strip()
                    state = (payload.get('state') or '').strip()
                    location = normalize_location(
                        (payload.get('full_location') or payload.get('short_location') or '').strip()
                        or (f'{city}, {state}' if city and state else city or state)
                    )
                    if country and country.lower() not in (
                        'united states', 'us', 'usa', 'u.s.', 'u.s.a.', 'canada', 'ca',
                    ):
                        continue
                    if not is_candidate_title(title):
                        continue
                    if not location or not is_us_location(location):
                        continue
                    jobs.append({
                        'id': f'careers_{host}_{slug}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': f'{base}/jobs/{slug}?lang=en-us',
                        'board': 'CareersPortal',
                    })
                total = data.get('totalCount') or data.get('count') or 0
                if page * 100 >= total or len(rows) < 100:
                    break
                page += 1
                time.sleep(0.15)
    except Exception as e:
        print(f'  [{company}] careers portal error: {e}')
    return jobs

def _workday_job_url(base_url, board, external_path):
    path = re.sub(r'^/[a-z]{2}-[A-Z]{2}/[^/]+(?=/job/)', '', external_path)
    if not path.startswith('/job/'):
        path = external_path
    if board:
        return f'{base_url}/en-US/{board}{path}'
    return f'{base_url}{path}'

def _oracle_job_url(host, site_number, job_id):
    return (
        f'https://{host}/hcmUI/CandidateExperience/en/sites/'
        f'{site_number}/job/{job_id}'
    )

def scrape_oracle(company, host, site_number, keywords=None):
    """Scrape Oracle HCM Candidate Experience (CE) recruiting API."""
    host = host.strip().removeprefix('https://').removeprefix('http://').rstrip('/')
    site_number = site_number.strip()
    search_terms = list(keywords) if keywords else list(ORACLE_SEARCH_TERMS)

    api_base = (
        f'https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions'
    )
    headers = {
        **HEADERS,
        'Accept': 'application/json',
    }

    jobs = []
    seen_ids = set()

    for search_term in search_terms:
        offset = 0
        pages_fetched = 0
        while pages_fetched < MAX_ORACLE_PAGES_PER_TERM:
            finder = (
                f'findReqs;siteNumber={site_number},'
                'facetsList=LOCATIONS;WORK_LOCATIONS;WORKPLACE_TYPES;TITLES;'
                'CATEGORIES;ORGANIZATIONS;JOB_FAMILY;JOB_FUNCTION;WORK_LEVEL;'
                f'WORKER_TYPES,limit={ORACLE_PAGE_SIZE},offset={offset},'
                f'keyword={search_term}'
            )
            try:
                resp = requests.get(
                    api_base,
                    params={
                        'onlyData': 'true',
                        'expand': 'requisitionList.secondaryLocations',
                        'finder': finder,
                    },
                    headers=headers,
                    timeout=(10, 45),
                )
                if resp.status_code != 200:
                    print(f'  [{company}] Oracle HTTP {resp.status_code} ({search_term})')
                    if resp.status_code in (401, 403, 404):
                        return jobs
                    break
                data = resp.json()
                items = data.get('items') or []
                block = items[0] if items else {}
                reqs = block.get('requisitionList') or []
                if not reqs:
                    break

                for job in reqs:
                    job_id = str(job.get('Id') or '').strip()
                    if not job_id or job_id in seen_ids:
                        continue
                    title = (job.get('Title') or '').strip()
                    location = (job.get('PrimaryLocation') or '').strip()
                    if not title:
                        continue
                    if not is_candidate_title(title):
                        continue
                    if not is_us_location(location):
                        continue
                    seen_ids.add(job_id)
                    jobs.append({
                        'id': f'oracle_{site_number}_{job_id}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': _oracle_job_url(host, site_number, job_id),
                        'board': 'Oracle HCM',
                    })

                total = block.get('TotalJobsCount') or block.get('totalJobsCount')
                offset += len(reqs)
                pages_fetched += 1
                if total is not None and offset >= int(total):
                    break
                if len(reqs) < ORACLE_PAGE_SIZE:
                    break
                time.sleep(0.2)
            except Exception as e:
                print(f'  [{company}] Oracle error ({search_term}): {e}')
                if isinstance(e, requests.ConnectionError):
                    return jobs
                break

    return jobs

_workday_rate_limited = set()
MAX_WORKDAY_PAGES_HARD = 3
MAX_WORKDAY_DETAIL_FETCHES = 4
_WORKDAY_RETRY_CAP = 150
_WORKDAY_SWEEPS = 3
_WORKDAY_SWEEP_PAUSE_SEC = 45.0
_WORKDAY_SWEEP_MIN_SEC = 240.0

def _workday_detail_location(base_url, tenant, board, external_path, headers):
    path = f'/wday/cxs/{tenant}/{board}{external_path}' if board else f'/wday/cxs/{tenant}{external_path}'
    try:
        resp = _workday_session.get(f'{base_url}{path}', headers=headers, timeout=(8, 20))
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        info = resp.json().get('jobPostingInfo') or {}
    except ValueError:
        return None
    places = [info.get('location') or '']
    places += [p for p in (info.get('additionalLocations') or []) if p]
    country = ((info.get('country') or {}).get('descriptor') or '').strip()
    return [p for p in places if p], country

def _workday_pick_location(places, country):
    country_l = country.lower()
    in_na = country_l in ('united states of america', 'united states', 'canada')
    us_places = [normalize_location(p) for p in places if is_us_location(p)]
    if us_places:
        return '; '.join(dict.fromkeys(us_places))
    if in_na and places:
        suffix = 'Canada' if country_l == 'canada' else 'United States'
        return '; '.join(dict.fromkeys(f'{p}, {suffix}' for p in places))
    return None

def _workday_location_unknown(location):
    if not location or not location.strip():
        return False
    if is_us_location(location):
        return False
    loc = location.lower()
    if any(s in loc for s in NON_US_SIGNALS) or _NON_US_COUNTRY_PREFIX.search(loc):
        return False
    return True

def scrape_workday(company, tenant, instance, board):
    if _workday_deadline is not None and time.monotonic() >= _workday_deadline:
        return []

    if board:
        api_url = f'https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/{board}/jobs'
    else:
        api_url = f'https://{tenant}.{instance}.myworkdayjobs.com/wday/cxs/{tenant}/jobs'
    base_url = f'https://{tenant}.{instance}.myworkdayjobs.com'

    wd_headers = {
        **HEADERS,
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }

    jobs = []
    seen_paths = set()
    detail_fetches = 0

    for search_term in WORKDAY_SEARCH_TERMS:
        if _workday_deadline is not None and time.monotonic() >= _workday_deadline:
            return jobs
        offset = 0
        pages_fetched = 0
        while True:
            payload = {
                'appliedFacets': {},
                'limit': 20,
                'offset': offset,
                'searchText': search_term,
            }
            page_candidates = 0
            try:
                resp = _workday_post(api_url, payload, wd_headers)
                if resp is None:
                    break
                if resp.status_code == 429:
                    print(f'  [{company}] Workday HTTP 429')
                    _workday_rate_limited.add(f'{tenant}/{board}')
                    return jobs
                if resp.status_code != 200:
                    print(f'  [{company}] Workday HTTP {resp.status_code} for "{search_term}"')
                    break
                data = resp.json()
                postings = data.get('jobPostings', [])
                if not postings:
                    break
                for job in postings:
                    external_path = job.get('externalPath', '')
                    if external_path in seen_paths:
                        continue
                    seen_paths.add(external_path)
                    title = job.get('title', '')
                    raw_location = job.get('locationsText', '') or ''
                    location = normalize_location(raw_location)
                    relevant = is_candidate_title(title)
                    if relevant:
                        page_candidates += 1
                    if not relevant:
                        continue
                    if not is_us_location(location):
                        if (
                            not external_path
                            or detail_fetches >= MAX_WORKDAY_DETAIL_FETCHES
                            or not (
                                re.match(r'^\d+ locations?$', raw_location.strip(), re.I)
                                or _workday_location_unknown(location)
                            )
                        ):
                            continue
                        detail_fetches += 1
                        detail = _workday_detail_location(
                            base_url, tenant, board, external_path, wd_headers,
                        )
                        if not detail:
                            continue
                        picked = _workday_pick_location(*detail)
                        if not picked:
                            continue
                        location = picked
                    jobs.append({
                        'id': f'workday_{tenant}_{external_path}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': _workday_job_url(base_url, board, external_path),
                        'board': 'Workday',
                    })
                total = data.get('total', 0)
                offset += len(postings)
                pages_fetched += 1
                if offset >= total:
                    break
                if pages_fetched >= MAX_WORKDAY_PAGES_HARD:
                    break
                if pages_fetched >= MAX_WORKDAY_PAGES_PER_TERM and page_candidates == 0:
                    break
            except Exception as e:
                err = str(e)
                print(f'  [{company}] Workday error for "{search_term}": {e}')
                if '429' in err:
                    _workday_rate_limited.add(f'{tenant}/{board}')
                    return jobs
                break

    return jobs

def _parse_icims_locations(raw):
                                                                                 
    if not raw:
        return ''
    parts = []
    for piece in re.split(r'\s*\|\s*', raw):
        piece = piece.strip()
        if not piece:
            continue
        m = re.match(r'^US-([A-Z]{2})-(.+)$', piece, re.I)
        if m:
            parts.append(f'{m.group(2).strip()}, {m.group(1).upper()}')
        else:
            parts.append(piece)
    return normalize_location('; '.join(parts))

def _icims_infer_location(card_html, host):
    """Best-effort location when iCIMS search cards omit Job Locations."""
    m = re.search(r'\bUS-([A-Z]{2})-([A-Za-z0-9 .\'-]+)', card_html)
    if m:
        return _parse_icims_locations(f'US-{m.group(1)}-{m.group(2).strip()}')
    m = re.search(r'\bCA-([A-Z]{2})-([A-Za-z0-9 .\'-]+)', card_html)
    if m:
        return f'{m.group(2).strip()}, {m.group(1).upper()}'
    m = re.search(r'\b([A-Z][a-zA-Z .\'-]{1,40},\s*[A-Z]{2})\b', card_html)
    if m:
        cand = m.group(1).strip()
        abbr = cand.split(',')[-1].strip()
        if abbr in _US_STATE_ABBRS or abbr in set(CA_PROVINCE_ABBRS.values()):
            return cand
    host_l = (host or '').lower()
    if re.search(r'uk\.|eu\.|emea|ireland|india|singapore', host_l):
        return ''
    if re.search(r'canada|careersen-|careersca-|\.ca\.|canadian', host_l):
        return 'Remote (Canada)'
    return 'Remote (US)'


def scrape_icims(company, host, keywords=None):
    raw = list(keywords) if keywords else list(ICIMS_CAMPUS_KEYWORDS)
    keywords = []
    for kw in list(ICIMS_CAMPUS_KEYWORDS) + [str(k) for k in raw]:
        if kw and kw not in keywords:
            keywords.append(kw)
        if len(keywords) >= len(ICIMS_CAMPUS_KEYWORDS):
            break
    jobs = []
    seen_ids = set()
    base = f'https://{host}'

    for keyword in keywords:
        for page in range(0, MAX_ICIMS_PAGES):
            params = {
                'ss': '1',
                'searchKeyword': keyword,
                'searchRelation': 'keyword_all',
                'in_iframe': '1',
                'pr': str(page),
            }
            try:
                resp = requests.get(
                    f'{base}/jobs/search',
                    params=params,
                    headers=HEADERS,
                    timeout=(10, 30),
                )
                if resp.status_code != 200:
                    print(f'  [{company}] iCIMS HTTP {resp.status_code} for "{keyword}" page {page}')
                    break
                html = resp.text
                cards = re.findall(
                    r'<li class="iCIMS_JobCardItem">(.*?)</li>',
                    html,
                    re.S | re.I,
                )
                if not cards:
                    break
                found_new = False
                for card in cards:
                    m = re.search(
                        r'href="(https?://[^"]+/jobs/(\d+)/[^"]+/job)[^"]*"[^>]*'
                        r'class="iCIMS_Anchor"[^>]*title="([^"]+)"',
                        card,
                        re.I,
                    )
                    if not m:
                        m = re.search(
                            r'href="(/jobs/(\d+)/[^"]+/job)[^"]*"[^>]*'
                            r'class="iCIMS_Anchor"[^>]*title="([^"]+)"',
                            card,
                            re.I,
                        )
                    if not m:
                        continue
                    url, job_id, title_attr = m.group(1), m.group(2), m.group(3)
                    if job_id in seen_ids:
                        continue
                    seen_ids.add(job_id)
                    found_new = True
                    title = re.sub(r'^\d+\s*-\s*', '', _html.unescape(title_attr)).strip()
                    h3 = re.search(r'<h3[^>]*>(.*?)</h3>', card, re.S | re.I)
                    if h3:
                        title = re.sub(r'<[^>]+>', '', _html.unescape(h3.group(1))).strip() or title
                    loc_m = re.search(
                        r'Job Locations?</span>.*?<span[^>]*>\s*([^<]+)',
                        card,
                        re.S | re.I,
                    )
                    location = _parse_icims_locations(loc_m.group(1).strip() if loc_m else '')
                    if location and not (
                        re.match(r'US-[A-Z]{2}-', location)
                        or re.search(r',\s*[A-Z]{2}$', location)
                        or re.match(r'(?i)^remote', location)
                    ):
                        if not re.search(r',\s*[A-Z]{2}\b|US-[A-Z]{2}', loc_m.group(1) if loc_m else ''):
                            location = ''
                    if not location:
                        tm = re.search(r'\s[-–—]\s+([A-Za-z .]+,\s*[A-Z]{2})\s*$', title)
                        if tm:
                            location = tm.group(1).strip()
                    if not location:
                        location = _icims_infer_location(card, host)
                    if url.startswith('/'):
                        url = f'{base}{url}'
                    url = re.sub(r'\?.*$', '', url)
                    if is_candidate_title(title) and is_us_location(location):
                        jobs.append({
                            'id': f'icims_{host}_{job_id}',
                            'company': company,
                            'title': title,
                            'location': location,
                            'url': url,
                            'board': 'iCIMS',
                        })
                if not found_new:
                    break
                time.sleep(0.15)
            except Exception as e:
                print(f'  [{company}] iCIMS error for "{keyword}" page {page}: {e}')
                if isinstance(e, requests.ConnectionError):
                    return jobs
                break

    return jobs

def scrape_avature(company, portal, keywords=None):
                                                      
    keywords = keywords or ['2027', 'Internship', 'Graduate', 'Student', 'Early Career', 'Intern']
    jobs = []
    seen_ids = set()
    base = f'https://{portal}.avature.net/careers'

    for keyword in keywords:
        try:
            html = ''
            page_ids = set()
            for offset in range(0, 600, 12):
                resp = requests.get(
                    f'{base}/SearchJobs/',
                    params={
                        'listFilterMode': '1',
                        'jobRecordsPerPage': '12',
                        'jobOffset': str(offset),
                        'search': keyword,
                    },
                    headers=HEADERS,
                    timeout=(10, 30),
                )
                if resp.status_code != 200:
                    print(f'  [{company}] Avature HTTP {resp.status_code} for "{keyword}"')
                    break
                found = set(re.findall(r'/JobDetail/[^/]+/(\d+)', resp.text))
                if not found - page_ids:
                    break
                page_ids |= found
                html += resp.text
                time.sleep(0.2)
            if not html:
                continue
            for m in re.finditer(
                r'href="(https?://[^"]*?/JobDetail/([^/]+)/(\d+))"[^>]*>\s*([^<]+)\s*</a>',
                html,
                re.I,
            ):
                url, _slug, job_id, title = (
                    m.group(1), m.group(2), m.group(3), m.group(4).strip(),
                )
                if title.lower() == 'apply' or job_id in seen_ids:
                    continue
                seen_ids.add(job_id)
                if not is_candidate_title(title):
                    continue
                                                                   
                rest = html[m.end():m.end() + 900]
                loc = ''
                lm = re.search(
                    r'class="[^"]*(?:location|jobLocation)[^"]*"[^>]*>\s*([^<]+)',
                    rest,
                    re.I,
                )
                if lm:
                    loc = lm.group(1).strip()
                else:
                    segs = [t.strip() for t in re.split(r'<[^>]+>', rest) if t.strip()]
                    first = next((t for t in segs if t.lower() != 'apply'), '')
                    if first and len(first) < 60:
                        loc = first
                    else:
                        text = re.sub(r'<[^>]+>', ' ', rest)
                        text = re.sub(r'\s+', ' ', text)
                        lm = re.search(
                            r'([A-Za-z .]+,\s*(?:New York|[A-Z]{2}|United States|USA|Canada)[^|]{0,40})',
                            text,
                        )
                        if lm:
                            loc = lm.group(1).strip()
                location = normalize_location(loc) if loc else ''
                title_l = title.lower()
                if any(s in title_l for s in NON_US_SIGNALS):
                    continue
                if not location:
                    if any(s in title_l for s in (
                        'new york', ', ny', 'united states', 'usa', 'new jersey', ', nj',
                    )):
                        location = 'New York, NY'
                    elif any(s in title_l for s in ('toronto', 'canada', ', on', 'vancouver', ', bc')):
                        location = 'Toronto, ON'
                    else:
                        location = 'United States'
                if not is_us_location(location):
                    continue
                jobs.append({
                    'id': f'avature_{portal}_{job_id}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': url.split('?')[0],
                    'board': 'Avature',
                })
            time.sleep(0.2)
        except Exception as e:
            print(f'  [{company}] Avature error for "{keyword}": {e}')
            if isinstance(e, requests.ConnectionError):
                return jobs

    return jobs


def _ukg_format_location(locations):
    parts = []
    for loc in locations or []:
        if not loc:
            continue
        addr = loc.get('Address') or {}
        city = (addr.get('City') or '').strip()
        state = addr.get('State')
        if isinstance(state, dict):
            state = state.get('Code') or state.get('Name') or ''
        state = (state or '').strip()
        country = addr.get('Country')
        if isinstance(country, dict):
            country = country.get('Code') or country.get('Name') or ''
        country = (country or '').strip()
        if city and state:
            parts.append(f'{city}, {state}')
        elif city:
            parts.append(city)
        elif state:
            parts.append(state)
        elif country:
            parts.append(country)
        else:
            desc = (loc.get('LocalizedDescription') or '').strip()
            if desc:
                parts.append(desc)
    return normalize_location('; '.join(dict.fromkeys(parts)))


def scrape_ukg(company, host, tenant, board):
    """UKG Pro / UltiPro public job boards (recruiting*.ultipro.com and *.rec.pro.ukg.net)."""
    host = (host or '').strip().rstrip('/')
    tenant = (tenant or '').strip()
    board = (board or '').strip()
    if not host or not tenant or not board:
        return []
    if host.startswith('http'):
        host = host.split('://', 1)[1].split('/', 1)[0]

    api = f'https://{host}/{tenant}/JobBoard/{board}/JobBoardView/LoadSearchResults'
    detail = f'https://{host}/{tenant}/JobBoard/{board}/OpportunityDetail'
    jobs = []
    seen = set()
    top = 50
    skip = 0
    total = None
    pages = 0
    while pages < 40:
        try:
            resp = _post(
                api,
                json={'opportunitySearch': {'Top': top, 'Skip': skip}},
                headers={**HEADERS, 'Content-Type': 'application/json', 'Accept': 'application/json'},
                timeout=(10, 45),
            )
            if resp.status_code != 200:
                print(f'  [{company}] UKG HTTP {resp.status_code}')
                if pages == 0:
                    raise RuntimeError(f'UKG HTTP {resp.status_code} for {company}')
                break
            data = resp.json()
            ops = data.get('opportunities') or []
            if total is None:
                total = data.get('totalCount')
            if not ops:
                break
            for opp in ops:
                oid = opp.get('Id')
                if not oid or oid in seen:
                    continue
                seen.add(oid)
                title = (opp.get('Title') or '').strip()
                location = _ukg_format_location(opp.get('Locations'))
                if is_candidate_title(title) and is_us_location(location):
                    jobs.append({
                        'id': f'ukg_{tenant}_{oid}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': f'{detail}?opportunityId={oid}',
                        'board': 'UKG',
                    })
            skip += len(ops)
            pages += 1
            if total is not None and skip >= total:
                break
            if len(ops) < top:
                break
            time.sleep(0.15)
        except Exception as e:
            print(f'  [{company}] UKG error: {e}')
            if pages == 0:
                raise
            break
    return jobs


def scrape_bamboohr(company, slug):
    """BambooHR public careers list: https://{slug}.bamboohr.com/careers/list"""
    slug = (slug or '').strip()
    if not slug:
        return []
    jobs = []
    try:
        resp = _get(f'https://{slug}.bamboohr.com/careers/list', timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] BambooHR HTTP {resp.status_code}')
            raise RuntimeError(f'BambooHR HTTP {resp.status_code} for {company}')
        data = resp.json()
        for row in data.get('result') or []:
            jid = str(row.get('id') or '')
            title = (row.get('jobOpeningName') or '').strip()
            loc = row.get('location') or {}
            city = (loc.get('city') or '').strip()
            state = (loc.get('state') or '').strip()
            if city and state:
                location = normalize_location(f'{city}, {state}')
            elif city:
                location = normalize_location(city)
            elif row.get('isRemote') or str(row.get('locationType') or '') == '1':
                location = 'Remote'
            else:
                location = ''
            if not jid or not is_candidate_title(title):
                continue
            if not location or not is_us_location(location):
                continue
            jobs.append({
                'id': f'bamboohr_{slug}_{jid}',
                'company': company,
                'title': title,
                'location': location,
                'url': f'https://{slug}.bamboohr.com/careers/{jid}',
                'board': 'BambooHR',
            })
    except Exception as e:
        print(f'  [{company}] BambooHR error: {e}')
    return jobs


def _breezy_format_location(loc):
    if not isinstance(loc, dict):
        return normalize_location(str(loc or '').strip())
    if loc.get('is_remote'):
        country = ((loc.get('country') or {}).get('name') or '').strip()
        if country and 'canada' in country.lower():
            return 'Remote (Canada)'
        return 'Remote'
    name = (loc.get('name') or '').strip()
    if name:
        return normalize_location(name)
    city = (loc.get('city') or '').strip()
    state = ((loc.get('state') or {}).get('id') or (loc.get('state') or {}).get('name') or '').strip()
    if city and state:
        return normalize_location(f'{city}, {state}')
    return normalize_location(city)


def scrape_breezy(company, slug):
    """Breezy HR public JSON board: https://{slug}.breezy.hr/json"""
    slug = (slug or '').strip()
    if not slug:
        return []
    jobs = []
    try:
        resp = _get(f'https://{slug}.breezy.hr/json', timeout=(10, 30))
        if resp.status_code != 200:
            print(f'  [{company}] Breezy HTTP {resp.status_code}')
            return []
        rows = resp.json()
        if not isinstance(rows, list):
            return []
        for row in rows:
            jid = str(row.get('id') or '').strip()
            title = (row.get('name') or '').strip()
            location = _breezy_format_location(row.get('location'))
            url = (row.get('url') or '').strip()
            if not url and jid:
                url = f'https://{slug}.breezy.hr/p/{row.get("friendly_id") or jid}'
            if not jid or not title or not is_candidate_title(title):
                continue
            if not location or not is_us_location(location):
                continue
            jobs.append({
                'id': f'breezy_{slug}_{jid}',
                'company': company,
                'title': title,
                'location': location,
                'url': url,
                'board': 'Breezy',
            })
    except Exception as e:
        print(f'  [{company}] Breezy error: {e}')
    return jobs


def scrape_dover(company, slug):
    """Dover public board feed: https://jobs.dover.com/feed/v1/boards/{slug}/jobs"""
    slug = (slug or '').strip()
    if not slug:
        return []
    jobs = []
    try:
        resp = _get(
            f'https://jobs.dover.com/feed/v1/boards/{slug}/jobs',
            timeout=(10, 30),
        )
        if resp.status_code != 200:
            print(f'  [{company}] Dover HTTP {resp.status_code}')
            return []
        for row in (resp.json() or {}).get('jobs') or []:
            jid = str(row.get('id') or '').strip()
            title = (row.get('title') or '').strip()
            loc = row.get('location') or {}
            if isinstance(loc, dict):
                location = normalize_location((loc.get('name') or '').strip())
            else:
                location = normalize_location(str(loc or '').strip())
            if row.get('remote') and not location:
                location = 'Remote'
            url = (row.get('absolute_url') or '').strip()
            if not jid or not title or not is_candidate_title(title):
                continue
            if not location or not is_us_location(location):
                continue
            if not url:
                url = f'https://jobs.dover.com/{slug}/{jid}'
            jobs.append({
                'id': f'dover_{slug}_{jid}',
                'company': company,
                'title': title,
                'location': location,
                'url': url,
                'board': 'Dover',
                'visa_text': extract_visa_snippets(html_to_text(row.get('content') or '')),
            })
    except Exception as e:
        print(f'  [{company}] Dover error: {e}')
    return jobs


def scrape_phenom(company, host, path='/us/en/search-results'):
    """Phenom careers widgets search (CSRF from search-results page)."""
    host = (host or '').strip().rstrip('/')
    path = (path or '/us/en/search-results').strip() or '/us/en/search-results'
    if not host:
        return []
    if host.startswith('http'):
        host = host.split('://', 1)[1].split('/', 1)[0]
    if not path.startswith('/'):
        path = '/' + path

    base = f'https://{host}'
    jobs = []
    seen = set()
    try:
        session = requests.Session()
        session.headers.update(HEADERS)
        page = session.get(base + path, timeout=(10, 30), allow_redirects=True)
        if page.status_code != 200:
            print(f'  [{company}] Phenom page HTTP {page.status_code}')
            return []
        csrf_m = re.search(r'"csrfToken"\s*:\s*"([^"]+)"', page.text)
        if not csrf_m:
            print(f'  [{company}] Phenom missing csrfToken')
            return []
        csrf = csrf_m.group(1)
        page_size = 50
        offset = 0
        total = None
        pages = 0
        while pages < 40:
            payload = {
                'ddoKey': 'refineSearch',
                'jobs': True,
                'from': offset,
                'size': page_size,
                'sort': {'order': 'desc', 'field': 'dateCreated'},
                'pageName': 'search-results',
                'siteType': 'external',
                'lang': 'en_us',
                'deviceType': 'desktop',
                'country': 'us',
            }
            resp = session.post(
                base + '/widgets',
                json=payload,
                headers={
                    'Content-Type': 'application/json',
                    'Accept': 'application/json',
                    'x-csrf-token': csrf,
                    'Referer': page.url,
                },
                timeout=(10, 45),
            )
            if resp.status_code != 200 or not (resp.text or '').strip().startswith('{'):
                print(f'  [{company}] Phenom widgets HTTP {resp.status_code}')
                break
            refine = (resp.json() or {}).get('refineSearch') or {}
            data = refine.get('data') or {}
            rows = data.get('jobs') or []
            if total is None:
                total = data.get('totalHits')
                if total is None:
                    total = refine.get('totalHits')
            if not rows:
                break
            for row in rows:
                jid = str(row.get('jobId') or row.get('jobSeqNo') or '').strip()
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                title = (row.get('title') or '').strip()
                location = normalize_location(
                    (row.get('cityState') or row.get('location') or '').strip()
                )
                country = (row.get('country') or '').lower()
                url = (row.get('applyUrl') or row.get('jobUrl') or '').strip()
                if not title or not is_candidate_title(title):
                    continue
                if country and not any(
                    c in country for c in ('united states', 'usa', 'u.s', 'canada')
                ):
                    continue
                if not location or not is_us_location(location):
                    continue
                if not url:
                    continue
                jobs.append({
                    'id': f'phenom_{host}_{jid}',
                    'company': company,
                    'title': title,
                    'location': location,
                    'url': url,
                    'board': 'Phenom',
                })
            offset += len(rows)
            pages += 1
            if total is not None and offset >= total:
                break
            if len(rows) < page_size:
                break
            time.sleep(0.2)
    except Exception as e:
        print(f'  [{company}] Phenom error: {e}')
    return jobs


def scrape_eightfold(company, host, domain, keywords=None):
    host = (host or '').strip().rstrip('/')
    if host.startswith('http'):
        host = host.split('://', 1)[1].split('/', 1)[0]
    if not host or not domain:
        return []
    base = f'https://{host}'
    queries = keywords or [
        'intern', 'internship', 'new grad', 'graduate', 'university',
        'early career', '2027', 'co-op', 'entry level', 'student',
    ]
    jobs = []
    seen = set()
    legacy = False
    try:
        for query in queries:
            start = 0
            while start < 200:
                if legacy:
                    resp = _get(
                        f'{base}/api/apply/v2/jobs',
                        params={'domain': domain, 'query': query, 'start': start, 'num': 10},
                        timeout=(10, 30),
                    )
                else:
                    resp = _get(
                        f'{base}/api/pcsx/search',
                        params={'domain': domain, 'query': query, 'start': start, 'sort_by': 'relevance'},
                        timeout=(10, 30),
                    )
                    if resp.status_code == 403 and start == 0:
                        legacy = True
                        continue
                if resp.status_code != 200:
                    print(f'  [{company}] Eightfold HTTP {resp.status_code}')
                    return jobs
                body = resp.json() or {}
                rows = ((body.get('data') or {}).get('positions') if not legacy else body.get('positions')) or []
                if not rows:
                    break
                for row in rows:
                    jid = str(row.get('id') or '').strip()
                    title = (row.get('name') or '').strip()
                    if not jid or not title or jid in seen:
                        continue
                    seen.add(jid)
                    if not is_candidate_title(title):
                        continue
                    locations = row.get('locations') or ([row.get('location')] if row.get('location') else [])
                    location = ''
                    for raw in locations:
                        parts = [x.strip() for x in (raw or '').split(',') if x.strip()]
                        if len(parts) > 1 and parts[0].lower() in ('united states', 'usa', 'canada'):
                            parts = parts[:0:-1]
                        cand = normalize_location(', '.join(parts))
                        if cand and is_us_location(cand):
                            location = cand
                            break
                    if not location:
                        continue
                    path = row.get('positionUrl') or f'/careers/job/{jid}'
                    jobs.append({
                        'id': f'eightfold_{host}_{jid}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': base + path,
                        'board': 'Eightfold',
                    })
                start += len(rows)
                if len(rows) < 10:
                    break
                time.sleep(0.15)
    except Exception as e:
        print(f'  [{company}] Eightfold error: {e}')
    return jobs


def _clean_google_location(raw):
    if not raw:
        return ''
    loc = re.sub(r'\s*;\s*\+\d+\s+more\b.*$', '', raw, flags=re.I)
    loc = re.sub(r'\s*(?:bar_chart|share|link|content_copy).*$', '', loc, flags=re.I)
    loc = loc.replace('USA', '').replace('United States', '')
    loc = re.sub(r'\s+', ' ', loc).strip(' ;,')
    first = loc.split(';')[0].strip(' ;,')
    return normalize_location(first)

def scrape_google_careers():
                                                                         
    queries = [
        'Software Engineer Intern 2027',
        'early career 2027',
        'Student Researcher 2027',
        'Software Engineer Early Career',
        'intern 2027',
    ]
    jobs = []
    seen_ids = set()
    skip_headings = {
        'locations', 'experience', 'skills & qualifications', 'degree',
        'job types', 'organizations', 'sort by', 'search sidebar',
    }

    for query in queries:
        for page in range(1, 6):
            params = {
                'q': query,
                'location': 'United States',
                'page': str(page),
            }
            try:
                resp = requests.get(
                    'https://www.google.com/about/careers/applications/jobs/results/',
                    params=params,
                    headers={
                        **HEADERS,
                        'Accept': 'text/html,application/xhtml+xml',
                    },
                    timeout=(10, 30),
                )
                if resp.status_code != 200:
                    print(f'  [Google] HTTP {resp.status_code} for "{query}" page {page}')
                    break
                html = resp.text
                page_jobs = 0
                for m in re.finditer(r'<h3[^>]*>(.*?)</h3>', html, re.S | re.I):
                    title = _html.unescape(re.sub(r'<[^>]+>', '', m.group(1)))
                    title = re.sub(r'\s+', ' ', title).strip()
                    if not title or title.lower() in skip_headings:
                        continue
                    chunk = html[m.end():m.end() + 4000]
                    ids = re.findall(r'jobs/results/(\d+)', chunk)
                    if not ids:
                        continue
                    job_id = ids[0]
                    if job_id in seen_ids:
                        continue
                    text = re.sub(r'<[^>]+>', ' ', chunk)
                    text = re.sub(r'\s+', ' ', text)
                    loc = ''
                    lm = re.search(
                        r'place\s+(.+?)(?:\s+share|\s+link|\s+content_copy|\s+schedule|'
                        r'\s+Full-time|\s+Temporary|\s+Learn more|\s+bar_chart)',
                        text,
                    )
                    if lm:
                        loc = _clean_google_location(lm.group(1).strip())
                    if not loc:
                        loc = 'United States'
                    if not is_candidate_title(title):
                        continue
                    if not (is_us_location(loc) or loc == 'United States'):
                        continue
                    seen_ids.add(job_id)
                    page_jobs += 1
                    jobs.append({
                        'id': f'google_{job_id}',
                        'company': 'Google',
                        'title': title,
                        'location': loc,
                        'url': (
                            'https://www.google.com/about/careers/applications/'
                            f'jobs/results/{job_id}'
                        ),
                        'board': 'Google Careers',
                    })
                if page_jobs == 0:
                    break
                time.sleep(0.25)
            except Exception as e:
                print(f'  [Google] Error for "{query}" page {page}: {e}')
                break

    return jobs

def scrape_linkedin_apify(company, company_id):
    apify_token = os.environ.get('APIFY_TOKEN')
    if not apify_token:
        return []

    jobs = []
    seen_ids = set()

    for keyword in ['intern', 'new grad', 'early career']:
        encoded_keyword = keyword.replace(' ', '+')
        search_url = (
            f'https://www.linkedin.com/jobs/search/'
            f'?keywords={encoded_keyword}'
            f'&f_C={company_id}'
            f'&location=United+States'
            f'&f_TPR=r2592000'
        )
        try:
            resp = requests.post(
                'https://api.apify.com/v2/acts/harvestapi~linkedin-job-search/run-sync-get-dataset-items',
                params={'token': apify_token, 'timeout': 60},
                json={'searchUrl': search_url, 'count': 15},
                timeout=90,
            )
            if resp.status_code not in (200, 201):
                print(f'  [{company}] Apify LinkedIn HTTP {resp.status_code} for "{keyword}": {resp.text[:200]}')
                continue
            items = resp.json()
            if not isinstance(items, list):
                print(f'  [{company}] Apify LinkedIn unexpected response shape for "{keyword}"')
                continue
            for item in items:
                job_id = str(
                    item.get('id') or item.get('jobId') or item.get('entityUrn', '')
                ).strip()
                if not job_id or job_id in seen_ids:
                    continue
                seen_ids.add(job_id)
                title = (
                    item.get('title') or item.get('jobTitle') or item.get('name') or ''
                ).strip()
                location = (
                    item.get('location') or item.get('jobLocation') or item.get('formattedLocation') or ''
                ).strip()
                url = (
                    item.get('url') or item.get('jobUrl') or item.get('applyUrl')
                    or f'https://www.linkedin.com/jobs/view/{job_id}'
                ).strip()
                if not title:
                    continue
                relevant = is_candidate_title(title)
                if relevant and is_us_location(location):
                    jobs.append({
                        'id': f'linkedin_{job_id}',
                        'company': company,
                        'title': title,
                        'location': location,
                        'url': url,
                        'board': 'LinkedIn',
                        })
        except Exception as e:
            print(f'  [{company}] Apify LinkedIn error for "{keyword}": {e}')
        time.sleep(2)

    return jobs

def scrape_amazon():
    base_url = 'https://www.amazon.jobs/en/search.json'
    params = {
        'base_query': 'intern OR "new grad" OR "university hire"',
        'loc_query': 'united states',
        'result_limit': 100,
        'offset': 0,
        'job_type': 'Full-Time,Part-Time,Temporary,Internship',
    }
    jobs = []

    while True:
        try:
            resp = requests.get(base_url, params=params, headers=HEADERS, timeout=(10, 30))
            if resp.status_code != 200:
                print(f'  [Amazon] HTTP {resp.status_code}')
                break
            data = resp.json()
            postings = data.get('jobs', [])
            if not postings:
                break
            for job in postings:
                title = job.get('title', '')
                location = job.get('location', '')
                job_id = str(job.get('id_icims', job.get('id', '')))
                job_path = job.get('job_path', '')
                url = f'https://www.amazon.jobs{job_path}' if job_path else f'https://www.amazon.jobs/en/jobs/{job_id}'

                relevant = is_candidate_title(title)
                if relevant and is_us_location(location):
                    jobs.append({
                        'id': f'amazon_{job_id}',
                        'company': 'Amazon',
                        'title': title,
                        'location': location,
                        'url': url,
                        'board': 'Amazon Jobs',
                        })

            total = data.get('hits', 0)
            params['offset'] += len(postings)
            if params['offset'] >= total or len(postings) < params['result_limit']:
                break
            time.sleep(0.5)
        except Exception as e:
            print(f'  [Amazon] Error: {e}')
            break

    return jobs

_BOARD_GROUP_BOARDS = {
    'greenhouse': {'greenhouse'},
    'ashby': {'ashby'},
    'workday': {'workday'},
    'oracle': {'oracle'},
    'linkedin_amazon': {'linkedin', 'amazon', 'google'},
    'ukg': {'ukg'},
    'bamboohr': {'bamboohr'},
    'other': {
        'lever', 'smartrecruiters', 'workable', 'recruitee', 'pinpoint',
        'icims', 'avature', 'breezy', 'dover', 'phenom', 'careers_portal',
        'applytojob', 'eightfold',
    },
}

def _workday_key(entry):
    return f"{entry['tenant']}/{entry.get('board', '')}"

def _workday_cursor_file():
    return Path(f'.github/data/workday_cursor_{WORKDAY_SHARD}.json')

def _load_workday_cursor():
    try:
        with open(_workday_cursor_file()) as f:
            data = json.load(f)
        return {
            'next': int(data.get('next', 0)),
            'retry': [str(x) for x in data.get('retry', [])][:_WORKDAY_RETRY_CAP],
        }
    except (OSError, ValueError, TypeError):
        return {'next': 0, 'retry': []}

def _save_workday_cursor(next_index, retry):
    path = _workday_cursor_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w') as f:
        json.dump(
            {'next': int(next_index), 'retry': list(retry)[:_WORKDAY_RETRY_CAP]},
            f,
        )
        f.write('\n')

def main():
    load_claude_usage()

    try:
        with open('companies.yml') as f:
            config = yaml.safe_load(f)
    except Exception as e:
        print(f'ERROR: Failed to load companies.yml: {e}')
        return

    included_boards = _BOARD_GROUP_BOARDS.get(BOARD_GROUP) if BOARD_GROUP else None
    if BOARD_GROUP:
        print(f'Board group: {BOARD_GROUP} (boards: {sorted(included_boards)})')
    else:
        print('Board group: all')

    global _workday_deadline
    _workday_deadline = (
        time.monotonic() + WORKDAY_TIME_BUDGET_SEC if BOARD_GROUP == 'workday' else None
    )

    seen = load_seen_jobs()
    followed_companies = load_followed_companies()

    scrape_tasks = []

    for board, scraper in [
        ('greenhouse', scrape_greenhouse),
        ('lever', scrape_lever),
        ('ashby', scrape_ashby),
    ]:
        if included_boards is None or board in included_boards:
            for entry in config.get(board, []):
                scrape_tasks.append((scraper, entry['name'], entry['slug'], board))

    for board_key, scraper, slug_field in [
        ('smartrecruiters', scrape_smartrecruiters, 'identifier'),
        ('workable', scrape_workable, 'slug'),
        ('recruitee', scrape_recruitee, 'slug'),
        ('pinpoint', scrape_pinpoint, 'slug'),
    ]:
        if included_boards is None or board_key in included_boards:
            for entry in config.get(board_key, []):
                scrape_tasks.append((scraper, entry['name'], entry[slug_field], board_key))

    if included_boards is None or 'icims' in included_boards:
        for entry in config.get('icims', []):
            scrape_tasks.append((
                scrape_icims,
                entry['name'],
                entry['host'],
                entry.get('keywords'),
                'icims',
            ))

    if included_boards is None or 'avature' in included_boards:
        for entry in config.get('avature', []):
            scrape_tasks.append((
                scrape_avature,
                entry['name'],
                entry['portal'],
                entry.get('keywords'),
                'avature',
            ))

    if included_boards is None or 'oracle' in included_boards:
        for entry in config.get('oracle', []):
            scrape_tasks.append((
                scrape_oracle,
                entry['name'],
                entry['host'],
                entry['site'],
                entry.get('keywords'),
                'oracle',
            ))

    workday_cursor_start = 0
    workday_retry_count = 0
    workday_total = 0
    if included_boards is None or 'workday' in included_boards:
        workday_entries = list(config.get('workday', []))
        if WORKDAY_SHARD_COUNT > 1:
            workday_entries = [
                e for i, e in enumerate(workday_entries)
                if i % WORKDAY_SHARD_COUNT == WORKDAY_SHARD
            ]
        if workday_entries:
            cursor = _load_workday_cursor()
            rot = cursor['next'] % len(workday_entries)
            workday_entries = workday_entries[rot:] + workday_entries[:rot]
            retry_keys = set(cursor['retry'])
            if retry_keys:
                retried = [e for e in workday_entries if _workday_key(e) in retry_keys]
                workday_entries = retried + [
                    e for e in workday_entries if _workday_key(e) not in retry_keys
                ]
            workday_cursor_start = rot
            workday_retry_count = len(retried) if retry_keys else 0
            workday_total = len(workday_entries)
        print(f'Workday shard {WORKDAY_SHARD}/{WORKDAY_SHARD_COUNT}: {len(workday_entries)} board(s)')
        for entry in workday_entries:
            scrape_tasks.append((
                scrape_workday,
                entry['name'], entry['tenant'], entry['instance'], entry.get('board', ''),
                'workday',
            ))

    if included_boards is None or 'ukg' in included_boards:
        for entry in config.get('ukg', []):
            scrape_tasks.append((
                scrape_ukg,
                entry['name'],
                entry['host'],
                entry['tenant'],
                entry['board'],
                'ukg',
            ))

    if included_boards is None or 'bamboohr' in included_boards:
        for entry in config.get('bamboohr', []):
            scrape_tasks.append((
                scrape_bamboohr,
                entry['name'],
                entry['slug'],
                'bamboohr',
            ))

    if included_boards is None or 'breezy' in included_boards:
        for entry in config.get('breezy', []):
            scrape_tasks.append((
                scrape_breezy,
                entry['name'],
                entry['slug'],
                'breezy',
            ))

    if included_boards is None or 'dover' in included_boards:
        for entry in config.get('dover', []):
            scrape_tasks.append((
                scrape_dover,
                entry['name'],
                entry['slug'],
                'dover',
            ))

    if included_boards is None or 'phenom' in included_boards:
        for entry in config.get('phenom', []):
            scrape_tasks.append((
                scrape_phenom,
                entry['name'],
                entry['host'],
                entry.get('path', '/us/en/search-results'),
                'phenom',
            ))

    if included_boards is None or 'eightfold' in included_boards:
        for entry in config.get('eightfold', []):
            scrape_tasks.append((
                scrape_eightfold,
                entry['name'],
                entry['host'],
                entry['domain'],
                entry.get('keywords'),
                'eightfold',
            ))

    if included_boards is None or 'careers_portal' in included_boards:
        for entry in config.get('careers_portal', []):
            scrape_tasks.append((
                scrape_careers_portal,
                entry['name'],
                entry['host'],
                'careers_portal',
            ))

    if included_boards is None or 'applytojob' in included_boards:
        for entry in config.get('applytojob', []):
            scrape_tasks.append((
                scrape_applytojob,
                entry['name'],
                entry['slug'],
                'applytojob',
            ))

    if included_boards is None or 'linkedin' in included_boards:
        for entry in config.get('linkedin', []):
            scrape_tasks.append((scrape_linkedin_apify, entry['name'], str(entry['company_id']), 'linkedin'))

    if included_boards is None or 'amazon' in included_boards:
        scrape_tasks.append(('amazon_special', scrape_amazon))

    if included_boards is None or 'google' in included_boards:
        scrape_tasks.append(('google_special', scrape_google_careers))

    def _run_task(task):
        fn, *args = task
        board_label = args[-1]
        scraper_args = args[:-1]
        company = scraper_args[0] if scraper_args else 'Unknown'
        print(f'Checking {company} ({board_label})...')
        try:
            return fn(*scraper_args)
        except Exception as e:
            print(f'  [{company}] Scraper crashed: {e}')
            return None

    candidate_jobs = []
    max_workers = WORKDAY_MAX_WORKERS if BOARD_GROUP == 'workday' else SCRAPER_MAX_WORKERS
    print(f'Scraping {len(scrape_tasks)} sources concurrently (max {max_workers} workers)...')
    scrape_ok = scrape_fail = scrape_empty = 0
    scrape_skipped_budget = 0
    workday_attempted = set()

    def _run_workday_task(task):
        _, company, tenant, instance, board_name, _label = task
        if _workday_deadline is not None and time.monotonic() >= _workday_deadline:
            return []
        print(f'Checking {company} (workday/{tenant}/{board_name})...')
        workday_attempted.add(_workday_key({'tenant': tenant, 'board': board_name}))
        try:
            return scrape_workday(company, tenant, instance, board_name)
        except Exception as e:
            print(f'  [{company}] Scraper crashed: {e}')
            return None

    def _run_oracle_task(task):
        _, company, host, site_number, keywords, _label = task
        print(f'Checking {company} (oracle/{host}/{site_number})...')
        try:
            return scrape_oracle(company, host, site_number, keywords)
        except Exception as e:
            print(f'  [{company}] Scraper crashed: {e}')
            return None

    def _run_amazon_task():
        print('Checking Amazon (amazon.jobs)...')
        try:
            return scrape_amazon()
        except Exception as e:
            print(f'  [Amazon] Scraper crashed: {e}')
            return None

    def _run_google_task():
        print('Checking Google (careers.google.com)...')
        try:
            return scrape_google_careers()
        except Exception as e:
            print(f'  [Google] Scraper crashed: {e}')
            return None

    counts = {}

    def _consume_result(task, result):
        nonlocal scrape_ok, scrape_empty, scrape_fail
        if isinstance(task[0], str):
            source = task[0]
        else:
            source = f'{task[-1]}:{task[1]}:{task[2]}'
            if task[0] is scrape_workday:
                source += f':{task[4]}'
        if result is None:
            counts[source] = -1
            scrape_fail += 1
            return
        counts[source] = len(result)
        if not result:
            scrape_empty += 1
            return
        scrape_ok += 1
        for job in result:
            if job['id'] not in seen:
                candidate_jobs.append(job)

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {}

        def _submit(task):
            fn = task[0]
            if fn == 'amazon_special':
                return executor.submit(_run_amazon_task)
            if fn == 'google_special':
                return executor.submit(_run_google_task)
            if fn is scrape_workday:
                return executor.submit(_run_workday_task, task)
            if fn is scrape_oracle:
                return executor.submit(_run_oracle_task, task)
            return executor.submit(_run_task, task)

        if BOARD_GROUP == 'workday':
            pending_tasks = list(scrape_tasks)
            reserve_sec = 90.0
            workday_first_pass_done = None
            for sweep in range(_WORKDAY_SWEEPS + 1):
                while pending_tasks or futures:
                    if (
                        _workday_deadline is not None
                        and time.monotonic() >= _workday_deadline
                    ):
                        scrape_skipped_budget += len(pending_tasks) + len(futures)
                        print(
                            f'  [workday] Soft deadline hit — abandoning '
                            f'{len(pending_tasks)} queued + {len(futures)} in-flight'
                        )
                        pending_tasks.clear()
                        for future in list(futures):
                            future.cancel()
                        futures.clear()
                        break
                    while (
                        pending_tasks
                        and len(futures) < max_workers
                        and (
                            _workday_deadline is None
                            or time.monotonic() < (_workday_deadline - reserve_sec)
                        )
                    ):
                        task = pending_tasks.pop(0)
                        futures[_submit(task)] = task
                    if not futures:
                        scrape_skipped_budget += len(pending_tasks)
                        break
                    done, _ = wait(futures, timeout=1.0, return_when=FIRST_COMPLETED)
                    if not done:
                        continue
                    for future in done:
                        task = futures.pop(future)
                        try:
                            _consume_result(task, future.result())
                        except Exception as e:
                            scrape_fail += 1
                            print(f'  [task] Future error: {e}')
                if workday_first_pass_done is None:
                    workday_first_pass_done = scrape_ok + scrape_empty + scrape_fail
                if sweep >= _WORKDAY_SWEEPS or not _workday_rate_limited:
                    break
                if (
                    _workday_deadline is not None
                    and time.monotonic() + _WORKDAY_SWEEP_MIN_SEC >= _workday_deadline
                ):
                    break
                limited = set(_workday_rate_limited)
                pending_tasks = [
                    t for t in scrape_tasks
                    if t[0] is scrape_workday
                    and _workday_key({'tenant': t[2], 'board': t[4]}) in limited
                ]
                if not pending_tasks:
                    break
                _workday_rate_limited.difference_update(limited)
                print(
                    f'  [workday] sweep {sweep + 1}: retrying '
                    f'{len(pending_tasks)} rate-limited board(s) after a pause'
                )
                time.sleep(_WORKDAY_SWEEP_PAUSE_SEC)
        else:
            for task in scrape_tasks:
                futures[_submit(task)] = task
            for future in as_completed(futures):
                try:
                    _consume_result(futures[future], future.result())
                except Exception as e:
                    scrape_fail += 1
                    print(f'  [task] Future error: {e}')

    from check_scrape_health import record_counts
    record_counts(SEEN_JOBS_FILE.with_name(_seen_jobs_filename.replace('seen_jobs', 'counts')), counts)

    if BOARD_GROUP == 'workday' and workday_total:
        completed = workday_first_pass_done or (scrape_ok + scrape_empty + scrape_fail)
        rate_limited = len(_workday_rate_limited)
        advanced = max(0, completed - rate_limited - workday_retry_count)
        prev_retry = _load_workday_cursor()['retry']
        cleared = workday_attempted - _workday_rate_limited
        retry = [
            k for k in dict.fromkeys(
                sorted(_workday_rate_limited) + list(prev_retry)
            )
            if k not in cleared
        ][:_WORKDAY_RETRY_CAP]
        _save_workday_cursor(
            (workday_cursor_start + advanced) % workday_total,
            retry,
        )
        print(
            f'  [workday] cursor {workday_cursor_start} -> '
            f'{(workday_cursor_start + advanced) % workday_total} '
            f'({completed} board(s) completed, {advanced} advanced, '
            f'{rate_limited} rate limited, {len(retry)} retry queued)'
        )

    print(
        f'\nPass 1 complete: {len(candidate_jobs)} candidate job(s) to classify '
        f'(sources ok={scrape_ok} empty={scrape_empty} fail={scrape_fail}'
        f'{f" skipped_budget={scrape_skipped_budget}" if scrape_skipped_budget else ""} '
        f'total={len(scrape_tasks)})'
    )

    if candidate_jobs:
        all_titles = list(dict.fromkeys(j['title'] for j in candidate_jobs))
        classified = classify_titles_batch(all_titles)
        print(f'  [Claude] Classified {classified} unique title(s); '
              f'{_claude_calls_this_run} call(s) this run, {_claude_calls_today} today')

    new_jobs = []
    for job in candidate_jobs:
        if job['title'].lower() in _deferred_titles:
            continue
        try:
            is_tech, confident = classify_title(job['title'], allow_claude=False)
        except Exception as e:
            print(f'  [classify] Error on "{job["title"]}": {e} — skipping')
            continue
        if is_tech:
            new_jobs.append(job)
            print(f'  NEW: {job["title"]} @ {job["location"]}')
        elif confident:
                                                                  
            seen.add(job['id'])

    print(f'\nFound {len(new_jobs)} new tech job(s)')

    to_list = []
    to_list_ids = set()
    for job in new_jobs:
        tl = job['title'].lower()
        if tl not in _add_cache:
            _add_cache[tl] = _derive_add_decision(job['title'], True)
        if should_list_job(job):
            to_list.append(job)
            to_list_ids.add(job['id'])
            continue
        if tl in _add_cache and not _add_cache[tl]:
            seen.add(job['id'])

    classify_sponsorship(to_list)
    print(f'  Adding {len(to_list)} job(s) to pending')

    if PENDING_FILE is not None:
        pending = []
        for j in to_list:
            entry = build_entry(j)
            violations = validate_entry(entry)
            if violations:
                print(f'  REJECT: {entry["company"]} — {entry["role"][:55]}')
                print(f'    {violations[0][2]}')
                continue
            pending.append(entry)
            seen.add(j['id'])
        PENDING_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(PENDING_FILE, 'w') as f:
            json.dump(pending, f, indent=2)
        print(f'  [pending] Saved {len(pending)} job(s) to {PENDING_FILE}')

    if new_jobs:
        followed_matches = [j for j in new_jobs if is_followed_company(j['company'], followed_companies)]
        if followed_matches:
            print(f'  [alerts] Sending {len(followed_matches)} followed-company alert(s)')
            for job in followed_matches:
                send_followed_company_webhook_alert(job)
                time.sleep(0.3)

        listings_file = Path('listings.json')

        if PENDING_FILE is None:
            for job in to_list:
                add_job_directly(job, listings_file, rebuild=False)
                seen.add(job['id'])
                time.sleep(0.5)

            if to_list:
                result = subprocess.run(
                    ['python3', '.github/scripts/rebuild_readme.py'],
                    capture_output=True,
                    text=True,
                )
                if result.returncode != 0:
                    print(f'  [direct] rebuild_readme.py failed: {result.stderr[:200]}')
                else:
                    print(f'  [direct] README rebuilt ({len(to_list)} job(s) added)')

    save_seen_jobs(seen)
    save_title_cache()
    if _claude_usage_dirty:
        save_claude_usage()
    print(f'Board group: {BOARD_GROUP or "all"} | Claude: {_claude_calls_this_run} this run, '
          f'{_claude_calls_today} in {CLAUDE_USAGE_FILE.name}, '
          f'{_total_claude_calls_today()} today all groups '
          f'(caps run={CLAUDE_MAX_CALLS_PER_RUN} day={CLAUDE_MAX_CALLS_PER_DAY} '
          f'titles/run={CLAUDE_MAX_TITLES_PER_RUN})')
    print('Done')

if __name__ == '__main__':
    main()
