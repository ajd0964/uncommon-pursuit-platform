"""Read a canon document (.docx) into its passages, word for word (decision 0068).

The canon is written in Word with a fixed set of paragraph styles: a title block
(TitleSuperscript, Title, Subtitle, TitleBlockText), then sections opened by a
Heading1Superscript line ("SECTION 02") and a Heading1 title, with Heading2 to Heading4
inside them. Every paragraph becomes one passage carrying the exact characters of its runs;
nothing is summarized, re-ordered or re-worded. Bold and italic are not carried, the words
are. A table row becomes one passage, its cells joined by " | ".

Only the standard library is used, so the platform needs no Word converter to load the
canon."""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

# D02_UncommonPursuitPlaybook_2026-08-29_v157.docx, FC_FoundingCharter_2026-08-27_v18.docx,
# TE_FieldValidationProtocol_2026-08-28_v11.docx. A "PROPOSED_" draft or any other name does
# not match, so a draft cannot enter the library as canon.
NAME = re.compile(
    r"^(?P<code>FC|TE|D\d{2})_(?P<name>[A-Za-z]+)_(?P<dated>\d{4}-\d{2}-\d{2})_v(?P<version>\d+)\.docx$"
)
SECTION = re.compile(r"^SECTION\s+(\d+)([A-Z]?)$", re.IGNORECASE)

STYLES = {
    "Heading1Superscript": "section_mark",
    "Heading1": "heading1",
    "Heading2": "heading2",
    "Heading3": "heading3",
    "Heading4": "heading4",
    "ListParagraph": "list",
    "TitleSuperscript": "label",
    "Title": "title",
    "Subtitle": "tagline",
    "TitleBlockText": "purpose",
}
HEADINGS = ("heading1", "heading2", "heading3", "heading4")


class NotCanon(ValueError):
    """The file is not a canon document the library can take."""


@dataclass(frozen=True)
class Passage:
    ordinal: int
    section: str | None  # "02", or None before the first section or in an unnumbered one
    section_title: str | None
    path: tuple[str, ...]  # the Heading2..Heading4 titles above this passage, outermost first
    style: str  # heading1..heading4, text, list, table, meta
    body: str
    list_format: str | None = None  # "decimal", "bullet" or another Word number format
    list_level: int = 0

    @property
    def heading(self) -> str | None:
        return self.body if self.style in HEADINGS else None


@dataclass
class Document:
    doc_key: str  # D02_UncommonPursuitPlaybook
    code: str  # D02, FC, or TE_FieldValidationProtocol
    dated: date
    version: int
    source_name: str
    source_sha256: str
    label: str = ""
    title: str = ""
    tagline: str = ""
    purpose: str = ""
    passages: list[Passage] = field(default_factory=list)


def name_parts(filename: str) -> tuple[str, str, date, int]:
    """(doc_key, code, dated, version) from a canon file name, or NotCanon."""
    m = NAME.match(filename)
    if not m:
        raise NotCanon(
            f"{filename} is not named as a canon document (for example "
            "D02_UncommonPursuitPlaybook_2026-08-29_v157.docx)."
        )
    code, name = m["code"], m["name"]
    doc_key = f"{code}_{name}"
    shown = doc_key if code == "TE" else code
    try:
        dated = date.fromisoformat(m["dated"])
    except ValueError as e:
        raise NotCanon(f"{filename} carries an impossible date.") from e
    return doc_key, shown, dated, int(m["version"])


def _text(p: ET.Element) -> str:
    out = []
    for el in p.iter():
        if el.tag == W + "t":
            out.append(el.text or "")
        elif el.tag == W + "tab":
            out.append("\t")
        elif el.tag in (W + "br", W + "cr"):
            out.append("\n")
        elif el.tag == W + "noBreakHyphen":
            out.append("‑")
    return "".join(out).strip()


def _numbering(z: zipfile.ZipFile) -> dict[tuple[str, int], str]:
    """(numId, level) -> Word number format, so a numbered list stays numbered."""
    try:
        root = ET.fromstring(z.read("word/numbering.xml"))
    except KeyError:
        return {}
    abstract: dict[str, dict[int, str]] = {}
    for a in root.findall(W + "abstractNum"):
        levels = {}
        for lvl in a.findall(W + "lvl"):
            fmt = lvl.find(W + "numFmt")
            levels[int(lvl.get(W + "ilvl", "0"))] = (
                fmt.get(W + "val") if fmt is not None else "bullet"
            )
        abstract[a.get(W + "abstractNumId")] = levels
    out = {}
    for n in root.findall(W + "num"):
        ref = n.find(W + "abstractNumId")
        if ref is None:
            continue
        for level, fmt in abstract.get(ref.get(W + "val"), {}).items():
            out[(n.get(W + "numId"), level)] = fmt
    return out


def read(data: bytes, filename: str) -> Document:
    """Every paragraph of the document as a passage, in order."""
    doc_key, code, dated, version = name_parts(filename)
    try:
        z = zipfile.ZipFile(BytesIO(data))
        root = ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as e:
        raise NotCanon(f"{filename} is not a readable Word document.") from e
    numbering = _numbering(z)
    doc = Document(doc_key, code, dated, version, filename, hashlib.sha256(data).hexdigest())
    body = root.find(W + "body")
    if body is None:
        raise NotCanon(f"{filename} has no body.")

    section: str | None = None
    section_title: str | None = None
    path: list[tuple[int, str]] = []  # (level 2..4, title)
    pending_mark = False

    def add(style, text, fmt=None, level=0):
        doc.passages.append(
            Passage(
                len(doc.passages) + 1,
                section,
                section_title,
                tuple(t for _, t in path),
                style,
                text,
                fmt,
                level,
            )
        )

    for el in body:
        if el.tag == W + "tbl":
            for tr in el.iter(W + "tr"):
                cells = [
                    " ".join(t for t in (_text(p) for p in tc.iter(W + "p")) if t)
                    for tc in tr.findall(W + "tc")
                ]
                row = " | ".join(cells).strip(" |")
                if row:
                    add("table", row)
            continue
        if el.tag != W + "p":
            continue
        text = _text(el)
        if not text:
            continue
        ppr = el.find(W + "pPr")
        sid = None
        num = None
        if ppr is not None:
            ps = ppr.find(W + "pStyle")
            sid = ps.get(W + "val") if ps is not None else None
            num = ppr.find(W + "numPr")
        style = STYLES.get(sid or "", "text")

        if style in ("label", "title", "tagline", "purpose") and not doc.passages:
            if not getattr(doc, style):
                setattr(doc, style, text)
            continue
        if style == "section_mark":
            m = SECTION.match(text)
            section = m.group(1).zfill(2) + m.group(2).upper() if m else None
            section_title, path, pending_mark = None, [], True
            continue
        if style == "heading1":
            if not pending_mark:  # a section with no number line
                section = None
            section_title, path, pending_mark = text, [], False
            add("heading1", text)
            continue
        pending_mark = False
        if style in HEADINGS:
            level = int(style[-1])
            path = [(lv, t) for lv, t in path if lv < level]
            add(style, text)
            path.append((level, text))
            continue
        fmt, level = None, 0
        if num is not None or style == "list":
            nid = num.find(W + "numId") if num is not None else None
            ilvl = num.find(W + "ilvl") if num is not None else None
            level = int(ilvl.get(W + "val")) if ilvl is not None else 0
            fmt = numbering.get((nid.get(W + "val"), level)) if nid is not None else None
            style = "list"
        add(style if style in ("list", "table") else "text", text, fmt, level)
    if not doc.title:
        raise NotCanon(f"{filename} has no title block.")
    _mark_furniture(doc, filename)
    return doc


CLASS_LINE = re.compile(r"^[A-Z][A-Za-z ]+ · ")


def _mark_furniture(doc: Document, filename: str) -> None:
    """The classification and date line under the title block ("Confidential · August 29,
    2026") and the file-name line at the foot are the document's furniture, not its words:
    they keep their place in the reader but are styled `meta`, so a page that quotes the
    canon, and a search, never takes them for doctrine."""
    stem = filename.rsplit(".", 1)[0]
    for i, p in enumerate(doc.passages):
        first = i == 0 and p.section is None and p.section_title is None
        if (first and CLASS_LINE.match(p.body)) or p.body == stem:
            doc.passages[i] = Passage(p.ordinal, p.section, p.section_title, p.path, "meta", p.body)
