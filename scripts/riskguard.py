"""The risk hook of a model profile's workers: a PreToolUse hook on Bash that lets a command run, asks the user, or refuses it.

A worker on a profile (a model that is not Claude) cannot use Claude Code's auto mode checks, so `chief.build_command` starts it in
`acceptEdits` with `Bash` allowed, and this hook stops the commands that need a decision: other machines, services, containers, work or
history that would be lost, files outside its folders, the Chief itself. `git push` and changes of remotes are refused.

It avoids accidents; it is no barrier against a model that wants to get round it: paths in variables, scripts and `python -c` run
without a question. `docs/reference/workers.md` has the groups and the known limits. Standard library only: it runs at every command."""
import functools
import itertools
import json
import os
import posixpath
import re
import shlex
import sys
from pathlib import Path

import control
import home

DEFAULT_PORT = 8780
MAX_COMMAND = 100_000
MAX_PATH = 4096
MAX_NESTED = 20
MAX_TAG = 80
ASKED = "This needs the user's decision ({rule})."
REFUSED = ("git push and changes of remotes are left to the user. Do not retry it another way. "
           "If you are only writing about it, use the Write tool, or git commit -F <file>.")

# ---------------------------------------------------------------- the patterns (proved form by form in tests/test_riskguard.py)
# Each option is read in ONE way only: two readings of the same word make the time double with every repetition (`nice -n nice -n …`)
V = r"(?:'[^'\n]*'|\"[^\"\n]*\"|[^\s'\"])+"           # one value, with its quotes
WRAP = (r"(?:(?:exec|nohup|time|command|setsid|nice|env|xargs|timeout|stdbuf)\b(?:\s+(?:-[uksnILPdEaC]\s+(?:-\d\S*|[^\s-]\S*)|"
        r"--(?:signal|kill-after|unset|adjustment)\s+[^\s-]\S*|-(?![uksnILPdEaC]\s|-(?:signal|kill-after|unset|adjustment)\s)\S+|\d\S*|[A-Za-z_]\w*=(?:" + V + r")?|\{\}))*\s+)*")
# The start of a command: of the line, after a separator, in `$(…)`, after `bash -c '`, `do`, `then`… and behind assignments and wrappers
S = (r"(?:^|[;&|\n({`!]|-\w*c\s+\$?['\"]|\beval\s+['\"]?|\b(?:do|then|else|elif|if|while|until)\b)\s*(?:\w+=(?:" + V + r")?\s+)*" + WRAP + r"(?:\\|(?:~|\$HOME)?/[\w./-]*/)?")
GIT_OPTIONS = r"(?:\s+(?:-[Cc]\s+" + V + r"|--(?:git-dir|work-tree|namespace)\s+[^\s-]\S*|-(?![Cc]\s|-(?:git-dir|work-tree|namespace)\s)\S+))*"
GIT = S + r"git\b" + GIT_OPTIONS + r"\s+"
R = r"[^\n;|&]*(?:(?:(?<=>)&|&(?=>))[^\n;|&]*)*"      # the rest of the same command; the & of `2>&1` and `&>` does not end it
DOCKER_VALUE = r"(?:file|project-name|profile|context|env-file|project-directory|host|config|log-level|builder)"
DENY = {
    "push": GIT + r"(?:push|send-pack|(?:lfs|subtree)\s+push)\b",
    "remote": GIT + r"(?:remote\s+(?:-\S+\s+)*(?:add|set-url|set-branches|rm|remove|rename)\b|config\s+(?!" + R + r"(?:--get|--list|-l\b)|get\b|list\b)"
              + r"(?=" + R + r"(?<=\s)['\"]?(?:remote|url)\.)(?:"       # a quick no for the rest, which is slow to look for
              + R + r"(?:--unset|--remove-section|--rename-section|\bunset\s|\b(?:remove|rename)-section)" + R + r"\s['\"]?(?:remote|url)\.|"
              + R + r"(?<=\s)['\"]?(?:remote|url)\.[^\s;|&]+[ \t]+(?!\d?>|#)[^\s;|&)]))",
}
ASK = {
    "ssh": S + r"(?:ssh|scp|sftp|rsync)\s",
    "service": S + r"(?:sudo|systemctl|crontab|reboot|shutdown)\b",
    "service-old": S + r"service\s+[\w@.-]+\s+(?:start|stop|restart|reload)\b",
    "docker": S + r"docker(?:-compose)?\b(?:\s+(?:compose|container|volume|image|network|system|builder|buildx|-[fpHc]\s+[^\s-]\S*|"
              r"--" + DOCKER_VALUE + r"\s+[^\s-]\S*|-(?![fpHc]\s|-" + DOCKER_VALUE + r"\s)\S+))*\s+(?:down|rm|rmi|prune|stop|kill|restart|exec)\b",
    "git": GIT + r"(?:reset\s" + R + r"--hard|clean\s|branch\s+(?:" + R + r"\s)?(?:-\w*[Df]\w*|--force)(?=\s|$)|update-ref\s+(?:" + R
           + r"\s)?(?:-d|--stdin)\b|reflog\s+(?:expire|delete)\b|prune\b|gc\s+" + R + r"--prune=(?:now|all)|worktree\s+remove|stash\s+(?:drop|clear)|checkout\s+(?:" + R
           + r"\s)?(?:(?:--|-f|--force|\.)(?:\s|$)|-\w*B\b)|restore\s(?!(?:--staged|-S)\s)|restore\s" + R + r"\s(?:--worktree|-\w*W\w*)(?=\s|$)|"
           r"switch\s+(?:" + R + r"\s)?(?:-[fC]\b|--force|--discard-changes)|filter-branch\b)",
    "chief": S + r"(?:['\"]?[\w./~$:-]*python[\d.]*(?:\.exe)?['\"]?\s+(?:-\S+\s+)*)?['\"]?[\w./~$:-]*chief\.py['\"]?\s+(?:approve|revise|cancel|ask|dispatch)\b|\bstate/server\.json",
    "claude": S + r"claude\s+(?:stop|rm|kill|respawn|" + R + r"(?:--bg|--background|-p|--print)(?:\s|$))",
    "gh": S + r"gh\s",
    "kill": S + r"(?:pkill|killall)\b",
    "publish": S + r"(?:(?:npm|pnpm|yarn)\s+(?:" + R + r"\s)?publish(?![\w:-])|(?:[\w./~$:-]*python[\d.]*(?:\.exe)?\s+(?:-\S+\s+)*)?twine\s+upload\b)",
    # `-sF`: letters that take no value may come before the one that sends a file
    "upload": S + r"(?:curl\b" + R + r"\s(?:-[aBfgGiIjklLMnNOpqRsSvZ#0-9]*(?:[TF]|d\s*['\"]?@)|--form|--upload-file|--(?:data|json)\S*\s*['\"]?@)|wget\b" + R + r"--(?:post|body)-file)",
    "secret": r"(?<![\w])\.env(?!\.example|\.sample|\.template|\w)|\.ssh/|\bid_(?:rsa|ed25519)\b",
}
# The arguments are only looked at, so a command inside them (`find … -exec sh -c 'rm …'`) is found too
FILES = re.compile(S + r"(?P<c>rm|unlink|shred|truncate|tee|mv|cp|install|ln|sed|perl|find)\s+(?=(?P<a>" + R + r")(?P<x>\|\s*xargs\s[^\n;|&]*\b(?:rm|unlink|mv)\b)?)")
REDIRECT = re.compile(r"(?<![-=<>])(?:\d|&)?>>?\|?\s*(?P<p>['\"]?[^\s;|&()<>'\"`]+)")
# git that changes the repository it is told to work in. `tag` and `branch` alone, or with options that only list, just read
GIT_WRITES = re.compile(S + r"git\b(?P<o>" + GIT_OPTIONS + r")\s+(?:"
                        r"(?:commit|add|am|apply|merge|rebase|cherry-pick|revert|checkout|switch|restore|reset|stash|pull|mv|rm|init|clone)\b|"
                        r"(?:tag|branch) (?!\d?[<>])[^-\s;|&)]|tag (?:-[adfsu]|--delete\b)|branch (?:-[cCdmMu]|--(?:delete|move|copy)\b))")
GIT_FOLDER = re.compile(r"\s-C\s*(" + V + ")")
MAKES = re.compile(S + r"(?:mkdir|touch)\s+(?P<a>" + R + ")")
CD = re.compile(S + r"(?P<c>cd|pushd|popd)(?=[\s;|&)'\"]|$)(?:[ \t]+(?:--[ \t]+|-[LPe]+[ \t]+)*(?P<d>'[^']*'|\"[^\"]*\"|[^\s;|&)]+))?")
HOME_VAR = re.compile(r"^(?:~|\$HOME|\$\{HOME\})(?=/|$)")
FROM_THE_TOP = re.compile(r"['\"]?(?:/|~|\$HOME|\$\{HOME|[A-Za-z]:[\\/])")     # a path that does not depend on the current folder
FIND_ACTS = re.compile(r"\s-(?:delete\b|(?:exec|execdir|ok)\s+(?:\S*/)?(?:rm|unlink|mv|sed\s+-\S*i)\b)")
FIND_FILTERS = re.compile(r"\s-(?:i?name|i?path|i?regex|newer\w*|[mca](?:time|min)|size|empty)\b")
FIND_OPTION = re.compile(r"-(?:[HLP]|O\d)$")                                       # these come before the folders
# a `find` that looks for `.git` itself, not one that leaves it out (`-not -path`, `-path ./.git -prune -o`)
FIND_GIT = re.compile(r"(?<!!)(?<!-not)\s-i?(?:name|path|wholename|regex)\s+[^\s]*\.git(?=['\"/*\s]|$)(?!\S*\s+-prune\s+-o\b)")
DEVICES = ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")


@functools.lru_cache
def _chief_page(port: int) -> re.Pattern:
    """The dashboard's address anywhere in the text: its page carries the token that approves in the user's name."""
    return re.compile(r"(?i)(?:\b127\.[\d.]+|\blocalhost|\[::1?\]|\b0\.0\.0\.0|(?<![\w.])0):" + str(int(port)) + r"\b")


# ---------------------------------------------------------------- the worker's folders
class Place:
    """Where a worker may write: its project (`root`), its other folders (`dirs`), /tmp and its session's own temporary folder.

    Paths are compared with `/` whatever the system. With a drive letter in play (Windows, Git Bash) `C:\\x`, `C:/x` and `/c/x` are the
    same path, in any case."""

    def __init__(self, root: str, dirs=()):
        user = os.path.expanduser("~")
        self.drives = any(re.match(r"[A-Za-z]:", p) for p in (user, root))
        self.home = self._clean(user)
        self.root = self._clean(root or "/tmp")
        self.dirs = tuple(self._clean(d) for d in dirs if d)
        self.jobs = self._clean(os.environ.get("CLAUDE_CONFIG_DIR") or self.home + "/.claude") + "/jobs"

    def _clean(self, path: str) -> str:
        if self.drives:
            path = re.sub(r"^/([A-Za-z])(?=/|$)", r"\1:", path.replace("\\", "/")).lower()
        return posixpath.normpath(path)

    def full(self, path: str, cwd: str) -> str:
        """The absolute path, or "" when it starts with a variable: unknown here, so it runs (a stated limit)."""
        path = HOME_VAR.sub(lambda _: self.home, path.strip("'\""))
        if not path or path.startswith("$"):
            return ""
        path = self._clean(path)
        if path.startswith("/") or (self.drives and re.match(r"[a-z]:", path)):
            return path
        return self._clean(posixpath.join(cwd, path))

    def outside(self, path: str, cwd: str, itself: bool = False) -> bool:
        """`itself`: the folders themselves are fine too (`find .` starts at, and `cp x .` writes into, the folder)."""
        full = self.full(path, cwd)
        if not full or full in DEVICES or full.startswith("/dev/fd/"):
            return False
        if itself and full in ("/tmp", self.root, *self.dirs):
            return False
        if re.match(re.escape(self.jobs) + r"/[^/]+/tmp(?:/|$)", full):
            return False
        return not any(full.startswith(d.rstrip("/") + "/") for d in ("/tmp", self.root, *self.dirs))

    def precious(self, path: str, cwd: str) -> bool:
        """Inside its folders, but losing it loses history or a whole request: `.git`, everything at the top, a request's folder."""
        full = self.full(path, cwd)
        if not full:
            return False
        if any(full.startswith(d + "/") for d in ("/tmp", self.jobs)) and not (self.root + "/").startswith("/tmp/"):
            return False                       # throw-away copies
        if re.search(r"/\.git(?:/|$)", full) and not full.endswith(".lock"):
            return True
        up, last = posixpath.split(full)
        every = bool(re.fullmatch(r"[.*?{},!\[\]]+", last))
        return any(self._a_request(d, full, every) for d in self.dirs) or (every and up in (self.root, *self.dirs))

    def history(self, path: str, cwd: str) -> bool:
        """Something inside a `.git` that is worth keeping."""
        return bool(re.search(r"/\.git/", self.full(path, cwd))) and self.precious(path, cwd)

    @staticmethod
    def _a_request(folder: str, full: str, every: bool) -> bool:
        """A request's folder, its worktree, or everything in one of them."""
        if not folder.endswith("/state/features") or not full.startswith(folder + "/"):
            return False
        rest = full[len(folder) + 1:].split("/")
        return len(rest) == 1 or (len(rest) == 2 and (rest[1] == "work" or every)) or (len(rest) == 3 and rest[1] == "work" and every)


class Folders:
    """The current folder along a command, after each literal `cd` or `pushd`; None after one that goes to a variable."""

    def __init__(self, command: str, place: Place, cwd: str):
        self.steps, left = [(0, cwd)], []
        for m in CD.finditer(command):
            here = self.steps[-1][1]
            if m["c"] == "popd":
                self.steps.append((m.end(), left.pop() if left else None))
                continue
            if m["c"] == "pushd":
                left.append(here)
            d = HOME_VAR.sub(lambda _: place.home, (m["d"] or "~").strip("'\""))      # `cd` alone goes to the user's folder
            if "$" in d or "`" in d or d == "-" or len(here or "") > MAX_PATH:
                self.steps.append((m.end(), None))
            elif FROM_THE_TOP.match(d) or here:
                self.steps.append((m.end(), place.full(d, here or "/")))

    def at(self, position: int) -> "str | None":
        """Matches come in order, so the steps already passed are dropped: one look per command, however long the text."""
        while len(self.steps) > 1 and self.steps[1][0] <= position:
            self.steps.pop(0)
        return self.steps[0][1]


# ---------------------------------------------------------------- what is between quotes
HIDDEN = {";": "\ue000", "|": "\ue001", "&": "\ue002", "\n": "\ue003"}
TAG = re.compile(r"(<[^<>\n]*)>")                        # `<work>/x` in a text: a mark, not a redirection
HIDE, SHOW = str.maketrans(HIDDEN), str.maketrans({"\ue004": ">", **{v: k for k, v in HIDDEN.items()}})
TOKEN = re.compile(r"(?P<doc>(?<!<)<<-?\s*['\"\\]?(?P<word>[\w.-]+)['\"]?)|(?P<line>\n)|(?P<note>(?<![^\s;&|(])#[^\n]*)|(?P<escaped>\\[\s\S])"
                   r"|(?P<single>'[^']*')|(?P<double>\"(?:\\[\s\S]|[^\"\\])*\")")
OPEN_TAG = re.compile(r"<[^\s<>]*$")
RUNS_IT = re.compile(r"(?:-\w*c\s+\$?|\beval\s+)$")       # the quoted text after it is a command of its own


def _hide_tags(text: str) -> str:
    return TAG.sub("\\1\ue004", text)


def _hide_quoted(text: str, depth: int = 0) -> str:
    """The command with the separators inside quotes out of sight, so that `sed -i 's|a|b|' /etc/hosts` is read as one command.
    The text of `bash -c '…'` and of a heredoc is read on its own."""
    if depth > MAX_NESTED:
        return text
    out, done, docs = [], 0, []
    m = TOKEN.search(text)
    while m:
        out.append(text[done:m.start()])
        done, token = m.end(), m[0]
        if m["doc"]:
            docs.append(m["word"])
        elif m["line"] and docs:
            for word in docs:
                end = re.compile(r"\n" + re.escape(word) + r"(?=\n|$)").search(text, done - 1)
                if end:
                    token += _hide_tags(_hide_quoted(text[done:end.start()], depth + 1)) + end[0]
                    done = end.end()
            docs = []
        elif m["escaped"]:
            token = token.translate(HIDE)
        elif m["single"] or m["double"]:
            if RUNS_IT.search(text, max(0, m.start() - 20), m.start()):
                inside = token[1:-1] if m["single"] else token[1:-1].replace('\\"', '"')
                token = token[0] + _hide_quoted(inside, depth + 1) + token[0]
            else:
                token = _hide_tags(token).translate(HIDE)
        out.append(token)
        m = TOKEN.search(text, done)
    return "".join(out) + text[done:]


# ---------------------------------------------------------------- the decision
def _words(text: str) -> list:
    """The arguments of a command, without redirections. Quoting that cannot be read falls back to a plain split."""
    try:
        words = shlex.split(text) if re.search(r"['\"\\]", text) else text.split()      # shlex goes letter by letter: only when it is needed
    except ValueError:
        words = text.split()
    kept, skip = [], False
    for w in words:
        sign = re.match(r"(?:\d|&)?>[>|&]?|<", w)
        if not sign and not skip:
            kept.append(w.translate(SHOW))
        skip = bool(sign) and sign.end() == len(w)        # `> file`: the file is the next word
    return kept


def _targets(m) -> list:
    """(path, itself) of what a file command changes."""
    words, c = _words(m["a"]), m["c"]
    plain = [w for w in words if not w.startswith("-")]
    if c == "find":
        starts = []
        for w in itertools.dropwhile(FIND_OPTION.match, words):
            if w.startswith(("-", "(", "!")):
                break
            starts.append(w)
        return [(w, True) for w in starts or ["."]] if m["x"] or FIND_ACTS.search(" " + m["a"]) else []
    if c in ("sed", "perl"):
        if not re.search(r"(?:^|\s)(?:-\w*i|--in-place)", m["a"]):
            return []
        return [(w, False) for w in (plain if re.search(r"(?:^|\s)-\w*e\b", m["a"]) else plain[1:])]
    if c in ("cp", "install", "ln"):
        return [(w, True) for w in plain[-1:]] if len(plain) > 1 else []
    if c == "mv":
        return [(w, False) for w in plain[:-1]] + [(w, True) for w in plain[-1:]]
    return [(w, False) for w in plain]


def _known(targets: list, here) -> list:
    """After a `cd` to a variable a relative path is unknown."""
    return [(t, itself) for t, itself in targets if here or FROM_THE_TOP.match(t)]


def _loses(m, known: list, here: str, place: Place) -> bool:
    """Does this file command lose something precious inside the worker's own folders?"""
    c = m["c"]
    few = c == "find" and FIND_FILTERS.search(" " + m["a"])
    lost = c in ("rm", "unlink", "shred", "mv", "find") and not few
    for t, itself in known:
        if c == "find" and FIND_GIT.search(" " + m["a"]) and place.precious(t.rstrip("/") + "/.git", here):
            return True
        if c == "find" and lost and place.full(t, here) in (place.root, *place.dirs):
            return True
        if lost and not (c == "mv" and itself) and place.precious(t, here):
            return True
        if place.history(t, here):
            return True
    return False


def _files(command: str, place: Place, cwd: str) -> str:
    folders = Folders(command, place, cwd)
    for m in FILES.finditer(command):
        here = folders.at(m.start("c"))
        known = _known(_targets(m), here)
        if any(place.outside(t, here or "/", itself) for t, itself in known):
            return "files"
        if _loses(m, known, here or "/", place):
            return "precious"
    return ""


def _redirects(command: str, place: Place, cwd: str, hidden: bool = True) -> str:
    """`hidden`: the marks in quoted text are out of sight, so a `<in>file` still there is a real redirection."""
    folders = Folders(command, place, cwd)
    for m in REDIRECT.finditer(command):
        here = folders.at(m.start())
        if not hidden and OPEN_TAG.search(command[max(0, m.start() - MAX_TAG):m.start()]):
            continue
        if not _known([(m["p"], False)], here):
            continue
        if place.outside(m["p"], here or "/"):
            return "redirect"
        if place.history(m["p"], here or "/"):
            return "precious"
    return ""


def _git_elsewhere(command: str, place: Place, cwd: str) -> str:
    """git that writes with its folder (each `-C` in turn, or a literal `cd` before it) outside the worker's folders."""
    folders = Folders(command, place, cwd)
    for m in GIT_WRITES.finditer(command):
        here = folders.at(m.start("o"))
        for folder in GIT_FOLDER.findall(m["o"]):
            folder = folder.strip("'\"")
            here = (place.full(folder, here or "/") or None) if here or FROM_THE_TOP.match(folder) else None
        if here and place.outside(here, "/", itself=True):
            return "git-outside"
    return ""


def _makes(command: str, place: Place, cwd: str) -> str:
    folders = Folders(command, place, cwd)
    for m in MAKES.finditer(command):
        here = folders.at(m.start("a"))
        names = [(w, True) for w in _words(m["a"]) if not w.startswith("-")]
        if any(place.outside(w, here or "/", itself) for w, itself in _known(names, here)):
            return "make-outside"
    return ""


def _tidy(command: str) -> str:
    command = re.sub(r"\\\r?\n", " ", command)     # a line broken with a backslash is one line
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t]+", " ", command))


def decide(command, root: str = "", dirs=(), cwd: str = "", port: int = DEFAULT_PORT) -> tuple:
    """(None | "ask" | "deny", the rule that said so). `root`: the worker's project; `dirs`: the other folders it may write (its request,
    the vault's inbox); `cwd`: where it is now."""
    if not isinstance(command, str) or not command or len(command) > MAX_COMMAND:
        return "ask", "unreadable"
    command, place = _tidy(command), Place(root, dirs)
    cwd = place.full(cwd or place.root, place.root)
    # Read twice, as written and with the quoted separators hidden: whatever either reading finds counts
    texts = {_hide_quoted(command): True}
    texts.setdefault(command, False)
    for rule, pattern in DENY.items():
        if any(re.search(pattern, text) for text in texts):
            return "deny", rule
    for text, hidden in texts.items():
        rule = _asks(text, place, cwd, port, hidden)
        if rule:
            return "ask", rule
    return None, ""


def _asks(command: str, place: Place, cwd: str, port: int, hidden: bool) -> str:
    if _chief_page(port).search(command):
        return "chief-page"
    for rule, pattern in ASK.items():
        if re.search(pattern, command):
            return rule
    return (_files(command, place, cwd) or _redirects(command, place, cwd, hidden) or _git_elsewhere(command, place, cwd)
            or _makes(command, place, cwd))


# ---------------------------------------------------------------- the hook
def chief_port(data: Path) -> int:
    """The dashboard's port now: the running server's, else the configured one. Read at every command, so a worker that is already
    running follows a change. The token next to it in the file is never used nor shown."""
    running = control.read(home.state_dir(data))
    if running:
        return running["port"]
    config = home.read_config(data)
    port = config.get("dashboard_port") if isinstance(config, dict) else None
    return port if isinstance(port, int) and not isinstance(port, bool) else DEFAULT_PORT


def _answer(decision: str, reason: str) -> str:
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, "permissionDecisionReason": reason}})


def guard(stdin_text: str, data: Path, inbox: str = "", env=None) -> str:
    """The hook's answer to one event, or "" to let the command run. Anything it cannot read, or a failure of its own, asks."""
    env = os.environ if env is None else env
    try:
        event = json.loads(stdin_text)
        cwd = event.get("cwd") or ""
        dirs = [(home.state_dir(data) / "features").as_posix(), *([inbox] if inbox else [])]
        decision, rule = decide(event["tool_input"]["command"], env.get("CLAUDE_PROJECT_DIR") or cwd, dirs, cwd, chief_port(data))
    except Exception as e:  # noqa: BLE001 - failing here must ask, never let the command through
        decision, rule = "ask", f"it could not be checked: {type(e).__name__}"
    if not decision:
        return ""
    return _answer(decision, REFUSED if decision == "deny" else ASKED.format(rule=rule))


def main(argv=None) -> int:
    """`riskguard.py <data folder> [<vault inbox>]`, the event on the standard input. It writes its own JSON or nothing, always with code 0:
    Claude Code refuses the command when the hook ends in any other way (`"onFailure": "block"`)."""
    args = sys.argv[1:] if argv is None else argv
    try:
        text = sys.stdin.buffer.read().decode("utf-8")
    except (OSError, ValueError):
        text = ""                              # unreadable: `guard` asks
    out = guard(text, Path(args[0]), args[1] if len(args) > 1 else "")
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
