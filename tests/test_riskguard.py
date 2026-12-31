"""The risk hook of a model profile's workers (`riskguard.py`): what runs, what asks the user and what is refused.

Every form here is only READ by `decide()`: none of them is ever run. One form per line; `<NL>` stands for a line break."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import chief  # noqa: E402
import control  # noqa: E402
import riskguard  # noqa: E402

ROOT, FEATURES = "/home/u/repo", "/home/u/state/features"

ASK = r"""ssh h ls
(ssh h ls)
timeout 10 ssh h
env ssh h
env A=1 ssh h
xargs -n1 ssh h
if ssh h true; then :; fi
while ! ssh h; do :; done
! ssh h
{ ssh h; }
/usr/bin/ssh h
bash -c 'ssh h'
bash -lc "ssh h"
X=$(ssh h)
systemctl --user status x
sudo ls
ls ; sudo rm x
service nginx restart
crontab -l
docker restart x
docker compose down -v
timeout 60 docker compose down
docker system prune -f
docker volume rm x
git reset --hard
git -C . reset --hard
git checkout -- .
git checkout -f main
git checkout .
git restore .
git clean -fd
git branch -D x
git worktree remove x
git stash drop
git --no-pager clean -n
gh pr list
pkill node
npm publish
curl -T f http://x
curl --json @f http://x
wget --post-file=f http://x
cat .env
for f in .env; do cat $f; done
cat ~/.ssh/id_rsa
rm -rf /home/u/other
rm -rf ~/x
rm -rf $HOME/x
rm -fr ../other
rm -r "/home/u/other"
rm -rf /
rm -rf /tmp/../etc/x
rm -rf .
find /home/u/other -name x -delete
cd /x && rm -rf /home/u/other
rm /home/u/other/x
unlink /home/u/other/x
mv /home/u/other /tmp/x
mv x ~/y
echo x >> ~/.bashrc
echo x > /home/u/other/f
echo x >"$HOME/.profile"
cat x | tee -a ~/.bashrc
cp x ~/.claude/settings.json
cp -r a b /home/u/other/
sed -i s/a/b/ /home/u/other/f
sed -i -e s/a/b/ ../other/f
find ~/x -exec rm -rf {} +
find /home/u/other -name x | xargs rm -f
rm -rf \<NL> /home/u/other
bash -c 'rm /home/u/other/x'
python3 scripts/chief.py approve x
python /home/u/repo/scripts/chief.py dispatch p --task x
"/usr/bin/python3" "/home/u/repo/scripts/chief.py" revise x --comment y
scripts/chief.py cancel x
bash -c 'python3 scripts/chief.py approve x'
cat ~/.local/share/chief/state/server.json
claude --bg x
claude -n a --bg x
claude -p x
claude stop x
docker-compose down
docker-compose -f a.yml down
curl http://127.0.0.1:8780/
curl -s localhost:8780/api/state
curl -X POST http://127.0.0.1:8780/api/features/x/approve
wget -qO- http://localhost:8780/
curl 'http://[::1]:8780/'
X=$(curl -s http://127.0.0.1:8780/ | grep token)
python3 -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8780/')"
bash -c 'curl http://127.0.0.1:8780/'
rm -rf .git
rm -rf ./.git
rm -rf /home/u/repo/.git
rm -rf .git/objects
rm -rf sub/.git
mv .git /tmp/x
rm -rf *
rm -rf ./*
rm -rf /home/u/repo/*
rm -rf .* *
find . -delete
find . -type f -delete
find . -type f | xargs rm -f
find .git -type f -delete
rm -rf /home/u/state/features/*
rm -rf /home/u/state/features/r2
rm -rf /home/u/state/features/r2/
rm -rf /home/u/state/features/r2/*
rm -rf /home/u/state/features/r2/work
cd /home/u/state/features/r2/work && rm -rf *
cd /home/u/state/features && rm -rf r2
rm -rf /home/u/state/features
echo x > .git/config
sed -i s/a/b/ .git/config
cd /home/u/other && rm -rf x
cd ~ && rm -rf x
cd .. && rm -rf other
git branch --delete --force x
git branch -d -f x
git branch -f x HEAD~3
git branch -Df x
git update-ref -d refs/heads/x
git -C . update-ref -d refs/heads/x
git reflog expire --expire=now --all
git reflog delete HEAD@{1}
git gc --prune=now
git prune
bash -c 'git branch --delete --force x'"""

DENY = r"""git push
git -C . push
git -C '/a b' push
git -c a.b=c push
git --no-pager push
git --git-dir=.git push
git --git-dir .git push
bash -c 'git push origin x'
env git push
timeout 5 git push
/usr/bin/git push
git -C . remote add x y
git remote set-url origin y
git remote rm x
for i in 1; do git -C . push; done
git \<NL> push
git \<NL>  -C . \<NL>  push
env -u X git push
timeout --signal KILL 5 git push
\git push
git lfs push origin main
git subtree push -P a b c
git send-pack x
git config remote.origin.url y
git config --local remote.origin.pushurl y
git config set remote.origin.url y
git config --add remote.origin.fetch y
git config --unset remote.origin.url
git config --remove-section remote.origin
git config --global url.x.insteadOf y
git -C . config remote.origin.url y"""

RUN = r"""git stash push -m x
git log --grep=push
grep -r 'git push' .
echo "git push"
git status; echo push
git remote -v
git commit -m 'push it'
def echo(service: str)
x = 'service'
grep -rn ssh .
echo "ssh host"
git checkout -b x
git checkout main
git restore --staged x
git diff -- x
docker ps
docker compose up -d
docker compose logs x
rm -rf build
rm -rf ./node_modules
rm -rf /tmp/x
rm -rf $T/x
rm x.txt
rm -rf /home/u/repo/build
rm -rf x 2>/dev/null
find . -name x -delete
cat .env.example
cat env.txt
python3 x.py
curl -s http://x
git worktree add x
git config --get remote.origin.url
git config --get-regexp remote.*
git config get remote.origin.url
git config remote.origin.url
git config remote.origin.url 2>/dev/null
git config -l
git config user.name x
git config remote.origin.url; echo x
mv a b
mv /tmp/a .
cp /home/u/other/x .
cp ~/x /tmp/y
echo x > out.txt
echo x > /tmp/y
echo x 2>/dev/null >&2
cat > /home/u/state/features/r1/spec.md
sed -n 1,5p /home/u/other/f
sed -i s/a/b/ f
sed -i '/x/d' f
find . -name x | xargs rm -f
find /home/u/other -name x | xargs grep y
echo "a -> /home/u/x"
python3 scripts/chief.py status
python3 scripts/chief.py home
python3 /home/u/repo/scripts/proposals.py add --project p
"/usr/bin/python3" "/home/u/repo/scripts/testslot.py" --home "/home/u/s" run -- bash -c 'make test'
grep -n "chief.py approve" README.md
claude --version
claude agents --json
rm -rf \<NL> build
docker-compose ps
curl -s http://127.0.0.1:8000/health
curl http://localhost:8790/
curl http://localhost:87801/
rm -f .git/index.lock
rm -rf .github/x
rm .gitignore
rm -rf build/*
rm *.pyc
rm -rf /tmp/x/*
rm -rf /tmp/x/.git
cd /tmp/x && rm -rf *
cd /tmp/x && rm -rf .git
cd build && rm -rf *
cd "$T" && rm -rf *
cd /home/u/state/features/r2/work && rm -rf build
rm /home/u/state/features/r2/report.md
find . -name '*.pyc' -delete
find . -type d -name __pycache__ -exec rm -rf {} +
cat .git/HEAD
git branch
git branch -d x
git branch --format='%(refname)'
git branch --merged main
git branch feat/fix-D
git update-ref refs/heads/x HEAD
git reflog
git gc
git worktree prune
cd sub && echo x > ../y.txt"""

PROTOTYPE_FORMS = [(want, c) for want, text in (("ask", ASK), ("deny", DENY), (None, RUN)) for c in text.split("\n")]

SLOW = {"empty lines": "echo a" + "\n" * 5000 + "echo b", "spaces": "echo a" + " " * 90000 + "b", "heredoc": "cat > x <<'E'\n" + "some words = here (a, b)\n" * 3600 + "E",
        "lines of spaces": "echo a" + "\n \t" * 5000 + "b", "one line": "echo " + "a-b_c=1 " * 11000, "-x": "env" + " -x" * 20000, "A=1": "A=1 " * 20000,
        "git options": "git" + " -x" * 20000, "config words": "git config " + "a.b " * 20000, "sed": "sed -i " + "a " * 40000, "dollar quotes": "$HOME/" * 14000,
        "many commands": "cd a; rm x; mkdir y; git add z; " * 3000, "nice -n": "nice -n " * 24, "nice -n 5": "nice" + " -n 5" * 24, "env -u": "env -u " * 24,
        "kill-after": "timeout" + " --kill-after 5" * 24, "1=1": "env" + " 1=1" * 24, "git -c": "git" + " -c" * 40, "git -c quoted": "git" + " -c 'a'" * 24,
        "docker -f": "docker" + " -f" * 40, "docker -f compose": "docker" + " -f compose" * 24, "many folders": "cd a;" * 19000, "quotes": "echo " + "'a;b' " * 15000,
        "one quote": "echo '" + "a;b " * 20000, "heredocs": "cat <<A\n" * 10000, "escapes": 'echo "' + '\\"' * 40000, "redirections": "echo a>b " * 10000, "unset": "git config " + "--unset " * 2500}


def said(command, root=ROOT, dirs=(FEATURES,), **kw):
    return riskguard.decide(command.replace("<NL>", "\n"), root, dirs, **kw)[0]


def test_the_forms_are_all_there():
    assert [sum(w == want for w, _ in PROTOTYPE_FORMS) for want in ("ask", "deny", None)] == [128, 31, 91]


@pytest.mark.parametrize("want,command", PROTOTYPE_FORMS)
def test_every_known_form(want, command):
    assert said(command) == want


# ---------------------------------------------------------------- Windows: the CI runs there, and so may the Chief
@pytest.fixture
def windows_home(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, "C:\\Users\\u")


def test_the_forms_do_not_depend_on_a_windows_home(windows_home):
    assert [(w, c) for w, c in PROTOTYPE_FORMS if said(c) != w] == []


@pytest.mark.parametrize("root", ["C:/Users/u", "C:\\Users\\u", "c:/users/U"])
def test_the_forms_hold_with_windows_paths(windows_home, root):
    sep = "\\" if "\\" in root else "/"
    forms = [(w, c.replace("/home/u", "C:/Users/u")) for w, c in PROTOTYPE_FORMS]
    assert [(w, c) for w, c in forms if said(c, root + sep + "repo", (sep.join((root, "state", "features")),)) != w] == []


@pytest.mark.parametrize("want,command", [
    ("ask", r"rm 'C:\Users\u\other\x'"), ("ask", "rm /c/Users/u/other/x"), ("ask", r"echo x > 'C:\Users\u\other\x'"), ("ask", "rm D:/x"),
    ("ask", '"C:/Python/python.exe" "C:/Users/u/repo/scripts/chief.py" approve x'),
    (None, r"rm 'C:\Users\u\repo\x'"), (None, "rm /c/users/u/repo/x"), (None, "rm x.txt"), (None, "mv a b"), (None, "rm -rf ~/.claude/jobs/ab/tmp/x")])
def test_windows_ways_to_write_a_path(windows_home, want, command):
    assert said(command, "C:\\Users\\u\\repo", ()) == want


# ---------------------------------------------------------------- what cannot be read, and time
@pytest.mark.parametrize("command", [None, 7, "", ["ls"], "a" * 100_001])
def test_what_cannot_be_read_asks(command):
    assert riskguard.decide(command, ROOT)[0] == "ask"


@pytest.mark.parametrize("name", SLOW)
def test_the_worst_cases_are_decided_in_time(name):
    start = time.process_time()                # its own time: other workers' suites share the machine
    riskguard.decide(SLOW[name], ROOT)
    assert time.process_time() - start < 2


def test_the_request_and_inbox_folders_can_be_written_into():
    assert riskguard.decide("cp n.md /home/u/vault/inbox/", ROOT, ("/home/u/vault/inbox",))[0] is None
    assert riskguard.decide("cp n.md /home/u/vault/", ROOT, ("/home/u/vault/inbox",))[0] == "ask"


# ---------------------------------------------------------------- git and folders outside the project, and writing about a push
OUTSIDE_ASK = r"""git -C /home/u/other commit -am x
git -C /home/u/other checkout main
cd /home/u/other && git commit -am x
git -C /home/u/other branch new
git -C /home/u/other branch -d old
git -C /home/u/other tag v1
git -C /home/u/other tag -d v1
git -C '/home/u/my other' commit -m x
git -C $HOME/x commit -m y
git -C /home/u/repo -C ../other commit -m y
mkdir /home/u/other/z
touch /home/u/other/z
mkdir '/home/u/my other'
mkdir -p "$HOME/x"
bash -c 'mkdir /home/u/other/z'"""
OUTSIDE_RUN = r"""git -C /home/u/other log
git -C /home/u/other status
git -C /home/u/other branch
git -C /home/u/other branch -a
git -C /home/u/other branch 2>/dev/null
git -C /home/u/other branch | cat
git -C /home/u/other tag<NL>ls
git -C /home/u/other tag
git -C /home/u/other tag -l
git -C . commit -m x
cd /tmp/a && git init
mkdir -p sub/x
mkdir -m 755 build
touch x 2>/dev/null
touch /home/u/repo/src/x
mkdir -p /home/u/state/features
mkdir -p ~/.claude/jobs/ab/tmp
mkdir -p ~/.claude/jobs/ab/tmp/x
git commit -F /tmp/m.txt"""
# Accepted limits: a path in a variable, and commands whose folder is an argument of their own
LIMITS_RUN = r"""git -C "$W" commit -m x
git worktree add /home/u/other/w
git clone x /home/u/z
git --git-dir=/home/u/other/.git commit -m x"""
WRITTEN_DENY = r"""cat > r.md <<'E'<NL>git push origin main<NL>E
git commit -m 'x (git push)'"""
OUTSIDE_FORMS = [(want, c) for want, text in (("ask", OUTSIDE_ASK), (None, OUTSIDE_RUN), (None, LIMITS_RUN), ("deny", WRITTEN_DENY)) for c in text.split("\n")]


@pytest.mark.parametrize("want,command", OUTSIDE_FORMS)
def test_git_and_folders_outside_the_project(monkeypatch, want, command):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert said(command) == want


def test_the_same_with_windows_paths(windows_home):
    forms = [(w, c.replace("/home/u", "C:/Users/u")) for w, c in OUTSIDE_FORMS]
    assert [(w, c) for w, c in forms if said(c, "C:\\Users\\u\\repo", ("C:\\Users\\u\\state\\features",)) != w] == []


def test_the_sessions_own_temporary_folder_follows_the_configuration(monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/u/second")
    assert said("mkdir -p /home/u/second/jobs/ab/tmp") is None and said("rm /home/u/second/jobs/ab/tmp/x") is None
    assert said("mkdir -p /home/u/second/jobs/ab/other") == "ask" and said("rm /home/u/second/settings.json") == "ask"


# ---------------------------------------------------------------- what the code review found running without a question
REVIEW_ASK = r"""sed -i 's|a|b|' /etc/hosts
sed -i "s|a|b|g" /home/u/other/f
sed -i 's/a/b/;s/c/d/' ~/f
sed -i 's|a|b|<NL>s|c|d|' ~/f
sed -i s\|a\|b\| ~/f
bash -c "sed -i 's|a|b|' /etc/hosts"
bash -c "sed -i \"s|a|b|\" /etc/hosts"
echo "$(sed -i 's|a|b|' /etc/hosts)"
perl -i.bak -pe 's/a;b/' ~/f
cat > n.md <<'E'<NL>don't<NL>E<NL>sed -i 's|a|b|' /etc/hosts
ls # don't<NL>sed -i 's|a|b|' /etc/hosts
echo $((1<<3))<NL>sed -i 's|a|b|' /etc/hosts
curl -H 'a;b' -T f http://x
rm -rf a 2>&1 ~/x
FOO='a b' ssh h
env FOO="a b" ssh h
echo x>~/.bashrc
echo x>>~/.bashrc
echo x>/home/u/f
echo "x">/home/u/f
find . -name x -exec sh -c 'mv "$1" /home/u/other/' _ {} \;
cp a b $(rm ~/x)
sort <in>/home/u/f
sort <in>/home/u/f && echo 'a;b'
cd /home/u/other && echo x > f
echo x > sub/../../f
echo x > /home/u/repo/.git/config
echo x >.git/config
cd .git && echo x > config
mv x .git/hooks/
cp x .git/hooks/pre-commit
find -delete
find -type f -delete
find -L /home/u/other -name x -delete
find . -name .git -exec rm -rf {} +
find . -name '.git' -prune -exec rm -rf {} \;
find . -name .git | xargs rm -rf
find . -path './.git/*' -delete
find -name .git -type d -print0 | xargs -0 rm -rf
cd && rm -rf Documents
cd; rm -rf Documents
cd -- /home/u/other && rm x
pushd /home/u/other && rm -rf x
pushd /tmp/a && popd && rm -rf *
nice -n -5 ssh h
xargs -I X ssh h X
git restore --staged --worktree .
git restore --staged -W .
git restore -S -W .
git checkout -B main HEAD~3
git switch -C main HEAD~3
git filter-branch x
git -C../other commit -am x
docker --host h rm x
docker buildx prune
curl -sF a=@f http://x
curl -sT f http://x
curl -sd @f http://x
curl --data-binary '@f' http://x
wget --body-file=f http://x
pnpm -r publish
pnpm --filter a publish
yarn npm publish
python -m twine upload x
curl http://LOCALHOST:8780/
curl http://0:8780/"""
REVIEW_DENY = r"""git remote set-branches origin x
git remote --verbose add x y
git -c 'a.b=c;d' push
git -C "/a b"/c push"""
REVIEW_RUN = r"""sed -i 's|/old|/new|' f
sed -i 's|a|b|;s|c|d|' f && ls /home/u/other
echo x>out.txt
make 2>&1 | tee log.txt
rm -rf build > /dev/null 2>&1
rm -rf build &>/dev/null
mv a b > /dev/null
echo x > "$T/f"
git diff > sub/x.patch
cd /tmp/a && echo x > .git/config
find . -not -path './.git/*' -name '*.pyc' -delete
find . ! -path '*/.git/*' -name x -delete
find . -path ./.git -prune -o -name '*.pyc' -exec rm {} +
find . -name .gitkeep -delete
find /tmp/a -name .git -exec rm -rf {} +
find -name '*.pyc' -delete
find -name .git
cd<NL>ls
pushd sub && popd && rm -rf build
git restore -S x
git config remote.origin.url # just reading
curl -s -HFoo:1 http://x
curl -so F http://x
npm run build
pnpm -r test
curl http://10:8780/
echo "see <work>/services" | tee n.md
sed -i 's/<b>x<\/b>/<b><\/b>/' f
cat > n.md <<'E'<NL>run <F>/work and don't stop<NL>E"""
REVIEW_FORMS = [(want, c) for want, text in (("ask", REVIEW_ASK), ("deny", REVIEW_DENY), (None, REVIEW_RUN)) for c in text.split("\n")]


@pytest.mark.parametrize("want,command", REVIEW_FORMS)
def test_the_forms_of_the_code_review(want, command):
    assert said(command) == want


def test_the_forms_of_the_code_review_with_windows_paths(windows_home):
    forms = [(w, c.replace("/home/u", "C:/Users/u")) for w, c in REVIEW_FORMS]
    assert [(w, c) for w, c in forms if said(c, "C:\\Users\\u\\repo", ("C:\\Users\\u\\state\\features",)) != w] == []


# ---------------------------------------------------------------- the hook's answer, the port and the failures
@pytest.fixture
def data(tmp_path):
    """The Chief's data folder."""
    home = tmp_path / "data"
    (home / "state").mkdir(parents=True)
    return home


def answer(event, data, **kw):
    """"" or what the hook answers."""
    out = riskguard.guard(event if isinstance(event, str) else json.dumps(event), data, **{"env": {}, **kw})
    return json.loads(out)["hookSpecificOutput"] if out else ""


def bash(command, cwd=ROOT):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": cwd}


def test_a_normal_command_gets_no_answer(data):
    assert answer(bash("ls -la"), data) == ""


def test_a_risky_one_asks_and_says_which_rule(data):
    got = answer(bash("ssh h ls"), data)
    assert got["hookEventName"] == "PreToolUse" and got["permissionDecision"] == "ask" and "ssh" in got["permissionDecisionReason"]


def test_a_push_is_refused_with_the_way_out(data):
    got = answer(bash("git push origin main"), data)
    assert got["permissionDecision"] == "deny"
    assert "Write" in got["permissionDecisionReason"] and "git commit -F" in got["permissionDecisionReason"]


@pytest.mark.parametrize("text", ["", "not json", "[]", "7", "{}", '{"tool_input": "x"}', '{"tool_input": {"command": 7}}'])
def test_an_unreadable_event_asks(data, text):
    assert answer(text, data)["permissionDecision"] == "ask"


def test_a_failure_of_its_own_asks(data, monkeypatch):
    monkeypatch.setattr(riskguard, "decide", lambda *a, **k: 1 / 0)
    assert answer(bash("ls"), data)["permissionDecision"] == "ask"


def test_the_project_folder_wins_over_the_current_one(data):
    inside = bash("rm ../x", ROOT + "/sub")
    assert answer(inside, data, env={"CLAUDE_PROJECT_DIR": ROOT}) == ""
    assert answer(inside, data)["permissionDecision"] == "ask"


def test_the_worker_may_write_its_request_and_the_inbox():
    data, inbox = Path("/home/u/data"), "/home/u/vault/inbox"
    note = bash(f"echo x > {inbox}/n.md")
    assert answer(bash("echo x > /home/u/data/state/features/r/x.md"), data) == ""
    assert answer(note, data, inbox=inbox) == "" and answer(note, data)["permissionDecision"] == "ask"
    assert answer(bash("echo x > /home/u/data/projects.json"), data, inbox=inbox)["permissionDecision"] == "ask"


def test_the_port_is_read_at_each_command(data):
    asks = lambda port: answer(bash(f"curl http://127.0.0.1:{port}/"), data) != ""  # noqa: E731
    assert riskguard.chief_port(data) == 8780 and asks(8780) and not asks(9001)
    (data / "projects.json").write_text('{"dashboard_port": 9001}', encoding="utf-8")
    assert riskguard.chief_port(data) == 9001 and asks(9001)
    control.announce(data / "state", 9123, "tok")
    assert riskguard.chief_port(data) == 9123 and asks(9123) and not asks(9001)


@pytest.mark.parametrize("config", ['{"dashboard_port": true}', '{"dashboard_port": "9001"}', "[]", "not json"])
def test_an_odd_configuration_means_the_default_port(data, config):
    (data / "projects.json").write_text(config, encoding="utf-8")
    (data / "state" / "server.json").write_text('{"port": 91', encoding="utf-8")             # half written
    assert riskguard.chief_port(data) == 8780


def test_the_token_is_never_in_the_answer(data):
    control.announce(data / "state", 9123, "tok-secret")
    out = riskguard.guard(json.dumps(bash("curl http://127.0.0.1:9123/")), data, env={})
    assert '"ask"' in out and "tok-secret" not in out


def run_hook(command, text: bytes, **env):
    r = subprocess.run(command, shell=isinstance(command, str), input=text, capture_output=True, timeout=60, env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else ""


@pytest.mark.parametrize("text", [b"\xff\xfe", b"", b"{"])
def test_bytes_that_are_not_an_event_ask(data, text):
    assert run_hook([sys.executable, riskguard.__file__, str(data)], text) == "ask"


# ---------------------------------------------------------------- the plugin that carries it to a worker
def hook_of(plugin):
    hooks = json.loads((plugin / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert list(hooks) == ["PreToolUse"]
    (entry,) = hooks["PreToolUse"]
    (hook,) = entry["hooks"]
    return entry["matcher"], hook


@pytest.fixture
def spaced(tmp_path, monkeypatch):
    monkeypatch.setattr(chief, "HOME", tmp_path / "with space")
    monkeypatch.setattr(chief, "STATE", tmp_path / "with space" / "state")
    monkeypatch.setattr(chief, "vault_enabled", lambda: False)


def test_the_plugin_has_the_hook_with_its_limits(spaced):
    d = chief.risk_plugin()
    matcher, hook = hook_of(d)
    assert d == chief.STATE / "profile-plugin"
    assert json.loads((d / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["name"] == "chief-profile"
    assert matcher == "Bash" and hook["type"] == "command" and hook["timeout"] == 10 and hook["onFailure"] == "block"


def test_the_plugin_command_really_decides(spaced):
    command = hook_of(chief.risk_plugin())[1]["command"]
    ask = lambda what: run_hook(command, json.dumps(bash(what)).encode(), CLAUDE_PROJECT_DIR=ROOT)  # noqa: E731
    assert (ask("ssh h ls"), ask("git push"), ask("ls")) == ("ask", "deny", "")


def test_the_vault_inbox_is_given_only_with_a_vault(spaced, monkeypatch, tmp_path):
    assert hook_of(chief.risk_plugin())[1]["command"].endswith(f'"{chief.HOME.as_posix()}"')
    monkeypatch.setattr(chief, "vault_enabled", lambda: True)
    monkeypatch.setattr(chief, "VAULT", tmp_path / "my vault")
    assert hook_of(chief.risk_plugin())[1]["command"].endswith(f'"{(tmp_path / "my vault" / "inbox").as_posix()}"')


def test_a_new_port_needs_no_new_plugin(spaced):
    d = chief.risk_plugin()
    files = [d / ".claude-plugin" / "plugin.json", d / "hooks" / "hooks.json"]
    stamps = [f.stat().st_mtime_ns for f in files]
    curl = json.dumps(bash("curl http://127.0.0.1:9123/")).encode()
    command = hook_of(d)[1]["command"]
    assert run_hook(command, curl) == ""
    control.announce(chief.STATE, 9123, "tok")
    chief.risk_plugin()
    assert run_hook(command, curl) == "ask" and [f.stat().st_mtime_ns for f in files] == stamps
