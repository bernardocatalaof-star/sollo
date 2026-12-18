"""Staff vacation days (e.g. the cleaning lady away) -- shown on the
Calendar with a different background, and flagged on the Dashboard when a
booking's check-in or check-out lands on one of those days, since that's
when the absence actually matters: no one lined up to do the turnover clean.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.orm import Session, joinedload

from app.models import Booking, StaffVacation

CONFLICT_HORIZON_DAYS = 60


def vacations_overlapping(db: Session, start: date, end_inclusive: date) -> list[StaffVacation]:
    """All vacations touching [start, end_inclusive]."""
    return (
        db.query(StaffVacation)
        .filter(StaffVacation.start_date <= end_inclusive, StaffVacation.end_date >= start)
        .order_by(StaffVacation.start_date)
        .all()
    )


def vacation_days_by_date(vacations: list[StaffVacation]) -> dict[date, list[str]]:
    """Maps each day covered by any vacation to the staff name(s) away that day."""
    by_day: dict[date, list[str]] = {}
    for v in vacations:
        day = v.start_date
        while day <= v.end_date:
            by_day.setdefault(day, []).append(v.staff_name or "Empregada")
            day += timedelta(days=1)
    return by_day


@dataclass
class VacationConflict:
    booking: Booking
    day: date
    event: str  # "check-in" | "check-out"
    staff_names: list[str]


def upcoming_conflicts(db: Session, today: date, horizon_days: int = CONFLICT_HORIZON_DAYS) -> list[VacationConflict]:
    """Bookings whose check-in or check-out lands on a day a staff member is
    on vacation, from `today` through `horizon_days` ahead -- a past conflict
    doesn't linger as a dashboard alert forever, and a vacation marked a year
    out doesn't show up before it's actually relevant."""
    horizon = today + timedelta(days=horizon_days)
    vacations = vacations_overlapping(db, today, horizon)
    if not vacations:
        return []
    by_day = vacation_days_by_date(vacations)

    candidates = (
        db.query(Booking)
        .options(joinedload(Booking.cabin), joinedload(Booking.cabin_override))
        .filter(Booking.check_in <= horizon)
        .all()
    )
    conflicts = []
    for booking in candidates:
        if (booking.status or "").strip().lower() == "cancelled":
            continue
        check_in = booking.check_in
        check_out = booking.effective_check_out
        if check_in >= today and check_in in by_day:
            conflicts.append(VacationConflict(booking=booking, day=check_in, event="check-in", staff_names=by_day[check_in]))
        if check_out >= today and check_out in by_day:
            conflicts.append(VacationConflict(booking=booking, day=check_out, event="check-out", staff_names=by_day[check_out]))
    conflicts.sort(key=lambda c: c.day)
    return conflicts
