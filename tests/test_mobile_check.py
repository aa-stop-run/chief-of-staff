"""`docs/check_mobile.mjs`: the dashboard on an emulated phone (needs node and Chrome), and the shared DevTools helper `docs/cdp.mjs`."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "docs" / "check_mobile.mjs"
NODE = shutil.which("node")
CHROMES = [os.environ.get("CHROME_PATH"), "C:/Program Files/Google/Chrome/Application/chrome.exe",
           "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]
HAS_CHROME = any(p and Path(p).exists() for p in CHROMES)
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def run(*args):
    env = {**os.environ, "PYTHON": sys.executable}
    return subprocess.run([NODE, str(SCRIPT), *args], capture_output=True, text=True, encoding="utf-8", timeout=240, cwd=ROOT, env=env)


@needs_node
@pytest.mark.parametrize("name", ["cdp.mjs", "check_mobile.mjs", "capture_screenshots.mjs"])
def test_the_scripts_parse(name):
    r = subprocess.run([NODE, "--check", str(ROOT / "docs" / name)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@needs_node
def test_the_screenshot_script_uses_the_shared_helper():
    src = (ROOT / "docs" / "capture_screenshots.mjs").read_text(encoding="utf-8")
    assert 'from "./cdp.mjs"' in src and "class Page extends Cdp" in src and "function findChrome" not in src


@needs_node
def test_cdp_sends_commands_and_reads_results_and_errors():
    code = """
import { Cdp } from "./docs/cdp.mjs";
const sent = [];
const ws = { send(m) { const x = JSON.parse(m); sent.push(x.method);
  setTimeout(() => ws.onmessage({ data: JSON.stringify(x.method === "Bad" ? { id: x.id, error: { message: "nope" } }
    : { id: x.id, result: { result: { value: x.params.expression === "1+1" ? 2 : true } } }) }), 0); } };
const p = new Cdp(ws);
const two = await p.eval("1+1");
let err = ""; try { await p.send("Bad"); } catch (e) { err = e.message; }
await p.waitFor("ok");
console.log(JSON.stringify({ two, err, sent }));
"""
    r = subprocess.run([NODE, "--input-type=module", "-e", code], capture_output=True, text=True, cwd=ROOT, timeout=20)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == '{"two":2,"err":"nope","sent":["Runtime.evaluate","Bad","Runtime.evaluate"]}'


@pytest.mark.slow
@pytest.mark.skipif(NODE is None or not HAS_CHROME, reason="needs node and Chrome/Chromium (set CHROME_PATH)")
def test_phone_check_passes_on_the_demo():
    r = run()
    assert r.returncode == 0 and "OK" in r.stdout, r.stdout + r.stderr


@pytest.mark.slow
@pytest.mark.skipif(NODE is None or not HAS_CHROME, reason="needs node and Chrome/Chromium (set CHROME_PATH)")
def test_phone_check_reports_a_small_target():
    r = run("--inject-small")
    assert r.returncode == 1 and "#x" in r.stdout, r.stdout + r.stderr
