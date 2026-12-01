"""
Tools › SOW (scope of work), Tal 2026-12-01.

A SOW is a list of work for one house: each line has a free-text location, the
work, and Must / Optional. Lines can sit in one plain list or in groups ("Main
work", "Additional / small fixes" - names and number are up to Tal). Each
contractor gets a private link (/s/<token>) to price every line and download a
PDF; Tal compares the quotes side by side.

Inspection reports are read without AI (Tal's choice): the "Report Summary"
of a HomeGauge-style report lists each area, then "Page N Item: K <item>" and
one bullet per issue. The inspector colors issues red (top priority) or blue
(lower priority); red comes in as Must, blue as Optional, and Tal changes what
he wants before adding.
"""

import io
import re
import secrets
from dataclasses import dataclass
from typing import List, Optional

ITEM_RE = re.compile(r"^Page\s+(\d+)\s+Item:\s*(\d+)\s*(.*)$")
PAGE_FOOTER_RE = re.compile(r"^Page\s+\d+\s+of\s+\d+$")
RED = (1.0, 0.2, 0.0)
BLUE = (0.0, 0.0, 1.0)


def new_token() -> str:
    return secrets.token_urlsafe(12)


@dataclass
class ReportItem:
    location: str
    item: str
    text: str
    priority: Optional[str]  # "red" / "blue" / None (black)
    page: Optional[int] = None

    @property
    def work(self) -> str:
        return f"{self.item}: {self.text}" if self.item else self.text

    @property
    def must(self) -> bool:
        return self.priority != "blue"


def _page_lines(page) -> List[tuple]:
    """(color, text) per text fragment, in reading order."""
    state = {"c": None}
    out: List[tuple] = []

    def before(op, args, cm, tm):
        if op == b"rg" and len(args) == 3:
            try:
                v = tuple(round(float(a), 2) for a in args)
            except (TypeError, ValueError):
                return
            state["c"] = "red" if v == RED else "blue" if v == BLUE else None

    def visit(text, cm, tm, font, size):
        for line in (text or "").split("\n"):
            if line.strip():
                out.append((state["c"], " ".join(line.split())))

    page.extract_text(visitor_operand_before=before, visitor_text=visit)
    return out


def parse_inspection_report(data: bytes) -> List[ReportItem]:
    """Reads the Report Summary of the PDF. Returns [] when the format isn't recognized."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    items: List[ReportItem] = []
    started = False
    section = ""
    item = ""
    page_no = None
    pending: List[str] = []          # black lines since the last issue: the last one names the next area
    name_parts: Optional[List[str]] = None  # collecting an item's name right after "Page N Item: K"
    current: Optional[ReportItem] = None

    def finish():
        nonlocal current
        if current and current.text.strip():
            current.text = " ".join(current.text.split())
            items.append(current)
        current = None

    for page in reader.pages:
        lines = _page_lines(page)
        if not started:
            # The summary is the first page listing "Page N Item: K" entries.
            if not any(ITEM_RE.match(t) for _, t in lines):
                continue
            started = True
        # Skip the page header (inspector, client, address, "Page N of M").
        first = next((i + 1 for i, (_, t) in enumerate(lines) if PAGE_FOOTER_RE.match(t)), 0)
        done = False
        for color, text in lines[first:]:
            if text == "Inspection Details":  # the detailed part of the report begins
                done = True
                break
            m = ITEM_RE.match(text)
            if m:
                finish()
                if pending:
                    section = pending[-1]
                pending = []
                page_no = int(m.group(1))
                name_parts = [m.group(3)] if m.group(3) else []
                continue
            if color and text.startswith("\u2022"):
                finish()
                if name_parts is not None:
                    item = " ".join(name_parts).strip()
                    name_parts = None
                current = ReportItem(location=section, item=item, text=text.lstrip("\u2022 ").strip(),
                                     priority=color, page=page_no)
                continue
            if color and current:
                current.text += " " + text
                continue
            if name_parts is not None:
                name_parts.append(text)
            else:
                finish()
                pending.append(text)
        if done:
            break
    finish()
    return items


# ---------- Lines in display order, totals ----------

def sections(sow) -> List[tuple]:
    """[(group or None, [lines])] - one (None, all lines) block when there are no groups."""
    if not sow.groups:
        return [(None, list(sow.lines))]
    by_group = {g.id: [] for g in sow.groups}
    loose = []
    for line in sow.lines:
        (by_group[line.group_id] if line.group_id in by_group else loose).append(line)
    out = [(g, by_group[g.id]) for g in sow.groups]
    if loose:  # shouldn't happen, but never hide a line
        out.insert(0, (None, loose))
    return out


def ordered_lines(sow) -> list:
    return [line for _, lines in sections(sow) for line in lines]


def quote_totals(sow, quote) -> dict:
    prices = quote.price_map() if quote else {}
    t = {"must": 0.0, "optional": 0.0, "priced": 0, "lines": 0}
    for line in sow.lines:
        t["lines"] += 1
        p = prices.get(line.id)
        if p is not None and p.price is not None:
            t["priced"] += 1
            t["must" if line.must else "optional"] += float(p.price)
    t["total"] = t["must"] + t["optional"]
    return t


# ---------- PDF (core fonts are Latin-1 only, so text is simplified first) ----------

_REPLACE = {"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
            "•": "-", "…": "...", " ": " ", "−": "-"}


def _latin(text) -> str:
    s = "".join(_REPLACE.get(ch, ch) for ch in str(text or ""))
    return s.encode("latin-1", "replace").decode("latin-1")


def _money(v) -> str:
    return "${:,.0f}".format(v) if float(v).is_integer() else "${:,.2f}".format(v)


def build_pdf(sow, quote=None) -> bytes:
    from fpdf import FPDF

    prices = quote.price_map() if quote else {}
    pdf = FPDF(orientation="P", unit="mm", format="Letter")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(14, 14, 14)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, _latin("Scope of Work"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 12)
    pdf.cell(0, 7, _latin(sow.title), new_x="LMARGIN", new_y="NEXT")
    if quote:
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 6, _latin(f"Contractor: {quote.contractor_name}"), new_x="LMARGIN", new_y="NEXT")
    if sow.notes:
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)
        pdf.multi_cell(0, 5, _latin(sow.notes), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    widths = (8, 38, 96, 20, 24)  # #, location, work, must/optional, price
    heads = ("#", "Location", "Work to be done", "Must/Opt.", "Price")

    def header_row():
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_fill_color(235, 239, 245)
        for w, h in zip(widths, heads):
            pdf.cell(w, 7, h, border=1, fill=True, align="R" if h == "Price" else "L")
        pdf.ln()

    n = 0
    for group, lines in sections(sow):
        if not lines:
            continue
        if group:
            pdf.ln(2)
            pdf.set_font("Helvetica", "B", 12)
            pdf.cell(0, 8, _latin(group.name), new_x="LMARGIN", new_y="NEXT")
        header_row()
        pdf.set_font("Helvetica", "", 9)
        for line in lines:
            n += 1
            p = prices.get(line.id)
            price = _money(float(p.price)) if p is not None and p.price is not None else ""
            work = line.work + (f"\nContractor note: {p.note}" if p is not None and p.note else "")
            cells = (str(n), line.location, work, "Must" if line.must else "Optional", price)
            row_h = max(pdf.multi_cell(w, 5, _latin(c), dry_run=True, output="HEIGHT") for w, c in zip(widths, cells))
            if pdf.get_y() + row_h > pdf.h - 15:
                pdf.add_page()
                header_row()
                pdf.set_font("Helvetica", "", 9)
            y = pdf.get_y()
            x = pdf.l_margin
            for w, c, align in zip(widths, cells, ("L", "L", "L", "L", "R")):
                pdf.set_xy(x, y)
                pdf.multi_cell(w, 5, _latin(c), border=0, align=align)
                pdf.rect(x, y, w, row_h)
                x += w
            pdf.set_xy(pdf.l_margin, y + row_h)

    if quote:
        t = quote_totals(sow, quote)
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 10)
        for label, v in (("Must items", t["must"]), ("Optional items", t["optional"]), ("Total", t["total"])):
            pdf.cell(sum(widths) - 30, 6, label, align="R")
            pdf.cell(30, 6, _money(v), align="R", new_x="LMARGIN", new_y="NEXT")
        if quote.contractor_notes:
            pdf.ln(3)
            pdf.set_font("Helvetica", "", 9)
            pdf.multi_cell(0, 5, _latin("Contractor notes: " + quote.contractor_notes))
    return bytes(pdf.output())
