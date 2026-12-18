from datetime import date

from app.models import Booking, Cabin, StaffVacation
from app.vacations import upcoming_conflicts, vacation_days_by_date, vacations_overlapping

TODAY = date(2026, 12, 18)


def _booking(db, external_id, check_in, check_out, status="completed"):
    cabin = db.query(Cabin).filter(Cabin.name == "Olivia").first()
    if cabin is None:
        cabin = Cabin(name="Olivia")
        db.add(cabin)
        db.flush()
    booking = Booking(
        external_id=external_id,
        cabin_id=cabin.id,
        guest_name="Guest",
        check_in=check_in,
        check_out=check_out,
        total_price=100.0,
        status=status,
    )
    db.add(booking)
    db.commit()
    return booking


def test_vacations_overlapping_matches_any_touching_range(db_session):
    v = StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 24))
    db_session.add(v)
    db_session.commit()

    assert vacations_overlapping(db_session, date(2026, 12, 1), date(2026, 12, 19)) == []
    assert vacations_overlapping(db_session, date(2026, 12, 1), date(2026, 12, 20)) == [v]
    assert vacations_overlapping(db_session, date(2026, 12, 25), date(2026, 12, 31)) == []


def test_vacation_days_by_date_expands_the_whole_range(db_session):
    v = StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 22))
    by_day = vacation_days_by_date([v])
    assert set(by_day) == {date(2026, 12, 20), date(2026, 12, 21), date(2026, 12, 22)}
    assert by_day[date(2026, 12, 21)] == ["Madalena"]


def test_vacation_days_by_date_lists_every_staff_member_on_overlapping_vacations(db_session):
    v1 = StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 21))
    v2 = StaffVacation(staff_name="Fatima", start_date=date(2026, 12, 21), end_date=date(2026, 12, 23))
    by_day = vacation_days_by_date([v1, v2])
    assert by_day[date(2026, 12, 21)] == ["Madalena", "Fatima"]


def test_upcoming_conflicts_flags_a_checkin_during_vacation(db_session):
    db_session.add(StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 21)))
    db_session.commit()
    booking = _booking(db_session, "R-1", date(2026, 12, 21), date(2026, 12, 27))

    conflicts = upcoming_conflicts(db_session, TODAY)

    assert len(conflicts) == 1
    assert conflicts[0].booking.id == booking.id
    assert conflicts[0].day == date(2026, 12, 21)
    assert conflicts[0].event == "check-in"
    assert conflicts[0].staff_names == ["Madalena"]


def test_upcoming_conflicts_flags_a_checkout_during_vacation(db_session):
    db_session.add(StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 23), end_date=date(2026, 12, 24)))
    db_session.commit()
    _booking(db_session, "R-1", date(2026, 12, 20), date(2026, 12, 23))

    conflicts = upcoming_conflicts(db_session, TODAY)

    assert len(conflicts) == 1
    assert conflicts[0].day == date(2026, 12, 23)
    assert conflicts[0].event == "check-out"


def test_upcoming_conflicts_ignores_cancelled_bookings(db_session):
    db_session.add(StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 24)))
    db_session.commit()
    _booking(db_session, "R-1", date(2026, 12, 21), date(2026, 12, 23), status="cancelled")

    assert upcoming_conflicts(db_session, TODAY) == []


def test_upcoming_conflicts_ignores_stays_outside_any_vacation(db_session):
    db_session.add(StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 20), end_date=date(2026, 12, 24)))
    db_session.commit()
    _booking(db_session, "R-1", date(2026, 12, 1), date(2026, 12, 5))

    assert upcoming_conflicts(db_session, TODAY) == []


def test_upcoming_conflicts_ignores_past_conflicts(db_session):
    db_session.add(StaffVacation(staff_name="Madalena", start_date=date(2026, 12, 1), end_date=date(2026, 12, 5)))
    db_session.commit()
    _booking(db_session, "R-1", date(2026, 12, 2), date(2026, 12, 4))

    assert upcoming_conflicts(db_session, TODAY) == []


def test_upcoming_conflicts_respects_the_horizon(db_session):
    far_out = TODAY.replace(year=TODAY.year + 1)
    db_session.add(StaffVacation(staff_name="Madalena", start_date=far_out, end_date=far_out))
    db_session.commit()
    _booking(db_session, "R-1", far_out, far_out)

    assert upcoming_conflicts(db_session, TODAY, horizon_days=60) == []
