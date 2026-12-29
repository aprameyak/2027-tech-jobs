## Description

<!-- Briefly describe what this PR changes. Examples:
  - Add [Company] [Role] to Summer 2027 internships
  - Mark [Company] [Role] as closed
  - Fix broken apply link for [Company]
  - Remove expired listings from Fall 2027
-->

---

## Type of Change

- [ ] Add new job listing(s)
- [ ] Mark role(s) as closed
- [ ] Fix broken link(s)
- [ ] Remove expired listing(s)
- [ ] Update documentation
- [ ] Other (describe below)

---

## Checklist

### Formatting

Edit `listings.json`, then run `python3 .github/scripts/rebuild_readme.py`. Do not edit table rows by hand. The script produces these columns, in this order:

| Listing type (file) | Column order |
|---------------------|--------------|
| Summer (`SUMMER.md`) | `Company \| Role \| Location \| Education \| Application/Link \| Date Added` |
| Off-Cycle (`OFFCYCLE.md`) | `Company \| Role \| Location \| Season / Term \| Education \| Application/Link \| Date Added` |
| New Grad (`NEWGRAD.md`) | `Company \| Role \| Location \| Grad Date \| Education \| Application/Link \| Date Added` |

- [ ] `company` and `role` are plain text (no hyperlinks, no flag emoji)
- [ ] `url` is the raw application URL (no Markdown or HTML around it), or `""` if the role is closed
- [ ] `date_added` is in `YYYY-MM-DD` format (e.g. `2027-01-05`)
- [ ] `sponsorship` and `citizenship` are set (the script adds 🛂 / 🇺🇸 to the company name)
- [ ] I rebuilt the tables with the script and did not edit rows by hand

### Scope
- [ ] The role is in the **United States, Canada, or is Remote** — no international-only roles

### Links
- [ ] The apply link goes directly to the job posting (not just the careers homepage)
- [ ] The posting is publicly accessible without requiring a login

### Duplicates & Order
- [ ] I checked that this listing does not already exist in `listings.json`
- [ ] I ran `python3 .github/scripts/validate_listings.py` (the rebuild script sorts rows, newest first)

---

## Notes for Reviewer

<!-- Anything else the reviewer should know? Leave blank if not applicable. -->
