"""SMS Inbox pages (2026-12-15): /sms (approve drafts) and /sms/settings."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app import config, sms_auto, sms_inbox, sms_score
from app.audit import current_user_email
from app.database import get_db
from app.models import SmsItem, SmsStoppedContact
from app.sms_inbox import (
    ET, LABELS, WORKFLOWS, SC, enroll, et_text, get_setting, in_window, next_window_start,
    pick_send_time, read_conversation, set_labels, set_setting, snapshot,
)


def pending_count(db) -> int:
    return db.query(SmsItem).filter(SmsItem.status == "pending").count()


def clean_text(text: str) -> str:
    """Browsers send line breaks as \\r\\n; keep plain \\n like every other text."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _ago(when) -> str:
    if not when:
        return ""
    s = (datetime.utcnow() - when).total_seconds()
    if s < 90:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86400)} d ago"


def _view(item: SmsItem) -> dict:
    convo = json.loads(item.conversation or "[]")
    for m in convo:
        try:
            t = datetime.fromisoformat(m["at"].replace("Z", "+00:00")).astimezone(ET)
            m["when"] = t.strftime("%b %-d, %-I:%M %p")
        except (ValueError, KeyError):
            m["when"] = ""
    return {"i": item, "convo": convo, "labels": json.loads(item.labels or "[]"),
            "ago": _ago(item.last_incoming_at or item.created_at), "send_at": et_text(item.send_after),
            "sent_at": et_text(item.sent_at), "decided_at": et_text(item.decided_at)}


def _back_note(type_name: str) -> str:
    return f'; "{type_name}" needs your approval again' if type_name else ""


def _old_test(db) -> dict:
    """Result of testing the drafts on Tal's past decisions: {type: [matched, total, advice]}."""
    try:
        return json.loads(get_setting(db, "old_test") or "{}")
    except ValueError:
        return {}


def build_router(templates: Jinja2Templates) -> APIRouter:
    router = APIRouter(prefix="/sms")
    templates.env.globals["sms_pending_count"] = lambda: _safe_count()

    def _decide(item: SmsItem, reply: str, label: str, workflow: str, note: str) -> None:
        item.final_reply = clean_text(reply)
        item.final_label = label if label in LABELS else ""
        item.final_workflow = workflow if workflow in WORKFLOWS else ""
        item.note = note.strip()
        item.decided_at = datetime.utcnow()
        item.decided_by = current_user_email.get() or ""
        item.updated_at = datetime.utcnow()

    @router.get("")
    def inbox(request: Request, db: Session = Depends(get_db)):
        pending = db.query(SmsItem).filter(SmsItem.status == "pending").order_by(SmsItem.last_incoming_at.desc()).all()
        scheduled = db.query(SmsItem).filter(SmsItem.status == "approved").order_by(SmsItem.send_after).all()
        since = datetime.utcnow() - timedelta(days=2)
        recent = (db.query(SmsItem).filter(SmsItem.status.notin_(["pending", "approved"]), SmsItem.updated_at >= since)
                  .order_by(SmsItem.updated_at.desc()).limit(60).all())
        seen = get_setting(db, "worker_seen_at")
        worker_ok = bool(seen) and (datetime.utcnow() - datetime.fromisoformat(seen)).total_seconds() < 120
        return templates.TemplateResponse("sms_inbox.html", {
            "request": request, "active": "sms_inbox",
            "pending": [_view(i) for i in pending], "scheduled": [_view(i) for i in scheduled],
            "recent": [_view(i) for i in recent], "labels": LABELS, "workflows": WORKFLOWS,
            "worker_ok": worker_ok, "has_key": bool(config.ANTHROPIC_API_KEY), "can_send_now": in_window(),
            "next_window": et_text(next_window_start(datetime.utcnow())),
            "auto_types": [t for t in sms_score.TYPES if t in sms_auto.picked(db)], "auto_paused": sms_auto.paused(db),
        })

    @router.get("/count")
    def count(db: Session = Depends(get_db)):
        return JSONResponse({"pending": pending_count(db)})

    @router.post("/{item_id}/approve")
    async def approve(item_id: int, reply: str = Form(""), label: str = Form(""), workflow: str = Form(""),
                      note: str = Form(""), db: Session = Depends(get_db)):
        item = db.get(SmsItem, item_id)
        if not item or item.status != "pending" or not reply.strip():
            return RedirectResponse("/sms", status_code=303)
        _decide(item, reply, label, workflow, note)
        back = sms_auto.corrected(db, item)
        item.status = "approved"
        item.send_after = pick_send_time(item.last_incoming_at)
        item.result = "will send " + et_text(item.send_after) + _back_note(back)
        db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.post("/{item_id}/label")
    async def label_only(item_id: int, label: str = Form(""), workflow: str = Form(""), note: str = Form(""),
                         db: Session = Depends(get_db)):
        item = db.get(SmsItem, item_id)
        if not item or item.status != "pending":
            return RedirectResponse("/sms", status_code=303)
        _decide(item, "", label, workflow, note)
        back = sms_auto.corrected(db, item)
        item.result = (await run_in_threadpool(sms_inbox.apply_after, item) or "no change") + _back_note(back)
        item.status = "done"
        db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.post("/{item_id}/skip")
    def skip(item_id: int, note: str = Form(""), db: Session = Depends(get_db)):
        item = db.get(SmsItem, item_id)
        if item and item.status == "pending":
            _decide(item, "", "", "", note)
            item.status, item.result = "skipped", "skipped"
            db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.post("/{item_id}/stop")
    def stop(item_id: int, note: str = Form(""), db: Session = Depends(get_db)):
        item = db.get(SmsItem, item_id)
        if item and item.status in ("pending", "approved"):
            _decide(item, "", "", "", note)
            item.status, item.result = "stopped", "stopped tracking"
            if not db.get(SmsStoppedContact, item.contact_id):
                db.add(SmsStoppedContact(contact_id=item.contact_id, name=item.name,
                                         reason=note.strip() or "Tal took over", created_at=datetime.utcnow()))
            db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.post("/{item_id}/unschedule")
    def unschedule(item_id: int, db: Session = Depends(get_db)):
        """A scheduled text back to the inbox (not sent)."""
        item = db.get(SmsItem, item_id)
        if item and item.status == "approved":
            if item.kind == "planned":
                item.status, item.result = "cancelled", "cancelled by Tal"
            else:
                item.status, item.send_after, item.result, item.decided_at = "pending", None, "", None
            item.updated_at = datetime.utcnow()
            db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.post("/{item_id}/proofread")
    def proofread(item_id: int, text: str = Form(""), db: Session = Depends(get_db)):
        """Cleans up Tal's rough text and returns it to the box. Nothing is saved or sent."""
        item = db.get(SmsItem, item_id)
        if not item or item.status != "pending" or not text.strip():
            return JSONResponse({"error": "Nothing to proofread. Refresh the page and try again."}, status_code=400)
        from app import sms_ai
        try:
            p = sms_ai.proofread(db, item, text.strip()[:2000])
            if not p.text.strip():
                raise RuntimeError("empty answer")
        except Exception as e:
            print("sms inbox: proofread failed", item_id, type(e).__name__, e)
            return JSONResponse({"error": "Proofreading didn't work. Your text is unchanged - try again."}, status_code=502)
        return JSONResponse({"text": p.text.strip(), "heads_up": p.heads_up.strip()})

    @router.post("/{item_id}/reopen")
    async def reopen(item_id: int, db: Session = Depends(get_db)):
        """Tal wants to fix something Claude handled alone: back to the inbox."""
        item = db.get(SmsItem, item_id)
        newer = item and db.query(SmsItem).filter(SmsItem.contact_id == item.contact_id, SmsItem.id > item.id).count()
        if item and not newer and item.decided_by == sms_auto.AUTO and item.status in ("done", "sent", "failed"):
            try:
                c, msgs = await run_in_threadpool(read_conversation, item.contact_id)
            except Exception:
                return RedirectResponse("/sms?error=reopen", status_code=303)
            await run_in_threadpool(snapshot, item, c, msgs)  # today's labels, so the new one can replace them
            item.status, item.decided_at, item.decided_by, item.result = "pending", None, "", ""
            item.updated_at = datetime.utcnow()
            db.commit()
        return RedirectResponse(f"/sms#item-{item_id}", status_code=303)

    @router.post("/{item_id}/redraft")
    async def redraft(item_id: int, db: Session = Depends(get_db)):
        item = db.get(SmsItem, item_id)
        if item and item.status == "pending":
            from app import sms_ai

            def work():
                c, msgs = read_conversation(item.contact_id)
                snapshot(item, c, msgs)
                sms_ai.draft_for(db, item)
            try:
                await run_in_threadpool(work)
            except Exception as e:
                item.draft_error = f"draft failed: {e}"[:500]
            item.updated_at = datetime.utcnow()
            db.commit()
        return RedirectResponse(f"/sms#item-{item_id}", status_code=303)

    @router.post("/schedule")
    async def schedule(contact_id: str = Form(...), text: str = Form(...), day: str = Form(...),
                       at: str = Form("09:10"), db: Session = Depends(get_db)):
        """A planned text (a follow-up Tal approved): sends at that ET time, only if
        the seller hasn't written since it was scheduled."""
        contact_id = contact_id.strip().split("/")[-1] if "/" in contact_id.strip() else contact_id.strip()
        try:
            local = datetime.fromisoformat(f"{day}T{at}").replace(tzinfo=ET)
            send_at = local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
            c, msgs = await run_in_threadpool(read_conversation, contact_id)
        except Exception:
            return RedirectResponse("/sms?error=schedule", status_code=303)
        item = SmsItem(contact_id=contact_id, kind="planned", status="approved", created_at=datetime.utcnow())
        snapshot(item, c, msgs)
        item.final_reply = clean_text(text)
        item.decided_at, item.decided_by = datetime.utcnow(), current_user_email.get() or ""
        item.send_after = send_at if sms_inbox.in_window(send_at) else next_window_start(send_at)
        item.result = "will send " + et_text(item.send_after)
        item.updated_at = datetime.utcnow()
        db.add(item)
        db.commit()
        return RedirectResponse("/sms", status_code=303)

    @router.get("/score")
    def score_page(request: Request, db: Session = Depends(get_db)):
        return templates.TemplateResponse("sms_score.html", {
            "request": request, "active": "sms_inbox", "s": sms_score.score(db), "types": sms_score.TYPES,
            "picked": sms_auto.picked(db), "paused": sms_auto.paused(db), "allowed": sms_auto.ALLOWED,
            "explain": sms_auto.EXPLAIN, "old": _old_test(db),
        })

    @router.post("/auto")
    async def save_auto(request: Request, db: Session = Depends(get_db)):
        """Tal's choice for each type: he approves, or Claude handles it alone."""
        form = await request.form()
        sms_auto.save_picked(db, {t for t in sms_score.TYPES if form.get("type:" + t) == "alone"})
        db.commit()
        return RedirectResponse("/sms/score?saved=1", status_code=303)

    @router.post("/auto/pause")
    def pause_auto(on: str = Form("1"), db: Session = Depends(get_db)):
        set_setting(db, "auto_paused", "1" if on == "1" else "0")
        db.commit()
        return RedirectResponse("/sms/score", status_code=303)

    @router.get("/settings")
    def settings_page(request: Request, db: Session = Depends(get_db)):
        stopped = db.query(SmsStoppedContact).order_by(SmsStoppedContact.created_at.desc()).all()
        return templates.TemplateResponse("sms_settings.html", {
            "request": request, "active": "sms_settings",
            "playbook": get_setting(db, "playbook"), "notes": get_setting(db, "notes"),
            "ntfy_topic": get_setting(db, "ntfy_topic"), "stopped": stopped,
            "has_key": bool(config.ANTHROPIC_API_KEY), "has_sc": SC.configured(),
            "worker_seen": get_setting(db, "worker_seen_at"), "last_event": get_setting(db, "last_event_id"),
        })

    @router.post("/settings")
    def settings_save(playbook: str = Form(""), notes: str = Form(""), ntfy_topic: str = Form(""),
                      db: Session = Depends(get_db)):
        set_setting(db, "playbook", playbook)
        set_setting(db, "notes", notes)
        set_setting(db, "ntfy_topic", ntfy_topic.strip())
        db.commit()
        return RedirectResponse("/sms/settings?saved=1", status_code=303)

    @router.post("/settings/test-alert")
    async def test_alert(db: Session = Depends(get_db)):
        await run_in_threadpool(sms_inbox.alert, db, "Test from SharpREI: tap to open the SMS Inbox.")
        return RedirectResponse("/sms/settings?tested=1", status_code=303)

    @router.post("/stopped/{contact_id}/resume")
    def resume(contact_id: str, db: Session = Depends(get_db)):
        row = db.get(SmsStoppedContact, contact_id)
        if row:
            db.delete(row)
            db.commit()
        return RedirectResponse("/sms/settings", status_code=303)

    return router


def _safe_count() -> int:
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        return pending_count(db)
    except Exception:
        return 0
    finally:
        db.close()
