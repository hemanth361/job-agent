"""Write a tailored plan as DOCX and PDF.

Both renderers consume the same `resume_blocks()` list, so the two files cannot disagree
about what the resume says. Layout is single-column with standard headings, no tables and
no images, because that is what applicant tracking systems parse reliably.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape, quoteattr

if TYPE_CHECKING:
    from jobagent.tailor import Plan


@dataclass(frozen=True)
class Block:
    kind: str  # name | line | heading | entry | role | bullet
    text: str = ""
    lead: str = ""  # bold text in front of `text`
    links: tuple[str, ...] = ()  # substrings of `text` that are addresses


def resume_blocks(profile: dict, plan: Plan) -> list[Block]:
    """The resume's content in reading order, independent of file format."""
    c = profile["contact"]
    contact = [str(c[k]) for k in ("location", "phone", "email", "linkedin", "github") if c.get(k)]
    addresses = tuple(str(c[k]) for k in ("email", "linkedin", "github") if c.get(k))
    blocks = [Block("name", profile["name"]), Block("line", profile["headline"]),
              Block("line", " · ".join(contact), links=addresses),
              Block("heading", "Summary"), Block("line", plan.summary), Block("heading", "Skills")]
    blocks += [Block("bullet", ", ".join(profile["skills"][cat]), lead=f"{cat}: ") for cat in plan.skills_order]

    blocks.append(Block("heading", "Experience"))
    for e in profile["experience"]:
        blocks.append(Block("entry", f"  {e['dates']}", lead=f"{e['company']}, {e['location']}"))
        blocks += [Block("role", role) for role in e.get("roles", [])]
        ids = {b["id"] for b in e["bullets"]}
        blocks += [Block("bullet", b["text"]) for b in plan.bullets if b["id"] in ids]

    if plan.projects:
        blocks.append(Block("heading", "Projects"))
        known = {p["id"]: p for p in profile.get("projects", [])}
        for pr in (known[pid] for pid in plan.projects):
            blocks.append(Block("bullet", f"{pr['text']} {pr['repo']}", lead=f"{pr['name']} ({pr['stack']}). ",
                                links=(pr["repo"],)))
    for section in ("education", "certifications", "achievements"):
        if profile.get(section):
            blocks.append(Block("heading", section.capitalize()))
            blocks += [Block("bullet", line) for line in profile[section]]
    return blocks


# ---- DOCX --------------------------------------------------------------------------------

def render_docx(profile: dict, plan: Plan, path: Path) -> Path:
    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    for b in resume_blocks(profile, plan):
        if b.kind in ("name", "heading"):
            doc.add_heading(b.text, level=0 if b.kind == "name" else 1)
            continue
        p = doc.add_paragraph(style="List Bullet" if b.kind == "bullet" else None)
        if b.lead:
            p.add_run(b.lead).bold = True
        p.add_run(b.text)
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    return path


# ---- PDF ---------------------------------------------------------------------------------

MAX_PAGES = 2
FONT_SIZES = (10, 9.5, 9)  # tried in order until the resume fits MAX_PAGES; never smaller

# Characters models and editors like to emit that the PDF's built-in fonts cannot draw.
SUBSTITUTES = str.maketrans({
    "→": "->", "≥": ">=", "≤": "<=", "₹": "Rs ", "\u2212": "-", "\u2010": "-", "\u2011": "-",
    "•": "·",  # drawable, but ReportLab stores it as byte 0x7F, which parsers read as a control character
    "\u2009": " ", "\u202f": " ", "\u200b": "", "\u2060": "", "\ufeff": "",
})


class UnsupportedText(ValueError):
    """The text has characters the PDF fonts can't draw; printing them would show black boxes."""


def pdf_text(text: str) -> str:
    """Text as the PDF can show it, or an error naming what it can't."""
    text = unicodedata.normalize("NFC", text).translate(SUBSTITUTES)
    bad = sorted({ch for ch in text if not ch.encode("cp1252", "ignore")})
    if bad:
        raise UnsupportedText("no PDF glyph for " + ", ".join(f"{ch} (U+{ord(ch):04X})" for ch in bad))
    return text


def _markup(block: Block) -> str:
    """Escape for ReportLab's mini-XML, then make known addresses clickable."""
    text = escape(pdf_text(block.text))
    if block.links:
        # One pass, longest first, so an address inside another can't be linked twice.
        targets = {escape(pdf_text(a)): a for a in block.links if a}
        pattern = "|".join(re.escape(t) for t in sorted(targets, key=len, reverse=True))

        def link(m: re.Match) -> str:
            address = targets[m.group()]
            if not address.startswith(("http://", "https://")):
                address = f"mailto:{address}" if "@" in address and "/" not in address else f"https://{address}"
            return f"<a href={quoteattr(address)}>{m.group()}</a>"
        text = re.sub(pattern, link, text) if pattern else text
    return f"<b>{escape(pdf_text(block.lead))}</b>{text}" if block.lead else text


def _build_pdf(blocks: list[Block], name: str, size: float) -> tuple[bytes, int]:
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    # Bullets use an embedded font (shipped with ReportLab) so they extract as "•"; see SUBSTITUTES.
    pdfmetrics.registerFont(TTFont("Vera", "Vera.ttf"))
    ink = HexColor("#171717")
    body = ParagraphStyle("line", fontName="Helvetica", fontSize=size, leading=size * 1.32, textColor=ink,
                          spaceAfter=2)
    styles = {
        "line": body,
        "name": ParagraphStyle("name", body, fontName="Helvetica-Bold", fontSize=size * 1.9, leading=size * 2.3),
        # keepWithNext: a heading or employer never sits alone at the foot of a page.
        "heading": ParagraphStyle("heading", body, fontName="Helvetica-Bold", fontSize=size * 1.2,
                                  leading=size * 1.5, spaceBefore=size * 0.8, spaceAfter=3, keepWithNext=1),
        "entry": ParagraphStyle("entry", body, spaceBefore=3, keepWithNext=1),
        "role": ParagraphStyle("role", body, keepWithNext=1),
        "bullet": ParagraphStyle("bullet", body, leftIndent=11, bulletIndent=1,
                                 bulletFontName="Vera", bulletFontSize=size * 0.8),
    }
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=17 * mm, rightMargin=17 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=f"{name} - Resume", author=name, lang="en", invariant=1)
    doc.build([Paragraph(_markup(b), styles[b.kind], bulletText="•" if b.kind == "bullet" else None)
               for b in blocks])
    return buf.getvalue(), doc.page


def render_pdf(profile: dict, plan: Plan, path: Path) -> int:
    """Write the PDF and return its page count. Raises UnsupportedText before touching the disk."""
    blocks = resume_blocks(profile, plan)
    for size in FONT_SIZES:
        data, pages = _build_pdf(blocks, pdf_text(profile["name"]), size)
        if pages <= MAX_PAGES:
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return pages
