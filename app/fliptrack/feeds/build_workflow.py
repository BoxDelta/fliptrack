"""Build the n8n workflow that feeds Kijiji / Craigslist alert emails into the deal inbox, through AgentMail.

    .venv/bin/python app/fliptrack/feeds/build_workflow.py     # rewrites n8n-lead-feeds.json

Every 5 minutes: list the AgentMail inbox (GET /v0/inboxes/{inbox}/messages), skip messages already labelled
`fliptrack-seen`, fetch each new one (GET …/messages/{id}, which has the html/text body), run alerts.js on it,
POST its ads to FlipTrack's /api/leads, then label it `fliptrack-seen` (PATCH add_labels). A message that fails
to send isn't labelled, so it's retried next time; /api/leads also drops duplicates, so a retry adds nothing twice.
(AgentMail's webhooks can't reach n8n on localhost, hence polling.)

The Code node runs alerts.js as-is (plus a few lines of glue), so fix parsing there, run the tests, then rebuild
and re-import. No credentials in the file: the AgentMail API key and FlipTrack's leads token are added in n8n.
tests/test_ft_feeds.py fails if the JSON is out of date.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "n8n-lead-feeds.json"
NAME = "FlipTrack: Kijiji + Craigslist leads"
WORKFLOW_ID = "ftLeadFeedKjCl01"  # fixed, so importing a rebuilt file replaces the old copy instead of adding another
DEFAULT_URL = "http://127.0.0.1:8080/api/leads"
INBOX_PLACEHOLDER = "PASTE-YOUR-INBOX@agentmail.to"
API = "https://api.agentmail.to/v0"
SEEN = "fliptrack-seen"
LIST_LIMIT = 50

PICK = f"""// New messages: not yet labelled {SEEN!r}, not sent from this inbox, not in trash.
const inbox = String($('Settings').first().json.inbox || '').trim();
if (!inbox || inbox === {INBOX_PLACEHOLDER!r}) {{
  throw new Error('Put your AgentMail inbox address in the Settings step first.');
}}
const out = [];
for (const item of $input.all()) {{
  for (const m of (item.json.messages || [])) {{
    const labels = m.labels || [];
    if (labels.includes({SEEN!r}) || labels.includes('sent') || labels.includes('trash') || labels.includes('draft')) continue;
    out.push({{ json: {{ inbox, message_id: m.message_id, subject: m.subject || '', from: m.from || '' }} }});
  }}
}}
return out;
"""

GLUE = """
// ---- n8n glue: one item per AgentMail message (with or without ads), so every message gets labelled ----
const inbox = String($('Settings').first().json.inbox || '').trim();
const out = [];
for (const item of $input.all()) {
  const m = item.json || {};
  const html = await unwrapKijiji(m.html || '', async (url) => {
    const r = await this.helpers.httpRequest({ url, disableFollowRedirect: true, returnFullResponse: true, ignoreHttpStatusErrors: true, timeout: 15000 });
    return r.headers.location || '';
  });
  const leads = parseAlert({ from: m.from || '', subject: m.subject || '', html, text: m.text || '' });
  out.push({ json: { inbox, message_id: m.message_id, subject: m.subject || '', from: m.from || '', count: leads.length, leads } });
}
return out;
"""

NOTE = f"""## FlipTrack lead feed (AgentMail)

Every 5 minutes this checks your **AgentMail inbox** for Kijiji and Craigslist **saved-search alert emails**, sends each ad to the FlipTrack deal inbox (matched, scored, de-duplicated there), and labels the email `{SEEN}` so it's only read once.

**Your steps**
1. *Settings*: put your AgentMail inbox address in `inbox` (and check `fliptrack_url`: `{DEFAULT_URL}` is FlipTrack in Docker, `http://127.0.0.1:8091/api/leads` the dev server).
2. Create a **Header Auth** credential named *AgentMail*: Name `Authorization`, Value `Bearer ` + your AgentMail API key. Pick it on *List messages*, *Get message* and *Label as seen*.
3. Create a **Header Auth** credential named *FlipTrack leads*: Name `Authorization`, Value `Bearer ftl_…` (FlipTrack → Deal inbox → Intake setup). Pick it on *Send to FlipTrack*.
4. Save, then switch the workflow **Active**.

Parsing lives in the FlipTrack repo (`app/fliptrack/feeds/alerts.js`, tested); rebuild this workflow from there after changing it."""


def _id(n: int) -> str:
    return f"b6f0c7a2-1f3e-4c8e-9a51-6d2c1e4f0a{n:02d}"


def _agentmail(method: str, url: str, **extra) -> dict:
    return {"method": method, "url": url, "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
            **extra, "options": {}}


def build() -> dict:
    parse = (HERE / "alerts.js").read_text().rstrip() + "\n" + GLUE
    msg = f"{API}/inboxes/{{{{ encodeURIComponent($('Settings').first().json.inbox.trim()) }}}}/messages"
    nodes = [
        {"id": _id(1), "name": "Every 5 minutes", "type": "n8n-nodes-base.scheduleTrigger", "typeVersion": 1.2, "position": [0, 0],
         "parameters": {"rule": {"interval": [{"field": "minutes", "minutesInterval": 5}]}}},
        {"id": _id(2), "name": "Settings", "type": "n8n-nodes-base.set", "typeVersion": 3.4, "position": [220, 0],
         "parameters": {"assignments": {"assignments": [
             {"id": _id(20), "name": "inbox", "value": INBOX_PLACEHOLDER, "type": "string"},
             {"id": _id(21), "name": "fliptrack_url", "value": DEFAULT_URL, "type": "string"}]}, "options": {}}},
        {"id": _id(3), "name": "List messages", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [440, 0],
         "parameters": _agentmail("GET", "=" + msg, sendQuery=True,
                                  queryParameters={"parameters": [{"name": "limit", "value": str(LIST_LIMIT)}]})},
        {"id": _id(4), "name": "Pick new messages", "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [660, 0],
         "parameters": {"jsCode": PICK}},
        {"id": _id(5), "name": "Get message", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [880, 0],
         "parameters": _agentmail("GET", "=" + msg + "/{{ encodeURIComponent($json.message_id) }}")},
        {"id": _id(6), "name": "Parse ads", "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [1100, 0],
         "parameters": {"jsCode": parse}},
        {"id": _id(7), "name": "Has ads?", "type": "n8n-nodes-base.if", "typeVersion": 2.2, "position": [1320, 0],
         "parameters": {"conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
                                       "conditions": [{"id": _id(22), "leftValue": "={{ $json.count }}", "rightValue": 0,
                                                       "operator": {"type": "number", "operation": "gt"}}],
                                       "combinator": "and"}, "options": {}}},
        {"id": _id(8), "name": "Send to FlipTrack", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [1540, -100],
         "parameters": {"method": "POST", "url": "={{ $('Settings').first().json.fliptrack_url }}",
                        "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
                        "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify({ leads: $json.leads }) }}",
                        "options": {}}},
        {"id": _id(9), "name": "Label as seen", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [1760, 0],
         "parameters": _agentmail("PATCH", "=" + msg + "/{{ encodeURIComponent($('Parse ads').item.json.message_id) }}",
                                  sendBody=True, specifyBody="json", jsonBody=json.dumps({"add_labels": [SEEN]}))},
        {"id": _id(10), "name": "Setup", "type": "n8n-nodes-base.stickyNote", "typeVersion": 1, "position": [-40, -520],
         "parameters": {"content": NOTE, "height": 420, "width": 900}},
    ]

    def to(name: str) -> list:
        return [{"node": name, "type": "main", "index": 0}]
    return {
        "id": WORKFLOW_ID,
        "name": NAME,
        "active": False,
        "settings": {"executionOrder": "v1"},
        "nodes": nodes,
        "connections": {
            "Every 5 minutes": {"main": [to("Settings")]},
            "Settings": {"main": [to("List messages")]},
            "List messages": {"main": [to("Pick new messages")]},
            "Pick new messages": {"main": [to("Get message")]},
            "Get message": {"main": [to("Parse ads")]},
            "Parse ads": {"main": [to("Has ads?")]},
            "Has ads?": {"main": [to("Send to FlipTrack"), to("Label as seen")]},  # true: send, then label; false: just label
            "Send to FlipTrack": {"main": [to("Label as seen")]},
        },
        "pinData": {},
        "tags": [],
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.write_text(render())
    print(f"wrote {OUT}", file=sys.stderr)
