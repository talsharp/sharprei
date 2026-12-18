"""
SMS Inbox (Tal, 2026-12-15): works while the Mac is off.

A background thread on the server:
1. picks up new seller replies (the Smarter Contact webhook already stores them),
2. reads the contact and the whole conversation from the Smarter Contact API,
3. asks Claude for a draft (app/sms_ai.py) and puts it on /sms for Tal,
4. sends ntfy a generic phone alert ("N new seller replies") with a link to /sms,
5. sends texts Tal approved, once their time comes.

Hard rules, checked again right before every send:
- only Monday-Friday 9:00-17:59 Pittsburgh time, never on a blocked holiday;
- never to an opted-out contact or one labeled Do Not Call / Wrong Number;
- never if the seller wrote again since Tal approved (he must see it first);
- never the same text twice in one conversation;
- every reply waits 60-120 seconds (varied) after that seller's last message.
Nothing is ever sent without Tal approving that exact text.
"""

import json
import random
import threading
import time
import traceback
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import httpx

from app import config
from app.database import SessionLocal
from app.models import SmarterContactEvent, SmsItem, SmsSetting, SmsStoppedContact

ET = ZoneInfo("America/New_York")
# Days no text goes out (US holidays Tal blocked, 2026-12-10).
BLOCKED_DAYS = {
    "2026-12-24", "2026-12-25", "2026-12-31", "2027-01-01", "2027-01-18", "2027-02-15",
    "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06", "2027-10-11",
    "2027-11-11", "2027-11-25", "2027-11-26", "2027-12-24", "2027-12-31",
}
LABELS = ["Not interested", "Wrong Number", "Do Not Call", "Low", "Medium", "Lead", "High", "Nurture"]
NO_TEXT_LABELS = {"Do Not Call", "Wrong Number"}
WORKFLOWS = ["House Rate - No Reply", "Timeframe - No Reply", "Price - No Reply",
             "1 Month", "3 Months", "6 Months", "12 Months"]  # exact names in Smarter Contact
# Follow-ups for a seller who goes quiet after one of our 3 questions (2026-12-17).
# A seller who rated the house 10 isn't added (Tal's rule).
NO_REPLY_WORKFLOWS = WORKFLOWS[:3]
# Contacts with these labels are Tal's now: the inbox leaves them alone.
TAL_LABELS = {"Lead"}
LOOP_SECONDS = 15

_lock = threading.Lock()  # one send/label change at a time


# ---------- settings ----------

def get_setting(db, key: str, default: str = "") -> str:
    row = db.get(SmsSetting, key)
    return row.value if row else default


def set_setting(db, key: str, value: str) -> None:
    row = db.get(SmsSetting, key)
    if row:
        row.value = value
        row.updated_at = datetime.utcnow()
    else:
        db.add(SmsSetting(key=key, value=value, updated_at=datetime.utcnow()))


# ---------- sending hours ----------

def in_window(now_utc: Optional[datetime] = None) -> bool:
    n = (now_utc or datetime.utcnow()).replace(tzinfo=ZoneInfo("UTC")).astimezone(ET)
    return n.weekday() < 5 and 9 <= n.hour <= 17 and n.strftime("%Y-%m-%d") not in BLOCKED_DAYS


def trusted(db, contact_id: str) -> dict:
    """Tal's one-off OK for a single seller (setting "trusted_contacts", a JSON list
    of {"contact_id", "until" (UTC ISO), "weekends": bool}; kept in the database
    because the code is public). While it lasts, playbook replies to that seller go
    out without his approval. Empty dict = no such OK."""
    try:
        rows = json.loads(get_setting(db, "trusted_contacts") or "[]")
    except ValueError:
        return {}
    now = datetime.utcnow().isoformat()
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("contact_id") == contact_id and str(r.get("until", "")) > now:
            return r
    return {}


def weekend_ok(now_utc: datetime, last_incoming_utc: Optional[datetime]) -> bool:
    """Tal's weekend exception (only for a trusted seller with "weekends"): Saturday
    or Sunday 9:00-17:59 ET, only on the same day the seller texted us."""
    if not last_incoming_utc:
        return False
    n = now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(ET)
    sent = last_incoming_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(ET)
    return (n.weekday() >= 5 and 9 <= n.hour <= 17 and n.date() == sent.date()
            and n.strftime("%Y-%m-%d") not in BLOCKED_DAYS)


def can_send(now_utc: datetime, last_incoming_utc: Optional[datetime] = None, weekends: bool = False) -> bool:
    return in_window(now_utc) or (weekends and weekend_ok(now_utc, last_incoming_utc))


def next_window_start(now_utc: datetime) -> datetime:
    """Next business day 9:00-9:30 ET (random minute), as naive UTC."""
    n = now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(ET)
    day = n.date()
    if n.hour >= 9:
        day += timedelta(days=1)
    while day.weekday() >= 5 or day.strftime("%Y-%m-%d") in BLOCKED_DAYS:
        day += timedelta(days=1)
    start = datetime(day.year, day.month, day.day, 9, 0, tzinfo=ET) + timedelta(seconds=random.randint(60, 29 * 60))
    return start.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def pick_send_time(last_incoming_utc: Optional[datetime], now_utc: Optional[datetime] = None,
                   weekends: bool = False) -> datetime:
    """60-120 s after the seller's last message (varied), never before now; moved
    to the next business morning when that falls outside sending hours."""
    now = now_utc or datetime.utcnow()
    at = (last_incoming_utc or now) + timedelta(seconds=random.randint(60, 120))
    at = max(at, now)
    if not can_send(at, last_incoming_utc, weekends):
        nine = at.replace(tzinfo=ZoneInfo("UTC")).astimezone(ET).replace(hour=9, minute=0, second=0, microsecond=0)
        nine = (nine + timedelta(seconds=random.randint(60, 29 * 60))).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        if weekends and nine > at and can_send(nine, last_incoming_utc, weekends):
            return nine  # texted us early on Saturday/Sunday: reply that morning
        at = next_window_start(at)
    return at


def et_text(utc: Optional[datetime]) -> str:
    if not utc:
        return ""
    return utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(ET).strftime("%a %b %-d, %-I:%M %p ET")


# ---------- Smarter Contact API ----------

class SC:
    """Tiny Smarter Contact client (one token, refreshed before it expires)."""
    _token = None
    _token_until = 0.0
    _labels = None  # name -> id
    _labels_at = 0.0

    @classmethod
    def configured(cls) -> bool:
        return bool(config.SMARTER_CONTACT_CLIENT_ID and config.SMARTER_CONTACT_CLIENT_SECRET)

    @classmethod
    def token(cls) -> str:
        if cls._token and time.time() < cls._token_until:
            return cls._token
        r = httpx.post(config.SMARTER_CONTACT_API_BASE + "/integration/oauth2/token", data={
            "grant_type": "client_credentials",
            "client_id": config.SMARTER_CONTACT_CLIENT_ID,
            "client_secret": config.SMARTER_CONTACT_CLIENT_SECRET,
            "scope": "contacts:read conversations:read messages:write metadata:write workflows:read workflows:write",
        }, timeout=30)
        r.raise_for_status()
        d = r.json()
        cls._token = d["access_token"]
        cls._token_until = time.time() + int(d.get("expires_in", 3600)) - 120
        return cls._token

    @classmethod
    def call(cls, method: str, path: str, body=None):
        r = httpx.request(method, config.SMARTER_CONTACT_API_BASE + path, json=body,
                          headers={"Authorization": "Bearer " + cls.token()}, timeout=30)
        try:
            data = r.json()
        except ValueError:
            data = {"text": r.text[:300]}
        return r.status_code, data

    @classmethod
    def labels(cls) -> dict:
        if cls._labels is None or time.time() - cls._labels_at > 3600:
            s, d = cls.call("GET", "/labels/v1?limit=100")
            if s == 200:
                cls._labels = {x["name"]: x["id"] for x in d.get("items", [])}
                cls._labels_at = time.time()
        return cls._labels or {}

    @classmethod
    def label_names(cls, ids) -> list:
        back = {v: k for k, v in cls.labels().items()}
        return [back.get(i, i) for i in ids or []]


def contact_name(c: dict) -> str:
    return ((c.get("first_name") or "") + " " + (c.get("last_name") or "")).strip()


def contact_address(c: dict) -> str:
    f = {q.get("name"): q.get("value") for q in c.get("fields", []) if isinstance(q, dict)}
    parts = [f.get("Property Address"), f.get("Property City")]
    return ", ".join(p for p in parts if p) + ((" " + f["Mailing Zip"]) if f.get("Mailing Zip") else "")


def parse_time(s: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    except (ValueError, AttributeError):
        return None


def read_conversation(contact_id: str):
    """(contact dict, messages newest-first) or raises."""
    s, c = SC.call("GET", f"/contacts/v1/{contact_id}")
    if s != 200:
        raise RuntimeError(f"contact read failed {s}")
    s, m = SC.call("GET", f"/contacts/v1/{contact_id}/messages")
    if s != 200:
        raise RuntimeError(f"messages read failed {s}")
    return c, m.get("items", [])


def snapshot(item: SmsItem, c: dict, msgs: list) -> None:
    item.name = contact_name(c)
    item.address = contact_address(c)
    item.labels = json.dumps(SC.label_names(c.get("label_ids")))
    convo = []
    for m in reversed(msgs):
        text = m.get("content") or "[no text: %s]" % m.get("type")
        convo.append({"dir": "in" if m.get("direction") == "incoming" else "out",
                      "at": m.get("created_at", ""), "text": text, "source": m.get("source", "")})
    item.conversation = json.dumps(convo)
    item.newest_msg_id = msgs[0]["id"] if msgs else ""
    incoming = [parse_time(m.get("created_at", "")) for m in msgs if m.get("direction") == "incoming"]
    item.last_incoming_at = max([t for t in incoming if t], default=None)


# ---------- actions (called from the page and the worker) ----------

def set_labels(contact_id: str, name: str, expected: list, new_label: str) -> str:
    """Replace the labels with [new_label], only if the contact still has the labels
    the item was built with (never overwrite a label Tal changed by hand)."""
    with _lock:
        s, c = SC.call("GET", f"/contacts/v1/{contact_id}")
        if s != 200:
            return f"label NOT changed: contact read failed {s}"
        if contact_name(c) != name:
            return "label NOT changed: name differs"
        now = SC.label_names(c.get("label_ids"))
        if sorted(now) != sorted(expected):
            return "label NOT changed: labels were changed since (now %s)" % (", ".join(now) or "none")
        ids = SC.labels()
        if new_label not in ids:
            return f"label NOT changed: no label named {new_label}"
        s, _ = SC.call("PUT", f"/contacts/v1/{contact_id}/labels", {"label_ids": [ids[new_label]]})
        return f"label {new_label}" if s in (200, 204) else f"label FAILED {s}"


def enroll(contact_id: str, name: str, workflow: str) -> str:
    with _lock:
        s, d = SC.call("GET", "/workflows/v1?limit=100")
        w = [x for x in d.get("items", []) if x.get("name") == workflow] if s == 200 else []
        if not w:
            return f"workflow NOT added: {workflow} not found"
        w = w[0]
        if any(max(m.get("delivery_window", {}).get("days", [0])) > 5 for m in w.get("messages", [])):
            return "workflow NOT added: it can text on weekends"
        s, c = SC.call("GET", f"/contacts/v1/{contact_id}")
        if s != 200 or contact_name(c) != name or c.get("opt_out"):
            return "workflow NOT added: contact changed or opted out"
        s, cur = SC.call("GET", f"/contacts/v1/{contact_id}/enrollments")
        if s != 200:
            return f"workflow NOT added: couldn't read the contact's workflows ({s})"
        already = cur.get("items", [])
        if workflow in NO_REPLY_WORKFLOWS:
            # A seller who answered moves on to the next No Reply workflow: take them out
            # of the old one first (a reply already stopped its texts). Never the long drips.
            for x in [x for x in already if x.get("resource_name") in NO_REPLY_WORKFLOWS]:
                s, _ = SC.call("DELETE", f"/workflows/v1/{x.get('resource_id')}/enrollments/{contact_id}")
                if s not in (200, 204):
                    return f"workflow NOT added: couldn't remove from {x.get('resource_name')} ({s})"
                already.remove(x)
        if already:
            return "workflow NOT added: already in " + ", ".join(x.get("resource_name", "?") for x in already)
        s, _ = SC.call("POST", f"/workflows/v1/{w['id']}/enrollments", {"contact_id": contact_id})
        return f"added to {workflow}" if s in (200, 201) else f"workflow FAILED {s}"


def rated_10(conversation: str) -> bool:
    """True if the seller answered our condition question (1 to 10) with a 10 and
    no lower number. Anything else (no answer, 9, "9 or 10") is False."""
    import re
    nums, after_question = [], False
    for m in json.loads(conversation or "[]"):
        if m["dir"] == "out":
            if after_question and nums:
                break
            after_question = "1 to 10" in m["text"] and "condition" in m["text"].lower()
        elif after_question:
            nums += [int(n) for n in re.findall(r"(?<![\d.,$])\d{1,2}(?!\d|,\d|%|\s*k\b)", m["text"], re.I)]
    nums = [n for n in nums if 1 <= n <= 10]
    return 10 in nums and min(nums) == 10


def apply_after(item: SmsItem) -> str:
    """The label + workflow Tal chose. For an approved reply this runs after the
    text is sent (a Wrong Number label would otherwise block the send)."""
    out = []
    before = json.loads(item.labels or "[]")
    if item.final_label and [item.final_label] != before:
        out.append(set_labels(item.contact_id, item.name, before, item.final_label))
    if item.final_workflow:
        out.append(enroll(item.contact_id, item.name, item.final_workflow))
    return "; ".join(out)


def send_now(item: SmsItem, weekends: bool = False) -> str:
    """Final checks, then send. Returns SENT ... / NOT SENT: why / RETRY n / FAILED.
    weekends=True only for a seller Tal trusted with the weekend exception."""
    def window_open() -> bool:
        return can_send(datetime.utcnow(), item.last_incoming_at, weekends)

    with _lock:
        if not window_open():
            return "NOT SENT: outside sending hours"
        s, c = SC.call("GET", f"/contacts/v1/{item.contact_id}")
        if s != 200:
            return f"FAILED: contact read {s}"
        if contact_name(c) != item.name:
            return "NOT SENT: name changed to " + contact_name(c)
        if c.get("opt_out") or not c.get("can_be_messaged", True):
            return "NOT SENT: opted out"
        if set(SC.label_names(c.get("label_ids"))) & NO_TEXT_LABELS:
            return "NOT SENT: labeled Do Not Call / Wrong Number"
        s, m = SC.call("GET", f"/contacts/v1/{item.contact_id}/messages")
        if s != 200:
            return f"FAILED: messages read {s}"
        msgs = m.get("items", [])
        if msgs and msgs[0]["id"] != item.newest_msg_id:
            return "NOT SENT: the seller wrote again - new message needs Tal"
        text = item.final_reply.strip()
        if any((x.get("content") or "").replace("\r\n", "\n").strip() == text for x in msgs):
            return "NOT SENT: same text already in the conversation"
        if not window_open():
            return "NOT SENT: outside sending hours"
        s, res = SC.call("POST", f"/contacts/v1/{item.contact_id}/messages", {"content": text})
        if s == 201:
            return "SENT"
        if s == 429:
            # {"code":"too_many_requests","reason":"reply_too_soon","retry_after_seconds":11}
            try:
                wait = int(res.get("retry_after_seconds", 15))
            except (ValueError, AttributeError, TypeError):
                wait = 15
            return f"RETRY {wait + random.randint(3, 10)}"
        return f"FAILED {s} {json.dumps(res)[:200]}"


# ---------- phone alert ----------

def alert(db, message: str) -> None:
    topic = get_setting(db, "ntfy_topic").strip()
    if not topic:
        return
    try:
        httpx.post("https://ntfy.sh/" + topic, content=message.encode(), timeout=15, headers={
            "Title": "SharpREI SMS", "Priority": "high", "Tags": "speech_balloon",
            "Click": (config.BASE_URL or "https://app.sharprei.com") + "/sms",
        })
    except Exception:
        traceback.print_exc()


# ---------- the worker ----------

def _new_events(db):
    last = get_setting(db, "last_event_id")
    if last == "":
        # first run: start from now, don't replay old replies
        top = db.query(SmarterContactEvent.id).order_by(SmarterContactEvent.id.desc()).first()
        set_setting(db, "last_event_id", str(top[0] if top else 0))
        db.commit()
        return [], None
    rows = (db.query(SmarterContactEvent)
            .filter(SmarterContactEvent.id > int(last), SmarterContactEvent.is_test.is_(False))
            .order_by(SmarterContactEvent.id).all())
    return rows, (rows[-1].id if rows else None)


def take_in_replies(db) -> int:
    """New webhook events -> pending items (one per contact). Returns how many new."""
    from app import sms_ai, sms_auto
    rows, top = _new_events(db)
    if not rows:
        return 0
    # let a burst of messages from the same seller settle for a few seconds
    if (datetime.utcnow() - rows[-1].received_at).total_seconds() < 8:
        return 0
    contact_ids = []
    for r in rows:
        if r.contact_id and r.event_type.startswith("message.received") and r.contact_id not in contact_ids:
            contact_ids.append(r.contact_id)
    fresh = 0
    for cid in contact_ids:
        if db.get(SmsStoppedContact, cid):
            continue
        try:
            c, msgs = read_conversation(cid)
        except Exception as e:
            # never lose a reply: it waits on the page, and "Refresh & redraft" reads it again
            print("sms inbox: read failed", cid, e)
            item = db.query(SmsItem).filter(SmsItem.contact_id == cid, SmsItem.status == "pending").first()
            if not item:
                item = SmsItem(contact_id=cid, status="pending", kind="reply", name="New reply", created_at=datetime.utcnow())
                db.add(item)
                fresh += 1
            item.draft_error = "Smarter Contact didn't answer, so this reply isn't loaded. Tap Refresh & redraft."
            item.draft_needs_tal, item.updated_at = True, datetime.utcnow()
            for old in db.query(SmsItem).filter(SmsItem.contact_id == cid, SmsItem.status == "approved").all():
                old.status, old.result = "cancelled", "cancelled: the seller wrote again before it was sent"
                old.updated_at = datetime.utcnow()
            db.commit()
            continue
        if c.get("opt_out"):
            continue  # Smarter Contact handled it; Tal: ignore opt-outs completely
        if set(SC.label_names(c.get("label_ids"))) & TAL_LABELS:
            continue
        # a scheduled text that hasn't gone out yet: the seller wrote again, so hold it
        for old in db.query(SmsItem).filter(SmsItem.contact_id == cid, SmsItem.status == "approved").all():
            old.status = "cancelled"
            old.result = "cancelled: the seller wrote again before it was sent"
            old.updated_at = datetime.utcnow()
        item = (db.query(SmsItem).filter(SmsItem.contact_id == cid, SmsItem.status == "pending")
                .order_by(SmsItem.id.desc()).first())
        new = not item
        if new:
            item = SmsItem(contact_id=cid, status="pending", kind="reply", created_at=datetime.utcnow())
            db.add(item)
        snapshot(item, c, msgs)
        item.updated_at = datetime.utcnow()
        db.commit()
        try:
            sms_ai.draft_for(db, item)
        except Exception as e:
            item.draft_error = f"draft failed: {e}"[:500]
            item.draft_needs_tal = True
        db.commit()
        try:
            alone = sms_auto.handle(db, item)
        except Exception as e:  # unsure what happened: Tal looks at it
            traceback.print_exc()
            db.rollback()
            item.status, item.decided_at, item.decided_by, item.auto = "pending", None, "", False
            item.draft_error = f"I tried to handle this alone and it failed: {e}"[:500]
            db.commit()
            alone = False
        fresh += 1 if new and not alone else 0
    set_setting(db, "last_event_id", str(top))
    db.commit()
    if fresh:
        alert(db, "%d new seller repl%s. Open SharpREI to review." % (fresh, "y" if fresh == 1 else "ies"))
    return fresh


def send_due(db) -> None:
    due = (db.query(SmsItem).filter(SmsItem.status == "approved", SmsItem.send_after <= datetime.utcnow())
           .order_by(SmsItem.send_after).all())
    for item in due:
        weekends = bool(trusted(db, item.contact_id).get("weekends"))
        if not can_send(datetime.utcnow(), item.last_incoming_at, weekends):
            item.send_after = next_window_start(datetime.utcnow())
            db.commit()
            continue
        try:
            r = send_now(item, weekends)
        except Exception as e:
            r = f"FAILED: {e}"
        item.updated_at = datetime.utcnow()
        if r == "SENT":
            item.status, item.sent_at, item.result = "sent", datetime.utcnow(), "sent " + et_text(datetime.utcnow())
            try:
                extra = apply_after(item)
            except Exception as e:
                extra = f"label/workflow failed: {e}"
            if extra:
                item.result += "; " + extra
        elif r.startswith("RETRY"):
            item.send_after = datetime.utcnow() + timedelta(seconds=int(r.split()[1]))
        elif r == "NOT SENT: outside sending hours":
            item.send_after = next_window_start(datetime.utcnow())
        else:
            item.status, item.result = "failed", r
            alert(db, "A scheduled seller text was not sent. Open SharpREI to see why.")
        db.commit()


def _loop() -> None:
    from app import sms_auto
    time.sleep(20)  # let the app finish starting
    while True:
        db = SessionLocal()
        try:
            set_setting(db, "worker_seen_at", datetime.utcnow().isoformat(timespec="seconds"))
            db.commit()
            take_in_replies(db)
            send_due(db)
            sms_auto.daily_summary(db)
        except Exception:
            traceback.print_exc()
            db.rollback()
        finally:
            db.close()
        time.sleep(LOOP_SECONDS)


def start() -> None:
    flag = config.SMS_INBOX_WORKER
    if flag == "0" or (flag == "auto" and not SC.configured()):
        return
    threading.Thread(target=_loop, name="sms-inbox", daemon=True).start()
