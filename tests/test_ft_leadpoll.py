"""FlipTrack lead feed without n8n (feeds/poll.js) against a fake AgentMail and a fake intake.

Run: .venv/bin/python tests/test_ft_leadpoll.py   (needs node)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POLL = os.path.join(ROOT, "app/fliptrack/feeds/poll.js")
AD = "https://vancouver.craigslist.org/van/sop/d/corsair-ram/7700000001.html"
LABELLED: list[str] = []
POSTED: list[dict] = []
INTAKE = {"status": 200}


class Fake(BaseHTTPRequestHandler):
    def reply(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

    def do_GET(self):
        if self.headers["Authorization"] != "Bearer am-key":
            return self.reply(403, {})
        if self.path.startswith("/inboxes/in%40box/messages?"):
            return self.reply(200, {"messages": [{"message_id": "new", "labels": ["received"]},
                                                 {"message_id": "old", "labels": ["fliptrack-seen"]}]})
        assert self.path == "/inboxes/in%40box/messages/new", self.path
        self.reply(200, {"from": "craigslist", "subject": "alert", "text": f"Corsair 16GB DDR4 - $45\n{AD}\n"})

    def do_PATCH(self):
        assert self.body() == {"add_labels": ["fliptrack-seen"]}
        LABELLED.append(self.path.rsplit("/", 1)[1])
        self.reply(200, {})

    def do_POST(self):
        if self.headers["Authorization"] != "Bearer ftl_token" or INTAKE["status"] != 200:
            return self.reply(401, {})
        leads = self.body()["leads"]
        POSTED.extend(leads)
        self.reply(200, {"results": [{"created": True} for _ in leads], "created": len(leads)})

    def log_message(self, *a):
        pass


def main():
    if not shutil.which("node"):
        print("SKIP: node is not installed")
        return
    server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    state = tempfile.mkdtemp()
    shim = os.path.join(state, "bin")
    os.mkdir(shim)
    with open(f"{shim}/notify-send", "w") as f:
        f.write(f"#!/bin/sh\necho x >> {state}/notices\n")
    os.chmod(f"{shim}/notify-send", 0o755)

    def poll(**extra):
        # "bearer " in front of a key is the mistake that broke the n8n feed; here it must not matter
        env = {"PATH": f"{shim}:{os.environ['PATH']}", "STATE_DIRECTORY": state, "AGENTMAIL_API_URL": url,
               "AGENTMAIL_API_KEY": "bearer am-key", "AGENTMAIL_INBOX": "in@box",
               "FLIPTRACK_LEADS_TOKEN": "ftl_token", "FLIPTRACK_LEADS_URL": f"{url}/api/leads", **extra}
        return subprocess.run(["node", POLL], env=env, capture_output=True, text=True, timeout=60)

    r = poll()
    assert r.returncode == 0, r.stderr
    assert "emails 1, ads sent 1, new 1" in r.stdout, r.stdout
    assert LABELLED == ["new"] and [p["url"] for p in POSTED] == [AD] and POSTED[0]["price"] == 45

    INTAKE["status"] = 401  # a failed send leaves the email unlabelled, and notifies once however often it fails
    for _ in range(2):
        r = poll()
        assert r.returncode == 1 and "FlipTrack answered 401" in r.stderr, r.stderr
    assert LABELLED == ["new"] and open(f"{state}/notices").read() == "x\n"
    INTAKE["status"] = 200
    assert poll().returncode == 0 and not os.path.exists(f"{state}/failing")

    r = poll(AGENTMAIL_API_KEY="wrong")
    assert r.returncode == 1 and "AgentMail answered 403" in r.stderr and "wrong" not in r.stderr, r.stderr
    server.shutdown()
    print("ALL PASSED")


if __name__ == "__main__":
    main()
