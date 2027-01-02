import { readFileSync, writeFileSync } from 'node:fs';

const site = 'https://2027techjobs.aprameyakannan.com';
const title = '2027 Tech Jobs';
const categories = ['summer', 'offcycle', 'newgrad'];
const today = new Date().toISOString().slice(0, 10);
const listings = JSON.parse(readFileSync('../listings.json', 'utf8'))
  .filter(row => /^https?:\/\//i.test(row.url) && /^\d{4}-\d{2}-\d{2}$/.test(row.date_added))
  .sort((a, b) => b.date_added.localeCompare(a.date_added));

function xml(value) {
  return value.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '')
    .replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
}

const links = [];
for (const category of ['', ...categories]) {
  const file = category ? 'feed-' + category.toLowerCase() + '.xml' : 'feed.xml';
  const label = category ? title + ' / ' + category : title;
  const url = site + '/' + file;
  const rows = listings.filter(row => !category || row.type === category);
  const entries = new Map();
  for (const row of rows) {
    if (entries.has(row.url)) continue;
    const href = xml(row.url);
    entries.set(row.url, `  <entry>
    <id>${href}</id><link href="${href}"/>
    <title>${xml(row.company + ' — ' + row.role)}</title>
    <summary>${xml(row.location || 'Location unavailable')}</summary>
    <updated>${row.date_added}T00:00:00Z</updated>
  </entry>`);
    if (entries.size === 100) break;
  }
  writeFileSync('out/' + file, `<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <id>${url}</id><title>${label}</title><author><name>${title}</name></author>
  <link rel="self" href="${url}"/><link href="${site}/"/>
  <updated>${rows[0]?.date_added || today}T00:00:00Z</updated>
${[...entries.values()].join('\n')}
</feed>
`);
  links.push(`- [${label}](${url})`);
}

writeFileSync('out/llms.txt', `# ${title}

> Listings by date added. Check the linked posting for current availability and eligibility.

## Feeds

${links.join('\n')}
`);
