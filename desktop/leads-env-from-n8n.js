// Prints leads.env from what n8n already holds (the two Header Auth credentials and the workflow's Settings step),
// so nobody has to type a key again. Used once by install-leads.sh; its output goes straight into that 0600 file.
const { execFileSync } = require('child_process');

// Exports into a private temp file inside the container and deletes it, whatever happens.
const n8n = (args) => JSON.parse(execFileSync('docker', ['exec', 'n8n', 'sh', '-c',
  `umask 077; f=$(mktemp) && trap 'rm -f "$f"' EXIT && n8n ${args} --output="$f" >/dev/null 2>&1 && cat "$f"`],
  { encoding: 'utf8' }));

const creds = n8n('export:credentials --all --decrypted');
const key = (name) => {
  const c = creds.find((x) => x.name === name);
  const v = String((c && c.data && c.data.value) || '').trim().replace(/^bearer\s+/i, '');
  if (!v || /\s/.test(v)) throw new Error(`n8n has no usable "${name}" credential`);
  return v;
};
const [wf] = [].concat(n8n('export:workflow --id=ftLeadFeedKjCl01'));
const inbox = wf.nodes.find((n) => n.name === 'Settings').parameters.assignments.assignments.find((a) => a.name === 'inbox').value;

console.log(`AGENTMAIL_API_KEY=${key('AgentMail')}
AGENTMAIL_INBOX=${inbox.trim()}
FLIPTRACK_LEADS_TOKEN=${key('Fliptrack leads')}
FLIPTRACK_LEADS_URL=http://127.0.0.1:8092/api/leads`);
