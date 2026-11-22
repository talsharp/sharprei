import shutil
from datetime import date, datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.documents import MAX_FILE_MB, folder_for, save_uploads, serve, too_big_suffix
from app.finance import (
    CHANNELS,
    DEAL_STATUSES,
    LEAD_CHANNELS,
    SMS_SOURCES,
    BUYER_STATUSES,
    contract_clock,
    expected_closing,
    follow_expected_closing,
    local_today,
    renegotiation_credit,
    renegotiation_report,
    WHOLESALE_CHANNELS,
    MonthSummary,
    build_month_summaries,
    build_totals,
    channel_vendors,
    get_or_create_vendor,
    next_month,
    parse_month_key,
    start_month,
)
from app.statements import charges_by_expense
from app.task_logic import (
    default_status, deal_tasks, due_tasks, next_board_position, place_by_date, set_deal_order, set_due_date, soft_delete,
    sort_by_date,
)
from app.models import Task, TaskStatus
from app.deal_pages import public_base, view_stats
from app.buyer_activity import deal_reach
from app.buyers import GRADES, NEARBY_MILES, suggest_buyers
from app.models import Buyer, DealBuyer, DealFile, DealPlatformView, DealShowing, DealPage, FinanceExpense, FinanceMonth, Property, Vendor, WholesaleDeal, ZipCode


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _money(value: str) -> float:
    try:
        return float((value or "0").replace(",", "").replace("$", "").strip() or 0)
    except ValueError:
        return 0.0


def _optional_money(value: str) -> Optional[float]:
    return _money(value) if (value or "").strip() else None


def _int(value: str) -> int:
    try:
        return max(0, int(float(value or 0)))
    except ValueError:
        return 0


def _commission(value: str, revenue: float):
    """A commission box: "15%" is a % of revenue, anything else dollars. Returns (pct, dollars)."""
    value = (value or "").replace(",", "").replace("$", "").strip()
    if value.endswith("%"):
        try:
            pct = max(0.0, float(value[:-1]))
        except ValueError:
            return None, 0.0
        return pct, round(revenue * pct / 100, 2)
    return None, _money(value)


def _datetime(value: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _optional_date(value: str) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _deal_dir(deal_id: int):
    return folder_for("deals", deal_id)


def _street(address: str) -> str:
    return (address or "").split(",")[0].strip().lower()


def _matching_property(db: Session, deal: WholesaleDeal):
    """For a deal kept for the portfolio: the Rentals property at the same address."""
    if deal.status != "kept":
        return None
    return next((p for p in db.query(Property).all() if _street(p.address) == _street(deal.address)), None)


def build_router(templates: Jinja2Templates) -> APIRouter:
    router = APIRouter(prefix="/finance")
    templates.env.globals["CHANNELS"] = CHANNELS
    templates.env.globals["DEAL_STATUSES"] = DEAL_STATUSES
    templates.env.globals["SMS_SOURCES"] = SMS_SOURCES
    templates.env.globals["BUYER_STATUSES"] = BUYER_STATUSES
    templates.env.globals["local_today"] = local_today
    templates.env.globals["renegotiation_credit"] = renegotiation_credit
    templates.env.globals["contract_clock"] = contract_clock
    templates.env.globals["expected_closing"] = expected_closing

    # ---------- Overview ----------

    @router.get("")
    def finance_overview(request: Request, channel: str = "", kept: str = "1", db: Session = Depends(get_db)):
        include_kept = kept != "0"  # the "Include houses kept for portfolio" switch
        summaries = build_month_summaries(db, include_kept)
        totals = build_totals(db, summaries, include_kept)
        channel = channel if channel in LEAD_CHANNELS else ""
        all_deals = [d for d in db.query(WholesaleDeal).all() if include_kept or d.status != "kept"]
        context = {
            "request": request,
            "active": "fin_overview",
            "summaries": list(summaries.values()),
            "totals": totals,
            "lead_channels": LEAD_CHANNELS,
            "wholesale_channels": WHOLESALE_CHANNELS,
            "channel": channel,
            "renegotiations": renegotiation_report(all_deals),
            "include_kept": include_kept,
            "kept_count": sum(1 for d in db.query(WholesaleDeal).all() if d.status == "kept"),
        }
        if channel:
            context["cs"] = totals.channels[channel]
            context["vendors"] = channel_vendors(db, channel)
            context["deals"] = sorted(
                (d for d in all_deals if d.channel == channel),
                key=lambda d: d.agreement_date or date.min, reverse=True,
            )
            context["shared_expenses"] = totals.channels["shared"].expenses
        return templates.TemplateResponse("finance_overview.html", context)

    # ---------- Monthly expenses ----------

    def _month_context(request: Request, db: Session, month: date) -> dict:
        summaries = build_month_summaries(db)
        summary = summaries.get(month) or MonthSummary(month=month)
        fm = summary.finance_month
        expenses = sorted(fm.expenses, key=lambda e: (e.channel == "general", -float(e.amount or 0))) if fm else []
        all_months = sorted({m for m in summaries} | {month}, reverse=True)
        latest = max((m for m, s in summaries.items() if s.finance_month), default=None)
        return {
            "request": request,
            "active": "fin_month",
            "month": month,
            "key": month.strftime("%Y-%m"),
            "summary": summary,
            "fm": fm,
            "wholesale_expenses": [e for e in expenses if e.channel != "general"],
            "general_expenses": [e for e in expenses if e.channel == "general"],
            "statement_charges": charges_by_expense(expenses),
            "vendors": db.query(Vendor).order_by(Vendor.name).all(),
            "all_months": all_months,
            "next_new_month": next_month(latest) if latest else date.today().replace(day=1),
            "lead_channels": LEAD_CHANNELS,
            "wholesale_channels": WHOLESALE_CHANNELS,
        }

    def _month_body(request: Request, db: Session, month: date):
        if _is_htmx(request):
            return templates.TemplateResponse("_finance_month_body.html", _month_context(request, db, month))
        return RedirectResponse(f"/finance/month/{month:%Y-%m}", status_code=303)

    @router.get("/month")
    def finance_month_latest(db: Session = Depends(get_db)):
        latest = db.query(FinanceMonth).order_by(FinanceMonth.month.desc()).first()
        key = (latest.month if latest else date.today()).strftime("%Y-%m")
        return RedirectResponse(f"/finance/month/{key}", status_code=303)

    @router.get("/month/{key}")
    def finance_month(request: Request, key: str, db: Session = Depends(get_db)):
        month = parse_month_key(key)
        if not month:
            return RedirectResponse("/finance/month", status_code=303)
        return templates.TemplateResponse("finance_month.html", _month_context(request, db, month))

    @router.post("/month/start")
    def finance_month_start(month: str = Form(...), db: Session = Depends(get_db)):
        m = parse_month_key(month)
        if not m:
            return RedirectResponse("/finance/month", status_code=303)
        start_month(db, m)
        db.commit()
        return RedirectResponse(f"/finance/month/{m:%Y-%m}", status_code=303)

    @router.post("/month/{key}/leads")
    def finance_month_leads(
        request: Request,
        key: str,
        sms_leads: str = Form("0"),
        sms_follow_up_leads: str = Form("0"),
        cold_call_leads: str = Form("0"),
        facebook_leads: str = Form("0"),
        facebook_outside_leads: str = Form("0"),
        website_leads: str = Form("0"),
        db: Session = Depends(get_db),
    ):
        month = parse_month_key(key)
        fm = db.query(FinanceMonth).filter(FinanceMonth.month == month).first()
        if fm:
            fm.sms_leads = _int(sms_leads)
            fm.sms_follow_up_leads = _int(sms_follow_up_leads)
            fm.cold_call_leads = _int(cold_call_leads)
            fm.facebook_leads = _int(facebook_leads)
            fm.facebook_outside_leads = min(_int(facebook_outside_leads), fm.facebook_leads)
            fm.website_leads = _int(website_leads)
            db.commit()
        return _month_body(request, db, month)

    @router.post("/month/{key}/expenses/new")
    def finance_expense_new(
        request: Request,
        key: str,
        vendor_name: str = Form(""),
        amount: str = Form("0"),
        channel: str = Form(""),
        description: str = Form(""),
        db: Session = Depends(get_db),
    ):
        month = parse_month_key(key)
        fm = db.query(FinanceMonth).filter(FinanceMonth.month == month).first()
        if fm and not vendor_name.strip():
            # Keep what was typed and say what's missing, instead of silently doing nothing.
            if _is_htmx(request):
                context = _month_context(request, db, month)
                context["add_error"] = "Type a vendor name - pick one from the list or type a new one and it's saved."
                context["add_values"] = {"amount": amount, "channel": channel, "description": description}
                return templates.TemplateResponse("_finance_month_body.html", context)
        if fm and vendor_name.strip():
            vendor = get_or_create_vendor(db, vendor_name, channel)
            db.add(
                FinanceExpense(
                    finance_month_id=fm.id,
                    vendor_id=vendor.id,
                    amount=_money(amount),
                    channel=channel if channel in CHANNELS else vendor.default_channel,
                    description=description.strip() or None,
                )
            )
            db.commit()
        return _month_body(request, db, month)

    @router.post("/expenses/{expense_id}/update")
    def finance_expense_update(
        request: Request,
        expense_id: int,
        vendor_name: str = Form(""),
        amount: str = Form("0"),
        channel: str = Form(""),
        description: str = Form(""),
        db: Session = Depends(get_db),
    ):
        expense = db.get(FinanceExpense, expense_id)
        if not expense:
            return RedirectResponse("/finance/month", status_code=303)
        month = expense.finance_month.month
        if vendor_name.strip():
            expense.vendor_id = get_or_create_vendor(db, vendor_name, channel).id
        expense.amount = _money(amount)
        if channel in CHANNELS:
            expense.channel = channel
        expense.description = description.strip() or None
        expense.source = "manual"
        db.commit()
        return _month_body(request, db, month)

    @router.post("/expenses/{expense_id}/delete")
    def finance_expense_delete(request: Request, expense_id: int, db: Session = Depends(get_db)):
        expense = db.get(FinanceExpense, expense_id)
        if not expense:
            return RedirectResponse("/finance/month", status_code=303)
        month = expense.finance_month.month
        db.delete(expense)
        db.commit()
        return _month_body(request, db, month)

    # ---------- Deals ----------

    @router.get("/deals")
    def finance_deals(request: Request, db: Session = Depends(get_db)):
        deals = db.query(WholesaleDeal).all()
        deals.sort(key=lambda d: (d.agreement_date or date.min), reverse=True)
        summaries = build_month_summaries(db)
        totals = build_totals(db, summaries)
        return templates.TemplateResponse(
            "finance_deals.html",
            {"request": request, "active": "fin_deals", "deals": deals, "totals": totals,
             "today": date.today().isoformat(), "lead_channels": LEAD_CHANNELS,
             "due": due_tasks(db), "task_today": local_today()},
        )

    @router.post("/deals/{deal_id}/channel")
    def finance_deal_channel(deal_id: int, channel: str = Form(""), db: Session = Depends(get_db)):
        deal = db.get(WholesaleDeal, deal_id)
        if deal:
            deal.channel = channel if channel in LEAD_CHANNELS else None
            db.commit()
        return Response(status_code=204)

    @router.post("/deals/new")
    def finance_deal_new(
        address: str = Form(...),
        agreement_date: str = Form(""),
        agreement_price: str = Form(""),
        db: Session = Depends(get_db),
    ):
        deal = WholesaleDeal(
            address=address.strip(),
            agreement_date=_optional_date(agreement_date),
            agreement_price=_optional_money(agreement_price),
            status="under_contract",
        )
        db.add(deal)
        db.commit()
        return RedirectResponse(f"/finance/deals/{deal.id}", status_code=303)

    @router.get("/deals/{deal_id}")
    def finance_deal_detail(request: Request, deal_id: int, db: Session = Depends(get_db)):
        deal = db.get(WholesaleDeal, deal_id)
        if not deal:
            return RedirectResponse("/finance/deals", status_code=303)
        zip_codes = db.query(ZipCode).order_by(ZipCode.zip_code).all()
        return templates.TemplateResponse(
            "finance_deal_detail.html",
            {"request": request, "active": "fin_deals", "deal": deal, "zip_codes": zip_codes, "lead_channels": LEAD_CHANNELS,
             "too_big": [n for n in request.query_params.get("too_big", "").split(",") if n],
             "max_mb": MAX_FILE_MB, "portfolio_property": _matching_property(db, deal),
             "buyer_names": _buyer_names(db), "landing": _landing(request, db, deal), "statuses": _statuses(db),
             "suggested": suggest_buyers(db, deal) if deal.status == "under_contract" else None, "nearby_miles": NEARBY_MILES,
             "reach": deal_reach(db, deal)},
        )

    def _statuses(db: Session):
        return db.query(TaskStatus).order_by(TaskStatus.position, TaskStatus.id).all()

    def _task_rows(request: Request, db: Session, deal_id: int):
        return templates.TemplateResponse("_deal_task_rows.html", {
            "request": request, "tasks": deal_tasks(db, deal_id), "statuses": _statuses(db)})

    def _landing(request: Request, db: Session, deal: WholesaleDeal):
        page = db.query(DealPage).filter(DealPage.deal_id == deal.id).first()
        if not page:
            return None
        return {"page": page, "stats": view_stats(page.views), "url": f"{public_base(request)}/d/{page.token}"}

    # ---------- Under contract: inspection clock + buyers / walkthroughs ----------

    def _buyer_names(db: Session):
        """Names on the buyer list or used on any deal before - suggested when adding a buyer."""
        names = {b.name for b in db.query(DealBuyer).all()} | {name for (name,) in db.query(Buyer.name).all()}
        return sorted(names, key=str.lower)

    @router.post("/deals/{deal_id}/contract")
    async def finance_deal_contract(request: Request, deal_id: int, db: Session = Depends(get_db)):
        """The fields behind the under-contract boxes (signed date, price, inspection days,
        closing days, renegotiated price, buyer, sell price, closing date). Saved as they
        change, whichever were sent; returns the boxes."""
        deal = db.get(WholesaleDeal, deal_id)
        if not deal:
            return Response(status_code=404)
        form = await request.form()
        was_expected = expected_closing(deal)
        if "agreement_date" in form:
            signed = _optional_date(form["agreement_date"])
            if signed is None or signed.year >= 2000:  # a half-typed year never lands
                deal.agreement_date = signed
        if "agreement_price" in form:
            deal.agreement_price = _optional_money(form["agreement_price"])
        if "inspection_days" in form:
            deal.inspection_days = _int(form["inspection_days"]) or None
        if "closing_days" in form:
            deal.closing_days = _int(form["closing_days"]) or None
        if "renegotiated_price" in form:
            deal.renegotiated_price = _optional_money(form["renegotiated_price"])
        if "buyer_name" in form:
            deal.buyer_name = form["buyer_name"].strip()[:120] or None
        if "sell_price" in form:
            deal.sell_price = _optional_money(form["sell_price"])
        if "closed_date" in form:
            closing = _optional_date(form["closed_date"])
            if closing is None or closing.year >= 2000:  # a half-typed year never lands
                deal.closed_date = closing
        moved = follow_expected_closing(deal, was_expected)
        # "Use it": Tal chooses the calculated date over the one he set by hand.
        if "use_expected" in form and expected_closing(deal):
            deal.closed_date = expected_closing(deal)
            moved = True
        db.commit()
        return templates.TemplateResponse("_deal_contract_stats.html", {"request": request, "deal": deal, "closing_moved": moved})

    # ---------- Deal tasks ----------

    @router.post("/deals/{deal_id}/tasks/new")
    def finance_task_new(request: Request, deal_id: int, title: str = Form(""), due_date: str = Form(""), db: Session = Depends(get_db)):
        """Adds a task in its date's spot and returns the whole list."""
        deal = db.get(WholesaleDeal, deal_id)
        if not deal or not title.strip():
            return Response(status_code=204)
        status = default_status(db)
        task = Task(deal_id=deal.id, title=title.strip()[:255], due_date=_optional_date(due_date), day="later",
                    status_id=status.id if status else None, position=next_board_position(db))
        db.add(task)
        place_by_date(db, task)
        db.commit()
        return _task_rows(request, db, deal.id)

    @router.post("/deal-tasks/{task_id}")
    async def finance_task_update(task_id: int, request: Request, db: Session = Depends(get_db)):
        """Saves the fields sent. Returns the deal's task order, which changes
        when the date does (the task jumps to its date's spot)."""
        task = db.get(Task, task_id)
        if not task or not task.deal_id:
            return Response(status_code=404)
        form = await request.form()
        if form.get("title", "").strip():
            task.title = form["title"].strip()[:255]
        if "description" in form:
            task.description = form["description"].strip() or None
        if "due_date" in form:
            due = _optional_date(form["due_date"])
            if due is None or due.year >= 2000:  # ignore a half-typed year
                set_due_date(db, task, due)
        if "status_id" in form:
            status = db.get(TaskStatus, int(form["status_id"])) if form["status_id"].isdigit() else None
            task.status_id = status.id if status else None
            if not task.is_done:
                task.board_hidden = False
        db.commit()
        return {"order": [t.id for t in deal_tasks(db, task.deal_id)], "done": task.is_done}

    @router.post("/deals/{deal_id}/tasks/order")
    async def finance_task_order(deal_id: int, request: Request, db: Session = Depends(get_db)):
        """Body: {"ids": [3, 1, 2]} - Tal's order after dragging."""
        data = await request.json()
        set_deal_order(db, deal_id, [int(i) for i in data.get("ids", []) if str(i).isdigit()])
        db.commit()
        return Response(status_code=204)

    @router.post("/deals/{deal_id}/tasks/sort")
    def finance_task_sort(request: Request, deal_id: int, db: Session = Depends(get_db)):
        sort_by_date(db, deal_id)
        db.commit()
        return _task_rows(request, db, deal_id)

    @router.post("/deals/{deal_id}/buyers/new")
    def finance_buyer_new(request: Request, deal_id: int, name: str = Form(""), visit_at: str = Form(""), db: Session = Depends(get_db)):
        deal = db.get(WholesaleDeal, deal_id)
        if not deal or not name.strip():
            return Response(status_code=204)
        when = _datetime(visit_at)
        # Without a showing they're someone to follow up with; with one, waiting to confirm.
        buyer = DealBuyer(deal_id=deal.id, name=name.strip()[:120], visit_at=when, status="waiting" if when else "interested")
        db.add(buyer)
        db.commit()
        return templates.TemplateResponse("_deal_buyer_row.html", {"request": request, "b": buyer})

    @router.post("/deals/buyers/{buyer_id}")
    async def finance_buyer_update(buyer_id: int, request: Request, db: Session = Depends(get_db)):
        buyer = db.get(DealBuyer, buyer_id)
        if not buyer:
            return Response(status_code=404)
        form = await request.form()
        if form.get("name", "").strip():
            buyer.name = form["name"].strip()[:120]
        if "visit_at" in form:
            buyer.visit_at = _datetime(form["visit_at"])
        if form.get("status") in BUYER_STATUSES:
            buyer.status = form["status"]
        if "offer_amount" in form:
            buyer.offer_amount = _optional_money(form["offer_amount"])
        if "note" in form:
            buyer.note = form["note"].strip() or None
        db.commit()
        return Response(status_code=204)

    # ---------- Deal Views: other platforms ----------

    @router.post("/deals/{deal_id}/platforms")
    def finance_platform_add(deal_id: int, name: str = Form(""), views: str = Form("0"), db: Session = Depends(get_db)):
        """Adds a platform's views, or updates them if the deal already has that platform."""
        deal = db.get(WholesaleDeal, deal_id)
        if deal and name.strip():
            row = next((p for p in db.query(DealPlatformView).filter(DealPlatformView.deal_id == deal.id)
                        if p.name.lower() == name.strip().lower()), None)
            if not row:
                row = DealPlatformView(deal_id=deal.id, name=name.strip()[:80])
                db.add(row)
            row.views = _int(views)
            db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}#reach", status_code=303)

    @router.post("/deals/platforms/{row_id}")
    def finance_platform_update(row_id: int, views: str = Form("0"), db: Session = Depends(get_db)):
        row = db.get(DealPlatformView, row_id)
        if not row:
            return Response(status_code=404)
        row.views = _int(views)
        db.commit()
        return Response(status_code=204)

    @router.post("/deals/platforms/{row_id}/delete")
    def finance_platform_delete(row_id: int, db: Session = Depends(get_db)):
        row = db.get(DealPlatformView, row_id)
        deal_id = row.deal_id if row else None
        if row:
            db.delete(row)
            db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}#reach" if deal_id else "/finance/deals", status_code=303)

    # ---------- Showings ----------

    def _showing_title(at: datetime) -> str:
        return "Showing - " + at.strftime("%-I:%M%p" if at.minute else "%-I%p")

    @router.post("/deals/{deal_id}/showings/new")
    def finance_showing_new(deal_id: int, at: str = Form(""), db: Session = Depends(get_db)):
        """A showing time, plus its task on the Tasks board (an open deal's, from today on).
        A "Showing" task already on that date is used instead of adding a second one."""
        deal, when = db.get(WholesaleDeal, deal_id), _datetime(at)
        if deal and when and when.year >= 2000 and not any(sh.at == when for sh in deal.showings):
            showing = DealShowing(deal_id=deal.id, at=when)
            if deal.status == "under_contract" and when.date() >= local_today():
                task = next((t for t in deal_tasks(db, deal.id) if t.due_date == when.date()
                             and t.title.lower().startswith("showing") and not t.is_done
                             and not any(sh.task_id == t.id for sh in deal.showings)), None)
                if not task:
                    status = default_status(db)
                    task = Task(deal_id=deal.id, title=_showing_title(when), due_date=when.date(), day="later",
                                status_id=status.id if status else None, position=next_board_position(db))
                    db.add(task)
                    db.flush()
                    place_by_date(db, task)
                showing.task_id = task.id
            db.add(showing)
            db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}#buyers-card", status_code=303)

    @router.post("/deals/showings/{showing_id}/delete")
    def finance_showing_delete(showing_id: int, db: Session = Depends(get_db)):
        """Removes the showing and its board task (to Recently deleted). Buyers keep their time."""
        showing = db.get(DealShowing, showing_id)
        if not showing:
            return RedirectResponse("/finance/deals", status_code=303)
        deal_id = showing.deal_id
        task = db.get(Task, showing.task_id) if showing.task_id else None
        if task and task.deleted_at is None:
            soft_delete(task)
        db.delete(showing)
        db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}#buyers-card", status_code=303)

    @router.post("/deals/buyers/{buyer_id}/delete")
    def finance_buyer_delete(buyer_id: int, db: Session = Depends(get_db)):
        buyer = db.get(DealBuyer, buyer_id)
        if buyer:
            db.delete(buyer)
            db.commit()
        return Response(status_code=204)

    @router.post("/deals/{deal_id}/update")
    def finance_deal_update(
        deal_id: int,
        address: str = Form(...),
        agreement_date: str = Form(""),
        agreement_price: str = Form(""),
        renegotiated_price: str = Form(""),
        inspection_days: str = Form(""),
        closing_days: str = Form(""),
        bedrooms: str = Form(""),
        neighborhood_grade: str = Form(""),
        neighborhood: str = Form(""),
        sell_price: str = Form(""),
        status: str = Form("under_contract"),
        closed_date: str = Form(""),
        revenue: str = Form(""),
        realtor_commission: str = Form(""),
        realtor_name: str = Form(""),
        acquisition_commission: str = Form(""),
        acquisition_name: str = Form(""),
        closing_costs: str = Form(""),
        additional_costs: str = Form(""),
        estimated_value: str = Form(""),
        channel: str = Form(""),
        zip_code_id: str = Form(""),
        sms_source: str = Form(""),
        buyer_name: str = Form(""),
        notes: str = Form(""),
        db: Session = Depends(get_db),
    ):
        deal = db.get(WholesaleDeal, deal_id)
        if deal:
            was_expected = expected_closing(deal)
            deal.address = address.strip()
            deal.agreement_date = _optional_date(agreement_date)
            deal.agreement_price = _optional_money(agreement_price)
            deal.renegotiated_price = _optional_money(renegotiated_price)
            deal.inspection_days = _int(inspection_days) or None
            deal.closing_days = _int(closing_days) or None
            deal.bedrooms = _optional_money(bedrooms)
            deal.neighborhood_grade = neighborhood_grade if neighborhood_grade in GRADES else None
            deal.neighborhood = neighborhood.strip()[:120] or None
            deal.sell_price = _optional_money(sell_price)
            deal.status = status if status in DEAL_STATUSES else "under_contract"
            deal.closed_date = _optional_date(closed_date)
            deal.revenue = _money(revenue)
            deal.realtor_pct, deal.realtor_commission = _commission(realtor_commission, float(deal.revenue))
            deal.realtor_name = realtor_name.strip()[:120] or None
            deal.acquisition_pct, deal.acquisition_commission = _commission(acquisition_commission, float(deal.revenue))
            deal.acquisition_name = acquisition_name.strip()[:120] or None
            deal.closing_costs = _money(closing_costs)
            deal.additional_costs = _money(additional_costs)
            deal.estimated_value = _optional_money(estimated_value)
            deal.channel = channel if channel in CHANNELS else None
            deal.zip_code_id = int(zip_code_id) if zip_code_id.isdigit() else None
            deal.sms_source = sms_source if sms_source in SMS_SOURCES else None
            deal.buyer_name = buyer_name.strip()[:120] or None
            deal.notes = notes.strip() or None
            follow_expected_closing(deal, was_expected)
            db.commit()
        return RedirectResponse("/finance/deals", status_code=303)

    @router.post("/deals/{deal_id}/delete")
    def finance_deal_delete(deal_id: int, db: Session = Depends(get_db)):
        deal = db.get(WholesaleDeal, deal_id)
        if deal:
            db.query(Task).filter(Task.deal_id == deal.id).delete(synchronize_session=False)
            db.delete(deal)
            db.commit()
            shutil.rmtree(_deal_dir(deal_id), ignore_errors=True)
        return RedirectResponse("/finance/deals", status_code=303)

    @router.post("/deals/{deal_id}/files")
    async def finance_deal_files_upload(
        deal_id: int,
        files: List[UploadFile] = File(...),
        note: str = Form(""),
        db: Session = Depends(get_db),
    ):
        deal = db.get(WholesaleDeal, deal_id)
        if not deal:
            return RedirectResponse("/finance/deals", status_code=303)
        saved, too_big = await save_uploads(_deal_dir(deal_id), files)
        for f in saved:
            db.add(DealFile(deal_id=deal_id, note=note.strip()[:255] or None, **f))
        db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}{too_big_suffix(too_big)}#files", status_code=303)

    @router.get("/deals/{deal_id}/files/{file_id}")
    def finance_deal_file(deal_id: int, file_id: int, db: Session = Depends(get_db)):
        f = db.get(DealFile, file_id)
        if not f or f.deal_id != deal_id:
            return Response("File not found", status_code=404)
        return serve(_deal_dir(deal_id), f.stored_name, f.original_name)

    @router.post("/deals/{deal_id}/files/{file_id}/delete")
    def finance_deal_file_delete(deal_id: int, file_id: int, db: Session = Depends(get_db)):
        f = db.get(DealFile, file_id)
        if f and f.deal_id == deal_id:
            (_deal_dir(deal_id) / f.stored_name).unlink(missing_ok=True)
            db.delete(f)
            db.commit()
        return RedirectResponse(f"/finance/deals/{deal_id}#files", status_code=303)

    # ---------- Vendors ----------

    def _vendor_stats(db: Session) -> dict:
        stats = {}
        for e in db.query(FinanceExpense).join(FinanceMonth).all():
            s = stats.setdefault(e.vendor_id, {"count": 0, "total": 0.0, "last_month": None, "last_amount": None})
            s["count"] += 1
            s["total"] += float(e.amount or 0)
            m = e.finance_month.month
            if s["last_month"] is None or m >= s["last_month"]:
                s["last_month"], s["last_amount"] = m, float(e.amount or 0)
        return stats

    @router.get("/vendors")
    def finance_vendors(request: Request, db: Session = Depends(get_db)):
        vendors = db.query(Vendor).order_by(Vendor.name).all()
        return templates.TemplateResponse(
            "finance_vendors.html",
            {"request": request, "active": "fin_vendors", "vendors": vendors, "stats": _vendor_stats(db)},
        )

    @router.post("/vendors/new")
    def finance_vendor_new(
        name: str = Form(...),
        default_channel: str = Form("shared"),
        recurring: Optional[str] = Form(None),
        db: Session = Depends(get_db),
    ):
        if name.strip():
            vendor = get_or_create_vendor(db, name, default_channel)
            vendor.recurring = bool(recurring)
            db.commit()
        return RedirectResponse("/finance/vendors", status_code=303)

    @router.post("/vendors/{vendor_id}/update")
    def finance_vendor_update(
        request: Request,
        vendor_id: int,
        name: str = Form(""),
        default_channel: str = Form("shared"),
        recurring: Optional[str] = Form(None),
        db: Session = Depends(get_db),
    ):
        vendor = db.get(Vendor, vendor_id)
        error = None
        if vendor:
            new_name = name.strip()
            clash = db.query(Vendor).filter(Vendor.name == new_name, Vendor.id != vendor_id).first()
            if new_name and not clash:
                vendor.name = new_name
            elif clash:
                error = f'"{new_name}" already exists'
            if default_channel in CHANNELS:
                vendor.default_channel = default_channel
            vendor.recurring = bool(recurring)
            db.commit()
        if _is_htmx(request) and vendor:
            return templates.TemplateResponse(
                "_finance_vendor_row.html",
                {"request": request, "v": vendor, "stats": _vendor_stats(db), "error": error},
            )
        return RedirectResponse("/finance/vendors", status_code=303)

    @router.post("/vendors/{vendor_id}/delete")
    def finance_vendor_delete(request: Request, vendor_id: int, db: Session = Depends(get_db)):
        vendor = db.get(Vendor, vendor_id)
        if vendor and not vendor.expenses:
            db.delete(vendor)
            db.commit()
            if _is_htmx(request):
                return Response(content="", media_type="text/html")
        return RedirectResponse("/finance/vendors", status_code=303)

    return router
