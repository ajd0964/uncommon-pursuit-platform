"""The canon library: load a canon document word for word, read it back, cite it, search it
(decision 0063).

Every function takes a SQLAlchemy Connection. Reads see only what row-level security lets
the caller see (team members). Loading never changes a row: a new version of a document is
a new row, and the highest loaded version is the current one."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from upp.canon import docx

HEADINGS = docx.HEADINGS
LONGEST_FILE = 8_000_000


@dataclass(frozen=True)
class Loaded:
    filename: str
    status: str  # loaded, already, refused
    message: str
    doc_key: str | None = None
    version: int | None = None


@dataclass(frozen=True)
class Citation:
    """One passage of the current canon, with where it lives."""

    doc_key: str
    code: str
    version: int
    section: str | None
    section_title: str | None
    path: tuple[str, ...]
    ordinal: int
    style: str
    body: str
    excerpt: str = ""
    list_format: str | None = None

    @property
    def where(self) -> str:
        """D02 v157 §02, the form every citation on the platform takes."""
        out = f"{self.code} v{self.version}"
        return f"{out} §{self.section}" if self.section else out

    @property
    def heading(self) -> str | None:
        if self.style in HEADINGS:
            return self.body
        return self.path[-1] if self.path else self.section_title

    @property
    def href(self) -> str:
        return f"/team/experience/canon/{self.doc_key}?v={self.version}#p{self.ordinal}"


def load(conn: Connection, data: bytes, filename: str) -> Loaded:
    """Load one canon file. A file already loaded is not loaded twice; a draft, an archived
    copy, an older version than the one loaded, or a changed file under a version number
    already loaded is refused, and nothing is written."""
    if "/" in filename or "\\" in filename:
        filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    if len(data) > LONGEST_FILE:
        return Loaded(filename, "refused", "A canon file can be at most 8 MB.")
    try:
        doc = docx.read(data, filename)
    except docx.NotCanon as why:
        return Loaded(filename, "refused", str(why))
    same = conn.execute(
        text("SELECT doc_key, version FROM canon.document WHERE source_sha256 = :s"),
        {"s": doc.source_sha256},
    ).first()
    if same:
        return Loaded(
            filename, "already", f"{doc.code} v{same.version} is already loaded from this file.",
            same.doc_key, same.version,
        )  # fmt: skip
    current = conn.execute(
        text("SELECT version FROM canon.current WHERE doc_key = :k"), {"k": doc.doc_key}
    ).scalar()
    if current is not None and doc.version == current:
        return Loaded(
            filename, "refused",
            f"{doc.code} v{current} is already loaded from a different file. A changed "
            "document carries a new version number.", doc.doc_key, doc.version,
        )  # fmt: skip
    if current is not None and doc.version < current:
        return Loaded(
            filename, "refused",
            f"{doc.code} v{current} is already loaded; v{doc.version} is older. The Artifacts "
            "root holds the current version.", doc.doc_key, doc.version,
        )  # fmt: skip
    document_id = conn.execute(
        text(
            "INSERT INTO canon.document (doc_key, code, version, dated, label, title, tagline, "
            "purpose, source_name, source_sha256, passages) VALUES (:doc_key, :code, :version, "
            ":dated, :label, :title, :tagline, :purpose, :source_name, :source_sha256, "
            ":passages) RETURNING id"
        ),
        {
            "doc_key": doc.doc_key,
            "code": doc.code,
            "version": doc.version,
            "dated": doc.dated,
            "label": doc.label,
            "title": doc.title,
            "tagline": doc.tagline,
            "purpose": doc.purpose,
            "source_name": doc.source_name,
            "source_sha256": doc.source_sha256,
            "passages": len(doc.passages),
        },
    ).scalar()
    conn.execute(
        text(
            "INSERT INTO canon.passage (document_id, ordinal, section, section_title, path, "
            "style, body, list_format, list_level) VALUES (:d, :ordinal, :section, "
            ":section_title, :path, :style, :body, :list_format, :list_level)"
        ),
        [
            {
                "d": document_id,
                "ordinal": p.ordinal,
                "section": p.section,
                "section_title": p.section_title,
                "path": list(p.path),
                "style": p.style,
                "body": p.body,
                "list_format": p.list_format,
                "list_level": p.list_level,
            }
            for p in doc.passages
        ],
    )
    return Loaded(
        filename, "loaded", f"{doc.code} v{doc.version} loaded: {len(doc.passages)} passages.",
        doc.doc_key, doc.version,
    )  # fmt: skip


def current(conn: Connection) -> list[dict]:
    """The current version of every loaded document, in canon order (FC, D00..D24, TE)."""
    rows = conn.execute(
        text(
            "SELECT c.*, (SELECT count(*) FROM canon.document o WHERE o.doc_key = c.doc_key) "
            "AS versions FROM canon.current c"
        )
    ).mappings()
    return sorted((dict(r) for r in rows), key=_canon_order)


def _canon_order(d: dict) -> tuple:
    k = d["doc_key"]
    return (0 if k.startswith("FC") else 2 if k.startswith("TE") else 1, k)


def versions(conn: Connection, doc_key: str) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            text("SELECT * FROM canon.document WHERE doc_key = :k ORDER BY version DESC"),
            {"k": doc_key},
        ).mappings()
    ]


def document(conn: Connection, doc_key: str, version: int | None = None) -> dict | None:
    """One version of a document (the current one by default) with its passages."""
    row = conn.execute(
        text(
            "SELECT * FROM canon.document WHERE doc_key = :k "
            "AND (CAST(:v AS integer) IS NULL OR version = :v) ORDER BY version DESC LIMIT 1"
        ),
        {"k": doc_key, "v": version},
    ).mappings().first()  # fmt: skip
    if row is None:
        return None
    out = dict(row)
    out["passages"] = _citations(conn, "p.document_id = :d ORDER BY p.ordinal", {"d": row["id"]})
    return out


_SELECT = (
    "SELECT d.doc_key, d.code, d.version, p.section, p.section_title, p.path, p.ordinal, "
    "p.style, p.body, p.list_format{extra} "
    "FROM canon.passage p JOIN canon.document d ON d.id = p.document_id "
)


def _citations(conn, where: str, params: dict, extra: str = "") -> list[Citation]:
    rows = conn.execute(text(_SELECT.format(extra=extra) + "WHERE " + where), params)
    return [
        Citation(
            r.doc_key,
            r.code,
            r.version,
            r.section,
            r.section_title,
            tuple(r.path or ()),
            r.ordinal,
            r.style,
            r.body,
            getattr(r, "excerpt", "") or "",
            r.list_format,
        )  # fmt: skip
        for r in rows
    ]


def block(
    conn: Connection, doc_key: str, section: str | None, heading: str | None
) -> list[Citation]:
    """A heading in the current version of a document and every passage under it, up to the
    next heading at its level or above. With no heading, the passages of the section that
    sit before its first sub-heading. Empty when the current version has no such heading,
    so a screen shows nothing rather than words of its own."""
    rows = _citations(
        conn,
        "d.id = (SELECT id FROM canon.current WHERE doc_key = :k) "
        "AND p.section IS NOT DISTINCT FROM :s ORDER BY p.ordinal",
        {"k": doc_key, "s": section},
    )
    if heading is None:
        out = []
        for c in rows:
            if c.style in HEADINGS[1:]:
                break
            if c.style not in HEADINGS and c.style != "meta":
                out.append(c)
        return out
    for i, c in enumerate(rows):
        if c.style in HEADINGS and c.body == heading:
            level = int(c.style[-1])
            out = []
            for after in rows[i + 1 :]:
                if after.style in HEADINGS and int(after.style[-1]) <= level:
                    break
                out.append(after)
            return out
    return []


def opening(conn: Connection, doc_key: str) -> list[Citation]:
    """The passages of the current version that come before any section: the whole of a
    declaration such as D01, which has no sections."""
    return _citations(
        conn,
        "d.id = (SELECT id FROM canon.current WHERE doc_key = :k) AND p.section IS NULL "
        "AND p.section_title IS NULL AND p.style <> 'meta' ORDER BY p.ordinal",
        {"k": doc_key},
    )


def search(conn: Connection, query: str, limit: int = 12) -> list[Citation]:
    """Passages of the current canon that answer a plain-words query, best first, each with
    a short excerpt that marks the matched words with [[ and ]]. Postgres full-text search;
    nothing leaves the database."""
    query = (query or "").strip()[:200]
    if not query:
        return []
    return _citations(
        conn,
        "d.id IN (SELECT id FROM canon.current) AND p.style NOT IN ('heading1', 'meta') "
        "AND p.search @@ websearch_to_tsquery('english', :q) "
        "ORDER BY ts_rank(p.search, websearch_to_tsquery('english', :q)) DESC, d.doc_key, "
        "p.ordinal LIMIT :n",
        {"q": query, "n": limit},
        extra=(
            ", ts_headline('english', p.body, websearch_to_tsquery('english', :q), "
            "'StartSel=[[, StopSel=]], MaxWords=40, MinWords=18, MaxFragments=2, "
            "FragmentDelimiter= … ') AS excerpt"
        ),
    )


def cite(conn: Connection, doc_key: str, ordinal: int) -> Citation | None:
    """One passage of the current version, for a caller that stored where it was."""
    got = _citations(
        conn,
        "d.id = (SELECT id FROM canon.current WHERE doc_key = :k) AND p.ordinal = :o",
        {"k": doc_key, "o": ordinal},
    )
    return got[0] if got else None
