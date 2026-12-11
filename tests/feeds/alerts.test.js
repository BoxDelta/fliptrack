// Tests for app/fliptrack/feeds/alerts.js. Run through tests/test_ft_feeds.py (it finds a node to use),
// or directly: node tests/feeds/alerts.test.js   (add --dump to print what every fixture parses to).
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { parseAlert, adOf, kijijiCity, priceIn } = require(path.join(__dirname, '..', '..', 'app', 'fliptrack', 'feeds', 'alerts.js'));

const FIX = path.join(__dirname, 'fixtures');
const read = (f) => fs.readFileSync(path.join(FIX, f), 'utf8');
const email = (f) => (f.endsWith('.txt') ? { text: read(f) } : { html: read(f) });

if (process.argv.includes('--dump')) {
  const out = {};
  for (const f of fs.readdirSync(FIX).sort()) out[f] = parseAlert(email(f));
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
}

let n = 0;
const t = (name, fn) => { fn(); n++; };

t('kijiji alert: every ad, no navigation links', () => {
  const leads = parseAlert(email('kijiji_alert.html'));
  assert.deepStrictEqual(leads, [
    { title: 'EVGA RTX 3060 12GB XC Gaming', price: 260, city: 'Hamilton', source: 'Kijiji',
      url: 'https://www.kijiji.ca/v-graphics-card/hamilton/evga-rtx-3060-12gb-xc/1712345678' },
    { title: 'AMD Ryzen 5 5600X & stock cooler', price: 1140, city: 'Toronto', source: 'Kijiji',
      url: 'https://www.kijiji.ca/v-cpu-processor/city-of-toronto/ryzen-5-5600x/1712345999' },
    { title: 'Free old computer case', price: 0, city: 'Mississauga', source: 'Kijiji',
      url: 'https://www.kijiji.ca/v-desktop-computers/mississauga-peel-region/free-old-computer-case/1712340000' },
  ]);
});

t('craigslist alert (html): price and (city) after the link; falls back to the site name', () => {
  const leads = parseAlert(email('craigslist_alert.html'));
  assert.strictEqual(leads.length, 3);
  assert.deepStrictEqual(leads[0], { title: 'RTX 3070 Founders Edition', price: 350, city: 'Burnaby', source: 'Craigslist',
    url: 'https://vancouver.craigslist.org/bnc/sop/d/burnaby-rtx-3070-founders-edition/7812345678.html' });
  assert.deepStrictEqual([leads[1].title, leads[1].price, leads[1].city], ['Sapphire Pulse RX 6700 XT 12GB', 290, 'Vancouver']);
  assert.deepStrictEqual([leads[2].price, leads[2].city], [700, 'Surrey']);
});

t('craigslist alert (plain text): title from the line above the link', () => {
  const leads = parseAlert(email('craigslist_alert.txt'));
  assert.deepStrictEqual(leads.map((l) => [l.title, l.price, l.city]), [
    ['Corsair Vengeance 16GB (2x8GB) DDR4 3200', 45, 'Richmond'],
    ['G.Skill 32GB DDR4 kit', 90, 'New Westminster'],
  ]);
});

t('kijiji view-details links and French-style prices', () => {
  const [lead] = parseAlert(email('kijiji_view_details.html'));
  assert.deepStrictEqual([lead.title, lead.price, lead.url], ['MSI GeForce RTX 3060 Ti Gaming X', 275,
    'https://www.kijiji.ca/v-view-details.html?adId=1712399999']);
});

t('helpers', () => {
  assert.strictEqual(adOf('https://www.kijiji.ca/b-graphics-card/ontario/rtx/k0c333'), null);
  assert.strictEqual(adOf('https://accounts.craigslist.org/savesearch'), null);
  assert.strictEqual(adOf('https://x.example/r?u=https%3A%2F%2Fwww.kijiji.ca%2Fv-a%2Fb%2Fc%2F1234567').url, 'https://www.kijiji.ca/v-a/b/c/1234567');
  assert.strictEqual(kijijiCity('https://www.kijiji.ca/v-gpu/st-catharines/x/1234567'), 'St Catharines');
  assert.strictEqual(kijijiCity('https://www.kijiji.ca/v-gpu/oshawa-durham-region/x/1234567'), 'Oshawa');
  assert.deepStrictEqual(['$1,299.99', '450 $', 'Free', 'Please contact', 'RTX 3060 12GB'].map((s) => priceIn([s])), [1299.99, 450, 0, null, null]);
  assert.deepStrictEqual(parseAlert({}), []);
  assert.deepStrictEqual(parseAlert({ html: '<p>No ads today</p>' }), []);
});

console.log(`ok: ${n} alert parser tests`);
