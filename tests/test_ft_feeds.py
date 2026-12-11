"""FlipTrack phase 4b, lead feeds: the alert-email parser (JS), the n8n workflow file, and parsed leads
going through /api/leads into the deal inbox.

Run: .venv/bin/python tests/test_ft_feeds.py
The JS runs on `node` if it's installed, else inside the n8n Docker container (`docker exec n8n node`).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile

D = tempfile.mkdtemp()
os.environ.update(DATA_DIR=f"{D}/data", CONFIG_DIR=f"{D}/config", AUTH_MODE="none")
os.environ.pop("FLIPTRACK_HIDE_EBAY", None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

JS = "app/fliptrack/feeds/alerts.js"
WF = "app/fliptrack/feeds/n8n-lead-feeds.json"

# Runs the workflow's Code node the way n8n does (inside an async function, in a fresh sandbox
# without require/module) and prints its output for one fixture.
SANDBOX = r"""
const vm = require('vm'), fs = require('fs'), path = require('path');
const root = process.argv[process.argv.length - 1];
const wf = JSON.parse(fs.readFileSync(path.join(root, '%s'), 'utf8'));
const code = wf.nodes.find((n) => n.name === 'Parse ads').parameters.jsCode;
const html = fs.readFileSync(path.join(root, 'tests/feeds/fixtures/kijiji_alert.html'), 'utf8');
const items = [{ json: { subject: '3 new ads', from: { text: 'Kijiji <noreply@kijiji.ca>' }, html } }, { json: { subject: 'other', html: '<p>hi</p>' } }];
const ctx = vm.createContext({ $input: { all: () => items } });
vm.runInContext('(async function () {' + code + '\n})()', ctx).then((out) => process.stdout.write(JSON.stringify(out)));
""" % WF


def node_runner():
    """(run(args) -> stdout, where) or (None, reason)."""
    if shutil.which("node"):
        def run(args):
            return subprocess.run(["node", *args], cwd=ROOT, capture_output=True, text=True, timeout=60, check=True).stdout
        return run, "node"
    if shutil.which("docker"):
        ok = subprocess.run(["docker", "exec", "n8n", "node", "--version"], capture_output=True, text=True, timeout=30)
        if ok.returncode == 0:
            box = "/tmp/fliptrack-feeds-test"
            subprocess.run(["docker", "exec", "n8n", "sh", "-c", f"rm -rf {box} && mkdir -p {box}/app/fliptrack/feeds {box}/tests"], check=True, timeout=30)
            for src, dst in ((JS, "app/fliptrack/feeds/"), (WF, "app/fliptrack/feeds/"), ("tests/feeds", "tests/")):
                subprocess.run(["docker", "cp", os.path.join(ROOT, src), f"n8n:{box}/{dst}"], check=True, timeout=30)

            def run(args):
                args = [a.replace(ROOT, box) if a.startswith(ROOT) else (f"{box}/{a}" if a.startswith(("tests/", "app/")) else a) for a in args]
                return subprocess.run(["docker", "exec", "-w", box, "n8n", "node", *args], capture_output=True, text=True, timeout=60, check=True).stdout
            return run, "the n8n container"
    return None, "no node and no running n8n container"


def main():
    from app.fliptrack import deals as DL
    from app.fliptrack.feeds import build_workflow as B

    # ---- the workflow file is current and safe to share
    with open(os.path.join(ROOT, WF)) as f:
        committed = f.read()
    assert committed == B.render(), "n8n-lead-feeds.json is out of date: run .venv/bin/python app/fliptrack/feeds/build_workflow.py"
    wf = json.loads(committed)
    assert wf["active"] is False and wf["id"] == B.WORKFLOW_ID
    names = {n["name"]: n for n in wf["nodes"]}
    assert set(names) == {"Gmail: new alert emails", "Parse ads", "Send to FlipTrack", "Setup"}
    assert all("credentials" not in n for n in wf["nodes"]), "no credentials in the shared file"
    assert "ftl_" not in committed.replace("ftl_…", "")
    assert names["Gmail: new alert emails"]["parameters"]["filters"]["q"] == "from:(kijiji.ca OR craigslist.org)"
    assert names["Gmail: new alert emails"]["parameters"]["simple"] is False  # full email, with its HTML
    http = names["Send to FlipTrack"]["parameters"]
    assert (http["url"], http["genericAuthType"], http["method"]) == ("http://127.0.0.1:8080/api/leads", "httpHeaderAuth", "POST")
    assert names["Parse ads"]["parameters"]["jsCode"].startswith(open(os.path.join(ROOT, JS)).read().rstrip())

    # ---- the parser (JS)
    run, where = node_runner()
    if run is None:
        print(f"SKIPPED the JavaScript parser tests: {where}")
        parsed = None
    else:
        print(run(["tests/feeds/alerts.test.js"]).strip(), f"(on {where})")
        parsed = json.loads(run(["tests/feeds/alerts.test.js", "--dump"]))
        out = json.loads(run(["-e", SANDBOX, ROOT]))
        assert len(out) == 1 and out[0]["json"]["count"] == 3 and out[0]["json"]["from"] == "Kijiji <noreply@kijiji.ca>", out
        assert out[0]["json"]["leads"][0]["title"] == "EVGA RTX 3060 12GB XC Gaming"

    # ---- city names from alerts find your travel distances
    assert DL.place_key("St. Catharines") == DL.place_key("Saint-Catharines") == DL.place_key("st catharines") == "st catharines"

    with TestClient(app) as c:
        from app import settings
        from app.db import SessionLocal
        from app.fliptrack.models import Lead
        with SessionLocal() as db:
            settings.set_one(db, "FLIPTRACK_DEAL_TRAVEL", "Hamilton=20, St. Catharines=90")
            settings.invalidate()
            assert DL.Rules.load().km_for(Lead(title="x", city="Saint-Catharines")) == 90
            tok = DL.new_leads_token(db)
        setup = c.get("/settings/fliptrack/leads").text
        assert "Kijiji and Craigslist alerts (n8n)" in setup and B.NAME in setup and "n8n-workflow.json" in setup
        r = c.get("/settings/fliptrack/leads/n8n-workflow.json")
        assert r.status_code == 200 and r.json()["name"] == B.NAME

        if parsed is not None:
            # ---- what the workflow sends: one {"leads": [...]} per email
            h = {"Authorization": f"Bearer {tok}"}
            made = {}
            for fixture, leads in parsed.items():
                assert leads, fixture
                r = c.post("/api/leads", json={"leads": leads}, headers=h)
                assert r.status_code == 200, r.text
                made[fixture] = r.json()["results"]
            k = {x["title"]: x for x in made["kijiji_alert.html"]}
            assert k["EVGA RTX 3060 12GB XC Gaming"]["model"] == "RTX 3060 12GB" and k["EVGA RTX 3060 12GB XC Gaming"]["city"] == "Hamilton"
            assert k["AMD Ryzen 5 5600X & stock cooler"]["model"] == "Ryzen 5 5600X"
            assert k["Free old computer case"]["verdict"] == "review"
            cl = {x["title"]: x for x in made["craigslist_alert.html"]}
            assert cl["RTX 3070 Founders Edition"]["model"] == "RTX 3070" and cl["RTX 3070 Founders Edition"]["price"] == 350
            assert cl["Gaming PC - RTX 3060, Ryzen 5 3600, 16GB"]["verdict"] == "review"  # whole PC: never guessed
            txt = {x["title"]: x for x in made["craigslist_alert.txt"]}
            assert txt["Corsair Vengeance 16GB (2x8GB) DDR4 3200"]["model"] == "DDR4 16GB kit"
            assert txt["G.Skill 32GB DDR4 kit"]["model"] == "DDR4 32GB kit"
            # the same alert arriving twice adds nothing
            again = c.post("/api/leads", json={"leads": parsed["kijiji_alert.html"]}, headers=h).json()
            assert again["created"] == 0
            with SessionLocal() as db:
                assert db.query(Lead).count() == sum(len(v) for v in parsed.values())
                assert {lead.source for lead in db.query(Lead)} == {"Kijiji", "Craigslist"}

    print("ok: lead feeds")


if __name__ == "__main__":
    main()
