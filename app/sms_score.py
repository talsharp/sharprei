"""
SMS Inbox score (Tal, 2026-12-15): how often Claude's drafts match what Tal decides,
per type of reply. Counting only: nothing here sends or changes anything.

The long-term idea: once a type goes TARGET replies in a row with no change, Tal
may decide to let it run without him. That switch doesn't exist yet.
"""

import json

from app.models import SmsItem

TARGET = 20  # unchanged in a row before Tal considers letting a type run alone

# Every draft gets exactly one of these (order = order on the page).
TYPES = {
    "Clear no": "a plain no, with no hint about the future",
    "Wrong number": "says it's a wrong number, or isn't the owner",
    "Not that person": "\"I'm not [name]\", but may still own the house",
    "Who is this?": "asks who we are or what our name is",
    "Not now": "a no that is about timing, or gives a time to check back",
    "Stop or rude": "asks to be left alone, curses, or mocks",
    "Sold or listed": "sold it, it's under contract, or an agent has it",
    "Thumbs up": "only a reaction or emoji, no words",
    "Asks our price": "asks what we'd pay, or says make me an offer",
    "Interested": "says yes or sure, or is open to selling",
    "Answered our question": "answers about condition, timeframe or price",
    "Names a price": "gives a price before we asked",
    "Something else": "anything that doesn't fit the others",
}
# These stay with Tal even with a perfect score.
ALWAYS_TAL = {"Asks our price", "Interested", "Answered our question", "Names a price", "Something else"}


def _same_text(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def counts(item: SmsItem) -> bool:
    """Only real decisions on a real draft. Skip and Stop tracking say nothing about
    whether the draft was right (Tal may have handled that seller elsewhere)."""
    return bool(item.kind == "reply" and item.decided_at and item.draft_case and not item.draft_error
                and item.decided_by != "Claude (alone)"  # its own decisions can't raise its score
                and item.status not in ("pending", "skipped", "stopped"))


def changes(item: SmsItem) -> list:
    """What Tal changed in the draft: [(what, from, to)]. Empty = approved as it was."""
    out = []
    if not _same_text(item.draft_reply, item.final_reply):
        out.append(("Text", item.draft_reply or "no reply", item.final_reply or "no reply"))
    now = json.loads(item.labels or "[]")
    keep = now[0] if len(now) == 1 else ""  # choosing the label they already have = keeping it
    before, after = item.draft_label or keep, item.final_label or keep
    if before != after:
        out.append(("Label", before or "keep as is", after or "keep as is"))
    if item.draft_workflow != item.final_workflow:
        out.append(("Workflow", item.draft_workflow or "none", item.final_workflow or "none"))
    return out


def score(db) -> dict:
    rows = (db.query(SmsItem).filter(SmsItem.decided_at.isnot(None), SmsItem.kind == "reply")
            .order_by(SmsItem.decided_at.desc(), SmsItem.id.desc()).all())
    rows = [r for r in rows if counts(r)]
    types, edited = {}, []
    for r in rows:  # newest first
        name = r.draft_type if r.draft_type in TYPES else "Something else"
        t = types.setdefault(name, {"name": name, "total": 0, "same": 0, "streak": 0, "broken": False})
        ch = changes(r)
        t["total"] += 1
        if ch:
            t["broken"] = True
            edited.append({"i": r, "type": name, "changes": ch})
        else:
            t["same"] += 1
            if not t["broken"]:
                t["streak"] += 1
    for t in types.values():
        t["always_tal"] = t["name"] in ALWAYS_TAL
        t["ready"] = not t["always_tal"] and t["streak"] >= TARGET
        t["bar"] = min(100, round(100 * t["streak"] / TARGET))
    return {
        "total": len(rows), "same": len(rows) - len(edited), "edited": edited[:30], "target": TARGET,
        "types": [types.get(n) or {"name": n, "total": 0, "same": 0, "streak": 0, "bar": 0, "ready": False,
                                   "always_tal": n in ALWAYS_TAL} for n in TYPES],
    }
