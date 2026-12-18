// FlipTrack lead feed without n8n: read new alert emails from AgentMail, parse them with alerts.js, send the ads
// to FlipTrack's /api/leads, then label each email `fliptrack-seen`. Run by a systemd user timer
// (desktop/install-leads.sh). An email that fails isn't labelled, so it's tried again on the next run;
// /api/leads drops duplicates, so a retry adds nothing twice.
//
// Settings come from the environment (the unit reads ~/.config/fliptrack/leads.env): AGENTMAIL_API_KEY,
// AGENTMAIL_INBOX, FLIPTRACK_LEADS_TOKEN, FLIPTRACK_LEADS_URL. A key pasted with "Bearer " in front is fine.

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { parseAlert, unwrapKijiji } = require('./alerts.js');

const SEEN = 'fliptrack-seen';

const bare = (v) => String(v || '').trim().replace(/^bearer\s+/i, '');

async function call(name, url, { method = 'GET', key, body } = {}) {
  const res = await fetch(url, {
    method,
    headers: { Authorization: `Bearer ${key}`, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(30000),
  });
  if (!res.ok) {
    const hint = res.status === 401 || res.status === 403 ? ` (${name} refused the key in leads.env)` : '';
    throw new Error(`${name} answered ${res.status}${hint}`);
  }
  return res.json();
}

async function locate(url) {
  const res = await fetch(url, { redirect: 'manual', signal: AbortSignal.timeout(15000) });
  return res.headers.get('location') || '';
}

async function run(env = process.env) {
  const api = env.AGENTMAIL_API_URL || 'https://api.agentmail.to/v0';
  const key = bare(env.AGENTMAIL_API_KEY);
  const token = bare(env.FLIPTRACK_LEADS_TOKEN);
  const inbox = String(env.AGENTMAIL_INBOX || '').trim();
  const intake = env.FLIPTRACK_LEADS_URL || 'http://127.0.0.1:8092/api/leads';
  if (!key || !token || !inbox) throw new Error('leads.env needs AGENTMAIL_API_KEY, AGENTMAIL_INBOX and FLIPTRACK_LEADS_TOKEN');

  const messages = `${api}/inboxes/${encodeURIComponent(inbox)}/messages`;
  const list = await call('AgentMail', `${messages}?limit=50`, { key });
  const fresh = (list.messages || []).filter((m) => !(m.labels || []).some((l) => [SEEN, 'sent', 'trash', 'draft'].includes(l)));

  const total = { emails: 0, sent: 0, added: 0, rejected: 0, failed: 0 };
  let problem = null;
  for (const m of fresh) {
    const one = `${messages}/${encodeURIComponent(m.message_id)}`;
    try {
      const msg = await call('AgentMail', one, { key });
      const html = await unwrapKijiji(msg.html || '', locate);
      const leads = parseAlert({ from: msg.from || '', subject: msg.subject || '', html, text: msg.text || '' });
      for (let i = 0; i < leads.length; i += 200) {
        const out = await call('FlipTrack', intake, { method: 'POST', key: token, body: { leads: leads.slice(i, i + 200) } });
        total.sent += out.results.length;
        total.added += out.created;
        total.rejected += out.results.filter((l) => l.error).length;
      }
      await call('AgentMail', one, { method: 'PATCH', key, body: { add_labels: [SEEN] } });
      total.emails += 1;
    } catch (e) { // one bad email must not hold up the others
      total.failed += 1;
      problem = e;
    }
  }
  console.log(`emails ${total.emails}, ads sent ${total.sent}, new ${total.added}, rejected ${total.rejected}, failed emails ${total.failed}`);
  if (problem) throw problem;
  return total;
}

// A desktop notice when the feed starts failing (once, not every 5 minutes), so it can't break silently.
function report(problem, dir = process.env.STATE_DIRECTORY, notify = 'notify-send') {
  if (!dir) return;
  const flag = path.join(dir, 'failing');
  if (!problem) return fs.rmSync(flag, { force: true });
  if (fs.existsSync(flag)) return;
  const shown = spawnSync(notify, ['FlipTrack lead feed stopped working', problem]);
  if (shown.status === 0) fs.writeFileSync(flag, problem);
}

if (require.main === module) {
  run().then(() => report(null), (e) => {
    const problem = `${e.message}${e.cause ? ` (${e.cause.code || e.cause.message})` : ''}`;
    console.error(`lead feed failed: ${problem}`);
    report(problem);
    process.exitCode = 1;
  });
}

module.exports = { run, report };
