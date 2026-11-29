"""
The bell: everything that needs Tal today, across the system. Nothing is
stored - items appear and disappear by themselves as things are handled
(task marked Done, date passed, deal closed).

Included (Tal's list, 2026-10-28): deal tasks due today or late, today's
walkthroughs, inspection periods ending today/tomorrow, closings
today/tomorrow, and open tasks in today's group on Tools › Tasks. Since
2026-11-01 also server problems (app/monitor.py) until Tal marks them seen.
Since 2026-11-29: house visits due within a week or overdue (Rentals), and
board tasks with a date that's today or passed.
"""

from datetime import datetime, timedelta
from typing import List

from sqlalchemy.orm import Session

from app.finance import contract_clock, local_today
from app.models import DealBuyer, NotificationDismissal, Property, ServerProblem, Task, WholesaleDeal
from app.rentals import visits_needing_attention
from app.task_logic import day_key, done_status, due_board_tasks, due_tasks, live_tasks

STATUS_ICON = {"interested": "☆", "waiting": "⏳", "confirmed": "✓", "visited": "✓✓", "cant": "✕",
               "offer": "$", "bought": "★", "passed": "–"}


def _street(address: str) -> str:
    return (address or "").split(",")[0]


def _when(day, today) -> str:
    return "today" if day == today else "tomorrow"


def today_items(db: Session) -> List[dict]:
    """Each item: kind, title, detail, url, urgent (red) - in display order."""
    today = local_today()
    tomorrow = today + timedelta(days=1)
    items: List[dict] = []

    # Server problems first (an error on a page, the server stuck or restarted).
    from app.monitor import open_problems
    for p in open_problems(db):
        items.append({"key": f"server:{p.id}", "kind": "Server", "title": p.message,
                      "detail": p.created_at.strftime("%b %d, %H:%M UTC") + " · tell Claude to check it",
                      "url": "/server-problems", "urgent": True})

    under_contract = db.query(WholesaleDeal).filter(WholesaleDeal.status == "under_contract").all()

    # Deadlines first: inspections and closings.
    for deal in under_contract:
        clock = contract_clock(deal, today)
        if clock.inspection_end in (today, tomorrow):
            items.append({"key": f"inspection:{deal.id}:{clock.inspection_end}:{today}",
                          "kind": "Inspection", "title": f"{_street(deal.address)}: inspection ends {_when(clock.inspection_end, today)}",
                          "detail": clock.inspection_end.strftime("%a, %b %d"), "url": f"/finance/deals/{deal.id}",
                          "urgent": clock.inspection_end == today})
        if deal.closed_date in (today, tomorrow):
            items.append({"key": f"closing:{deal.id}:{deal.closed_date}:{today}",
                          "kind": "Closing", "title": f"{_street(deal.address)}: closing {_when(deal.closed_date, today)}",
                          "detail": f"Buyer: {deal.buyer_name}" if deal.buyer_name else deal.closed_date.strftime("%a, %b %d"),
                          "url": f"/finance/deals/{deal.id}", "urgent": deal.closed_date == today})

    # Today's walkthroughs, one line per deal and time.
    walk = {}
    deal_ids = [d.id for d in under_contract]
    if deal_ids:
        for b in db.query(DealBuyer).filter(DealBuyer.deal_id.in_(deal_ids), DealBuyer.visit_at.isnot(None)).all():
            if b.visit_at.date() == today and b.status not in ("cant", "passed"):
                walk.setdefault((b.deal_id, b.visit_at), []).append(b)
    for (deal_id, at), buyers in sorted(walk.items(), key=lambda kv: kv[0][1]):
        deal = buyers[0].deal
        items.append({"key": f"walk:{deal_id}:{at:%Y%m%d%H%M}",
                      "kind": "Walkthrough", "title": f"{_street(deal.address)}: {at.strftime('%-I:%M %p')}",
                      "detail": ", ".join(f"{b.name} {STATUS_ICON.get(b.status, '')}" for b in buyers),
                      "url": f"/finance/deals/{deal_id}#buyers-card", "urgent": False})

    # Deal tasks due today or late.
    for t in due_tasks(db):
        late = (today - t.due_date).days
        items.append({"key": f"dealtask:{t.id}", "done_label": "Done",
                      "kind": "Deal task", "title": t.title,
                      "detail": f"{_street(t.deal.address)} · " + ("due today" if late == 0 else f"{late} day{'s' if late != 1 else ''} late"),
                      "url": f"/finance/deals/{t.deal_id}#tasks-card", "urgent": late > 0})

    # House visits (every 6 months): due within a week or overdue.
    for prop, v in visits_needing_attention(db.query(Property).all(), today):
        items.append({"key": f"visit:{prop.id}:{v.due}:{today}",
                      "kind": "House visit", "title": f"{_street(prop.address)}: {v.label}",
                      "detail": v.since_text, "url": f"/rentals/{prop.id}", "urgent": v.state == "overdue"})

    # Board tasks with a date: due today or late.
    for t in due_board_tasks(db):
        late = (today - t.due_date).days
        items.append({"key": f"task:{t.id}", "done_label": "Done",
                      "kind": "Task", "title": t.title,
                      "detail": (t.label.name + " · " if t.label else "") + ("due today" if late == 0 else f"{late} day{'s' if late != 1 else ''} late"),
                      "url": "/tools/tasks", "urgent": late > 0})

    # Open tasks in today's group on the Tasks board (deal tasks and dated tasks are listed above).
    for t in live_tasks(db).filter(Task.day == day_key(today), Task.deal_id.is_(None), Task.due_date.is_(None)).order_by(Task.position, Task.id).all():
        if t.is_done:
            continue
        items.append({"key": f"task:{t.id}", "done_label": "Done",
                      "kind": "Task", "title": t.title,
                      "detail": (t.label.name + " · " if t.label else "") + (t.status.name if t.status else "Today"),
                      "url": "/tools/tasks", "urgent": False})
    dismissed = {d.key for d in db.query(NotificationDismissal.key).filter(
        NotificationDismissal.key.in_([i["key"] for i in items]))} if items else set()
    return [i for i in items if i["key"] not in dismissed]


def mark_done(db: Session, key: str) -> bool:
    """The ✓ in the bell. Tasks are really marked Done; reminders (walkthrough,
    inspection, closing) are hidden for today."""
    kind, _, rest = key.partition(":")
    if kind in ("dealtask", "task") and rest.isdigit():
        task = db.get(Task, int(rest))
        done = done_status(db)
        if not task or not done:
            return False
        task.status_id = done.id
    elif kind == "server" and rest.isdigit():
        problem = db.get(ServerProblem, int(rest))
        if not problem:
            return False
        problem.seen = True
    elif kind in ("inspection", "closing", "walk", "visit"):
        if not db.query(NotificationDismissal).filter_by(key=key[:120]).first():
            db.add(NotificationDismissal(key=key[:120]))
        # Keep the table small - old days don't matter.
        db.query(NotificationDismissal).filter(NotificationDismissal.created_at < datetime.utcnow() - timedelta(days=14)).delete()
    else:
        return False
    db.commit()
    return True
