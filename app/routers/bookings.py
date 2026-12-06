import csv
import io
from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.fees import calculate_booking_fees
from app.guest_export import guests_who_stayed
from app.models import Booking, Cabin, StayFlag
from app.sheets_sync import GoogleNotConnectedError, oauth_is_connected, sync_bookings

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")

_SORTABLE_COLUMNS = {
    "check_in": Booking.check_in,
    "check_out": Booking.check_out,
    "booked_at": Booking.booked_at,
}


def query_bookings(
    db: Session,
    cabin_id: int | None = None,
    check_in_from: date | None = None,
    check_in_to: date | None = None,
    check_out_from: date | None = None,
    check_out_to: date | None = None,
    sort: str = "check_in",
    order: str = "desc",
) -> tuple[list[Booking], str, str]:
    """Returns (bookings, normalized_sort, normalized_order)."""
    sort = sort if sort in _SORTABLE_COLUMNS else "check_in"
    order = "asc" if order == "asc" else "desc"
    sort_column = _SORTABLE_COLUMNS[sort]

    query = db.query(Booking).order_by(sort_column.asc() if order == "asc" else sort_column.desc())
    if cabin_id:
        query = query.filter(Booking.cabin_id == cabin_id)
    if check_in_from:
        query = query.filter(Booking.check_in >= check_in_from)
    if check_in_to:
        query = query.filter(Booking.check_in <= check_in_to)
    if check_out_from:
        query = query.filter(Booking.check_out >= check_out_from)
    if check_out_to:
        query = query.filter(Booking.check_out <= check_out_to)

    return query.all(), sort, order


@router.get("/bookings")
def list_bookings(
    request: Request,
    cabin_id: int | None = None,
    check_in_from: date | None = None,
    check_in_to: date | None = None,
    check_out_from: date | None = None,
    check_out_to: date | None = None,
    sort: str = "check_in",
    order: str = "desc",
    synced: int | None = None,
    created: int = 0,
    updated: int = 0,
    skipped: int = 0,
    removed: int = 0,
    error: str | None = None,
    google_connected: int | None = None,
    db: Session = Depends(get_db),
):
    bookings, sort, order = query_bookings(
        db, cabin_id, check_in_from, check_in_to, check_out_from, check_out_to, sort, order
    )
    rows = [(b, calculate_booking_fees(b)) for b in bookings]
    cabins = db.query(Cabin).order_by(Cabin.name).all()

    sync_message = None
    if synced:
        sync_message = (
            f"Sync complete: {created} created, {updated} updated, "
            f"{skipped} skipped (of which {removed} removed as no longer billable)."
        )
    if google_connected:
        sync_message = "Google account connected. You can sync now."

    needs_google_connect = settings.sheets_source_mode == "oauth_user" and not oauth_is_connected(db)

    return templates.TemplateResponse(
        "bookings.html",
        {
            "request": request,
            "rows": rows,
            "cabins": cabins,
            "selected_cabin_id": cabin_id,
            "check_in_from": check_in_from,
            "check_in_to": check_in_to,
            "check_out_from": check_out_from,
            "check_out_to": check_out_to,
            "sort": sort,
            "order": order,
            "sync_message": sync_message,
            "sync_error": error,
            "needs_google_connect": needs_google_connect,
        },
    )


@router.get("/bookings/{booking_id}")
def booking_detail(request: Request, booking_id: int, db: Session = Depends(get_db)):
    booking = db.get(Booking, booking_id)
    fees = calculate_booking_fees(booking)
    cabins = db.query(Cabin).order_by(Cabin.name).all()
    return templates.TemplateResponse(
        "booking_detail.html", {"request": request, "booking": booking, "fees": fees, "cabins": cabins}
    )


@router.post("/bookings/{booking_id}/override")
def set_booking_override(
    booking_id: int,
    cabin_override_id: str = Form(""),
    check_out_override: str = Form(""),
    skip_cleaning_fee: str = Form(""),
    override_note: str = Form(""),
    db: Session = Depends(get_db),
):
    booking = db.get(Booking, booking_id)
    booking.cabin_override_id = int(cabin_override_id) if cabin_override_id else None
    booking.check_out_override = date.fromisoformat(check_out_override) if check_out_override else None
    booking.skip_cleaning_fee = skip_cleaning_fee == "1"
    booking.override_note = override_note
    db.commit()
    return RedirectResponse(f"/bookings/{booking_id}", status_code=303)


@router.post("/bookings/{booking_id}/override/clear")
def clear_booking_override(booking_id: int, db: Session = Depends(get_db)):
    booking = db.get(Booking, booking_id)
    booking.cabin_override_id = None
    booking.check_out_override = None
    booking.skip_cleaning_fee = False
    booking.override_note = ""
    db.commit()
    return RedirectResponse(f"/bookings/{booking_id}", status_code=303)


@router.post("/bookings/{booking_id}/flags")
def add_flag(
    booking_id: int,
    category: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    db.add(StayFlag(booking_id=booking_id, category=category, note=note))
    db.commit()
    return RedirectResponse(f"/bookings/{booking_id}", status_code=303)


@router.post("/sync")
def trigger_sync(db: Session = Depends(get_db)):
    try:
        result = sync_bookings(db)
    except GoogleNotConnectedError as exc:
        return RedirectResponse(f"/bookings?error={quote(str(exc))}", status_code=303)
    return RedirectResponse(
        "/bookings?synced=1"
        f"&created={result.created}&updated={result.updated}"
        f"&skipped={result.skipped}&removed={result.removed}",
        status_code=303,
    )


@router.get("/bookings/export/guests.csv")
def export_guest_emails(db: Session = Depends(get_db)):
    """Email, first name and check-in date for every past, non-cancelled,
    non-no-show stay -- sorted by check-in -- ready to import into a Google
    Sheet for a Gmail mail merge."""
    contacts = guests_who_stayed(db)

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Email", "First Name", "Check-in"])
    for c in contacts:
        writer.writerow([c.email, c.first_name, c.check_in.isoformat()])

    return Response(
        # A leading UTF-8 BOM tells Excel (and anything else that guesses an
        # encoding instead of assuming UTF-8) to render accents correctly --
        # without it, a name like "Tomás" renders as "TomÃ¡s" when the CSV is
        # just double-clicked open rather than explicitly imported as UTF-8.
        content="﻿" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=sollo-guest-emails.csv"},
    )
