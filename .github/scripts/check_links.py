#!/usr/bin/env python3

import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
    _PLAYWRIGHT_AVAILABLE = True
except ImportError:
    _PLAYWRIGHT_AVAILABLE = False

JS_RENDERED_DOMAINS = [
    'myworkdayjobs.com',
    'icims.com',
    'amazon.jobs',
    'eightfold.ai',
    'smartjobboard.com',
    'brassring.com',
]

PLAYWRIGHT_EXTRA_PHRASES = [
    'this position is no longer available',
    'job is not available',
    'this job is not available',
    'position not found',
    'job not found',
    'sorry, this job',
    'this role is closed',
    'this req is no longer accepting',
    'req is closed',
    'position has been filled',
    'this opportunity has closed',
    'closed - no longer accepting',
]

def is_transient(status):
    return status in (401, 403, 408, 429) or status >= 500

class PlaywrightChecker:
    def __init__(self):
        self._pw = None
        self._browser = None

    def start(self):
        if not _PLAYWRIGHT_AVAILABLE:
            return False
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            return True
        except Exception as e:
            print(f'  [playwright] Failed to start browser: {e}')
            self._pw = None
            self._browser = None
            return False

    def check(self, url, timeout=20000):
        if not self._browser:
            return None
        page = None
        try:
            context = self._browser.new_context(
                user_agent=(
                    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                    'AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/120.0.0.0 Safari/537.36'
                ),
                java_script_enabled=True,
                ignore_https_errors=True,
            )
            page = context.new_page()
            resp = page.goto(url, wait_until='domcontentloaded', timeout=timeout)

            if resp and is_transient(resp.status):
                return None
            if resp and resp.status >= 400:
                return False

            page.wait_for_timeout(2500)

            current_url = page.url
            if current_url and current_url != url:
                redirected = current_url.lower()
                if any(p in redirected for p in ['/jobs/', '/job/', '/careers']):
                    pass
                elif 'error' in redirected or '404' in redirected or 'notfound' in redirected:
                    return False

            try:
                body_text = page.inner_text('body').lower()
            except Exception:
                body_text = page.content().lower()

            all_phrases = SOFT_404_PHRASES + PLAYWRIGHT_EXTRA_PHRASES
            for phrase in all_phrases:
                if phrase in body_text:
                    print(f'    [playwright] soft-404: "{phrase}"')
                    return False

            return True
        except PlaywrightTimeoutError:
            print(f'    [playwright] timeout on {url[:70]}')
            return None
        except Exception as e:
            print(f'    [playwright] error: {e}')
            return None
        finally:
            if page:
                try:
                    page.close()
                    context.close()
                except Exception:
                    pass

    def stop(self):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass

SKIP_ALL_DOMAINS = [
    'careers.ibm.com',
    'www.tesla.com',
    'tesla.com',
    'lockheedmartinjobs.com',
    'metacareers.com',
                                                                          
                                                             
    'google.com/about/careers',
    'careers.google.com',
]

HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
        'AppleWebKit/537.36 (KHTML, like Gecko) '
        'Chrome/120.0.0.0 Safari/537.36'
    )
}

APPLY_BTN_PATTERN = re.compile(
    r'(?:'
    r'<a href="([^"]+)"[^>]*><img src="https://i\.imgur\.com/u1KNU8z\.png" width="118" alt="Apply"></a>'
    r'|\[Apply\]\(([^)]+)\)'
    r')'
)

WD_BARE = re.compile(r'^(https://([^.]+)\.(wd\d+)\.myworkdayjobs\.com)/job/')

SOFT_404_PHRASES = [
    'this role does not exist',
    'does not exist or is no longer available',
    'norolefound',
    'this position is no longer available',
    'this job is no longer available',
    'job requisition has been closed',
    'job listing is no longer active',
    'this job is no longer accepting applications',
    'no longer accepting applications',
    'this posting is no longer accepting',
    'this position has been filled',
    'position has been filled',
    'this position has closed',
    'position is closed',
    'this opportunity is currently not available',
    'this opportunity is no longer available',
    'this role is no longer available',
    'this role is no longer open',
    'application is closed',
    'posting has expired',
    'job has expired',
    'opening has been closed',
    'does not exist',
    "doesn't exist",
    'does not exist or is no longer available',
    'job not found',
    'posting not found',
    'position not found',
    'requisition not found',
    'could not be found',
    'unable to find this',
    'page not found',
    'sorry, this job',
    'sorry, this position',
    'sorry, this role',
    'no open positions',
    'job posting has expired',
    'role has been filled',
    'application period has ended',
    'the page you are looking for',
    'no longer exists',
]

GH_HOST_BOARD = {
    'stripe.com': 'stripe',
    'nuro.ai': 'nuro',
    'www.nuro.ai': 'nuro',
    'instacart.careers': 'instacart',
    'databricks.com': 'databricks',
    'www.tower-research.com': 'towerresearchcapital',
    'www.boerboeltrading.com': 'boerboeltrading',
    'www.zipline.com': 'zipline',
    'www.ixl.com': 'ixllearning',
    'www.jumptrading.com': 'jumptrading',
    'www.quinstreet.com': 'quinstreet',
    'www.rentec.com': 'rentec',
    'www.oldmissioncapital.com': 'oldmissioncapital',
    'careers.appian.com': 'appian',
    'www.akunacapital.com': 'akunacapital',
    'akunacapital.com': 'akunacapital',
    'careers.roblox.com': 'roblox',
    'careers.duolingo.com': 'duolingo',
    'careers.withwaymo.com': 'waymo',
    'block.xyz': 'block',
    'www.esri.com': 'esri',
    'www.pathai.com': 'pathai',
}

def _gh_board_and_id(url):
                                                                         
    m = re.search(r'(?:job-boards|boards)\.greenhouse\.io/([^/]+)/jobs/(\d+)', url)
    if m:
        return m.group(1), m.group(2)
    m = re.search(r'[?&#]gh_jid=(\d+)', url)
    if m:
        return None, None
    return None, None

def check_greenhouse(url):
                                                                                 
    board, job_id = _gh_board_and_id(url)
    if not board or not job_id:
        return None
    return _gh_api_check(board, job_id)

def _gh_api_check(board, job_id):
    api = f'https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}'
    try:
        r = requests.get(api, timeout=10, headers=HEADERS)
        if r.status_code == 200:
            return True
        if r.status_code == 404:
            return False
    except Exception:
        pass
    return None

def load_greenhouse_boards():
                                                                  
    boards = {}
    section = None
    cur = None
    for line in Path('companies.yml').read_text().splitlines():
        if line.startswith('greenhouse:'):
            section = 'greenhouse'
            continue
        if line.endswith(':') and not line.startswith(' '):
            section = None
        if section != 'greenhouse':
            continue
        m = re.match(r'- name: (.+)', line)
        if m:
            cur = m.group(1).strip()
        if cur and line.strip().startswith('slug:'):
            boards[cur] = line.split('slug:', 1)[1].strip()
    return boards

def check_greenhouse_gh_jid(url, company=None, gh_boards=None):
                                                              
    m = re.search(r'[?&#]gh_jid=(\d+)', url)
    if not m:
        return None
    job_id = m.group(1)
    board = _gh_board_for_url(url, company, gh_boards)
    if board:
        return _gh_api_check(board, job_id)
    return None

def _gh_board_for_url(url, company=None, gh_boards=None):
    host = re.search(r'https?://([^/]+)', url)
    if not host:
        return None
    board = GH_HOST_BOARD.get(host.group(1).lower())
    if not board and gh_boards and company:
        board = gh_boards.get(company)
    return board

def check_greenhouse_careers_jobs(url, company=None, gh_boards=None):
                                                                       
    m = re.search(r'://([^/]+)/jobs/(\d+)', url)
    if not m:
        return None
    host, job_id = m.group(1).lower(), m.group(2)
    board = GH_HOST_BOARD.get(host) or (
        gh_boards.get(company) if gh_boards and company else None
    )
    if board:
        return _gh_api_check(board, job_id)
    return None

def check_smartrecruiters(url):
                                                                                  
    m = re.search(r'jobs\.smartrecruiters\.com/([^/]+)/(\d+)', url)
    if not m:
        return None
    company, job_id = m.group(1), m.group(2)
    api = f'https://api.smartrecruiters.com/v1/companies/{company}/postings/{job_id}'
    try:
        r = requests.get(api, timeout=10, headers=HEADERS)
        if r.status_code == 200:
            data = r.json()
                                                                   
            if data.get('active') is False:
                return False
            return True
        if r.status_code in (404, 410):
            return False
    except Exception:
        pass
    return None

def _lever_company_and_id(url):
                                                         
    m = re.search(r'jobs(?:\.eu)?\.lever\.co/([^/]+)/([a-f0-9-]{36})', url)
    if m:
        return m.group(1), m.group(2)
    return None, None

def check_lever(url):
                                                                
    company, posting_id = _lever_company_and_id(url)
    if not company or not posting_id:
        return None
    api = f'https://api.lever.co/v0/postings/{company}/{posting_id}'
    try:
        r = requests.get(api, timeout=10, headers=HEADERS)
        if r.status_code == 200:
            data = r.json()
            if data and data.get('id'):
                return True
            return False
        if r.status_code == 404:
            return False
    except Exception:
        pass
    return None

def _ashby_job_id(url):
                                                  
    m = re.search(
        r'jobs\.ashbyhq\.com/[^/]+/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})',
        url, re.I,
    )
    return m.group(1) if m else None

def check_ashby(url):
\
\
\
\
       
    try:
        r = requests.get(url, timeout=12, allow_redirects=True, headers=HEADERS)
        if r.status_code == 404:
            return False
        if r.status_code == 200:
            body = r.text.lower()
            for phrase in [
                'this role is no longer accepting applications',
                'this role is closed',
                'job not found',
                'position is no longer available',
            ] + SOFT_404_PHRASES:
                if phrase in body:
                    print(f'    soft-404 detected: "{phrase}"')
                    return False
            return True
    except Exception as e:
        print(f'    ashby check error: {e}')
    return None

def _apple_job_id(url):
                                                            
    m = re.search(r'/details/(\d+)', url)
    return m.group(1) if m else None

def check_apple(url):
\
\
\
\
       
    job_id = _apple_job_id(url)
    if job_id:
        api = f'https://jobs.apple.com/api/role/search?id={job_id}&lang=en-us'
        try:
            r = requests.get(api, timeout=15, headers=HEADERS)
            if r.status_code == 200:
                results = r.json().get('searchResults', None)
                if results is not None:
                    return len(results) > 0 if results else False
            if r.status_code in (404, 410):
                return False
        except Exception as e:
            print(f'    apple api error: {e}')

    try:
        r = requests.get(url, timeout=15, allow_redirects=True, headers=HEADERS)
        if r.status_code in (404, 410):
            return False
        if r.status_code == 200:
            body = r.text.lower()
            for phrase in SOFT_404_PHRASES:
                if phrase in body:
                    print(f'    apple soft-404 detected: "{phrase}"')
                    return False
            if job_id and job_id in r.text:
                return True
    except Exception as e:
        print(f'    apple html error: {e}')
    return None

def _meta_job_id(url):
    m = re.search(r'/jobs/(\d+)', url)
    return m.group(1) if m else None

def check_meta(url):
\
\
\
\
       
    job_id = _meta_job_id(url)
    if job_id:
        api = 'https://www.metacareers.com/graphql'
        payload = {
            'fb_api_caller_class': 'RelayModern',
            'variables': json.dumps({'job_id': job_id}),
            'doc_id': '7823148984374496',
        }
        try:
            r = requests.post(api, data=payload, timeout=12, headers={
                **HEADERS,
                'Content-Type': 'application/x-www-form-urlencoded',
                'x-fb-friendly-name': 'CareersJobDetailQuery',
            })
            if r.status_code == 200 and r.text.strip().startswith('{'):
                node = r.json().get('data', {}).get('job_posting', None)
                if node is None:
                    return False
                if node.get('id'):
                    return True
        except Exception as e:
            print(f'    meta api error: {e}')

    try:
        r = requests.get(url, timeout=12, allow_redirects=True, headers={
            **HEADERS,
            'Accept-Language': 'en-US,en;q=0.9',
        })
        if r.status_code in (404, 410):
            return False
        if r.status_code >= 400:
            print(f'    meta blocked (HTTP {r.status_code}) — skipping')
            return None
        body = r.text.lower()
        for phrase in SOFT_404_PHRASES + ['does not exist', "doesn't exist"]:
            if phrase in body:
                print(f'    meta soft-404 detected: "{phrase}"')
                return False
        if job_id and job_id in r.text:
            return True
    except Exception as e:
        print(f'    meta html error: {e}')
    return None

CITADEL_SOFT_404_PHRASES = [
    'this position is no longer available',
    'job is no longer available',
    'this role is no longer',
    'position has been filled',
    'application is closed',
    'page not found',
    '404',
]

def check_citadel(url):
                                                                            
    try:
        r = requests.get(url, timeout=15, allow_redirects=True, headers={
            **HEADERS,
            'Accept': 'text/html,application/xhtml+xml',
            'Accept-Language': 'en-US,en;q=0.9',
        })
        if r.status_code in (404, 410):
            return False
        if r.status_code == 200:
            body = r.text.lower()
            for phrase in CITADEL_SOFT_404_PHRASES:
                if phrase in body:
                    print(f'    soft-404 detected: "{phrase}"')
                    return False
            return True
    except Exception as e:
        print(f'    citadel check error: {e}')
    return None

def check_http_and_content(url):
\
\
\
       
    try:
        r = requests.get(url, timeout=12, allow_redirects=True, headers=HEADERS)
    except Exception as e:
        print(f'    request error: {e}')
        return None

    if is_transient(r.status_code):
        print(f'    HTTP {r.status_code}, leaving as is')
        return None
    if r.status_code >= 400:
        return False

    body = r.text.lower()
    for phrase in SOFT_404_PHRASES:
        if phrase in body:
            print(f'    soft-404 detected: "{phrase}"')
            return False

    return True

def load_workday_boards():
    company_board = {}
    tenant_board = {}
    cur = None
    section = None
    tenant = None
    for line in Path('companies.yml').read_text().splitlines():
        if line.startswith('workday:'):
            section = 'workday'
            continue
        if line.endswith(':') and not line.startswith(' '):
            section = None
        if section != 'workday':
            continue
        m = re.match(r'- name: (.+)', line)
        if m:
            cur = m.group(1).strip()
        if cur and line.strip().startswith('tenant:'):
            tenant = line.split('tenant:', 1)[1].strip()
        if cur and line.strip().startswith('board:'):
            board = line.split('board:', 1)[1].strip()
            company_board[cur] = board
            if tenant:
                tenant_board[tenant] = board
    return company_board, tenant_board

def is_truncated_workday_url(url):
    if 'myworkdayjobs.com' not in url or '/job/' not in url:
        return False
    path = url.split('?', 1)[0]
    if path.endswith('/job/') or path.endswith('/job'):
        return True
    last_segment = path.rstrip('/').rsplit('/', 1)[-1]
    return not re.search(r'_[A-Za-z0-9]+$', last_segment)

def fix_workday_url(url, company_board, tenant_board, company=None):
    m = WD_BARE.match(url)
    if not m:
        return url
    base, tenant = m.group(1), m.group(2)
    board = company_board.get(company or '') or tenant_board.get(tenant)
    if not board:
        return url
    return url.replace(f'{base}/job/', f'{base}/{board}/job/')

def is_skipped(url):
    for domain in SKIP_ALL_DOMAINS:
        if domain in url:
            return True
    return False

def _needs_playwright(url):
    return any(d in url for d in JS_RENDERED_DOMAINS)

def resolve_url(url, company_board, tenant_board, company=None, gh_boards=None, pw=None):
\
\
\
\
\
       
    if is_skipped(url):
        return url, True

    if is_truncated_workday_url(url):
        print(f'    TRUNCATED Workday URL (missing requisition id): {url}')
        return url, False

    result = check_smartrecruiters(url)
    if result is True:
        return url, True
    if result is False:
        return url, False

    if 'greenhouse.io' in url:
        result = check_greenhouse(url)
        if result is True:
            return url, True
        if result is False:
            return url, False
    result = check_greenhouse_gh_jid(url, company, gh_boards)
    if result is True:
        return url, True
    if result is False:
        return url, False
    result = check_greenhouse_careers_jobs(url, company, gh_boards)
    if result is True:
        return url, True
    if result is False:
        return url, False

    if 'lever.co' in url:
        result = check_lever(url)
        if result is True:
            return url, True
        if result is False:
            return url, False

    if 'ashbyhq.com' in url:
        result = check_ashby(url)
        if result is True:
            return url, True
        if result is False:
            return url, False

    if 'jobs.apple.com' in url:
        result = check_apple(url)
        if result is True:
            return url, True
        if result is False:
            return url, False

    if 'citadelsecurities.com' in url:
        result = check_citadel(url)
        if result is True:
            return url, True
        if result is False:
            return url, False

    if pw and _needs_playwright(url):
        fixed = fix_workday_url(url, company_board, tenant_board, company)
        target = fixed if fixed != url else url
        result = pw.check(target)
        if result is True:
            if target != url:
                print(f'    FIXED (board injection): {target}')
            return target, True
        if result is False:
            return url, False

    result = check_http_and_content(url)
    if result is False:
        fixed = fix_workday_url(url, company_board, tenant_board, company)
        if fixed != url:
            fixed_result = check_http_and_content(fixed)
            if fixed_result is True:
                print(f'    FIXED (board injection): {fixed}')
                return fixed, True
        return url, False
    if result is True:
        return url, True

    if pw:
        result = pw.check(url)
        if result is True:
            return url, True
        if result is False:
            return url, False

    return url, None

LINK_CHECK_WORKERS = int(os.environ.get('LINK_CHECK_WORKERS', '16'))


class _DeferredBrowser:
    """Stand-in for PlaywrightChecker that only records it was asked to check."""

    def __init__(self):
        self.used = False

    def check(self, url, timeout=20000):
        self.used = True
        return None


def mark_listing_closed(entry):
                                                                                   
    entry['url'] = ''

def main():
    unverified = set()
    company_board, tenant_board = load_workday_boards()
    gh_boards = load_greenhouse_boards()

    listings_file = Path('listings.json')
    with open(listings_file) as f:
        listings = json.load(f)

    initial_count = len(listings)

    live = [e for e in listings if e.get('url', '').strip()]
    print(f'Checking {len(live)} live URL(s)')

    pw = PlaywrightChecker()
    pw_available = pw.start()
    if pw_available:
        print('  Playwright available — JS-rendered pages will be fully checked')
    else:
        print('  Playwright unavailable — JS-rendered pages checked via requests only')

    dead_count = 0
    fixed_count = 0

    def apply_result(entry, resolved, alive):
        nonlocal dead_count, fixed_count
        url = entry['url']
        if alive is None:
            unverified.add(url)
        elif not alive:
            print(f'  DEAD: {entry.get("company")} — {entry["role"][:50]} — {url}')
            mark_listing_closed(entry)
            dead_count += 1
        elif resolved != url:
            print(f'  FIXED: {entry.get("company")} — {resolved[:70]}')
            entry['url'] = resolved
            fixed_count += 1

    def check_without_browser(entry):
        deferred = _DeferredBrowser()
        resolved, alive = resolve_url(
            entry['url'], company_board, tenant_board, entry.get('company'), gh_boards,
            pw=deferred if pw_available else None,
        )
        return entry, resolved, alive, deferred.used

    try:
        needs_browser = []
        with ThreadPoolExecutor(max_workers=LINK_CHECK_WORKERS) as executor:
            for i, (entry, resolved, alive, used_browser) in enumerate(
                executor.map(check_without_browser, live), 1,
            ):
                if i % 200 == 0 or i == 1:
                    print(f'  Progress: {i}/{len(live)}')
                if used_browser:
                    needs_browser.append(entry)
                else:
                    apply_result(entry, resolved, alive)

        if needs_browser:
            print(f'  Re-checking {len(needs_browser)} JS-rendered URL(s) with Playwright')
        for entry in needs_browser:
            resolved, alive = resolve_url(
                entry['url'], company_board, tenant_board, entry.get('company'), gh_boards,
                pw=pw,
            )
            apply_result(entry, resolved, alive)
            time.sleep(0.15)
    finally:
        pw.stop()

    Path('.github/data/unverified.json').write_text(json.dumps(sorted(unverified), indent=2) + '\n')
    if dead_count or fixed_count:
        if len(listings) != initial_count:
            raise SystemExit(
                f'Refusing to write: listing count changed '
                f'{initial_count} -> {len(listings)} (only url may change)',
            )
        tmp = listings_file.with_suffix('.tmp')
        with open(tmp, 'w') as f:
            json.dump(listings, f, indent=2, ensure_ascii=False)
            f.write('\n')
        tmp.replace(listings_file)
        print(f'\nMarked {dead_count} dead, fixed {fixed_count} URL(s)')
        result = subprocess.run(
            ['python3', '.github/scripts/rebuild_readme.py'],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            print(f'rebuild_readme.py failed: {result.stderr[:300]}')
        else:
            print(result.stdout.strip())
    else:
        print('\nNo confirmed closures or URL changes')

if __name__ == '__main__':
    main()
