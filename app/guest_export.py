"""CSV export of past guests' contact info, ready to import into a Google
Sheet for Gmail mail merge: email, first name, and check-in date, one row
per completed stay.

Only a booking whose stay has actually started (check_in in the past) and
that wasn't cancelled or a no-show (Booking.skip_landowner_fees -- the same
rule used everywhere else a stay that never really happened needs excluding)
is included. A booking without an email on file is skipped, since it's
useless for a mail merge.
"""

from dataclasses import dataclass
from datetime import date

from sqlalchemy.orm import Session

from app.models import Booking


@dataclass
class GuestContact:
    email: str
    first_name: str
    check_in: date


def _first_name(guest_name: str) -> str:
    return guest_name.strip().split(" ")[0] if guest_name and guest_name.strip() else ""


def guests_who_stayed(db: Session, as_of: date | None = None) -> list[GuestContact]:
    as_of = as_of or date.today()
    bookings = (
        db.query(Booking)
        .filter(Booking.check_in <= as_of)
        .order_by(Booking.check_in)
        .all()
    )
    contacts = []
    for booking in bookings:
        if booking.skip_landowner_fees:
            continue  # cancelled or a manual no-show -- they never actually came
        if not booking.email:
            continue
        contacts.append(
            GuestContact(email=booking.email, first_name=_first_name(booking.guest_name), check_in=booking.check_in)
        )
    return contacts
