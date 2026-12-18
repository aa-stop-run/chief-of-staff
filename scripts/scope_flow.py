"""Scope check of a new request, first part: the earlier open requests of its project are written for its first worker."""
import atomicio
import scope

OPEN_REQUESTS = "open-requests.md"


class ScopeFlow:
    """`Features` inherits this; it needs `self._scope_check`, `self._landed`, `self._touched`, `self._dir` and `self._lang`."""

    def _begin_scope(self, fs: list, f: dict) -> None:
        """Write `open-requests.md` and mark the request as being checked, when the check is on, the request is eligible and an
        earlier open request of the same project exists. Otherwise nothing happens."""
        if not self._scope_check or not scope.eligible(f):
            return
        cands = scope.candidates(f, fs, self._landed)
        if not cands:
            return
        text = scope.render_open_requests(cands, self._touched, self._lang(f))
        atomicio.write_text(self._dir(f["id"]) / OPEN_REQUESTS, text)
        f["scope"] = {"checking": True}
