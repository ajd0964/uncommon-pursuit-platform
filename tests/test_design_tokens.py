"""Uniform dimensions across every door (Ara 2026-12-11, decision 0078).

Every font size, radius and control height in the three stylesheets is a token from
upp.css :root, every button uses one of the shared variants, and no template carries an
inline style. A literal written anywhere else fails here, so the system cannot drift back
into 22, 26, 30, 34 and 36px buttons side by side."""

from __future__ import annotations

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "upp" / "web"
SHEETS = ("upp.css", "console.css", "field.css")
CONTROLS = re.compile(
    r"\.btn|\binput\b|\.input\b|\bselect\b|\.select\b|textarea|\bbutton\b|\.chip\b|\.seg|"
    r"\.fbar label|\.filterbar|\.pager|\.sitechips|nav\.vs|\.railtog|\.scope summary"
)
BUTTON_VARIANTS = {"small", "xsmall", "quiet", "block", "is-off", "apply", "only-narrow",
                   "voicerec"}  # fmt: skip


def _rules(css: str):
    """(selector, body) for every rule, media queries flattened."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        yield m.group(1).strip(), m.group(2)


def _tokens() -> set[str]:
    root = (WEB / "static" / "upp.css").read_text()
    return set(re.findall(r"(--(?:fs|r|control)-[a-z0-9-]+):", root))


def test_the_scale_is_defined_once():
    t = _tokens()
    assert {f"--fs-{k}" for k in ("2xs", "xs", "sm", "base", "md", "lg", "xl")} <= t
    assert {"--r-xs", "--r-sm", "--r-md", "--r-lg", "--r-pill"} <= t
    assert {"--control-desk", "--control-touch", "--control-field"} <= t


def test_every_font_size_and_radius_is_a_token():
    known = _tokens()
    problems = []
    for name in SHEETS:
        css = (WEB / "static" / name).read_text()
        for sel, body in _rules(css):
            for prop, value in re.findall(r"(font-size|border-radius)\s*:\s*([^;]+)", body):
                v = value.replace("!important", "").strip()
                for used in re.findall(r"var\((--[a-z0-9-]+)\)", v):
                    if used.startswith(("--fs-", "--r-", "--radius")) and not (
                        used in known or used in ("--radius", "--radius-sm")
                    ):
                        problems.append(f"{name}: {sel} {prop}: {v} (unknown token)")
                bare = re.sub(r"var\([^)]*\)", "", v)
                if re.search(r"\d+(\.\d+)?(px|rem|em)", bare):
                    problems.append(f"{name}: {sel} {prop}: {v}")
    assert not problems, "\n".join(problems)


def test_every_control_height_is_a_token():
    problems = []
    for name in SHEETS:
        css = (WEB / "static" / name).read_text()
        for sel, body in _rules(css):
            if not CONTROLS.search(sel):
                continue
            for prop, value in re.findall(r"(?<![-\w])(height|min-height)\s*:\s*([^;]+)", body):
                if (
                    "audio" in sel
                    or "::" in sel
                    or "textarea" in sel
                    or re.search(r"\btog i\b|railtog i", sel)
                    or re.search(r"input\[type=\"(checkbox|radio)\"\]|\.check input", sel)
                    or value.strip() == "1px"
                ):
                    continue  # media, marks, multi-line boxes, tick boxes, visually hidden inputs
                if re.search(r"\b\d+px\b", value) and "var(" not in value:
                    problems.append(f"{name}: {sel} {prop}: {value.strip()}")
    assert not problems, "\n".join(problems)


def test_templates_use_the_shared_button_variants_and_no_inline_style():
    problems = []
    for path in (WEB / "templates").rglob("*.html"):
        html = path.read_text()
        if re.search(r"\sstyle=\"", html):
            problems.append(f"{path.name}: inline style (the CSP forbids it)")
        for cls in re.findall(r'class="btn((?: [a-z-]+)*)"', html):
            extra = set(cls.split()) - BUTTON_VARIANTS
            if extra:
                problems.append(f"{path.name}: btn {' '.join(sorted(extra))}")
    assert not problems, "\n".join(problems)


def test_every_console_form_that_posts_asks_first():
    """Decision 0078: a console form that changes anything includes team/_csrf.html, which
    carries the confirmation mark. Only a question (Ask) and Sign out may post without."""
    exempt = {"ask.html", "base.html"}
    problems = []
    for path in (WEB / "templates" / "team").rglob("*.html"):
        if path.name in exempt:
            continue
        html = path.read_text()
        for form in re.findall(r"<form[^>]*method=\"post\".*?</form>", html, flags=re.S):
            if "team/_csrf.html" not in form:
                problems.append(f"{path.name}: {form[:90]}")
    assert not problems, "\n".join(problems)
