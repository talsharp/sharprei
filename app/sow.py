"""
Tools › SOW (scope of work), Tal 2026-12-01.

A SOW is a list of work for one house: each line has a free-text location, a
category (trade), the work, and "Need to fix" / "Need to check" (stored as
must=True/False - "need to check" lines are priced and decided after the quote).
Sections were dropped on 2026-12-01 (Tal: "not needed") - one list, which can be
viewed by category and filtered by fix/check and category. A contractor's link
can be limited to categories (the electrician sees only Electrical). Lines can sit in one plain list or in groups ("Main
work", "Additional / small fixes" - names and number are up to Tal). Each
contractor gets a private link (/s/<token>) to price every line and download a
PDF; Tal compares the quotes side by side.

Inspection reports are read without AI (Tal's choice): the "Report Summary"
of a HomeGauge-style report lists each area, then "Page N Item: K <item>" and
one bullet per issue. The inspector colors issues red (top priority) or blue
(lower priority); red comes in as "Need to fix", blue as "Need to check", and a
category is guessed from keywords (no AI); Tal changes what he wants before adding.

Photos (Tal, 2026-12-01): in the detailed part each item starts with a heading
"K. <item>" and its photos are drawn below it, running onto the next pages
until the next heading. They go onto the first line imported for that item.
Any line can also get photos uploaded by hand; photos are never required.
"""

import io
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from uuid import uuid4

from PIL import Image, ImageOps

from app.database import UPLOAD_ROOT

try:  # iPhone photos (HEIC)
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:  # pragma: no cover
    pass

ITEM_RE = re.compile(r"^Page\s+(\d+)\s+Item:\s*(\d+)\s*(.*)$")
HEADING_RE = re.compile(r"^(\d+)\.\s+\S")
PHOTO_MAX_SIDE = 1600
PHOTO_QUALITY = 82
PDF_PHOTO_SIDE = 700  # smaller copies inside PDFs keep the file light
# Shown at the top of every contractor page and PDF (Tal, 2026-12-01).
COMPANY_NAME = "3Rivers Buys Houses LLC"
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
    item_no: Optional[int] = None

    @property
    def key(self) -> Tuple[Optional[int], Optional[int]]:
        return (self.page, self.item_no)

    @property
    def work(self) -> str:
        return f"{self.item}: {self.text}" if self.item else self.text

    @property
    def must(self) -> bool:
        return self.priority != "blue"

    @property
    def category(self) -> str:
        return guess_category(f"{self.item} {self.text}", self.location)


# Keyword rules for the category of an imported issue, checked in this order
# (first match wins). Tal changes any guess on the review page or later.
CATEGORY_RULES = [
    ("Electrical", r"electric|outlet|junction box|wiring|\bwire|breaker|panel|service entrance|\blight|switch|"
                   r"ground-fault|gfci|polarity|knob and tube|grounding|conductor|meter"),
    ("Plumbing", r"plumb|drain|\btrap|pipe|valve|water heater|faucet|toilet|sewer|water supply|combustion chamber"),
    ("HVAC", r"hvac|furnace|register|condens|refrigerant|\bduct|air condition|heat source"),
    ("Exterior", r"siding|wall covering|grading"),  # before Roof: siding can be "composite shingles"
    ("Roof & Gutters", r"\broof|shingle|gutter|downspout|flashing"),
    ("Masonry & Foundation", r"chimney|foundation|mortar|\bbrick|parging|masonry|weather cap|sandstone"),
    ("Windows & Doors", r"window|glazed|\bglass|\bdoor"),
    ("Carpentry & Deck", r"\bdeck|handrail|railing|stair|column"),
    ("Paint", r"\bpaint|peeling"),
    ("Exterior", r"siding|wall covering|grading|\btrim|fascia|facia|soffit|porch|exterior|walkway|driveway"),
    ("Kitchen & Bath", r"counter ?top|cabinet|dishwasher|grout|\btile|\bbath|\bsink|shower|\btub"),
    ("Flooring", r"\bfloor"),
]


def guess_category(text: str, area: str = "") -> str:
    s = f"{text} {area}".lower()
    for name, pattern in CATEGORY_RULES:
        if re.search(pattern, s):
            return name
    return "General"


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
    item_no = None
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
                item_no = int(m.group(2))
                name_parts = [m.group(3)] if m.group(3) else []
                continue
            if color and text.startswith("\u2022"):
                finish()
                if name_parts is not None:
                    item = " ".join(name_parts).strip()
                    name_parts = None
                current = ReportItem(location=section, item=item, text=text.lstrip("\u2022 ").strip(),
                                     priority=color, page=page_no, item_no=item_no)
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


def filter_lines(lines, need: str = "", category: str = "") -> list:
    """need: "fix" / "check" / "" (all); category: a name, "-" (no category) or "" (all)."""
    out = []
    for line in lines:
        if need == "fix" and not line.must or need == "check" and line.must:
            continue
        if category == "-" and line.category or category and category != "-" and (line.category or "") != category:
            continue
        out.append(line)
    return out


def group_by_category(lines, order: List[str]) -> List[tuple]:
    """[(category or None, [lines])] in Tal's category order (Tools › SOW › Categories);
    inside a category the list's own order is kept; lines with no category come last."""
    rank = {name: i for i, name in enumerate(order)}
    blocks: Dict[Optional[str], list] = {}
    for line in lines:
        blocks.setdefault(line.category or None, []).append(line)
    names = sorted((n for n in blocks if n), key=lambda n: (rank.get(n, len(rank)), n.lower()))
    return [(n, blocks[n]) for n in names] + ([(None, blocks[None])] if None in blocks else [])


def quote_lines(sow, quote) -> list:
    """The lines a contractor is asked to price, in list order."""
    lines = ordered_lines(sow)
    return [l for l in lines if quote.covers(l)] if quote else lines


def quote_totals(sow, quote) -> dict:
    prices = quote.price_map() if quote else {}
    t = {"must": 0.0, "optional": 0.0, "priced": 0, "lines": 0}
    for line in quote_lines(sow, quote):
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


def _pdf_photos(pdf, line) -> None:
    """The line's photos in a row under it (4 per row, small copies)."""
    photos = [p for p in line.photos if photo_path(line.sow_id, p.filename)]
    if not photos:
        return
    cell_w, gap = 44, 3
    x0 = pdf.l_margin + 8
    x, row_h = x0, 0
    pdf.ln(1.5)
    for p in photos:
        buf, size = _pdf_image(photo_path(line.sow_id, p.filename))
        if not buf:
            continue
        w = cell_w
        h = w * size[1] / size[0]
        if h > 50:  # tall photos: cap the height
            h = 50
            w = h * size[0] / size[1]
        if x + w > pdf.w - pdf.r_margin:
            pdf.set_y(pdf.get_y() + row_h + gap)
            x, row_h = x0, 0
        if pdf.get_y() + h > pdf.h - 15:
            pdf.add_page()
            x, row_h = x0, 0
        pdf.image(buf, x=x, y=pdf.get_y(), w=w, h=h)
        x += w + gap
        row_h = max(row_h, h)
    pdf.set_y(pdf.get_y() + row_h + gap)


def build_pdf(sow, quote=None, lines=None, subtitle: str = "", category_order: Optional[List[str]] = None) -> bytes:
    from fpdf import FPDF

    prices = quote.price_map() if quote else {}
    pdf = FPDF(orientation="P", unit="mm", format="Letter")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(14, 14, 14)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(31, 58, 95)
    pdf.cell(0, 6, _latin(COMPANY_NAME), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 9, _latin("Scope of Work"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 12)
    pdf.cell(0, 7, _latin(sow.title), new_x="LMARGIN", new_y="NEXT")
    if quote:
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 6, _latin(f"Contractor: {quote.contractor_name}"), new_x="LMARGIN", new_y="NEXT")
    if subtitle:
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 6, _latin(subtitle), new_x="LMARGIN", new_y="NEXT")
    if sow.notes:
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10)
        pdf.multi_cell(0, 5, _latin(sow.notes), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    widths = (8, 40, 92, 24, 22)  # #, location + category, work, fix/check, price
    heads = ("#", "Location", "Work to be done", "Need to", "Price")

    def header_row():
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_fill_color(235, 239, 245)
        for w, h in zip(widths, heads):
            pdf.cell(w, 7, h, border=1, fill=True, align="R" if h == "Price" else "L")
        pdf.ln()

    n = 0
    if lines is None:
        lines = quote_lines(sow, quote)
    for cat, block in group_by_category(lines, category_order or []):
        pdf.ln(2)
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 8, _latin(cat or "Other"), new_x="LMARGIN", new_y="NEXT")
        header_row()
        pdf.set_font("Helvetica", "", 9)
        for line in block:
            n += 1
            p = prices.get(line.id)
            price = _money(float(p.price)) if p is not None and p.price is not None else ""
            work = line.work + (f"\nContractor note: {p.note}" if p is not None and p.note else "")
            where = line.location + (f"\n({line.category})" if line.category else "")
            cells = (str(n), where, work, "Fix" if line.must else "Check", price)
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
            _pdf_photos(pdf, line)

    if quote:
        t = quote_totals(sow, quote)
        pdf.ln(4)
        pdf.set_font("Helvetica", "B", 10)
        for label, v in (("Need to fix", t["must"]), ("Need to check", t["optional"]), ("Total", t["total"])):
            pdf.cell(sum(widths) - 30, 6, label, align="R")
            pdf.cell(30, 6, _money(v), align="R", new_x="LMARGIN", new_y="NEXT")
        if quote.contractor_notes:
            pdf.ln(3)
            pdf.set_font("Helvetica", "", 9)
            pdf.multi_cell(0, 5, _latin("Contractor notes: " + quote.contractor_notes))
    return bytes(pdf.output())


# ---------- Photos ----------

def _mult(m, n):
    return [m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2],
            m[2] * n[1] + m[3] * n[3], m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5]]


def extract_item_photos(data: bytes) -> Dict[Tuple[int, int], List[bytes]]:
    """{(report page, item number): [image bytes, ...]} from the detailed part of the report.
    Walks the pages after the summary in reading order: a heading "K. <item>" starts an
    item, and every photo until the next heading (on any page) belongs to it."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    photos: Dict[Tuple[int, int], List[bytes]] = {}
    current: Optional[Tuple[int, int]] = None
    in_details = False
    for index, page in enumerate(reader.pages):
        events = []
        texts = []
        report_page = [None]

        def before(op, args, cm, tm):
            if op == b"Do" and args:
                events.append((cm[5], 1, "img", str(args[0])))

        def visit(text, cm, tm, font, size):
            for line in (text or "").split("\n"):
                s = " ".join(line.split())
                if not s:
                    continue
                texts.append(s)
                m = PAGE_FOOTER_RE.match(s) and re.match(r"^Page\s+(\d+)", s)
                if m:
                    report_page[0] = int(m.group(1))
                h = HEADING_RE.match(s)
                if h:
                    events.append((_mult(tm, cm)[5], 0, "hdr", int(h.group(1))))

        try:
            page.extract_text(visitor_operand_before=before, visitor_text=visit)
        except Exception:
            continue
        if not in_details:
            if "Inspection Details" not in texts:
                continue
            in_details = True
        images = None
        # Top of the page first; at the same height a heading comes before a photo.
        for y, order, kind, value in sorted(events, key=lambda e: (-e[0], e[1])):
            if kind == "hdr":
                current = (report_page[0] if report_page[0] is not None else index, value)
            elif current:
                if images is None:
                    try:
                        images = page.images
                    except Exception:
                        images = {}
                try:
                    img = images[value]
                except Exception:
                    continue
                if getattr(img, "data", None):
                    photos.setdefault(current, []).append(img.data)
    return photos


def sow_folder(sow_id: int) -> Path:
    return UPLOAD_ROOT / "sow" / str(sow_id)


def save_photo(sow_id: int, data: bytes) -> Optional[str]:
    """A web-sized JPEG: upright, at most 1600px, no hidden metadata (GPS). None if it isn't an image."""
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
    except Exception:
        return None
    folder = sow_folder(sow_id)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid4().hex}.jpg"
    img.save(folder / name, "JPEG", quality=PHOTO_QUALITY, optimize=True, progressive=True)
    return name


def photo_path(sow_id: int, filename: str) -> Optional[Path]:
    path = sow_folder(sow_id) / Path(filename).name
    return path if path.is_file() else None


def import_folder(sow_id: int, token: str) -> Path:
    return sow_folder(sow_id) / "imports" / re.sub(r"[^A-Za-z0-9_-]", "", token)


def clean_old_imports(sow_id: int, max_age_hours: int = 24) -> None:
    root = sow_folder(sow_id) / "imports"
    if not root.exists():
        return
    cutoff = time.time() - max_age_hours * 3600
    for folder in root.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder, ignore_errors=True)


def stage_report_photos(sow_id: int, token: str, photos: Dict[Tuple[int, int], List[bytes]]) -> Dict[Tuple[int, int], List[str]]:
    """Saves the report's photos into a temporary import folder (shown in the preview,
    moved onto the lines when Tal adds them). Returns {(page, item): [file names]}."""
    folder = import_folder(sow_id, token)
    folder.mkdir(parents=True, exist_ok=True)
    staged: Dict[Tuple[int, int], List[str]] = {}
    for (page, item), datas in photos.items():
        for i, data in enumerate(datas):
            try:
                img = Image.open(io.BytesIO(data))
                img.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE))
                if img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
            except Exception:
                continue
            name = f"{page}_{item}_{i}.jpg"
            img.save(folder / name, "JPEG", quality=PHOTO_QUALITY, optimize=True)
            staged.setdefault((page, item), []).append(name)
    return staged


def staged_photos(sow_id: int, token: str, page, item) -> List[str]:
    folder = import_folder(sow_id, token)
    if not folder.exists():
        return []
    names = [p.name for p in folder.glob(f"{int(page)}_{int(item)}_*.jpg")]
    return sorted(names, key=lambda n: int(n.rsplit("_", 1)[1].split(".")[0]))


def adopt_staged_photo(sow_id: int, token: str, name: str) -> Optional[str]:
    """Moves one staged report photo into the SOW's folder; returns its stored name."""
    src = import_folder(sow_id, token) / Path(name).name
    if not src.is_file():
        return None
    final = f"{uuid4().hex}.jpg"
    shutil.move(str(src), str(sow_folder(sow_id) / final))
    return final


def _pdf_image(path: Path):
    """A small copy for the PDF (bytes buffer)."""
    try:
        img = Image.open(path)
        img.thumbnail((PDF_PHOTO_SIDE, PDF_PHOTO_SIDE))
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        buf.seek(0)
        return buf, img.size
    except Exception:
        return None, None
