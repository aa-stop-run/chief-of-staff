"""Scope check, start: a new request's first worker gets the earlier open requests of its project."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import prompts_pt  # noqa: E402
from features import Features  # noqa: E402
from test_auto_review import Fake  # noqa: E402


def _world(root, scope_check=True, touched=lambda f: [], landed=None):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    fake = Fake()
    fake.stopped = []
    kw = {"landed": landed} if landed else {}
    fs = Features(root, fake.launch, fake.is_active, auto_review=True, scope_check=scope_check, touched=touched,
                  on_release=fake.stopped.append, **kw)
    return fs, fake


def test_a_new_request_with_an_earlier_one_open_gets_the_list_and_the_block(tmp_path):
    fs, fake = _world(tmp_path, touched=lambda f: ["gateway/proxy.py"])
    a = fs.create("LexIA", "B1 proxy", "x", None, kind="fix")
    b = fs.create("LexIA", "B1 proxy again", "y", None, kind="fix")
    assert "scope" not in a and b["scope"] == {"checking": True}
    text = (tmp_path / "features" / b["id"] / "open-requests.md").read_text(encoding="utf-8")
    assert a["id"] in text and "gateway/proxy.py" in text
    assert "scope.json" in fake.calls[-1]["task"] and "scope.json" not in fake.calls[0]["task"]


def test_nothing_changes_when_off_alone_or_excluded(tmp_path):
    off, fake = _world(tmp_path / "off", scope_check=False)
    off.create("LexIA", "A", "x", None, kind="fix")
    b = off.create("LexIA", "B", "y", None, kind="fix")
    assert "scope" not in b and not (tmp_path / "off" / "features" / b["id"] / "open-requests.md").exists()
    on, _ = _world(tmp_path / "on")
    on.create("LexIA", "A", "x", None, kind="fix")
    c = on.create("LexIA", "C", "z", None, kind="analysis")
    assert "scope" not in c


def test_portuguese_requests_get_the_portuguese_block(tmp_path):
    fs, fake = _world(tmp_path)
    fs.create("LexIA", "A", "x", None, kind="fix", lang="pt")
    fs.create("LexIA", "B", "y", None, kind="fix", lang="pt")
    assert prompts_pt.SCOPE_BLOCK.split("{")[0][:40] in fake.calls[-1]["task"]
