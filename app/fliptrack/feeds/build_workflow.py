"""Build the n8n workflow that feeds Kijiji / Craigslist alert emails into the deal inbox.

    .venv/bin/python app/fliptrack/feeds/build_workflow.py     # rewrites n8n-lead-feeds.json

The Code node runs alerts.js as-is (plus a few lines of glue), so fix parsing there, run the tests, then
rebuild and re-import. The workflow has no credentials in it: Gmail and the leads token are added in n8n.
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
GMAIL_QUERY = "from:(kijiji.ca OR craigslist.org)"

GLUE = """
// ---- n8n glue: one output item per alert email that had ads in it ----
const out = [];
for (const item of $input.all()) {
  const j = item.json || {};
  const from = (j.from && (j.from.text || (j.from.value && j.from.value[0] && j.from.value[0].address))) || '';
  const leads = parseAlert({ from, subject: j.subject || '', html: j.html || j.textAsHtml || '', text: j.text || '' });
  if (leads.length) out.push({ json: { subject: j.subject || '', from, count: leads.length, leads } });
}
return out;
"""

NOTE = f"""## FlipTrack lead feed

Reads Kijiji and Craigslist **saved-search alert emails** from Gmail every 5 minutes and sends each ad to the FlipTrack deal inbox, where it's matched, scored and de-duplicated.

**Your steps**
1. *Gmail: new alert emails* → Credential → create a **Gmail OAuth2** credential and sign in.
2. *Send to FlipTrack* → Credential → create a **Header Auth** credential: Name `Authorization`, Value `Bearer ftl_…` (the token from FlipTrack → Deal inbox → Intake setup).
3. Check the URL in *Send to FlipTrack*: `{DEFAULT_URL}` is FlipTrack in Docker; the dev server is `http://127.0.0.1:8091/api/leads`.
4. Save, then switch the workflow **Active**.

Parsing lives in the FlipTrack repo (`app/fliptrack/feeds/alerts.js`, tested); rebuild this workflow from there after changing it."""


def build(url: str = DEFAULT_URL) -> dict:
    code = (HERE / "alerts.js").read_text().rstrip() + "\n" + GLUE
    return {
        "id": WORKFLOW_ID,
        "name": NAME,
        "active": False,
        "settings": {"executionOrder": "v1"},
        "nodes": [
            {"id": "b6f0c7a2-1f3e-4c8e-9a51-6d2c1e4f0a01", "name": "Gmail: new alert emails", "type": "n8n-nodes-base.gmailTrigger",
             "typeVersion": 1.3, "position": [0, 0],
             "parameters": {"pollTimes": {"item": [{"mode": "everyX", "value": 5, "unit": "minutes"}]}, "simple": False,
                            "filters": {"q": GMAIL_QUERY}, "options": {}}},
            {"id": "b6f0c7a2-1f3e-4c8e-9a51-6d2c1e4f0a02", "name": "Parse ads", "type": "n8n-nodes-base.code", "typeVersion": 2,
             "position": [260, 0], "parameters": {"jsCode": code}},
            {"id": "b6f0c7a2-1f3e-4c8e-9a51-6d2c1e4f0a03", "name": "Send to FlipTrack", "type": "n8n-nodes-base.httpRequest",
             "typeVersion": 4.2, "position": [520, 0],
             "parameters": {"method": "POST", "url": url, "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
                            "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify({ leads: $json.leads }) }}",
                            "options": {}}},
            {"id": "b6f0c7a2-1f3e-4c8e-9a51-6d2c1e4f0a04", "name": "Setup", "type": "n8n-nodes-base.stickyNote", "typeVersion": 1,
             "position": [-40, -420], "parameters": {"content": NOTE, "height": 380, "width": 760}},
        ],
        "connections": {
            "Gmail: new alert emails": {"main": [[{"node": "Parse ads", "type": "main", "index": 0}]]},
            "Parse ads": {"main": [[{"node": "Send to FlipTrack", "type": "main", "index": 0}]]},
        },
        "pinData": {},
        "tags": [],
    }


def render() -> str:
    return json.dumps(build(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    OUT.write_text(render())
    print(f"wrote {OUT}", file=sys.stderr)
