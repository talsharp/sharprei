"""
Smarter Contact connection (Tal, 2026-12-01).

Stage 1 - watching: Smarter Contact posts every seller reply to
/hooks/smarter-contact (event message.received.v1). We check the signature,
keep the raw event, and answer 200 at once (their docs: answer fast, process
later; the same event can arrive more than once - its id drops repeats).

Nothing is ever sent to a seller from here. Later stages (shadow drafts, drafts
for approval, auto-send) come only when Tal says so.
"""

import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Request, Response
from sqlalchemy.exc import IntegrityError

from app import config
from app.database import SessionLocal
from app.models import SmarterContactEvent

SIGNATURE_MAX_AGE = 2 * 60 * 60  # their retries can arrive ~90 minutes after the first try


def verify_signature(raw_body: bytes, header: str, secret: str) -> bool:
    """X-SC-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of "<t>.<raw body>">."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + raw_body, hashlib.sha256).hexdigest()
        fresh = abs(time.time() - int(parts["t"])) < SIGNATURE_MAX_AGE
        return fresh and hmac.compare_digest(expected, parts.get("v1", ""))
    except (ValueError, KeyError):
        return False


def _contact_id(data: dict):
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    for d in (inner, data):
        for key in ("contact_id", "contactId"):
            if d.get(key):
                return str(d[key])
        contact = d.get("contact")
        if isinstance(contact, dict) and contact.get("id"):
            return str(contact["id"])
    return None


def build_router() -> APIRouter:
    router = APIRouter()

    @router.post("/hooks/smarter-contact")
    async def smarter_contact_hook(request: Request):
        raw = await request.body()
        secret = config.SMARTER_CONTACT_WEBHOOK_SECRET
        signature_ok = None
        if secret:
            signature_ok = verify_signature(raw, request.headers.get("x-sc-signature", ""), secret)
            if not signature_ok:
                return Response("bad signature", status_code=401)
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            return Response("not json", status_code=400)
        if not isinstance(data, dict):
            return Response("not an object", status_code=400)
        event_type = data.get("event") or ("message.received.v0" if data.get("direction") == "incoming" else "unknown")
        db = SessionLocal()
        try:
            db.add(SmarterContactEvent(
                event_id=str(data["id"])[:120] if data.get("id") else None,
                event_type=str(event_type)[:60],
                contact_id=_contact_id(data),
                is_test=bool(data.get("test")),
                signature_ok=signature_ok,
                body=raw.decode("utf-8", "replace"),
            ))
            db.commit()
        except IntegrityError:  # already have this event (a repeat delivery)
            db.rollback()
        finally:
            db.close()
        return Response(status_code=204)

    return router
