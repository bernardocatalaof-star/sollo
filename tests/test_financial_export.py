from datetime import date

from app.financial_export import (
    build_financial_report_csv,
    ledger_totals_by_month_and_category,
    monthly_closeout_fee_split,
    monthly_profit_summary,
    other_operating_costs,
)
from app.models import Booking, Cabin, Expense, ExtraRevenue


def test_ledger_totals_by_month_and_category_sums_same_month_and_category(db_session):
    db_session.add_all(
        [
            Expense(month=date(2026, 1, 1), category="supplies", amount=10.0),
            Expense(month=date(2026, 1, 1), category="supplies", amount=5.0),
            Expense(month=date(2026, 1, 1), category="maintenance", amount=40.0),
            Expense(month=date(2025, 12, 1), category="supplies", amount=99.0),  # different year, excluded
        ]
    )
    db_session.commit()

    rows = ledger_totals_by_month_and_category(db_session, Expense, 2026)

    assert rows == [("2026-01", "maintenance", 40.0), ("2026-01", "supplies", 15.0)]


def test_ledger_totals_by_month_and_category_works_for_extra_revenue(db_session):
    db_session.add(ExtraRevenue(month=date(2026, 3, 1), category="gift_card", amount=75.0))
    db_session.commit()

    rows = ledger_totals_by_month_and_category(db_session, ExtraRevenue, 2026)

    assert rows == [("2026-03", "gift_card", 75.0)]


def test_monthly_closeout_fee_split_covers_all_twelve_months(db_session):
    cabin = Cabin(name="Olivia")
    db_session.add(cabin)
    db_session.flush()
    db_session.add(
        Booking(
            external_id="R-1", cabin=cabin, guest_name="Guest",
            check_in=date(2026, 6, 10), check_out=date(2026, 6, 13), total_price=200, status="completed",
        )
    )
    db_session.commit()

    rows = monthly_closeout_fee_split(db_session, 2026)

    assert len(rows) == 12
    assert rows[0][0] == "2026-01"
    june = next(r for r in rows if r[0] == "2026-06")
    # 3 nights x 19.80 night fee + 1 cleaning x 33.00
    assert june[1] == 59.4
    assert june[2] == 33.0
    assert june[3] == 92.4
    # a month with no bookings owes nothing
    jan = next(r for r in rows if r[0] == "2026-01")
    assert jan[1:] == (0.0, 0.0, 0.0)


def test_other_operating_costs_includes_flat_fees_every_month(db_session):
    rows = other_operating_costs(db_session, 2026)

    assert len(rows) == 12
    for month_label, website_fixed, website_variable, tech_tools, accounting, social_security, supplies in rows:
        assert website_fixed == 200.0
        assert tech_tools == 66.0
        assert accounting == 246.0
        assert social_security == 184.0
        assert website_variable == 0.0  # no bookings closing this year in this test
        assert supplies == 0.0


def test_monthly_profit_summary_matches_financial_summary(db_session):
    cabin = Cabin(name="Olivia")
    db_session.add(cabin)
    db_session.flush()
    db_session.add(
        Booking(
            external_id="R-1", cabin=cabin, guest_name="Guest",
            check_in=date(2026, 6, 10), check_out=date(2026, 6, 13), total_price=300, status="completed",
        )
    )
    db_session.add(ExtraRevenue(month=date(2026, 6, 1), category="gift_card", amount=50.0))
    db_session.commit()

    rows = monthly_profit_summary(db_session, 2026)
    june = next(r for r in rows if r[0] == "2026-06")

    from app.analytics import financial_summary

    expected = financial_summary(db_session, 2026, 6)
    assert june[1] == round(expected.booking_revenue, 2)
    assert june[2] == round(expected.extra_revenue, 2)
    assert june[3] == expected.total_revenue
    assert june[8] == expected.profit
    assert june[9] == expected.stays_closed


def test_build_financial_report_csv_has_all_five_sections(db_session):
    db_session.add(Expense(month=date(2026, 2, 1), category="staff", amount=200.0))
    db_session.add(ExtraRevenue(month=date(2026, 2, 1), category="booking", amount=50.0))
    db_session.commit()

    csv_text = build_financial_report_csv(db_session, 2026)

    assert "Revenue mensal (Ledger, manual) — 2026" in csv_text
    assert "Expenses mensais (Ledger, manual), por categoria — 2026" in csv_text
    assert "Monthly Close-out 2026 — Night fee vs Cleaning fee" in csv_text
    assert "Outros custos operacionais, fixos e variáveis — 2026" in csv_text
    assert "Profit mensal completo (exato, igual à Dashboard) — 2026" in csv_text
    assert "2026-02,staff,200.0" in csv_text
    assert "2026-02,booking,50.0" in csv_text
