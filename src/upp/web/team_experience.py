"""Experience Delivery and the Canon Library (decision 0065).

The primary mission is the delivery of the experience. This page sets the canon's own words
(Our Conviction, the Credo, the Seven Standards, the Five Emotional Signatures and the
audience experience documents) beside the features that deliver each, read from the canon
documents the Principal loaded. Nothing on these screens is a paraphrase: a passage the
loaded version does not carry is shown as not found, never re-worded."""

from __future__ import annotations

import dataclasses
import html
import re

from fastapi import APIRouter, HTTPException, Request
from markupsafe import Markup
from starlette.datastructures import UploadFile

from upp.access.catalog import BY_KEY, FEATURES
from upp.canon import experience as X
from upp.canon import store
from upp.web.core import FLASHES, form_of, go, page, templates
from upp.web.team import _base, team_door

router = APIRouter(prefix="/team")

FLASHES.update(
    {
        "canon_empty": ("guidance", "Please choose one or more canon files (.docx)."),
    }
)

_END = re.compile(r"[.!?](?=\s|$)")


def _sentence(c: store.Citation, start: str) -> store.Citation | None:
    """The one sentence of a passage that begins with `start`, word for word."""
    i = c.body.find(start)
    if i < 0:
        return None
    m = _END.search(c.body, i + len(start))
    return dataclasses.replace(c, body=c.body[i : m.end() if m else len(c.body)])


def words(conn, loc: X.Locator) -> list[store.Citation]:
    """The canon's own words at a locator, from the current loaded version; empty when the
    current version does not carry them."""
    found = (
        store.opening(conn, loc.doc_key)
        if loc.section is None and loc.heading is None
        else store.block(conn, loc.doc_key, loc.section, loc.heading)
    )
    if loc.sentence is None:
        return found
    for c in found:
        got = _sentence(c, loc.sentence)
        if got:
            return [got]
    return []


def _features(keys) -> list[dict]:
    out = []
    for k in keys:
        f = BY_KEY.get(k)
        if f:
            out.append({"key": f.key, "name": f.name, "status": f.status, "route": f.route,
                        "module": f.module, "door": f.door})  # fmt: skip
    return out


def _concepts(conn, concepts) -> list[dict]:
    out = []
    for c in concepts:
        traces = X.traces_for(c.key)
        feats = _features(t.feature for t in traces)
        bases = {}
        for t in traces:
            hit = words(conn, t.basis)
            bases[t.feature] = hit[0] if hit else None
        for f in feats:
            f["basis"] = bases.get(f["key"])
        out.append(
            {
                "key": c.key,
                "number": c.number,
                "name": c.name,
                "words": words(conn, c.words),
                "practice": words(conn, c.practice) if c.practice else [],
                "features": feats,
                "live": sum(1 for f in feats if f["status"] == "live"),
            }
        )
    return out


def _audiences(conn, docs: dict) -> list[dict]:
    out = []
    for a in X.AUDIENCES:
        if a.key == "team":
            feats = _features(X.TEAM_MEMBER_FEATURES)
        else:
            feats = _features(f.key for f in FEATURES if f.door == a.door)
        feelings = [w for loc in a.feelings for w in words(conn, loc)]
        out.append(
            {
                "key": a.key,
                "name": a.name,
                "documents": [(k, docs.get(k)) for k in a.documents],
                "feelings": feelings,
                "gap": a.gap,
                "features": feats,
                "live": sum(1 for f in feats if f["status"] == "live"),
            }
        )
    return out


@router.get("/experience")
def experience(request: Request):
    with team_door(request) as d:
        conn = d.session.connection()
        docs = {r["doc_key"]: r for r in store.current(conn)}
        standards = _concepts(conn, X.STANDARDS)
        signatures = _concepts(conn, X.SIGNATURES)
        return page(
            request,
            "team/experience.html",
            d,
            **_base(d, "experience"),
            loaded=bool(docs),
            docs=docs,
            d01=docs.get(X.D01),
            d02=docs.get(X.D02),
            definition=words(conn, X.DEFINITION),
            purpose=words(conn, X.PURPOSE),
            promise=words(conn, X.PROMISE),
            affirmation=words(conn, X.AFFIRMATION),
            standards=standards,
            signatures=signatures,
            audiences=_audiences(conn, docs),
            can_load=d.can("admin.canon", "A"),
        )


def _library(request, d, q: str = "", results=None, code: int = 200):
    conn = d.session.connection()
    response = page(
        request,
        "team/canon_library.html",
        d,
        **_base(d, "canon"),
        docs=store.current(conn),
        canon_q=q,
        hits=store.search(conn, q) if q else [],
        results=results or [],
        can_load=d.can("admin.canon", "A"),
    )
    response.status_code = code
    return response


@router.get("/experience/canon")
def library(request: Request, q: str = ""):
    with team_door(request) as d:
        return _library(request, d, q.strip()[:200])


@router.post("/experience/canon/load")
async def load(request: Request):
    with team_door(request) as d:
        await form_of(request, d)
        form = await request.form()  # the same parsed form, read again for every file
        files = [f for f in form.getlist("files") if isinstance(f, UploadFile) and f.filename]
        if not files:
            return go("/team/experience/canon", "canon_empty")
        conn = d.session.connection()
        results = []
        for f in files:
            data = await f.read(store.LONGEST_FILE + 1)
            nested = conn.begin_nested()
            try:
                got = store.load(conn, data, f.filename)
            except Exception:
                nested.rollback()
                raise
            if got.status == "loaded":
                nested.commit()
            else:
                nested.rollback()
            results.append(got)
        code = 200 if any(r.status != "refused" for r in results) else 422
        return _library(request, d, results=results, code=code)


def blocks(passages: list[store.Citation]) -> list[dict]:
    """The reader's blocks: consecutive list passages of one format grouped into one list,
    every other passage as itself."""
    out: list[dict] = []
    for c in passages:
        if c.style == "list":
            ordered = c.list_format not in (None, "bullet", "none")
            last = out[-1] if out else None
            if last and last["kind"] == "list" and last["ordered"] == ordered:
                last["items"].append(c)
                continue
            out.append({"kind": "list", "ordered": ordered, "items": [c]})
        else:
            out.append({"kind": c.style, "c": c})
    return out


@router.get("/experience/canon/{doc_key}")
def reader(request: Request, doc_key: str, v: int | None = None):
    with team_door(request) as d:
        conn = d.session.connection()
        doc = store.document(conn, doc_key, v)
        if doc is None:
            raise HTTPException(404, "That canon document is not in the library.")
        all_versions = store.versions(conn, doc_key)
        return page(
            request,
            "team/canon_document.html",
            d,
            **_base(d, "canon"),
            doc=doc,
            blocks=blocks(doc["passages"]),
            sections=[c for c in doc["passages"] if c.style == "heading1"],
            versions=all_versions,
            latest=all_versions[0]["version"],
        )


def marked(excerpt: str) -> Markup:
    """A search excerpt with the matched words marked, every other character escaped."""
    safe = html.escape(excerpt)
    return Markup(safe.replace("[[", "<mark>").replace("]]", "</mark>"))


SMALL = frozenset(
    ("a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into", "nor", "of", "on",
     "or", "the", "to", "with")
)  # fmt: skip


def canon_title(title: str) -> str:
    """A canon title as screens show titles, in Title Case (owner's rule, 2026-12-08). The
    documents set their titles in capitals; the words are unchanged."""
    words = title.split()
    out = []
    for i, w in enumerate(words):
        low = w.lower()
        out.append(low if i and low in SMALL else w[:1].upper() + w[1:].lower())
    return " ".join(out)


templates.env.filters["marked"] = marked
templates.env.filters["canon_title"] = canon_title
