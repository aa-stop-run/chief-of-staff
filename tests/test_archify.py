"""`archify.py`, the only way the Chief runs Archify: the pinned copy, its hash, its environment and how a run is stopped.
A tiny stand-in for Archify is used (the real one: tests/real/test_real_archify.py)."""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import archify  # noqa: E402
import chief  # noqa: E402
import procs  # noqa: E402

LINUX = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
NODE = pytest.mark.skipif(archify.shutil.which("node") is None, reason="node is not installed")
FAKE = """
import { spawn } from "node:child_process";
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
const args = process.argv.slice(2), mode = args[2] || "";
console.log(JSON.stringify({ args, env: process.env, cwd: process.cwd() }));
if (mode === "hang") {
  const c = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
  writeFileSync(join(process.env.TMPDIR, "left.txt"), String(c.pid));
  setInterval(() => {}, 1000);
}
if (mode === "fail") process.exit(2);
"""


def source(root: Path, code: str = FAKE) -> Path:
    (root / "bin").mkdir(parents=True)
    (root / "SKILL.md").write_text("# Archify\n", encoding="utf-8")
    (root / "bin" / "archify.mjs").write_text(code, encoding="utf-8")
    (root / "references").mkdir()
    (root / "references" / "a b ã.md").write_text("x\n", encoding="utf-8")
    return root


@pytest.fixture
def src(tmp_path, monkeypatch):
    s = source(tmp_path / "audited")
    monkeypatch.setattr(archify, "TREE_HASH", archify.tree_hash(s))
    return s


@pytest.fixture
def temp(tmp_path_factory, monkeypatch):
    """The system's temporary folder, short, and empty at the start."""
    d = Path(tempfile.mkdtemp(prefix="t-"))
    monkeypatch.setattr(tempfile, "tempdir", str(d))
    yield d
    archify.shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def home(tmp_path):
    return tmp_path / "home"


def nothing_installed(home):
    return not (home / "tools").exists() or not any((home / "tools").iterdir())


@LINUX
def test_the_hash_is_the_one_the_shell_command_gives(src):
    (src / "Z.md").write_text("z", encoding="utf-8")
    (src / "a-b").mkdir()
    (src / "a-b" / "c").write_text("c", encoding="utf-8")
    (src / "a").write_text("a", encoding="utf-8")
    shell = subprocess.run(["bash", "-c", "find . -type f | LC_ALL=C sort | xargs -d '\\n' sha256sum | sha256sum"], cwd=src, capture_output=True, text=True)
    assert archify.tree_hash(src) == shell.stdout.split()[0]


def test_the_hash_works_on_python_3_10(src, monkeypatch):
    """`hashlib.file_digest` only exists since 3.11, and the Chief runs on 3.10."""
    big = src / "big.bin"
    big.write_bytes(b"0123456789" * 300_000)          # more than one read
    listed = "".join(f"{hashlib.sha256((src / n).read_bytes()).hexdigest()}  ./{n}\n"
                     for n in ("SKILL.md", "big.bin", "bin/archify.mjs", "references/a b ã.md"))
    monkeypatch.delattr(hashlib, "file_digest", raising=False)
    assert archify.tree_hash(src) == hashlib.sha256(listed.encode("utf-8")).hexdigest()


def test_the_pinned_hash_is_the_audited_copy():
    assert archify.VERSION == "3.4.0" and archify.TREE_HASH == "0f68e64eefdd3b89559f795157a1342b6a0f55a2f6c0478237d7a17bcc48ed1b"


def change(src):
    f = src / "bin" / "archify.mjs"
    f.write_text(f.read_text(encoding="utf-8").replace("hang", "hanG", 1), encoding="utf-8")


def extra(src):
    (src / "extra.txt").write_text("", encoding="utf-8")


def missing(src):
    (src / "references" / "a b ã.md").unlink()


@pytest.mark.parametrize("damage", [change, extra, missing])
def test_install_refuses_a_changed_an_extra_and_a_missing_file(src, home, damage):
    damage(src)
    with pytest.raises(archify.ArchifyError):
        archify.install(home, src)
    assert nothing_installed(home) and archify.problem(home) == archify.MISSING


def test_install_refuses_a_folder_that_is_not_archify(home, tmp_path):
    for bad in (tmp_path / "nope", tmp_path):
        with pytest.raises(archify.ArchifyError):
            archify.install(home, bad)
    assert nothing_installed(home)


@LINUX
def test_install_refuses_a_symlink(src, home):
    (src / "link").symlink_to("/etc/passwd")            # `find -type f` would not see it, so the hash would still match
    with pytest.raises(archify.ArchifyError):
        archify.install(home, src)
    assert nothing_installed(home)


def test_install_replaces_a_changed_copy(src, home):
    at = archify.install(home, src)
    assert at == archify.folder(home) == home / "tools" / "archify-3.4.0"
    assert archify.install(home, src) == at                                  # already there and right
    extra(at)
    assert archify.problem(home) == archify.CHANGED
    archify.install(home, src)
    assert not (at / "extra.txt").exists() and archify.tree_hash(at) == archify.TREE_HASH
    assert [p.name for p in (home / "tools").iterdir()] == ["archify-3.4.0"]


def test_a_missing_node_is_said(src, home, monkeypatch):
    archify.install(home, src)
    monkeypatch.setattr(archify.shutil, "which", lambda name: None)
    assert archify.problem(home) == archify.NO_NODE


def go(home, tmp, *args, timeout=20, stop=None, on_start=lambda pid: None):
    return archify.run(home, ["code-analysis", "prepare", *args], cwd=tmp, tmp=tmp, timeout=timeout, stop=stop or threading.Event(), on_start=on_start)


@NODE
def test_a_copy_changed_after_installing_does_not_run(src, home, temp):
    at = archify.install(home, src)
    tmp = archify.make_tmp()
    assert go(home, tmp)["rc"] == 0
    extra(at)
    seen = []
    with pytest.raises(archify.ArchifyError, match=re.escape(archify.CHANGED)):
        go(home, tmp, on_start=seen.append)
    assert seen == []


@NODE
def test_only_known_subcommands_run(src, home, temp):
    archify.install(home, src)
    tmp = archify.make_tmp()
    for args in (["update"], ["code-analysis", "serve", "x"], ["code-analysis"], []):
        with pytest.raises(archify.ArchifyError):
            archify.run(home, args, cwd=tmp, tmp=tmp, timeout=5, stop=threading.Event(), on_start=lambda pid: None)


@NODE
def test_the_environment_turns_off_updates_and_carries_no_chief_variables(src, home, temp, monkeypatch):
    for k in ("CHIEF_HOME", "INVOCATION_ID", "ARCHIFY_CHROME", "ARCHIFY_CHROME_NO_SANDBOX"):
        monkeypatch.setenv(k, "x")
    archify.install(home, src)
    tmp = archify.make_tmp()
    out = go(home, tmp, "ok")
    said = archify.json.loads(out["output"])
    env = said["env"]
    assert out["rc"] == 0 and out["why"] == "" and said["args"] == ["code-analysis", "prepare", "ok"]
    assert env["ARCHIFY_UPDATE_CHECK_DISABLED"] == "1"
    assert not {"CHIEF_HOME", "INVOCATION_ID", "ARCHIFY_CHROME", "ARCHIFY_CHROME_NO_SANDBOX"} & set(env)
    assert all(env[k].startswith(str(tmp)) for k in ("TMPDIR", "TEMP", "TMP", "ARCHIFY_INDEX_CACHE", "XDG_CACHE_HOME"))


@LINUX
def test_a_temporary_path_over_66_characters_is_refused(monkeypatch):
    base = Path(tempfile.mkdtemp(prefix="t-"))
    made = len("/chief-ax-") + 8                          # what mkdtemp adds: 8 random characters
    try:
        for total, ok in ((66, True), (67, False)):
            d = base / ("x" * (total - made - len(str(base)) - 1))
            d.mkdir()
            monkeypatch.setattr(tempfile, "tempdir", str(d))
            if ok:
                assert len(str(archify.make_tmp())) == 66
            else:
                with pytest.raises(archify.ArchifyError, match=r"67 characters, at most 66"):
                    archify.make_tmp()
                assert list(d.iterdir()) == []
    finally:
        archify.shutil.rmtree(base, ignore_errors=True)


def test_chrome_looks_where_the_docs_scripts_look(monkeypatch, tmp_path):
    cdp = (ROOT / "docs" / "cdp.mjs").read_text(encoding="utf-8")
    listed = re.findall(r'"([^"]*(?:chrome|msedge|chromium|Google Chrome|chromium-browser)[^"/]*)"', cdp[cdp.index("candidates"):cdp.index("];")])
    assert list(archify.CHROME_PATHS) == listed
    mine = tmp_path / "my-chrome"
    mine.write_text("", encoding="utf-8")
    monkeypatch.setenv("CHROME_PATH", str(mine))
    assert archify.chrome() == str(mine)
    monkeypatch.setenv("CHROME_PATH", str(tmp_path / "gone"))
    monkeypatch.setattr(archify, "CHROME_PATHS", (str(tmp_path / "no"), str(mine)))
    assert archify.chrome() == str(mine)
    monkeypatch.setattr(archify, "CHROME_PATHS", ())
    assert archify.chrome() == ""


@NODE
def test_stopping_leaves_no_process_and_no_file(src, home, temp):
    archify.install(home, src)
    tmp, stop, pids = archify.make_tmp(), threading.Event(), []

    def stop_when_it_has_a_child():
        end = time.time() + 15
        while time.time() < end and not ((tmp / "left.txt").exists() and (tmp / "left.txt").read_text()):
            time.sleep(0.02)
        pids.append(int((tmp / "left.txt").read_text()))
        stop.set()

    threading.Thread(target=stop_when_it_has_a_child, daemon=True).start()
    out = go(home, tmp, "hang", stop=stop, on_start=pids.append)
    assert out["why"] == "cancelled" and len(pids) == 2
    if procs.LINUX:
        assert not procs.group_alive(pids[0]) and all(procs.process_start(p) is None for p in pids)
    assert archify.remove_tmp(tmp) is True and list(temp.iterdir()) == []


@NODE
def test_the_time_limit_stops_it(src, home, temp):
    archify.install(home, src)
    pids, began = [], time.monotonic()
    out = go(home, archify.make_tmp(), "hang", timeout=1, on_start=pids.append)
    assert out["why"] == "timeout" and time.monotonic() - began < 15
    if procs.LINUX:
        assert not procs.group_alive(pids[0])


@NODE
def test_a_failure_gives_its_code_and_output(src, home, temp):
    archify.install(home, src)
    out = go(home, archify.make_tmp(), "fail")
    assert (out["rc"], out["why"]) == (2, "") and '"fail"' in out["output"]


def test_remove_tmp_only_removes_its_own_folders(temp, tmp_path):
    other, named = temp / "other", tmp_path / "chief-ax-1"
    for d in (other, named):
        d.mkdir()
        assert archify.remove_tmp(d) is False and d.is_dir()
    assert archify.remove_tmp("") is False and archify.remove_tmp(None) is False
    if os.name != "nt":
        link = temp / "chief-ax-link"
        link.symlink_to(named)
        assert archify.remove_tmp(link) is False and named.is_dir()


def test_the_command_installs_and_refuses(src, home, monkeypatch, capsys):
    monkeypatch.setattr(chief, "HOME", home)
    monkeypatch.setattr(sys, "argv", ["chief.py", "archify", "install", str(src)])
    chief.main()
    assert str(archify.folder(home)) in capsys.readouterr().out
    archify.shutil.rmtree(home / "tools")
    extra(src)
    with pytest.raises(SystemExit) as e:
        chief.main()
    assert e.value.code not in (0, None) and nothing_installed(home)
