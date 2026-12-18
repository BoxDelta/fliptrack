// FlipTrack lead feeds: turn a Kijiji or Craigslist saved-search alert email into leads.
//
// parseAlert({ from, subject, html, text }) -> [{ title, price, city, url, source }]
//
// It doesn't depend on one exact email layout: it finds every link to an ad (unwrapping click-tracking
// redirects), groups the links that point at the same ad, and reads the title, price and city from the
// text between that ad's first link and the next ad. When an email layout changes, add the new email to
// tests/feeds/fixtures/ and fix the rules here; tests/test_ft_feeds.py runs the tests.
//
// Plain JavaScript with no imports, so the n8n Code node can run this file as-is
// (app/fliptrack/feeds/build_workflow.py pastes it into the workflow).

const AD_URL = [
  { source: 'Kijiji', re: /^https?:\/\/(?:www\.)?kijiji\.ca\/v-[^?#]*?\/\d{6,}(?=[/?#]|$)/i },
  { source: 'Kijiji', re: /^https?:\/\/(?:www\.)?kijiji\.ca\/v-view-details\.html\?(?:[^#]*&)?adId=(\d+)/i, id: true },
  { source: 'Craigslist', re: /^https?:\/\/[a-z0-9-]+\.craigslist\.org\/(?:[a-z0-9_-]+\/)*\d{6,}\.html/i },
  { source: 'Craigslist', re: /^https?:\/\/www\.craigslist\.org\/view\/d\/[a-z0-9-]+\/[A-Za-z0-9]{10,}(?=[/?#]|$)/i },
];
const GENERIC = /^(?:view|view ad|see ad|view listing|see listing|open|details|more|more details|read more|image|photo|\d+ photos?|new|featured|top ad)$/i;
const PRICE = /(?:\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{2}))?|(\d{1,3}(?:[ ,]\d{3})+|\d+)(?:[.,](\d{2}))?\s*\$)/;
const FREE = /^(?:free|gratuit)$/i;

function decodeEntities(s) {
  return String(s || '')
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCodePoint(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCodePoint(parseInt(d, 10)))
    .replace(/&nbsp;/g, ' ').replace(/&quot;/g, '"').replace(/&apos;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&');
}

function htmlToLines(html) {
  const s = String(html || '')
    .replace(/<(head|style|script|title)\b[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/(?:p|div|td|th|tr|li|h[1-6]|table|section|span)>/gi, '\n')
    .replace(/<[^>]+>/g, ' ');
  return decodeEntities(s).split('\n').map((l) => l.replace(/[\s​­]+/g, ' ').trim()).filter(Boolean);
}

function stripTags(html) {
  return decodeEntities(String(html || '').replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
}

// The ad a link points at, as { url, source }, or null. Follows URL-encoded targets in tracking redirects.
function adOf(href) {
  let u = decodeEntities(String(href || '').trim());
  for (let hop = 0; hop < 4 && u; hop++) {
    for (const a of AD_URL) {
      const m = u.match(a.re);
      if (m) return { url: a.id ? `https://www.kijiji.ca/v-view-details.html?adId=${m[1]}` : m[0], source: a.source };
    }
    const inner = u.match(/[?&#=/](https?(?::|%3A)(?:\/\/|%2F%2F)[^&\s"']+)/i);
    if (!inner) return null;
    try { u = decodeURIComponent(inner[1]); } catch (e) { u = inner[1]; }
  }
  return null;
}

function priceIn(lines) {
  for (const line of lines) {
    if (FREE.test(line)) return 0;
    const m = line.match(PRICE);
    if (m) {
      const whole = (m[1] || m[3]).replace(/[ ,]/g, '');
      const cents = m[2] || m[4];
      const v = Number(whole + (cents ? '.' + cents : ''));
      if (v >= 0 && v <= 100000) return v;
    }
  }
  return null;
}

function titleCase(s) {
  return s.replace(/\b([a-z])([a-z']*)/g, (_, a, b) => a.toUpperCase() + b);
}

// Kijiji's URL carries the area: /v-graphics-card/city-of-toronto/… -> "Toronto".
function kijijiCity(url) {
  const m = url.match(/kijiji\.ca\/v-[^/]+\/([a-z0-9-]+)\/[^/]+\/\d+/i);
  if (!m) return null;
  const slug = m[1].toLowerCase().replace(/^city-of-/, '').replace(/-(?:peel-|york-|halton-|durham-)?region$/, '').replace(/-area$/, '');
  return titleCase(slug.replace(/-/g, ' ')) || null;
}

function craigslistCity(url, lines) {
  for (const line of lines) {
    const m = line.match(/\(([^()$\d][^()]{1,40})\)\s*$/) || line.match(/^\(([^()$\d][^()]{1,40})\)/);
    if (m) return titleCase(m[1].trim().toLowerCase());
  }
  const sub = url.match(/^https?:\/\/([a-z0-9-]+)\.craigslist\.org/i);
  return sub && sub[1].toLowerCase() !== 'www' ? titleCase(sub[1].toLowerCase()) : null;
}

function pickTitle(texts, lines) {
  const ok = (t) => t && t.length >= 3 && !GENERIC.test(t) && !FREE.test(t) && !/^https?:/i.test(t)
    && !/^[-\u2013(]*\s*\$?\s*[\d,.]+\s*\$?\s*\)?\s*(?:\([^()]*\))?$/.test(t);
  const fromLinks = texts.filter(ok).sort((a, b) => b.length - a.length)[0];
  return fromLinks || lines.find(ok) || '';
}

// "Corsair 16GB DDR4 - $45 (Richmond)" -> "Corsair 16GB DDR4" (price and place are read separately).
function cleanTitle(t) {
  return t.replace(/\s*[-\u2013\u00b7|]?\s*(?:\$\s*[\d,]+(?:\.\d{2})?|[\d,]+(?:\.\d{2})?\s*\$)\s*(?:\([^()]*\))?\s*$/, '').trim() || t;
}

function leadFrom(ad, texts, lines) {
  const title = pickTitle(texts, lines).slice(0, 500);
  if (!title) return null;
  const after = lines.slice(0, 12);
  const city = ad.source === 'Kijiji' ? kijijiCity(ad.url) : craigslistCity(ad.url, after);
  return { title, price: priceIn(after.filter((l) => l !== title)), city, url: ad.url, source: ad.source };
}

function fromHtml(html) {
  const anchors = [];
  const re = /<a\b[^>]*?\bhref\s*=\s*("([^"]*)"|'([^']*)')[^>]*>([\s\S]*?)<\/a>/gi;
  let m;
  while ((m = re.exec(html))) {
    const ad = adOf(m[2] !== undefined ? m[2] : m[3]);
    if (ad) anchors.push({ ad, start: m.index, end: re.lastIndex, text: stripTags(m[4]) });
  }
  const order = [];
  const groups = new Map();
  for (const a of anchors) {
    if (!groups.has(a.ad.url)) { groups.set(a.ad.url, { ad: a.ad, start: a.start, texts: [] }); order.push(a.ad.url); }
    groups.get(a.ad.url).texts.push(a.text);
  }
  return order.map((url, i) => {
    const g = groups.get(url);
    const end = i + 1 < order.length ? groups.get(order[i + 1]).start : Math.min(html.length, g.start + 6000);
    return leadFrom(g.ad, g.texts, htmlToLines(html.slice(g.start, end)));
  }).filter(Boolean);
}

function fromText(text) {
  const lines = String(text || '').split(/\r?\n/).map((l) => l.trim());
  const out = [];
  const seen = new Set();
  lines.forEach((line, i) => {
    for (const raw of line.match(/https?:\/\/\S+/g) || []) {
      const ad = adOf(raw.replace(/[>)\].,]+$/, ''));
      if (!ad || seen.has(ad.url)) continue;
      seen.add(ad.url);
      const before = lines.slice(Math.max(0, i - 3), i).filter(Boolean).reverse();
      const rest = line.replace(raw, '').trim();
      const near = [rest, ...before, ...lines.slice(i + 1, i + 3)].filter(Boolean);
      const rawTitle = pickTitle([rest].filter(Boolean), before);
      if (!rawTitle) continue;
      const title = cleanTitle(rawTitle);
      const lead = { title: title.slice(0, 500), price: priceIn([rawTitle !== title ? rawTitle : '', ...near.filter((l) => l !== rawTitle)].filter(Boolean)),
                     city: ad.source === 'Kijiji' ? kijijiCity(ad.url) : craigslistCity(ad.url, near), url: ad.url, source: ad.source };
      out.push(lead);
    }
  });
  return out;
}

// Kijiji's alert emails hide each ad behind an opaque tracking link; only the redirect says which ad it is.
// Looks up the "View Listing" links (never footer links such as unsubscribe) with locate(url) -> Location,
// and puts the ad's address on that link and on the picture link before it, which starts the ad's block.
async function unwrapKijiji(html, locate) {
  const re = /(<a\b[^>]*?\bhref\s*=\s*")([^"]*)("[^>]*>)([\s\S]*?)<\/a>/gi;
  const links = [...String(html || '').matchAll(re)].map((m) => ({ at: m.index + m[1].length, href: m[2], text: stripTags(m[4]) }));
  const edits = [];
  let picture = null;
  for (const l of links) {
    if (!/^https:\/\/email\.search\.kijiji\.ca\/c\//i.test(l.href)) continue;
    if (!l.text) { picture = l; continue; }
    if (!/^view listing$/i.test(l.text)) continue;
    const to = await locate(decodeEntities(l.href));
    if (!adOf(to)) throw new Error('A Kijiji "View Listing" link did not lead to an ad; the email is left unread.');
    for (const x of [picture, l]) if (x) edits.push({ ...x, to });
    picture = null;
  }
  return edits.reverse().reduce((s, e) => s.slice(0, e.at) + e.to.replace(/"/g, '%22') + s.slice(e.at + e.href.length), String(html || ''));
}

function parseAlert(email) {
  const e = email || {};
  if (/@marketing\.kijiji\.ca\b/i.test(e.from || '')) return []; // promotions, not saved-search results
  const html = String(e.html || '');
  const leads = html.trim() ? fromHtml(html) : [];
  const all = leads.length ? leads : fromText(e.text || '');
  const seen = new Set();
  return all.filter((l) => !seen.has(l.url) && seen.add(l.url));
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { parseAlert, unwrapKijiji, adOf, kijijiCity, priceIn, htmlToLines };
}
