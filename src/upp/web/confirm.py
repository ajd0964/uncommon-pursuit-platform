"""Nothing is added, changed or removed in the team console without a confirmation
(Ara 2026-12-10, decision 0078).

Every console form carries a hidden `_confirm` field (templates/team/_csrf.html, which every
posting form already includes for its form token). With script, console.js stops the
submit, asks in a dialog and, on Confirm, sends the form with `_confirmed=1`. Without
script, or if the dialog was bypassed, this middleware answers the post itself with a
confirmation page that carries every field forward and sends it again with `_confirmed=1`.
So the rule holds on the server, not only in the browser.

A post without `_confirm` (the API, the vendor door, tests that post directly, a form that
opts out by writing its own token field) passes through untouched. A post from another site
passes through too, so the route refuses it as it always has. A form with a file attached
cannot carry the file forward; its page asks the person to go back and confirm there.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlparse

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

PREFIX = "/team/"
MARK = "_confirm"
DONE = "_confirmed"
# Fields never shown back in the summary: tokens, the marks themselves, the return path.
HIDDEN = {"csrf", MARK, DONE, "next", "back"}

# The action a path ends in, in the words the person sees. A post to a collection adds.
VERBS = {
    "edit": "Save Changes",
    "retire": "Retire",
    "remove": "Remove",
    "delete": "Delete",
    "void": "Void",
    "cancel": "Cancel",
    "end": "End",
    "withdraw": "Withdraw",
    "revoke": "Revoke",
    "discard": "Discard",
    "reverse": "Reverse",
    "reopen": "Reopen",
    "close": "Close",
    "approve": "Approve",
    "send": "Send",
    "issue": "Issue",
    "publish": "Publish",
    "sign-off": "Sign Off",
    "certify": "Certify",
    "refund": "Refund",
    "paid": "Mark Paid",
    "hold": "Put On Hold",
    "release-hold": "Release Hold",
}
DESTRUCTIVE = {
    "retire",
    "remove",
    "delete",
    "void",
    "cancel",
    "end",
    "withdraw",
    "revoke",
    "discard",
    "reverse",
    "reopen",
    "refund",
}
_ID = re.compile(r"^[0-9a-f]{8}-|^\d+$|^\d{4}-\d{2}")


def describe(path: str) -> tuple[str, str, bool]:
    """(action, record, destructive) for a console path, e.g. /team/vendors/<id>/retire is
    ("Retire", "Vendors", True) and /team/vendors is ("Add", "Vendors", False)."""
    parts = [p for p in path[len(PREFIX) :].split("/") if p]
    named = [p for p in parts if not _ID.match(p)]
    record = (named[0] if named else "record").replace("-", " ").title()
    last = parts[-1] if parts else ""
    if len(parts) == 1 or last in ("new",):
        return "Add", record, False
    if last in VERBS:
        return VERBS[last], record, last in DESTRUCTIVE
    words = last.replace("-", " ").title() if not _ID.match(last) else "Save Changes"
    return words, record, False


def _same_origin(scope: Scope) -> bool:
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    origin = headers.get("origin") or headers.get("referer")
    return not origin or urlparse(origin).netloc == headers.get("host", "")


def _back(referer: str | None) -> str:
    """Where Go Back leads: the page the form was on, as a path on this site only."""
    if not referer:
        return "/team"
    u = urlparse(referer)
    path = u.path if u.path.startswith(PREFIX) or u.path == "/team" else "/team"
    return path + (f"?{u.query}" if u.query else "")


class ConfirmFirst:
    """Pure ASGI, so the body read here is replayed whole to the route behind it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or not scope["path"].startswith(PREFIX)
            or not _same_origin(scope)
        ):
            await self.app(scope, receive, send)
            return
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        ctype = headers.get("content-type", "")
        if not (ctype.startswith("application/x-www-form-urlencoded") or "multipart" in ctype):
            await self.app(scope, receive, send)
            return

        body = b""
        more = True
        while more:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)

        sent = False

        async def replay() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        if ctype.startswith("application/x-www-form-urlencoded"):
            pairs = parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True)
            files = False
        else:
            form = await Request(scope, replay).form()
            pairs = [(k, v) for k, v in form.multi_items() if isinstance(v, str)]
            files = any(not isinstance(v, str) for _, v in form.multi_items())
            sent = False  # the route reads the same body again

        keys = {k for k, _ in pairs}
        if MARK not in keys or dict(pairs).get(DONE) == "1":
            await self.app(scope, replay, send)
            return

        from upp.web.core import templates  # late: core imports this module's neighbours

        action, record, destructive = describe(scope["path"])
        summary = [
            (k.replace("_", " ").strip().title(), v)
            for k, v in pairs
            if k not in HIDDEN and not k.startswith("_") and v.strip()
        ][:24]
        response = templates.TemplateResponse(
            Request(scope, replay),
            "confirm.html",
            {
                "me": None,
                "action": action,
                "record": record,
                "destructive": destructive,
                "target": scope["path"],
                "fields": [(k, v) for k, v in pairs if k != DONE],
                "summary": summary,
                "files": files,
                "back": _back(headers.get("referer")),
            },
        )
        await response(scope, replay, send)
