"""
SMS Inbox: the types of reply Tal lets Claude handle alone (2026-12-15).

Tal picks each type on /sms/score; every type starts on "you approve". Even for a
type he switched on, anything below sends the reply to him instead:
- Claude isn't sure, or had to ask the stronger model (those always wait for Tal);
- the contact's label isn't just "Low" anymore (someone already decided on them);
- we already sent this seller 2+ texts of our own (a real conversation);
- the draft does more than the type allows (e.g. a text for a label-only type),
  names a price, or sets a label that means "Tal's turn" (Lead, High).
Texts still go through every check in sms_inbox.send_now (hours, holidays, 60-120
seconds, opt-outs, no repeats). If Tal corrects one, its type goes back to him.
"""

import json
import re
from datetime import datetime

from app import sms_inbox, sms_score
from app.models import SmsItem

AUTO = "Claude (alone)"  # decided_by of these items

# What a type may do when it runs alone.
LABEL, DRIP, TEXT = "label", "drip", "text"
ALLOWED = {
    "Clear no": LABEL, "Wrong number": LABEL, "Stop or rude": LABEL, "Sold or listed": LABEL,
    "Not now": DRIP, "Who is this?": TEXT, "Not that person": TEXT, "Thumbs up": TEXT,
    "Asks our price": TEXT, "Interested": TEXT, "Answered our question": TEXT, "Names a price": TEXT,
}
EXPLAIN = {
    LABEL: "Sets the label. Never sends a text.",
    DRIP: "Sets the label and starts the follow-up texts.",
    TEXT: "Sends a reply to the seller.",
}
# Not in ALLOWED, so it can't be switched on: "Something else" is whatever the
# playbook doesn't cover, and Tal's rule is that those always wait for him.
AUTO_LABELS = {"Not interested", "Wrong Number", "Do Not Call", "Low", "Medium"}
MAX_OWN_TEXTS = 1


def picked(db) -> set:
    try:
        saved = json.loads(sms_inbox.get_setting(db, "auto_types") or "[]")
    except ValueError:
        saved = []
    return {t for t in saved if t in ALLOWED}


def save_picked(db, types) -> None:
    sms_inbox.set_setting(db, "auto_types", json.dumps([t for t in sms_score.TYPES if t in types and t in ALLOWED]))


def paused(db) -> bool:
    return sms_inbox.get_setting(db, "auto_paused") == "1"


# Our price question. The seller's answer to it always goes to Tal (playbook).
PRICE_QUESTION = "what number would make sense"


def why_wait(db, item: SmsItem) -> str:
    """Empty = Claude may handle this one alone. Otherwise, why it waits for Tal.
    A seller Tal trusted for a while (sms_inbox.trusted) skips the per-type switch,
    the "still Low" and the "real conversation" checks, nothing else."""
    if paused(db):
        return "paused"
    trust = sms_inbox.trusted(db, item.contact_id)
    if item.draft_type not in ALLOWED:
        return "not a playbook case"
    if item.draft_type not in picked(db) and not trust:
        return "type needs approval"
    if item.auto:
        return "Tal sent it back"
    if item.draft_error or item.draft_needs_tal or (item.draft_confidence or 0) < 85:
        return "not sure"
    convo = json.loads(item.conversation or "[]")
    ours = [m["text"] for m in convo if m["dir"] == "out" and m.get("source") != "campaign"]
    if trust:
        if item.draft_type == "Names a price" or (ours and PRICE_QUESTION in ours[-1].lower()):
            return "price answer: Tal reviews"
    else:
        if json.loads(item.labels or "[]") != ["Low"]:
            return "label already changed"
        if len(ours) > MAX_OWN_TEXTS:
            return "already in a conversation"
    allowed = ALLOWED[item.draft_type]
    if item.draft_reply:
        if allowed != TEXT:
            return "would send a text"
        if re.search(r"\$|\d{4,}|\d+\s*k\b", item.draft_reply.replace(item.address.split(",")[0], ""), re.I):
            return "names a price"
        if any(" ".join(t.split()) == " ".join(item.draft_reply.split()) for t in ours):
            return "same text already sent"
    if item.draft_workflow and allowed == LABEL:
        return "would start follow-up texts"
    if item.draft_label and item.draft_label not in AUTO_LABELS:
        return "label is Tal's call"
    if not (item.draft_reply or item.draft_label or item.draft_workflow):
        return "nothing to do"
    if allowed != TEXT and not item.draft_label:
        return "no label suggested"
    return ""


def handle(db, item: SmsItem) -> bool:
    """Decide the item alone if it's allowed. False = it stays pending for Tal."""
    if item.status != "pending" or why_wait(db, item):
        return False
    item.final_reply, item.final_label, item.final_workflow = item.draft_reply, item.draft_label, item.draft_workflow
    item.auto, item.decided_by = True, AUTO
    item.decided_at = item.updated_at = datetime.utcnow()
    if item.draft_reply:
        item.status = "approved"
        weekends = bool(sms_inbox.trusted(db, item.contact_id).get("weekends"))
        item.send_after = sms_inbox.pick_send_time(item.last_incoming_at, weekends=weekends)
        item.result = "will send " + sms_inbox.et_text(item.send_after)
        db.commit()
        return True
    result = sms_inbox.apply_after(item) or "no change"
    if "NOT" in result or "FAILED" in result:
        item.status, item.decided_at, item.decided_by, item.auto = "pending", None, "", False
        item.draft_needs_tal = True
        item.draft_reason = (item.draft_reason + " (I tried to handle it alone, but: " + result + ")")[:1000]
        db.commit()
        return False
    item.status, item.result = "done", result
    db.commit()
    return True


def corrected(db, item: SmsItem) -> str:
    """Tal decided an item he had sent back. If he changed it, its type needs his
    approval again. Returns that type, or ''."""
    if item.auto and item.decided_by != AUTO and sms_score.changes(item) and item.draft_type in picked(db):
        save_picked(db, picked(db) - {item.draft_type})
        return item.draft_type
    return ""


def daily_summary(db) -> None:
    """One phone alert after 6 PM ET on days Claude handled something alone."""
    now = datetime.now(sms_inbox.ET)
    day = now.strftime("%Y-%m-%d")
    if now.hour < 18 or sms_inbox.get_setting(db, "auto_summary_day") == day:
        return
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = start.astimezone(sms_inbox.ZoneInfo("UTC")).replace(tzinfo=None)
    n = db.query(SmsItem).filter(SmsItem.decided_by == AUTO, SmsItem.decided_at >= start).count()
    sms_inbox.set_setting(db, "auto_summary_day", day)
    db.commit()
    if n:
        sms_inbox.alert(db, "Claude handled %d seller repl%s alone today. Tap to review." % (n, "y" if n == 1 else "ies"))
