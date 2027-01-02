import fs from 'fs';
import path from 'path';

export interface Listing {
  company: string;
  role: string;
  location: string;
  type: 'summer' | 'offcycle' | 'newgrad';
  season: string;
  education: string;
  url: string;
  sponsorship: string;
  sponsorship_note?: string;
  citizenship: string;
  date_added: string;
  grad_date?: string;
}

export interface ProcessedRow {
  unverified: boolean;
  sponsorshipNote?: string;
  companyDisplay: string;
  role: string;
  location: string;
  locations: string[];
  type: 'summer' | 'offcycle' | 'newgrad';
  season: string;
  education: string;
  url: string;
  dateFormatted: string;
  gradDate: string;
  isGrouped: boolean;
}

export interface ListingsData {
  activity: { day: string; count: number }[];
  summer: ProcessedRow[];
  offcycle: ProcessedRow[];
  newgrad: ProcessedRow[];
  counts: { summer: number; offcycle: number; newgrad: number };
}

function companySortKey(name: string): string {
  return name.replace(/[\u{1F000}-\u{1FFFF}\u2600-\u26FF\u2700-\u27BF]/gu, '').trim().toLowerCase();
}

function formatCompany(entry: Listing): string {
  let name = entry.company.trim();
  const sponsorship = (entry.sponsorship || '').toLowerCase();
  const citizenship = (entry.citizenship || '').toLowerCase();
  if (sponsorship.includes('not') || sponsorship.includes('no —') || sponsorship === 'no') {
    name += ' 🛂';
  }
  if (citizenship.includes('yes —') || citizenship === 'yes') {
    name += ' 🇺🇸';
  }
  return name;
}

function formatDate(dateAdded: string): string {
  try {
    const [year, month, day] = dateAdded.split('-').map(Number);
    const dt = new Date(year, month - 1, day);
    return dt.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  } catch {
    return dateAdded;
  }
}

export function getListings(): Listing[] {
  const listingsPath =
    process.env.LISTINGS_PATH ||
    path.join(/* turbopackIgnore: true */ process.cwd(), '..', 'listings.json');
  const raw = fs.readFileSync(listingsPath, 'utf-8');
  return JSON.parse(raw) as Listing[];
}

function processTable(
  listings: Listing[],
  type: 'summer' | 'offcycle' | 'newgrad'
): ProcessedRow[] {
  const report = path.resolve(process.cwd(), '..', '.github/data/unverified.json');
  const unverified = new Set<string>(fs.existsSync(report) ? JSON.parse(fs.readFileSync(report, 'utf8')) : []);
  const filtered = listings.filter((e) => e.type === type && e.url);

  const sorted = [...filtered].sort((a, b) => {
    const aClosed = a.url ? 0 : 1;
    const bClosed = b.url ? 0 : 1;
    if (aClosed !== bClosed) return aClosed - bClosed;
    if (a.date_added !== b.date_added) {
      return b.date_added.localeCompare(a.date_added);
    }
    return companySortKey(a.company).localeCompare(companySortKey(b.company));
  });

  const rows: ProcessedRow[] = [];
  const groupTracker = new Set<string>();

  for (const entry of sorted) {
    const companyKey = companySortKey(entry.company);
    const groupKey = `${companyKey}__${entry.date_added}`;
    const isGrouped = groupTracker.has(groupKey);
    const companyDisplay = isGrouped ? '↳' : formatCompany(entry);
    groupTracker.add(groupKey);

    const rawLocations = entry.location
      .split(';')
      .map((l) => l.trim())
      .filter(Boolean);

    rows.push({
      companyDisplay,
      role: entry.role.trim(),
      location: entry.location.trim(),
      locations: rawLocations,
      type: entry.type,
      season: (entry.season || '').trim(),
      education: (entry.education || 'Undergrad').trim(),
      url: (entry.url || '').trim(),
      unverified: unverified.has(entry.url),
      sponsorshipNote: entry.sponsorship_note,
      dateFormatted: formatDate(entry.date_added),
      gradDate: (entry.grad_date || '').trim(),
      isGrouped,
    });
  }

  return rows;
}

export function getAllListingsData(): ListingsData {
  const listings = getListings();
  const summer = processTable(listings, 'summer');
  const offcycle = processTable(listings, 'offcycle');
  const newgrad = processTable(listings, 'newgrad');
  const totals = new Map<string, number>();
  for (const { date_added } of listings) {
    totals.set(date_added, (totals.get(date_added) ?? 0) + 1);
  }
  const now = Date.now();
  const activity = Array.from({ length: 14 }, (_, index) => {
    const day = new Date(now - (13 - index) * 86400000).toISOString().slice(0, 10);
    return { day, count: totals.get(day) ?? 0 };
  });
  return {
    activity,
    summer,
    offcycle,
    newgrad,
    counts: {
      summer: summer.length,
      offcycle: offcycle.length,
      newgrad: newgrad.length,
    },
  };
}
