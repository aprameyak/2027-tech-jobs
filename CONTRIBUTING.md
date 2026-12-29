# Contributing to 2027 Tech Jobs

Thank you for helping keep this list accurate and up to date!

---

## Ways to Contribute

| Action | How |
|--------|-----|
| Add a new job listing | Submit an issue or open a pull request |
| Mark a role as closed | Set `"url": ""` in `listings.json` and rebuild — row stays in `listings.json` (so it isn't re-added) but is hidden from the tables and site |
| Fix a broken link | Open a PR with the corrected URL |
| Remove a listing entirely | Only for out-of-scope or duplicate entries — **not** for closed roles |

---

## Adding a Job Listing

### Canonical source: `listings.json`

All listings live in `listings.json`. The job tables in `SUMMER.md`, `OFFCYCLE.md`, and `NEWGRAD.md` are **always rebuilt** from that file — never edit table rows in those files (or the README) directly.

After editing `listings.json`, rebuild the tables:

```bash
python3 .github/scripts/rebuild_readme.py
```

The README index links to those three files (GitHub truncates giant single-file READMEs, which broke in-page anchors).
### Required fields

Each entry in `listings.json` must include:

| Field | Description |
|-------|-------------|
| `company` | Plain company name (no URL) |
| `role` | Exact job title |
| `location` | `City, ST` or `City, Province` (e.g. `San Francisco, CA`, `Toronto, ON`). Multiple: semicolon-separated (`New York, NY; Chicago, IL`). Remote: `Remote (US)` or `Remote (Canada)` |
| `type` | `summer`, `offcycle`, or `newgrad` |
| `season` | e.g. `Summer 2027`, `Fall 2026`, `Co-op`, or `2027 (New Grad — no specific season)` |
| `education` | `Undergrad`, `Masters`, `PhD`, or semicolon-separated combinations |
| `url` | Direct application link. Use `""` when closed (row is hidden from published tables) |
| `sponsorship` | `Yes — sponsorship available`, `No — does NOT offer sponsorship`, or `Unknown` |
| `citizenship` | `Yes — U.S. citizenship required`, `No`, or `Unknown` |
| `date_added` | `YYYY-MM-DD` — set once when first added; do not change on reclassify |

### Date formats

| Where | Format | Example |
|-------|--------|---------|
| `date_added` in `listings.json` (you write this) | `YYYY-MM-DD` | `2027-01-05` |
| `Date Added` column (generated) | `Mon D`, no leading zero | `Jan 5` |

### Application links

In `listings.json`, set `url` to the raw link only, with no Markdown or HTML:

```json
"url": "https://example.com/careers/jobs/12345"
```

The rebuild script formats it for you:

| Where | Generated markup |
|-------|------------------|
| `SUMMER.md`, `OFFCYCLE.md`, `NEWGRAD.md` | `[Apply](URL)` |
| `README.md` preview tables | `<a href="URL"><img src="https://i.imgur.com/u1KNU8z.png" width="118" alt="Apply"></a>` |

### Example listing and table row

Copy this entry into the array in `listings.json` and replace the values:

```json
{
  "company": "Example Corp",
  "role": "Software Engineer Intern",
  "location": "San Francisco, CA",
  "type": "summer",
  "season": "Summer 2027",
  "education": "Undergrad",
  "url": "https://example.com/careers/jobs/12345",
  "sponsorship": "Unknown",
  "citizenship": "Unknown",
  "date_added": "2027-01-05"
}
```

The rebuild script turns it into this row in `SUMMER.md`. Use it to check your output:

```markdown
| Example Corp | Software Engineer Intern | San Francisco, CA | Undergrad | [Apply](https://example.com/careers/jobs/12345) | Jan 5 |
```

`OFFCYCLE.md` adds a `Season / Term` column after `Location` (from `season`). `NEWGRAD.md` adds a `Grad Date` column there instead (from the optional `grad_date` field; blank if not set).

### Table classification

| `type` | When to use |
|--------|-------------|
| `summer` | Summer 2027 internships only |
| `offcycle` | Fall/Spring/Winter internships, co-ops, non-Summer-2027 terms, Summer 2026 still open, and Summer 2028 |
| `newgrad` | Full-time 2027 entry-level roles |

### Sponsorship flags in README

- 🛂 = company does not offer visa sponsorship
- 🇺🇸 = U.S. citizenship required

These are derived from `sponsorship` and `citizenship` fields when the README is rebuilt.

### Marking a role as closed

Set **only** `"url": ""` in `listings.json`, then rebuild the README. The row is then hidden from the published tables and the site.

**Closed listings are hidden, not deleted.** Keep the row in `listings.json` so the scraper doesn't re-add it.

**Preserve all original metadata** when closing — change nothing except `url`:

| Field | On close |
|-------|----------|
| `url` | Set to `""` |
| `date_added` | **Keep** — original add date, not the close date |
| `company`, `role`, `location`, `type`, `season`, `education` | **Keep** |
| `sponsorship`, `citizenship`, `grad_date` | **Keep** |

Do not reclassify, re-date, or move closed rows to another table. The nightly link checker (`check_links.py`) follows this rule automatically.

Only delete a row when it was added in error (duplicate, out of scope, wrong company) — not because the application closed.

---

## Scope

This repository is **exclusively for SWE/CS-adjacent roles** in the **United States, Canada, or Remote** (US/Canada).

In scope: software engineering, data/ML/AI, quant research/trading, product management, cybersecurity.

Out of scope: embedded/firmware, hardware, mechanical/electrical/civil engineering, manufacturing, sales, marketing, HR, legal, non-quant finance.

---

## Checking listings locally

From the repository root, run the [listing validator](.github/scripts/validate_listings.py) before opening a PR:

```bash
python3 .github/scripts/validate_listings.py
```

This checks local data, including duplicate URLs and mismatches between a role's season and table. It reports violations by company and role and exits with status 1 if any are found. Fix the reported entries and run it again.

### Optional live link check

The [link checker](.github/scripts/check_links.py) contacts external sites. It can clear URLs for closed roles, correct URLs and rebuild the tables. Run it in a disposable copy of the repository with your proposed changes. Use a Python environment with `requests` installed.

```bash
python3 .github/scripts/check_links.py
git diff --stat
git diff -- listings.json
```

Review each change before copying any fixes back to your branch. A listing submission does not need unrelated closures.

---

## Submitting a Pull Request

1. **Fork** this repository.
2. **Create a branch** from `main`:
   ```bash
   git checkout -b add/company-name-role
   ```
3. **Edit `listings.json`** and run `python3 .github/scripts/rebuild_readme.py`.
4. **Commit** with a descriptive message:
   ```bash
   git commit -m "Add [Company] [Role]"
   ```
5. **Open a pull request** against `main`.

---

## Opening an Issue

If you prefer not to submit a PR, [open an issue](https://github.com/aprameyak/2027-tech-jobs/issues/new/choose) using the Add Job template. A maintainer can approve it with the `approved` label, which triggers the automated add workflow.

To approve issues locally:

```bash
./approve.sh <issue_number>
```

---

Thank you for contributing!
