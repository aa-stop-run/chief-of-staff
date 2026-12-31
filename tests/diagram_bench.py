"""What the diagram tests share: a small stand-in for Archify that drafts, builds and finalizes, installed in a home of its own."""
import json
import os
import tempfile
from pathlib import Path

import archify
from test_archify import source

FAKE = r"""
import { appendFileSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { execFileSync, spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { join } from "node:path";
const args = process.argv.slice(2), { FAKE_MODE: mode = "pass", FAKE_LOG: log, FAKE_GATE: gate } = process.env, cmd = args[0];
const opt = (n) => args[args.indexOf(n) + 1], sha = (b) => createHash("sha256").update(b).digest("hex");
log && appendFileSync(log, cmd + " " + JSON.stringify(args) + "\n");
const end = (rc, o) => { console.log(JSON.stringify(o)); process.exit(rc); };
const diagnosed = (code, message) => ({ ok: false, status: "error", diagnostics: [{ code, severity: "error", message }] });
if (cmd === "guide") { console.log("GUIDE FOR " + args[2]); process.exit(0); }
if (cmd === "draft") {
  if (mode === "baddraft") end(1, diagnosed("draft/input", "no origin here"));
  const dir = join(opt("--out-dir"), "s1");
  mkdirSync(dir, { recursive: true });
  const root = opt("--repo-root"), revision = execFileSync("git", ["-C", root, "rev-parse", "HEAD"], { encoding: "utf8" }).trim();
  writeFileSync(join(dir, "session-1.json"), JSON.stringify({ type: args[1], root, revision, question: readFileSync(opt("--brief"), "utf8") }));
  writeFileSync(join(dir, "EVIDENCE.md"), "# evidence");
  end(0, { ok: true, command: "draft", session: join(dir, "session-1.json"), evidenceFile: join(dir, "EVIDENCE.md") });
}
if (mode === "hang") { spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" }); writeFileSync(join(process.env.TMPDIR, "up"), ""); await new Promise(() => setInterval(() => {}, 1000)); }
while (gate && !existsSync(gate)) await new Promise((r) => setTimeout(r, 20));
if (mode === "refuse") end(1, diagnosed("viewer/viewport-overflow", "the label does not fit in " + process.env.TMPDIR));
if (mode === "nochrome") end(2, { ok: false, status: "skipped", diagnostics: [{ code: "viewer/chrome-startup-timeout", severity: "error", message: "Chrome did not start" }] });
let input, page, revision, type;
if (cmd === "build") {
  const s = JSON.parse(readFileSync(opt("--session"), "utf8")), patch = JSON.parse(readFileSync(opt("--patch"), "utf8"));
  const out = mode === "outside" ? join(s.root, "..") : join(opt("--out-dir"), "build-x1");           // the real one makes a folder with a random name
  mkdirSync(out, { recursive: true });
  input = join(out, "candidate.json"); page = join(out, s.type + ".html"); revision = s.revision;
  writeFileSync(input, JSON.stringify({ ...patch, meta: { ...patch.meta, repository: { url: "https://example.com/x/y", revision } } }));
} else { [, type, input, page] = args; revision = JSON.parse(readFileSync(input, "utf8")).meta.repository.revision; }
writeFileSync(page, "<title>diagram</title>" + readFileSync(input, "utf8"));
end(0, { ok: true, status: "pass", gates: { validate: "pass", deliver: "pass", check: "pass", "browser-check": "pass" }, diagnostics: [],
  repositoryReferences: { status: "verified", revision, count: 1 }, specification: { path: input, sha256: sha(readFileSync(input)) }, artifact: { path: page, sha256: sha(readFileSync(page)) } });
"""
COMPACT = "intro\n\n## Compact graphs\n\nWrite `meta.title`.\n\n## Extracted inventories\n\nnot this\n"
DRAWING = {"meta": {"title": "T"}, "components": [{"id": "a", "sources": [{"path": "a.py", "line": 1}]}, {"id": "b", "sources": [{"path": "app/b.py", "line": 1}]}]}


class Fake:
    """Archify's stand-in installed in `home`, and a short temporary folder of its own."""

    def __init__(self, root: Path, home: Path, monkeypatch):
        self.home, self.mp, self.log, self.gate = home, monkeypatch, root / "archify-log.txt", root / "archify-gate"
        self.temp = Path(tempfile.mkdtemp(prefix="t-"))
        monkeypatch.setattr(tempfile, "tempdir", str(self.temp))
        monkeypatch.setenv("TMPDIR", str(self.temp))
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        src = source(root / "audited-diagrams", FAKE)
        (src / "references" / "repository-authoring.md").write_text(COMPACT, encoding="utf-8")
        self.hash = archify.tree_hash(src)
        monkeypatch.setattr(archify, "TREE_HASH", self.hash)
        archify.install(home, src)

    def mode(self, m: str) -> None:
        self.mp.setenv("FAKE_MODE", m)

    def hold(self) -> None:
        self.mp.setenv("FAKE_GATE", str(self.gate))

    def ran(self, cmd: str) -> int:
        return sum(1 for ln in self.log.read_text(encoding="utf-8").splitlines() if ln.startswith(cmd + " ")) if self.log.exists() else 0

    def close(self) -> None:
        self.gate.write_text("", encoding="utf-8")
        archify.shutil.rmtree(self.temp, ignore_errors=True)


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def tree(d: Path) -> dict:
    """The files of a folder and what they hold, to prove that nothing changed."""
    return {str(Path(at) / n): (Path(at) / n).read_bytes() for at, _, names in os.walk(d) for n in names}
