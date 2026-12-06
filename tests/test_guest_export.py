from datetime import date

from app.guest_export import guests_who_stayed
from app.models import Booking, Cabin


def _cabin(db):
    cabin = Cabin(name="Olivia")
    db.add(cabin)
    db.flush()
    return cabin


def test_guests_who_stayed_includes_completed_past_stays(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="ana@example.com",
            check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100,
        )
    )
    db_session.commit()

    contacts = guests_who_stayed(db_session, as_of=date(2026, 6, 1))

    assert len(contacts) == 1
    assert contacts[0].email == "ana@example.com"
    assert contacts[0].first_name == "Ana"
    assert contacts[0].check_in == date(2026, 1, 1)


def test_guests_who_stayed_includes_pending_payment_past_stays(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="ana@example.com",
            status="pending_payment", check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100,
        )
    )
    db_session.commit()

    contacts = guests_who_stayed(db_session, as_of=date(2026, 6, 1))

    assert len(contacts) == 1
    assert contacts[0].email == "ana@example.com"


def test_guests_who_stayed_excludes_cancelled(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="ana@example.com",
            status="cancelled", check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=0,
        )
    )
    db_session.commit()

    assert guests_who_stayed(db_session, as_of=date(2026, 6, 1)) == []


def test_guests_who_stayed_excludes_manual_no_show(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="ana@example.com",
            skip_cleaning_fee=True, check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100,
        )
    )
    db_session.commit()

    assert guests_who_stayed(db_session, as_of=date(2026, 6, 1)) == []


def test_guests_who_stayed_excludes_future_check_ins(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="ana@example.com",
            check_in=date(2026, 12, 25), check_out=date(2026, 12, 27), total_price=100,
        )
    )
    db_session.commit()

    assert guests_who_stayed(db_session, as_of=date(2026, 6, 1)) == []


def test_guests_who_stayed_excludes_bookings_without_an_email(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="Ana Silva", email="",
            check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100,
        )
    )
    db_session.commit()

    assert guests_who_stayed(db_session, as_of=date(2026, 6, 1)) == []


def test_guests_who_stayed_handles_a_blank_guest_name(db_session):
    cabin = _cabin(db_session)
    db_session.add(
        Booking(
            external_id="A", cabin=cabin, guest_name="", email="ana@example.com",
            check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100,
        )
    )
    db_session.commit()

    contacts = guests_who_stayed(db_session, as_of=date(2026, 6, 1))
    assert contacts[0].first_name == ""


def test_guests_who_stayed_sorts_by_check_in_ascending(db_session):
    cabin = _cabin(db_session)
    db_session.add_all(
        [
            Booking(external_id="LATER", cabin=cabin, guest_name="Later Guest", email="later@example.com",
                    check_in=date(2026, 3, 1), check_out=date(2026, 3, 3), total_price=100),
            Booking(external_id="EARLIER", cabin=cabin, guest_name="Earlier Guest", email="earlier@example.com",
                    check_in=date(2026, 1, 1), check_out=date(2026, 1, 3), total_price=100),
        ]
    )
    db_session.commit()

    contacts = guests_who_stayed(db_session, as_of=date(2026, 6, 1))

    assert [c.email for c in contacts] == ["earlier@example.com", "later@example.com"]
