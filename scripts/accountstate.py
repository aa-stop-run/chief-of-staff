"""What state each Claude account is in: logged in or not, at a limit until when. `chief` owns the one instance (`chief.ACCOUNTS`).

Three sources, none of which is a token: `claude auth status` run in the account's folder (only its `loggedIn` is kept), the limit and
expired-login lines in the logs of the workers that ran there, and the account's percentages (`planusage.view`). For the login only the
DATE of the credentials file is looked at, never its content: an error older than the file is from before the user logged in again."""
import json
import subprocess
import threading
import time
from datetime import datetime, timedelta

import accounts
import planusage
import usage

LOGIN_TTL_S, STATE_TTL_S = 60, 5
LOGIN_TIMEOUT_S = 15
RECENT = timedelta(days=8)          # a weekly limit seen in a worker's log cannot be older
MAX_WORKERS = 80                    # logs looked at, newest first


class AccountState:
    def __init__(self, configured, workers, view, run):
        """configured() -> the accounts; workers() -> state/workers.json; view(name) -> that account's percentages;
        run(cmd, account, **kw) -> a finished `claude` command in the account's folder."""
        self._configured, self._workers, self._view, self._run = configured, workers, view, run
        self._lock = threading.Lock()
        self.forget()

    def forget(self) -> None:
        self._login, self._logs, self._state, self._asking = {}, {}, None, set()
        self._notices, self._lost = planusage.NoticeCache(), planusage.NoticeCache(planusage.login_lost)

    def changed(self) -> None:
        """The accounts' settings changed: the state is worked out again at the next look."""
        with self._lock:
            self._state = None

    # ---- which account a worker is on ----
    def normal(self) -> "dict | None":
        """The account without a folder of its own: workers from before there were accounts, and model profiles, run there."""
        accs = self._configured()
        return next((a for a in accs if a["config_dir"] is None), accs[0] if accs else None)

    def named(self, name) -> "dict | None":
        return next((a for a in self._configured() if a["name"] == name), None) or self.normal()

    # ---- the state ----
    def _transcript(self, w: dict):
        found = self._logs.get(w["id"]) or usage.find_transcript(w["id"], w.get("cwd", ""))
        if found:
            self._logs[w["id"]] = found
        return found

    def _recent(self, now: datetime) -> list:
        """The latest workers that ran on one of the accounts (a model profile's limits are its own server's)."""
        since = (now - RECENT).isoformat()
        mine = [w for w in self._workers() if w.get("id") and not w.get("profile") and str(w.get("started") or "") >= since]
        return mine[-MAX_WORKERS:]

    def _asked_logged_out(self, account: dict) -> bool:
        """`claude auth status` says there is no login. Asked at once the first time; later the last answer is given while a new one is
        fetched, so nobody waits for the command."""
        name = account["name"]
        at, out = self._login.get(name, (0.0, False))
        if not at:
            return self._ask_login(account)
        if time.monotonic() - at >= LOGIN_TTL_S and name not in self._asking:
            self._asking.add(name)
            threading.Thread(target=self._ask_login, args=(account,), daemon=True).start()
        return out

    def _ask_login(self, account: dict) -> bool:
        """A check that fails says nothing."""
        try:
            r = self._run(["claude", "auth", "status"], account, capture_output=True, text=True, encoding="utf-8", timeout=LOGIN_TIMEOUT_S)
            answer = json.loads(r.stdout)
            out = isinstance(answer, dict) and answer.get("loggedIn") is False
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            out = False
        self._login[account["name"]] = (time.monotonic(), out)
        self._asking.discard(account["name"])
        return out

    @staticmethod
    def _login_changed(account: dict) -> "datetime | None":
        """When the account's login was last written, or None where it is not a file (macOS keeps it in the keychain)."""
        try:
            return datetime.fromtimestamp(((account["config_dir"] or usage.claude_dir()) / ".credentials.json").stat().st_mtime)
        except OSError:
            return None

    def _expired(self, account: dict, logs: list, left: list = ()) -> bool:
        changed = self._login_changed(account)
        seen = [*map(self._lost.notice, logs), *(datetime.fromisoformat(x["login_at"]) for x in left if x.get("login_at"))]
        return changed is not None and any(at and at > changed for at in seen)

    def stopped_by(self, w: dict) -> dict:
        """What stopped a worker, as its log shows it now: {"notice": the limit} or {"login_at": when}, {} for neither. A session that
        goes on in another account keeps this on its record (`left`), because its log moves on and the account it left is still stopped."""
        path = self._transcript(w)
        notice, lost = self._notices.notice(path), self._lost.notice(path)
        return {"notice": notice} if notice else {"login_at": lost.isoformat()} if lost else {}

    def lost_login(self, worker_id: str) -> bool:
        """Did this worker stop because its account's login had expired?"""
        w = next((x for x in self._workers() if x.get("id") == worker_id and not x.get("profile")), None)
        return bool(w and self._configured() and self._lost.notice(self._transcript(w)))

    def status(self, fresh: bool = False) -> list:
        """[{"name", "blocked_until": datetime or None, "reserved": bool, "logged_out": bool}] in order. Kept for a few seconds unless
        `fresh`. A reserved account (its week is kept for the user from there on) is blocked until that week ends."""
        accs = self._configured()
        if not accs:
            return []
        with self._lock:
            names = [a["name"] for a in accs]
            if not fresh and self._state and time.monotonic() - self._state[0] < STATE_TTL_S and [s["name"] for s in self._state[1]] == names:
                return self._state[1]
            now, logs, left = datetime.now(), {n: [] for n in names}, {n: [] for n in names}
            for w in self._recent(now):
                path = self._transcript(w)
                if path:
                    logs[self.named(w.get("account"))["name"]].append(path)
                for x in w.get("left") or []:
                    left.get(x.get("account"), []).append(x)
            out = [self._one(a, logs[a["name"]], left[a["name"]], now) for a in accs]
            self._state = (time.monotonic(), out)
            return out

    def _one(self, a: dict, logs: list, left: list, now: datetime) -> dict:
        view = self._view(a["name"])
        notices = [*(self._notices.notice(p) for p in logs), *(x["notice"] for x in left if x.get("notice"))]
        limit, reserve = accounts.blocked_until(view, notices, now), accounts.reserved_until(a, view, now)
        return {"name": a["name"], "blocked_until": max((u for u in (limit, reserve) if u), default=None), "reserved": reserve is not None,
                "logged_out": self._asked_logged_out(a) or self._expired(a, logs, left)}

    # ---- the choice ----
    def _choice(self, rule, fresh: bool) -> "dict | None":
        st = self.status(fresh)
        return rule(self._configured(), {s["name"]: s["blocked_until"] for s in st}, {s["name"] for s in st if s["logged_out"]})

    def free(self, fresh: bool = False) -> "dict | None":
        """The first account that can work now, or None."""
        return self._choice(accounts.choose, fresh)

    def pick(self) -> "dict | None":
        """The account of a new launch: the first free one, else the one whose limit ends first (its worker waits there), a reserved one
        only when there is no other. None: no accounts configured."""
        return self.free() or self._unreserved() or self._choice(accounts.soonest, False)

    def reserved(self) -> set:
        """The names of the accounts whose rest of the week is kept for the user now."""
        return {s["name"] for s in self.status() if s["reserved"]}

    def _unreserved(self) -> "dict | None":
        """Of the logged-in accounts that are not reserved, the one whose limit ends first, or None."""
        kept = self.reserved()
        return self._choice(lambda accs, blocked, out: accounts.soonest([a for a in accs if a["name"] not in kept | out], blocked, out), False)

    def leave(self, worker_id: str) -> "str | None":
        """The account a worker has to move to because the one it runs on became reserved, or None."""
        w = next((x for x in self._workers() if x.get("id") == worker_id), None)
        if not w or w.get("profile") or not self._configured() or self.named(w.get("account"))["name"] not in self.reserved():
            return None
        got = self.free() or self._unreserved()
        return got["name"] if got else None

    def other(self, worker_id: str) -> "str | None":
        """The free account a stopped worker's phase can go on in: another one, or its own once the user has logged in again."""
        w = next((x for x in self._workers() if x.get("id") == worker_id), None)
        if not w or w.get("profile") or not self._configured():
            return None
        got = self.free(fresh=True)
        if got is None or (got["name"] == self.named(w.get("account"))["name"] and not self.lost_login(worker_id)):
            return None
        return got["name"]
