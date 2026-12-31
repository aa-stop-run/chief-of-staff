"""One REAL worker for each type of diagram, in a throw-away Chief. Opt-in, and it SPENDS from the user's Claude plan (its cost is printed).

    CHIEF_REAL_TESTS=1 CHIEF_ARCHIFY_DIR=<folder of the audited copy> CHIEF_REAL_HOME=<new folder> python3 -m pytest tests/real/test_real_diagram_worker.py -q -s

CHIEF_REAL_HOME: a folder that does not exist or is empty, with a short path (a permission rule has at most 200 characters, and names both
this folder and the one of the application), inside one that
Claude Code trusts (the server's own `auto_trust_state` is off here: this test never changes what is trusted).
What must hold: nobody is asked for a permission, the server's check passes, the request closes by itself and the page has no folder of this machine."""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
for sub in ("scripts", "tests/real"):
    sys.path.insert(0, str(ROOT / sub))
import archify  # noqa: E402
import trust  # noqa: E402
from test_real_diagrams import AUDITED, git  # noqa: E402

PLACE = os.environ.get("CHIEF_REAL_HOME", "")
pytestmark = [pytest.mark.real, pytest.mark.skipif(os.environ.get("CHIEF_REAL_TESTS") != "1" or not AUDITED or not PLACE,
                                                    reason="spends from the plan: set CHIEF_REAL_TESTS=1, CHIEF_ARCHIFY_DIR and CHIEF_REAL_HOME")]
# the workers need the user's own Claude login: the throw-away configuration of tests/conftest.py is for everything else
ENV = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE") and k != "CHIEF_HOME"}
WAIT_S, POLL_S, UP_S = 1500, 5, 30
FILES = {
    "app/web.py": "from app.orders import place\n\n\ndef post_order(form):\n    order = place(form['item'], int(form['n']), form['email'])\n    return {'id': order['id'], 'status': 202}\n",
    "app/orders.py": "from app import queue, store\n\n\ndef place(item, n, email):\n    if n < 1:\n        raise ValueError('quantity')\n    order = store.save({'item': item, 'n': n, 'email': email, 'state': 'new'})\n"
                     "    queue.push('confirm', order['id'])\n    return order\n",
    "app/store.py": "import sqlite3\n\nDB = sqlite3.connect('orders.db', check_same_thread=False)\n\n\ndef save(order):\n    cur = DB.execute('insert into orders values (?, ?, ?, ?)', tuple(order.values()))\n"
                    "    DB.commit()\n    return {**order, 'id': cur.lastrowid}\n\n\ndef load(id):\n    return DB.execute('select * from orders where rowid = ?', (id,)).fetchone()\n",
    "app/queue.py": "from queue import Queue\n\nJOBS = Queue()\n\n\ndef push(kind, id):\n    JOBS.put((kind, id))\n\n\ndef pop():\n    return JOBS.get()\n",
    "app/worker.py": "from app import mail, queue, store\n\n\ndef run():\n    while True:\n        kind, id = queue.pop()\n        if kind == 'confirm':\n            mail.send(store.load(id))\n",
    "app/mail.py": "import smtplib\n\n\ndef send(order):\n    with smtplib.SMTP('localhost') as s:\n        s.sendmail('shop@example.com', order[2], 'Your order was received')\n",
    "README.md": "# Shop\n\nThe web handler saves an order and queues its confirmation; a separate worker sends the e-mail.\n"}


class Chief:
    def __init__(self, home: Path):
        self.home = home
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.log = open(home / "server.log", "w", encoding="utf-8")
        self.p = subprocess.Popen([sys.executable, str(ROOT / "app" / "server.py"), "--home", str(home), "--port", str(self.port)], stdout=self.log, stderr=subprocess.STDOUT,
                                  env=ENV)
        end = time.time() + UP_S
        while not (home / "state" / "server.json").is_file():
            assert self.p.poll() is None and time.time() < end, (home / "server.log").read_text(encoding="utf-8")[-2000:]
            time.sleep(0.2)
        self.token = json.loads((home / "state" / "server.json").read_text(encoding="utf-8"))["token"]

    def call(self, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=None if body is None else json.dumps(body).encode(), headers={
            "Content-Type": "application/json", "X-Token": self.token, "X-Lang": "pt", "Origin": f"http://127.0.0.1:{self.port}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise AssertionError(f"{path}: {e.code} {e.read().decode('utf-8')}") from e

    def close(self):
        self.p.terminate()
        try:
            self.p.wait(20)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.log.close()


@pytest.fixture
def real():
    home = Path(PLACE)
    assert not home.exists() or not any(home.iterdir()), "CHIEF_REAL_HOME must be empty"
    (home / "state").mkdir(parents=True)
    assert trust.is_trusted(home / "state", Path.home() / ".claude.json"), "CHIEF_REAL_HOME must be inside a folder that Claude Code trusts"
    repo = home / "repos" / "Shop"
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "remote", "add", "origin", "https://example.com/x/shop.git")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "one")
    example = json.loads((ROOT / "projects.example.json").read_text(encoding="utf-8"))
    (home / "projects.json").write_text(json.dumps({**example, "roots": [str(home / "repos")], "auto_trust_state": False, "phase_models": {"document:build": "opus"}}), encoding="utf-8")
    archify.install(home, AUDITED)
    c = Chief(home)
    yield c
    try:
        for f in c.call("/api/state")["features"] or []:
            if f["status"] not in ("done", "cancelled"):
                c.call(f"/api/features/{f['id']}/cancel", {})
    finally:
        c.close()


def test_one_worker_draws_each_type_without_asking_for_anything(real):
    asked = {kind: real.call("/api/project/document", {"name": "Shop", "action": "request", "type": kind, "subject": subject})["request"]
             for kind, subject in (("architecture", ""), ("sequence", "Da encomenda ao e-mail de confirmação"))}
    end, seen = time.time() + WAIT_S, {}
    while time.time() < end:
        state = real.call("/api/state")
        mine = {f["id"]: f for f in state["features"] or []}
        for i, f in mine.items():
            now = (f["status"], f.get("worker_state"), bool(f.get("verifying")), (f.get("doc") or {}).get("state"))
            if seen.get(i) != now:
                print(f"{time.strftime('%H:%M:%S')} {i}: {now}")
                seen[i] = now
        waiting = [a for a in state["alerts"] or [] if a.get("kind") == "blocked"]
        assert not waiting, waiting
        if all(mine[i]["status"] not in ("working",) for i in asked.values()):
            break
        time.sleep(POLL_S)
    for kind, i in asked.items():
        f = mine[i]
        print(json.dumps({"kind": kind, "status": f["status"], "cost": f.get("cost"), "history": [(h["event"], h.get("note", "")) for h in f["history"]]}, ensure_ascii=False))
        assert f["status"] == "done", (f.get("doc"), f.get("questions"), f.get("refusal"), f.get("last_message"))
        assert sum(1 for h in f["history"] if h["event"] == "diagram fixes") == 0 or f["doc"]["back"] == 1
    rows = real.call("/api/project?name=Shop")["diagrams"]["rows"]
    assert {r["kind"] for r in rows} == {"architecture", "sequence"} and all(r["fresh"]["state"] == "same" for r in rows)
    for page in (real.home / "state" / "documents").glob("*/diagrams/*.html"):
        text = page.read_text(encoding="utf-8")
        assert str(real.home) not in text and str(real.home.resolve()) not in text
