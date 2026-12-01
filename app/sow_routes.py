"""Tools › SOW (scope of work) - see app/sow.py for the rules.

Editor under /tools/sow (login), contractor pages at /s/<token> (public link,
served on the public address like the deal pages)."""

import json
import shutil
from datetime import datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import config
from app.database import get_db
from app.models import ServiceProvider, Sow, SowCategory, SowGroup, SowLine, SowPhoto, SowQuote, SowQuotePrice
from app.sow import (
    adopt_staged_photo, build_pdf, clean_old_imports, extract_item_photos, import_folder, new_token, ordered_lines,
    parse_inspection_report, photo_path, quote_totals, save_photo, sections, sow_folder, stage_report_photos,
    staged_photos,
)

DEFAULT_GROUPS = ["Main work", "Additional / small fixes"]
MAX_REPORT_MB = 40
MAX_PHOTO_MB = 25
LOOSE_PHOTO_KEEP = timedelta(hours=1)  # photos of a deleted line wait this long for Undo


def _int(value) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _price(value) -> Optional[float]:
    s = str(value or "").replace(",", "").replace("$", "").strip()
    if not s:
        return None
    try:
        return max(0.0, round(float(s), 2))
    except ValueError:
        return None


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _pdf_name(sow, quote=None) -> str:
    base = "".join(ch for ch in f"SOW - {sow.title}" + (f" - {quote.contractor_name}" if quote else "") if ch.isalnum() or ch in " -_,.")
    return (base.strip() or "SOW")[:120] + ".pdf"


def build_router(templates: Jinja2Templates) -> APIRouter:
    router = APIRouter()
    templates.env.globals["sow_sections"] = sections
    templates.env.globals["sow_totals"] = quote_totals

    def _share_base(request: Request) -> str:
        return config.PUBLIC_URL or config.BASE_URL or str(request.base_url).rstrip("/")

    def _next_position(db: Session, sow_id: int) -> int:
        return (db.query(func.max(SowLine.position)).filter(SowLine.sow_id == sow_id).scalar() or 0) + 1

    def _categories(db: Session) -> List[SowCategory]:
        return db.query(SowCategory).order_by(SowCategory.position, SowCategory.id).all()

    def _category(db: Session, value) -> Optional[str]:
        """Cleans a typed category; a new name joins the list (matching existing names ignoring case)."""
        name = " ".join(str(value or "").split())[:60]
        if not name:
            return None
        existing = db.query(SowCategory).filter(func.lower(SowCategory.name) == name.lower()).first()
        if existing:
            return existing.name
        last = db.query(func.max(SowCategory.position)).scalar()
        db.add(SowCategory(name=name, position=(last or 0) + 1))
        db.flush()
        return name

    def _by_category(sow: Sow, categories: List[SowCategory]) -> list:
        """[(category name or None, [lines])] in the list's order; categories nobody uses are left out."""
        order = {c.name: i for i, c in enumerate(categories)}
        blocks = {}
        for line in ordered_lines(sow):
            blocks.setdefault(line.category or None, []).append(line)
        names = sorted((n for n in blocks if n), key=lambda n: (order.get(n, len(order)), n.lower()))
        return [(n, blocks[n]) for n in names] + ([(None, blocks[None])] if None in blocks else [])

    def _detail_context(request: Request, db: Session, sow: Sow) -> dict:
        providers = db.query(ServiceProvider).order_by(ServiceProvider.name).all()
        locations = sorted({l.location for s in db.query(Sow).all() for l in s.lines if l.location}, key=str.lower)
        categories = _categories(db)
        view = request.query_params.get("view")
        view = view if view in ("section", "category") else request.cookies.get("sow_view", "section")
        return {
            "request": request, "active": "sow", "sow": sow, "providers": providers, "locations": locations,
            "share_base": _share_base(request), "submitted": [q for q in sow.quotes if q.submitted_at],
            "categories": categories, "view": view if view in ("section", "category") else "section",
            "by_category": _by_category(sow, categories),
            "used_categories": {l.category for s in db.query(Sow).all() for l in s.lines if l.category},
        }

    def _delete_photo(db: Session, photo: SowPhoto) -> None:
        path = photo_path(photo.sow_id, photo.filename)
        if path:
            path.unlink(missing_ok=True)
        db.delete(photo)

    def _clean_loose_photos(db: Session, sow: Sow) -> None:
        old = db.query(SowPhoto).filter(SowPhoto.sow_id == sow.id, SowPhoto.line_id.is_(None),
                                        SowPhoto.created_at < datetime.utcnow() - LOOSE_PHOTO_KEEP).all()
        for photo in old:
            _delete_photo(db, photo)
        if old:
            db.commit()

    def _line_row(request: Request, db: Session, line: SowLine):
        sow = line.sow
        return templates.TemplateResponse("_sow_line.html", {"request": request, "line": line, "sow": sow})

    # ---------- list ----------

    @router.get("/tools/sow")
    def sow_list(request: Request, db: Session = Depends(get_db)):
        sows = db.query(Sow).order_by(Sow.created_at.desc()).all()
        return templates.TemplateResponse("tools_sow_list.html", {"request": request, "active": "sow", "sows": sows})

    @router.post("/tools/sow/new")
    def sow_new(title: str = Form(""), db: Session = Depends(get_db)):
        title = title.strip()[:255] or "New scope of work"
        sow = Sow(title=title)
        db.add(sow)
        db.flush()
        for i, name in enumerate(DEFAULT_GROUPS):
            db.add(SowGroup(sow_id=sow.id, name=name, position=i))
        db.commit()
        return RedirectResponse(f"/tools/sow/{sow.id}", status_code=303)

    # ---------- one SOW ----------

    @router.get("/tools/sow/{sow_id}")
    def sow_detail(request: Request, sow_id: int, db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow:
            return RedirectResponse("/tools/sow", status_code=303)
        _clean_loose_photos(db, sow)
        return templates.TemplateResponse("tools_sow_detail.html", _detail_context(request, db, sow))

    @router.post("/tools/sow/{sow_id}/update")
    async def sow_update(sow_id: int, request: Request, db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow:
            return Response(status_code=404)
        form = await request.form()
        if "title" in form and form["title"].strip():
            sow.title = form["title"].strip()[:255]
        if "notes" in form:
            sow.notes = form["notes"].strip() or None
        db.commit()
        return Response(status_code=204)

    @router.post("/tools/sow/{sow_id}/delete")
    def sow_delete(sow_id: int, db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if sow:
            line_ids = [l.id for l in sow.lines]
            if line_ids:
                db.query(SowQuotePrice).filter(SowQuotePrice.line_id.in_(line_ids)).delete(synchronize_session=False)
            db.query(SowPhoto).filter(SowPhoto.sow_id == sow.id).delete(synchronize_session=False)
            folder = sow_folder(sow.id)
            db.delete(sow)
            db.commit()
            shutil.rmtree(folder, ignore_errors=True)
        return RedirectResponse("/tools/sow", status_code=303)

    @router.get("/tools/sow/{sow_id}/pdf")
    def sow_pdf(sow_id: int, db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow:
            return Response(status_code=404)
        return Response(build_pdf(sow), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{_pdf_name(sow)}"'})

    # ---------- lines ----------

    @router.post("/tools/sow/{sow_id}/lines/new")
    def line_new(request: Request, sow_id: int, location: str = Form(""), work: str = Form(""),
                 must: str = Form("1"), group_id: str = Form(""), category: str = Form(""), db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow or not work.strip():
            return Response(status_code=204)
        gid = _int(group_id)
        if gid not in {g.id for g in sow.groups}:
            gid = sow.groups[0].id if sow.groups else None
        line = SowLine(sow_id=sow.id, group_id=gid, position=_next_position(db, sow.id),
                       location=location.strip()[:120], work=work.strip(), must=must == "1",
                       category=_category(db, category))
        db.add(line)
        db.commit()
        db.refresh(line)
        return _line_row(request, db, line)

    @router.post("/tools/sow/lines/{line_id}")
    async def line_update(line_id: int, request: Request, db: Session = Depends(get_db)):
        line = db.get(SowLine, line_id)
        if not line:
            return Response(status_code=404)
        form = await request.form()
        if "location" in form:
            line.location = form["location"].strip()[:120]
        if "category" in form:
            line.category = _category(db, form["category"])
        if "work" in form and form["work"].strip():
            line.work = form["work"].strip()
        if "must" in form:
            line.must = form["must"] == "1"
        db.commit()
        return Response(status_code=204)

    @router.post("/tools/sow/lines/{line_id}/delete")
    def line_delete(line_id: int, db: Session = Depends(get_db)):
        line = db.get(SowLine, line_id)
        if line:
            db.query(SowQuotePrice).filter(SowQuotePrice.line_id == line.id).delete(synchronize_session=False)
            photo_ids = [p.id for p in line.photos]
            for photo in line.photos:  # kept a while, so Undo brings them back
                photo.line_id = None
                photo.created_at = datetime.utcnow()
            db.delete(line)
            db.commit()
            return {"photo_ids": photo_ids}
        return Response(status_code=204)

    @router.post("/tools/sow/{sow_id}/lines/restore")
    async def line_restore(sow_id: int, request: Request, db: Session = Depends(get_db)):
        """Undo for a deleted line: the browser sends back what it had."""
        data = await request.json()
        sow = db.get(Sow, sow_id)
        if not sow:
            return Response(status_code=404)
        gid = _int(data.get("group_id"))
        line = SowLine(sow_id=sow.id, group_id=gid if gid in {g.id for g in sow.groups} else (sow.groups[0].id if sow.groups else None),
                       position=_int(data.get("position")) or _next_position(db, sow.id),
                       location=str(data.get("location", ""))[:120], work=str(data.get("work", "")) or "-",
                       category=_category(db, data.get("category")),
                       must=bool(data.get("must")), inspection_priority=data.get("inspection_priority") or None,
                       inspection_page=_int(data.get("inspection_page")))
        db.add(line)
        db.flush()
        for pid in data.get("photo_ids") or []:
            photo = db.get(SowPhoto, _int(pid))
            if photo and photo.sow_id == sow.id and photo.line_id is None:
                photo.line_id = line.id
        db.commit()
        db.refresh(line)
        return {"id": line.id, "html": templates.get_template("_sow_line.html").render(line=line, sow=sow, request=request)}

    @router.post("/tools/sow/lines/{line_id}/photos")
    async def line_photos_add(line_id: int, request: Request, photos: List[UploadFile] = File(...), db: Session = Depends(get_db)):
        line = db.get(SowLine, line_id)
        if not line:
            return Response(status_code=404)
        pos = max((p.position for p in line.photos), default=0)
        for upload in photos:
            data = await upload.read()
            if not data or len(data) > MAX_PHOTO_MB * 1024 * 1024:
                continue
            name = save_photo(line.sow_id, data)
            if name:
                pos += 1
                db.add(SowPhoto(sow_id=line.sow_id, line_id=line.id, filename=name, source="upload", position=pos))
        db.commit()
        db.refresh(line)
        return _line_row(request, db, line)

    @router.post("/tools/sow/photos/{photo_id}/delete")
    def photo_delete(photo_id: int, db: Session = Depends(get_db)):
        photo = db.get(SowPhoto, photo_id)
        if photo:
            _delete_photo(db, photo)
            db.commit()
        return Response(status_code=204)

    @router.get("/tools/sow/photos/{photo_id}")
    def photo_file(photo_id: int, db: Session = Depends(get_db)):
        photo = db.get(SowPhoto, photo_id)
        path = photo_path(photo.sow_id, photo.filename) if photo else None
        if not path:
            return Response(status_code=404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @router.get("/tools/sow/{sow_id}/import/{token}/{name}")
    def staged_photo_file(sow_id: int, token: str, name: str):
        path = import_folder(sow_id, token) / name.split("/")[-1]
        if not path.is_file():
            return Response(status_code=404)
        return FileResponse(path, media_type="image/jpeg")

    @router.post("/tools/sow/{sow_id}/order")
    async def lines_order(sow_id: int, request: Request, db: Session = Depends(get_db)):
        """Body: {"groups": [{"id": 3, "lines": [5, 2]}, ...]} (id null = no sections)."""
        sow = db.get(Sow, sow_id)
        if not sow:
            return Response(status_code=404)
        data = await request.json()
        valid_groups = {g.id for g in sow.groups}
        lines = {l.id: l for l in sow.lines}
        pos = 0
        for block in data.get("groups", []):
            gid = _int(block.get("id"))
            for lid in block.get("lines", []):
                line = lines.get(_int(lid))
                if line:
                    pos += 1
                    line.position = pos
                    if gid in valid_groups:
                        line.group_id = gid
        db.commit()
        return Response(status_code=204)

    # ---------- sections ----------

    @router.post("/tools/sow/{sow_id}/groups/new")
    def group_new(sow_id: int, name: str = Form(""), db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if sow:
            had_groups = bool(sow.groups)
            group = SowGroup(sow_id=sow.id, name=name.strip()[:120] or "New section",
                             position=(max((g.position for g in sow.groups), default=-1) + 1))
            db.add(group)
            db.flush()
            if not had_groups:  # the plain list becomes the first section
                for line in sow.lines:
                    line.group_id = group.id
            db.commit()
        return RedirectResponse(f"/tools/sow/{sow_id}#lines", status_code=303)

    @router.post("/tools/sow/groups/{group_id}")
    def group_rename(group_id: int, name: str = Form(""), db: Session = Depends(get_db)):
        group = db.get(SowGroup, group_id)
        if group and name.strip():
            group.name = name.strip()[:120]
            db.commit()
        return Response(status_code=204)

    @router.post("/tools/sow/groups/{group_id}/delete")
    def group_delete(group_id: int, db: Session = Depends(get_db)):
        """Removes a section, never its lines: they move to the first other section
        (or, when it was the last section, the SOW becomes one plain list)."""
        group = db.get(SowGroup, group_id)
        if not group:
            return RedirectResponse("/tools/sow", status_code=303)
        sow = group.sow
        others = [g for g in sow.groups if g.id != group.id]
        for line in sow.lines:
            if line.group_id == group.id:
                line.group_id = others[0].id if others else None
        db.delete(group)
        db.commit()
        return RedirectResponse(f"/tools/sow/{sow.id}#lines", status_code=303)

    @router.post("/tools/sow/{sow_id}/groups/clear")
    def groups_clear(sow_id: int, db: Session = Depends(get_db)):
        """One plain list: removes every section, keeps all lines in their order."""
        sow = db.get(Sow, sow_id)
        if sow:
            order = ordered_lines(sow)
            for i, line in enumerate(order):
                line.group_id = None
                line.position = i + 1
            for g in list(sow.groups):
                db.delete(g)
            db.commit()
        return RedirectResponse(f"/tools/sow/{sow_id}#lines", status_code=303)

    # ---------- inspection report ----------

    @router.post("/tools/sow/{sow_id}/import")
    async def import_preview(request: Request, sow_id: int, report: UploadFile = File(...), db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow:
            return RedirectResponse("/tools/sow", status_code=303)
        data = await report.read()
        error = None
        items = []
        token, staged = "", {}
        if len(data) > MAX_REPORT_MB * 1024 * 1024:
            error = f"The file is bigger than {MAX_REPORT_MB} MB."
        else:
            try:
                items = parse_inspection_report(data)
            except Exception:  # not a PDF, or a damaged one
                error = "This file couldn't be read as a PDF."
            if items:
                clean_old_imports(sow.id)
                token = new_token()
                try:
                    staged = stage_report_photos(sow.id, token, extract_item_photos(data))
                except Exception:  # photos are a bonus - the items still come in without them
                    staged = {}
            if not error and not items:
                error = ("No items were found. This reader knows reports with a \"Report Summary\" that lists "
                         "\"Page N Item: K\" entries (like High Touch Home Inspections). Send the report to Claude "
                         "and the reader can be taught this format.")
        # Each item's photos are offered once - on its first issue (several issues can share an item).
        photos_for, seen = [], set()
        for it in items:
            photos_for.append(staged.get(it.key, []) if it.key not in seen else [])
            seen.add(it.key)
        return templates.TemplateResponse("tools_sow_import.html", {
            "request": request, "active": "sow", "sow": sow, "items": items, "error": error, "categories": _categories(db),
            "filename": report.filename or "inspection report", "token": token, "photos_for": photos_for,
            "photo_total": sum(len(v) for v in photos_for),
        })

    @router.post("/tools/sow/{sow_id}/import/confirm")
    async def import_confirm(sow_id: int, request: Request, db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        if not sow:
            return RedirectResponse("/tools/sow", status_code=303)
        form = await request.form()
        valid_groups = {g.id for g in sow.groups}
        pos = _next_position(db, sow.id)
        added = 0
        token = (form.get("import_token") or "").strip()
        given = set()  # (page, item) whose photos already went onto a line
        for key in form.keys():
            if not key.startswith("take_"):
                continue
            i = key[5:]
            work = (form.get(f"work_{i}") or "").strip()
            if not work:
                continue
            gid = _int(form.get(f"group_{i}"))
            line = SowLine(
                sow_id=sow.id, group_id=gid if gid in valid_groups else (sow.groups[0].id if sow.groups else None),
                position=pos, location=(form.get(f"location_{i}") or "").strip()[:120], work=work,
                must=form.get(f"must_{i}") == "1", inspection_priority=(form.get(f"priority_{i}") or None),
                inspection_page=_int(form.get(f"page_{i}")), category=_category(db, form.get(f"category_{i}")),
            )
            db.add(line)
            db.flush()
            page, item = _int(form.get(f"page_{i}")), _int(form.get(f"item_{i}"))
            if token and page is not None and item is not None and (page, item) not in given and form.get(f"photos_{page}_{item}") == "1":
                given.add((page, item))
                for n, name in enumerate(staged_photos(sow.id, token, page, item)):
                    final = adopt_staged_photo(sow.id, token, name)
                    if final:
                        db.add(SowPhoto(sow_id=sow.id, line_id=line.id, filename=final, source="report", position=n))
            pos += 1
            added += 1
        db.commit()
        if token:
            shutil.rmtree(import_folder(sow.id, token), ignore_errors=True)
        return RedirectResponse(f"/tools/sow/{sow.id}?imported={added}#lines", status_code=303)

    # ---------- categories ----------

    @router.post("/tools/sow/categories/new")
    def category_new(name: str = Form(""), back: str = Form(""), db: Session = Depends(get_db)):
        _category(db, name)
        db.commit()
        return RedirectResponse(back if back.startswith("/tools/sow") else "/tools/sow", status_code=303)

    @router.post("/tools/sow/categories/{category_id}/delete")
    def category_delete(category_id: int, back: str = Form(""), db: Session = Depends(get_db)):
        """Takes it off the list only; lines that use it keep their category."""
        cat = db.get(SowCategory, category_id)
        if cat:
            db.delete(cat)
            db.commit()
        return RedirectResponse(back if back.startswith("/tools/sow") else "/tools/sow", status_code=303)

    # ---------- contractor links ----------

    @router.post("/tools/sow/{sow_id}/quotes/new")
    def quote_new(sow_id: int, contractor_name: str = Form(""), db: Session = Depends(get_db)):
        sow = db.get(Sow, sow_id)
        name = contractor_name.strip()[:120]
        if sow and name:
            provider = db.query(ServiceProvider).filter(func.lower(ServiceProvider.name) == name.lower()).first()
            db.add(SowQuote(sow_id=sow.id, token=new_token(), contractor_name=name, provider_id=provider.id if provider else None))
            db.commit()
        return RedirectResponse(f"/tools/sow/{sow_id}#quotes", status_code=303)

    @router.post("/tools/sow/quotes/{quote_id}/delete")
    def quote_delete(quote_id: int, db: Session = Depends(get_db)):
        quote = db.get(SowQuote, quote_id)
        if not quote:
            return RedirectResponse("/tools/sow", status_code=303)
        sow_id = quote.sow_id
        db.delete(quote)
        db.commit()
        return RedirectResponse(f"/tools/sow/{sow_id}#quotes", status_code=303)

    # ---------- public: the contractor's page ----------

    def _public(token: str, db: Session):
        return db.query(SowQuote).filter(SowQuote.token == token).first()

    @router.get("/s/{token}")
    def public_page(request: Request, token: str, preview: str = "", saved: str = "", db: Session = Depends(get_db)):
        quote = _public(token, db)
        if not quote:
            return templates.TemplateResponse("sow_public_missing.html", {"request": request}, status_code=404)
        if not preview and not quote.opened_at:
            quote.opened_at = datetime.utcnow()
            db.commit()
        return templates.TemplateResponse("sow_public.html", {
            "request": request, "quote": quote, "sow": quote.sow, "prices": quote.price_map(),
            "preview": bool(preview), "saved": bool(saved), "token": token,
        })

    @router.post("/s/{token}")
    async def public_submit(request: Request, token: str, db: Session = Depends(get_db)):
        quote = _public(token, db)
        if not quote:
            return Response(status_code=404)
        form = await request.form()
        existing = quote.price_map()
        for line in quote.sow.lines:
            price = _price(form.get(f"price_{line.id}"))
            note = (form.get(f"note_{line.id}") or "").strip() or None
            row = existing.get(line.id)
            if price is None and not note:
                if row:
                    db.delete(row)
                continue
            if not row:
                row = SowQuotePrice(quote_id=quote.id, line_id=line.id)
                db.add(row)
            row.price, row.note = price, note
        quote.contractor_notes = (form.get("contractor_notes") or "").strip() or None
        quote.submitted_at = datetime.utcnow()
        db.commit()
        return RedirectResponse(f"/s/{token}?saved=1", status_code=303)

    @router.get("/s/{token}/p/{photo_id}")
    def public_photo(token: str, photo_id: int, db: Session = Depends(get_db)):
        quote = _public(token, db)
        photo = db.get(SowPhoto, photo_id) if quote else None
        path = photo_path(photo.sow_id, photo.filename) if photo and photo.sow_id == quote.sow_id and photo.line_id else None
        if not path:
            return Response(status_code=404)
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})

    @router.get("/s/{token}/pdf")
    def public_pdf(token: str, db: Session = Depends(get_db)):
        quote = _public(token, db)
        if not quote:
            return Response(status_code=404)
        sow = quote.sow
        return Response(build_pdf(sow, quote if quote.prices else None), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{_pdf_name(sow, quote if quote.prices else None)}"'})

    return router
