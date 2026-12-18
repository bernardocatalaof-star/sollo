"""/ferias: mark the days a cleaning-staff member is away. Shown with a
different background on the Calendar (see app/calendar_view.py) and flagged
on the Dashboard when a booking's check-in/check-out falls on one of those
days (see app/vacations.py)."""

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import StaffVacation

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

RECENT_DAYS = 14


def _back(path: str = "/ferias") -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


@router.get("/ferias")
def ferias(request: Request, db: Session = Depends(get_db)):
    today = date.today()
    cutoff = today - timedelta(days=RECENT_DAYS)
    rows = (
        db.query(StaffVacation)
        .filter(StaffVacation.end_date >= cutoff)
        .order_by(StaffVacation.start_date)
        .all()
    )
    return templates.TemplateResponse("ferias.html", {"request": request, "vacations": rows, "today": today})


@router.post("/ferias")
def ferias_add(
    staff_name: str = Form(...),
    start_date: str = Form(...),
    end_date: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    staff_name = staff_name.strip()
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if staff_name and end >= start:
        db.add(StaffVacation(staff_name=staff_name, start_date=start, end_date=end, note=note.strip()))
        db.commit()
    return _back()


@router.post("/ferias/{vacation_id}/apagar")
def ferias_delete(vacation_id: int, db: Session = Depends(get_db)):
    vacation = db.get(StaffVacation, vacation_id)
    if vacation is None:
        raise HTTPException(status_code=404)
    db.delete(vacation)
    db.commit()
    return _back()
