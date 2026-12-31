"""Things that need the user and would otherwise sit unnoticed: a worker stopped on a permission prompt, a request whose worker failed.
An alert shows only after it has lasted `after_s` (a prompt answered at once, or a worker still starting, is not worth a banner)."""
import time

AFTER_S = 180


class Alerts:
    def __init__(self, after_s: int = AFTER_S):
        self.after_s, self.seen, self.told = after_s, {}, set()

    @staticmethod
    def items(workers: list, features: list, asks=()) -> list:
        """The candidate alerts of this moment: (key, kind, project, title, detail, extra). `asks`: what workers ask the user
        (`workerask.pending`): each is an alert of its own, shown at once, with the request in it (`ask`) so it can be answered."""
        out, titles = [], {f.get("id"): f.get("title", "") for f in features}
        # stopped at an API error: it restarts by itself or its request has failed, nobody waits for an answer
        stopped = {(x.get(key) or {}).get("worker") for f in features for x in (f, *f.get("qa", [])) for key in ("api_wait", "api_error")}
        expected = {x.get("worker_id") for f in features for x in (f, *f.get("qa", [])) if x.get("status") == "working" and not x.get("verifying")}
        for w in workers:
            if w.get("state") == "blocked":
                title = titles.get(w.get("request")) or w.get("name") or w.get("label") or str(w.get("id"))
                detail = w.get("waiting_for") or "waiting for a permission or an answer"
                mine = [a for a in asks if a["worker"] == w.get("id")]
                out += [(f"ask:{a['id']}", "blocked", w.get("project", ""), title, detail, {"worker": w["id"], "name": w.get("name", ""), "ask": a})
                        for a in mine]
                # one that finished its phase ends with «approve it» and is listed as blocked too: that decision is on the request's card
                waited_for = not w.get("request") or w.get("id") in expected
                if not mine and waited_for and w.get("id") not in stopped:
                    out.append((f"blocked:{w.get('id')}", "blocked", w.get("project", ""), title, detail,
                                {"worker": w.get("id"), "name": w.get("name", "")}))
        for f in features:
            if f.get("status") == "failed":
                out.append((f"failed:{f.get('id')}", "failed", f.get("project", ""), f.get("title", ""), "the worker stopped without the result", {}))
        return out

    def update(self, candidates: list, now: float | None = None) -> tuple:
        """(alerts to show, the ones that just crossed the threshold). An alert that goes away is forgotten, so it can come back."""
        now = time.time() if now is None else now
        keys = {c[0] for c in candidates}
        self.seen = {k: v for k, v in self.seen.items() if k in keys}
        self.told &= keys
        shown, fresh = [], []
        for key, kind, project, title, detail, extra in candidates:
            since = self.seen.setdefault(key, now)
            if now - since < self.after_s and "ask" not in extra:
                continue
            a = {"key": key, "kind": kind, "project": project, "title": title, "detail": detail, "for_s": round(now - since), **extra}
            shown.append(a)
            if key not in self.told:
                self.told.add(key)
                fresh.append(a)
        return shown, fresh
