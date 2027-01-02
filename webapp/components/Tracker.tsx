import { useEffect, useState } from 'react';
import type { ListingsData } from '../lib/listings';

type Marks = { saved?: boolean; done?: boolean };
const key = '2027-tech-jobs:tracking:v1';

export function useTracker(rows: { url: string }[]) {
  const [marks, setMarks] = useState<Record<string, Marks>>({});
  const [fresh, setFresh] = useState<Set<string> | null>(null);
  const [temporary, setTemporary] = useState(false);
  const [saved, setSaved] = useState(false);
  const [newOnly, setNewOnly] = useState(false);
  const [hideDone, setHideDone] = useState(false);

  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      try {
        const stored = JSON.parse(localStorage.getItem(key) || '{}');
        if (stored && typeof stored === 'object') setMarks(stored);
        const previous = JSON.parse(localStorage.getItem(key + ':seen') || 'null');
        const urls = [...new Set(rows.map(row => row.url).filter(Boolean))];
        if (Array.isArray(previous)) {
          const seen = new Set(previous);
          setFresh(new Set(urls.filter(url => !seen.has(url))));
        }
        if (urls.length) localStorage.setItem(key + ':seen', JSON.stringify(urls));
      } catch {
        setTemporary(true);
      }
    });
    return () => cancelAnimationFrame(frame);
  }, [rows]);

  function toggle(url: string, field: keyof Marks) {
    const item = marks[url];
    const next = { ...marks, [url]: { ...item, [field]: !item?.[field] } };
    if (!next[url].done && !next[url].saved) delete next[url];
    setMarks(next);
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      setTemporary(true);
    }
  }

  function matches({ url }: { url: string }) {
    return (!saved || marks[url]?.saved) && (!hideDone || !marks[url]?.done) &&
      (!newOnly || fresh?.has(url));
  }

  return { fresh, marks, toggle, matches, temporary, saved, setSaved, newOnly, setNewOnly,
    hideDone, setHideDone, filtering: saved || hideDone || newOnly };
}

type Tracker = ReturnType<typeof useTracker>;

export function ListingTools({ state, filters, activity }: { state: Tracker; filters: string; activity: ListingsData['activity'] }) {
  const [message, setMessage] = useState('');

  async function copyFilters() {
    const url = new URL(window.location.pathname, window.location.origin);
    url.hash = filters;
    try {
      await navigator.clipboard.writeText(url.href);
      setMessage('Copied');
      setTimeout(() => setMessage(''), 2000);
    } catch {
      window.prompt('Copy this link', url.href);
    }
  }

  return (
    <div className="flex flex-wrap gap-4 border-b border-gray-200 px-4 py-3 text-sm text-gray-700">
      <label><input type="checkbox" disabled={!state.fresh} checked={state.newOnly} onChange={e => state.setNewOnly(e.target.checked)} /> New since last visit</label>
      <label><input type="checkbox" checked={state.saved} onChange={e => state.setSaved(e.target.checked)} /> Saved only</label>
      <label><input type="checkbox" checked={state.hideDone} onChange={e => state.setHideDone(e.target.checked)} /> Hide applied roles</label>
      <button type="button" className="text-blue-700 hover:underline" onClick={copyFilters} aria-live="polite">
        {message || 'Copy search link'}
      </button>
      <details>
        <summary className="cursor-pointer text-blue-700">Activity and feeds</summary>
        <div className="mt-2 text-xs">
          <p className="mb-2">Listings added by day (UTC)</p>
          {activity.map(({ day, count }) => (
            <div key={day} className="flex items-center gap-2">
              <time dateTime={day}>{day}</time>
              <meter value={count} max={Math.max(1, ...activity.map(item => item.count))} aria-label={day} />
              {count}
            </div>
          ))}
          <p className="mt-2">Subscribe with a feed reader</p>
          <a className="mr-2 text-blue-700 underline" href="/feed.xml">All</a>
          <a className="mr-2 text-blue-700 underline" href="/feed-summer.xml">Summer</a>
          <a className="mr-2 text-blue-700 underline" href="/feed-offcycle.xml">Off-cycle</a>
          <a className="mr-2 text-blue-700 underline" href="/feed-newgrad.xml">New grad</a>
        </div>
      </details>
      <a href="https://github.com/aprameyak/2027-tech-jobs/issues/new/choose" className="text-blue-700 hover:underline">Report or suggest a listing</a>
      <span className="text-xs text-gray-500">{state.temporary ? 'Storage unavailable. Changes may not persist.' : 'Tracking stays in this browser.'}</span>
    </div>
  );
}

export function ListingActions({ state, url, title }: { state: Tracker; url: string; title: string }) {
  if (!url) return null;
  const item = state.marks[url];
  return (
    <div className="mt-1 flex gap-3 text-xs text-gray-600" role="group" aria-label={title}>
      <button type="button" className="py-1 hover:underline aria-pressed:font-bold aria-pressed:text-blue-700"
        aria-pressed={!!item?.saved} onClick={() => state.toggle(url, 'saved')}>{item?.saved ? 'Saved' : 'Save'}</button>
      <label className="flex items-center gap-1"><input type="checkbox" checked={!!item?.done}
        onChange={() => state.toggle(url, 'done')} /> Applied</label>
    </div>
  );
}
