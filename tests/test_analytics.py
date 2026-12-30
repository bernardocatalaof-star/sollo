from datetime import date

from app.analytics import (
    _available_days_in_month,
    cost_breakdown_by_month,
    cumulative_profit_through,
    financial_summary,
    fixed_costs_for_month,
    landowner_justification,
    landowner_statement,
    occupancy_by_cabin_and_month,
    pnl_rows_for_month,
    profit_by_month,
    profit_year_to_date,
    revenue_by_month,
    revenue_by_stay_type_and_month,
    sales_in_month,
    supplies_cost_per_stay_rate,
    weekday_weekend_occupancy_by_month,
)
from app.models import Booking, Cabin, Expense, ExtraRevenue


def _seed(db_session):
    cabin1 = Cabin(name="Cabin 1")
    cabin2 = Cabin(name="Cabin 2")
    db_session.add_all([cabin1, cabin2])
    db_session.flush()

    bookings = [
        Booking(external_id="R-1", cabin=cabin1, guest_name="A", check_in=date(2026, 8, 1), check_out=date(2026, 8, 4), total_price=320),
        Booking(external_id="R-2", cabin=cabin2, guest_name="B", check_in=date(2026, 8, 3), check_out=date(2026, 8, 5), total_price=180),
        # spans into September -> should count for August occupancy but bill in September
        Booking(external_id="R-3", cabin=cabin1, guest_name="C", check_in=date(2026, 8, 30), check_out=date(2026, 9, 2), total_price=150),
    ]
    db_session.add_all(bookings)
    db_session.add(Expense(month=date(2026, 8, 1), category="supplies", description="cleaning kit", amount=25.0))
    db_session.commit()
    return cabin1, cabin2, bookings


def test_landowner_statement_only_counts_stays_closing_in_month(db_session):
    _seed(db_session)
    statement = landowner_statement(db_session, 2026, 8)
    cabins_billed = {c.cabin_name for c in statement.by_cabin}
    assert cabins_billed == {"Cabin 1", "Cabin 2"}
    assert statement.total_owed > 0


def test_landowner_statement_splits_cross_month_stay_nights_by_calendar_month(db_session):
    _seed(db_session)
    august = landowner_statement(db_session, 2026, 8)
    september = landowner_statement(db_session, 2026, 9)

    cabin1_august = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")
    cabin1_september = next(c for c in september.by_cabin if c.cabin_name == "Cabin 1")

    # R-3 (Aug 30 -> Sep 2): 2 nights actually slept in August, 1 in September.
    # R-1 (Aug 1-4, 3 nights) is entirely in August, so Cabin 1's August total is 3 + 2 = 5.
    assert cabin1_august.nights == 5
    assert cabin1_september.nights == 1


def test_landowner_statement_bills_cleaning_fee_only_in_checkout_month(db_session):
    _seed(db_session)
    august = landowner_statement(db_session, 2026, 8)
    september = landowner_statement(db_session, 2026, 9)

    cabin1_august = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")
    cabin1_september = next(c for c in september.by_cabin if c.cabin_name == "Cabin 1")

    # R-3 checks out in September, so its cleaning fee is billed there, not in
    # August, even though 2 of its nights were slept in August.
    assert cabin1_august.cleanings == 1  # just R-1
    assert cabin1_september.cleanings == 1  # just R-3


def test_financial_summary_includes_supply_expenses(db_session):
    _seed(db_session)  # includes a €25 "supplies" Expense in August
    summary = financial_summary(db_session, 2026, 8)
    # "supplies" is excluded from total_other_costs -- it's smoothed into
    # fixed_costs.supplies_per_stay instead, so it isn't double-counted.
    assert summary.total_other_costs == 0.0
    assert summary.fixed_costs.supplies_per_stay == 25.0  # €25 / 2 stays closing in the window x 2 stays this month
    assert summary.total_costs == round(summary.total_landowner_costs + summary.fixed_costs.total, 2)
    assert summary.profit == round(summary.total_revenue - summary.total_costs, 2)


def test_financial_summary_occupancy_counts_overlapping_nights(db_session):
    _seed(db_session)
    summary = financial_summary(db_session, 2026, 8)
    # Cabin1: Aug1-4 (3 nights) + Aug30-31 (2 nights of the cross-month stay) = 5
    # Cabin2: Aug3-5 (2 nights)
    assert summary.nights_occupied == 7
    assert summary.nights_available == 31 * 2  # 2 cabins x 31 days in August


def test_financial_summary_occupancy_counts_a_no_show_but_not_a_cancellation(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1, r2, r3 = bookings
    r1.skip_cleaning_fee = True  # no-show: slot was blocked, guest never showed
    r2.status = "cancelled"  # cancelled: never happened -- counts for nothing
    db_session.commit()

    summary = financial_summary(db_session, 2026, 8)

    # R-1 (no-show, 3 nights) still counts as occupied; R-2 (cancelled, 2
    # nights) doesn't count at all, same as any other unbooked night. R-3
    # contributes its 2 August nights.
    assert summary.nights_occupied == 5


def test_available_days_in_month_excludes_months_before_a_cabins_active_since(db_session):
    cabin = Cabin(name="Santiago", active_since=date(2025, 9, 1))
    db_session.add(cabin)
    db_session.commit()

    assert _available_days_in_month(cabin, 2025, 8) == 0  # a month before launch
    assert _available_days_in_month(cabin, 2025, 9) == 30 - 1 + 1  # launched mid-month -> partial
    assert _available_days_in_month(cabin, 2025, 10) == 31  # fully available afterwards


def test_available_days_in_month_is_unrestricted_when_active_since_is_unset(db_session):
    cabin = Cabin(name="Olivia")
    db_session.add(cabin)
    db_session.commit()
    assert _available_days_in_month(cabin, 2020, 1) == 31  # long before the business even existed


def test_financial_summary_nights_available_respects_each_cabins_launch_date(db_session):
    olivia = Cabin(name="Olivia", active_since=date(2025, 1, 1))
    santiago = Cabin(name="Santiago", active_since=date(2025, 9, 1))
    db_session.add_all([olivia, santiago])
    db_session.commit()

    summary = financial_summary(db_session, 2025, 8)  # Santiago not launched yet
    assert summary.nights_available == 31  # only Olivia's August


def test_occupancy_by_cabin_and_month_respects_active_since(db_session):
    olivia = Cabin(name="Olivia", active_since=date(2025, 1, 1))
    santiago = Cabin(name="Santiago", active_since=date(2025, 9, 1))
    db_session.add_all([olivia, santiago])
    db_session.add(
        Booking(
            external_id="R-1", cabin=santiago, guest_name="Guest",
            check_in=date(2025, 10, 5), check_out=date(2025, 10, 10), total_price=200,
        )
    )
    db_session.commit()

    months = occupancy_by_cabin_and_month(db_session, 2025, 10, months_before=1, months_after=0)
    santiago_rate = next(c for c in months[0].cabins if c.cabin_name == "Santiago").rate
    assert santiago_rate == round(5 / 31, 4) or abs(santiago_rate - 5 / 31) < 1e-6


def test_financial_summary_includes_extra_revenue_in_total(db_session):
    _seed(db_session)
    db_session.add(ExtraRevenue(month=date(2026, 8, 1), category="gift_card", description="", amount=50.0))
    db_session.add(ExtraRevenue(month=date(2026, 8, 1), category="booking", description="", amount=75.0))
    db_session.add(ExtraRevenue(month=date(2026, 9, 1), category="booking", description="", amount=999.0))
    db_session.commit()

    summary = financial_summary(db_session, 2026, 8)

    assert summary.booking_revenue == 500.0  # R-1 (320) + R-2 (180); R-3 bills in September
    assert summary.extra_revenue == 125.0
    assert summary.total_revenue == 625.0
    assert summary.profit == round(summary.total_revenue - summary.total_costs, 2)


def test_sales_in_month_counts_by_booked_at_not_checkout(db_session):
    cabin = Cabin(name="Cabin 1")
    db_session.add(cabin)
    db_session.flush()
    db_session.add_all(
        [
            # booked in August, checks out in September -- should count as an August sale
            Booking(external_id="A", cabin=cabin, guest_name="A", check_in=date(2026, 8, 30),
                    check_out=date(2026, 9, 2), booked_at=date(2026, 8, 15), total_price=150.0),
            # booked in July, checks out in August -- should NOT count as an August sale
            Booking(external_id="B", cabin=cabin, guest_name="B", check_in=date(2026, 8, 1),
                    check_out=date(2026, 8, 3), booked_at=date(2026, 7, 20), total_price=100.0),
            # no booked_at at all -- excluded, not crashing
            Booking(external_id="C", cabin=cabin, guest_name="C", check_in=date(2026, 8, 5),
                    check_out=date(2026, 8, 6), booked_at=None, total_price=80.0),
        ]
    )
    db_session.commit()

    sales = sales_in_month(db_session, 2026, 8)

    assert sales.count == 1
    assert sales.total_amount == 150.0


def test_revenue_by_month_spans_from_earliest_to_latest_activity(db_session):
    _seed(db_session)  # bookings checking out in Aug and Sep 2026 only

    months = revenue_by_month(db_session)

    assert [(m.year, m.month) for m in months] == [(2026, 8), (2026, 9)]
    assert months[0].label == "Aug 2026"
    assert months[0].amount == 500.0  # R-1 (320) + R-2 (180); R-3 bills in September
    assert months[1].amount == 150.0  # R-3


def test_revenue_by_month_includes_future_months_already_booked(db_session):
    cabin = Cabin(name="Cabin 1")
    db_session.add(cabin)
    db_session.flush()
    db_session.add(
        Booking(external_id="FUTURE", cabin=cabin, guest_name="Future Guest",
                check_in=date(2027, 3, 1), check_out=date(2027, 3, 3), total_price=200.0)
    )
    db_session.commit()

    months = revenue_by_month(db_session)

    assert (2027, 3) == (months[-1].year, months[-1].month)
    assert months[-1].amount == 200.0


def test_revenue_by_month_extends_range_to_cover_extra_revenue_entries(db_session):
    db_session.add(ExtraRevenue(month=date(2025, 1, 1), category="booking", description="", amount=60.0))
    db_session.commit()

    months = revenue_by_month(db_session)

    assert (months[0].year, months[0].month) == (2025, 1)
    assert months[0].amount == 60.0


def test_revenue_by_month_defaults_to_current_month_when_no_data(db_session):
    months = revenue_by_month(db_session)
    today = date.today()
    assert len(months) == 1
    assert (months[0].year, months[0].month) == (today.year, today.month)
    assert months[0].amount == 0.0


def test_fixed_costs_for_month_charges_flat_fees_even_with_no_bookings(db_session):
    costs = fixed_costs_for_month(db_session, 2026, 8)
    assert costs.website_fixed == 200.0
    assert costs.website_percentage == 0.0
    assert costs.website_per_transaction == 0.0
    assert costs.tech_tools == 66.0
    assert costs.accounting == 246.0
    assert costs.social_security == 184.0
    assert costs.website_total == 200.0
    assert costs.total == 696.0


def test_fixed_costs_for_month_adds_website_percentage_and_per_transaction_fee(db_session):
    _seed(db_session)  # R-1 (320) + R-2 (180) close in August = 500 net_paid, 2 transactions
    # _seed also adds a €25 "supplies" Expense in August, with 2 stays closing
    # in August and none in the other 5 months of the rolling window.

    costs = fixed_costs_for_month(db_session, 2026, 8)

    assert costs.website_percentage == 20.0  # 4% of 500
    assert costs.website_per_transaction == 0.5  # 2 x 0.25
    assert costs.website_total == 220.5  # 200 + 20 + 0.5
    assert costs.supplies_rate_per_stay == 12.5  # €25 / 2 stays closing within the 6-month window
    assert costs.supplies_per_stay == 25.0  # €12.5/stay x 2 stays closing this month
    assert costs.total == round(220.5 + 66.0 + 246.0 + 184.0 + 25.0, 2)


def test_supplies_cost_per_stay_rate_smooths_a_lumpy_purchase_across_the_window(db_session):
    cabin = Cabin(name="Cabin 1")
    db_session.add(cabin)
    db_session.flush()
    # One big, one-off Amazon order in August -- no supplies expenses in the
    # other 5 months of the trailing window.
    db_session.add(Expense(month=date(2026, 8, 1), category="supplies", description="Amazon order", amount=300.0))
    for m in range(3, 9):  # one stay closing each month, March through August
        db_session.add(
            Booking(external_id=f"S{m}", cabin=cabin, guest_name=f"G{m}",
                    check_in=date(2026, m, 1), check_out=date(2026, m, 3), total_price=100.0)
        )
    db_session.commit()

    rate = supplies_cost_per_stay_rate(db_session, 2026, 8)

    # €300 spread across all 6 stays in the window, not dumped entirely onto
    # August's single stay.
    assert rate == 50.0


def test_supplies_cost_per_stay_rate_is_zero_with_no_stays_in_the_window(db_session):
    assert supplies_cost_per_stay_rate(db_session, 2026, 8) == 0.0


def test_fixed_costs_only_counts_bookings_closing_in_month_not_extra_revenue(db_session):
    _seed(db_session)
    db_session.add(ExtraRevenue(month=date(2026, 8, 1), category="booking", description="", amount=1000.0))
    db_session.commit()

    costs = fixed_costs_for_month(db_session, 2026, 8)

    # Extra Revenue doesn't go through the website's payment processor, so it
    # must not affect the per-transaction/percentage website fee.
    assert costs.website_percentage == 20.0
    assert costs.website_per_transaction == 0.5


def test_financial_summary_deducts_fixed_costs_from_profit(db_session):
    _seed(db_session)
    summary = financial_summary(db_session, 2026, 8)
    assert summary.fixed_costs.total == round(220.5 + 66.0 + 246.0 + 184.0 + 25.0, 2)
    assert summary.profit == round(summary.total_revenue - summary.total_costs, 2)


def test_profit_year_to_date_sums_january_through_given_month(db_session):
    _seed(db_session)
    ytd = profit_year_to_date(db_session, 2026, 8)
    expected = round(sum(financial_summary(db_session, 2026, m).profit for m in range(1, 9)), 2)
    assert ytd == expected
    # Fixed costs are charged every month regardless of activity, so January-July
    # (no bookings) still drag the total down by their fixed costs alone.
    jan_to_july_fixed_costs = sum(fixed_costs_for_month(db_session, 2026, m).total for m in range(1, 8))
    assert ytd == round(financial_summary(db_session, 2026, 8).profit - jan_to_july_fixed_costs, 2)


def test_profit_by_month_matches_revenue_by_month_range(db_session):
    _seed(db_session)
    revenue_months = revenue_by_month(db_session)
    profit_months = profit_by_month(db_session)
    assert [(m.year, m.month) for m in profit_months] == [(m.year, m.month) for m in revenue_months]


def test_profit_by_month_values_match_financial_summary_profit(db_session):
    _seed(db_session)
    profit_months = profit_by_month(db_session)
    for m in profit_months:
        assert m.amount == financial_summary(db_session, m.year, m.month).profit


def test_profit_by_month_reflects_fixed_costs_even_on_a_slow_month(db_session):
    _seed(db_session)  # only 2 small bookings in August, 1 in September
    profit_months = profit_by_month(db_session)
    august = next(m for m in profit_months if (m.year, m.month) == (2026, 8))
    assert august.amount == financial_summary(db_session, 2026, 8).profit
    # Revenue (500) doesn't cover landowner + supply + fixed costs this small --
    # confirms fixed costs are actually landing in the monthly figure, not just
    # in the standalone fixed_costs_for_month() helper.
    assert august.amount < 0


def test_cost_breakdown_by_month_spans_six_months_ending_at_given_month(db_session):
    months = cost_breakdown_by_month(db_session, 2026, 8, count=6)
    assert [(m.year, m.month) for m in months] == [
        (2026, 3), (2026, 4), (2026, 5), (2026, 6), (2026, 7), (2026, 8),
    ]
    assert months[-1].label == "Aug 2026"


def test_cost_breakdown_by_month_shares_match_known_sources(db_session):
    _seed(db_session)  # includes a "supplies" Expense of 25.0 and real landowner costs
    db_session.add(Expense(month=date(2026, 8, 1), category="staff", description="Madalena", amount=200.0))
    db_session.add(Expense(month=date(2026, 8, 1), category="maintenance", description="AC", amount=150.0))
    db_session.commit()

    august = next(m for m in cost_breakdown_by_month(db_session, 2026, 8) if (m.year, m.month) == (2026, 8))
    by_label = {s.label: s for s in august.shares}

    summary = financial_summary(db_session, 2026, 8)
    # "Supplies" and "Social Security" are their own shares -- not this
    # month's raw Ledger amount (there is none for social security), lumped
    # into "Tech" instead.
    assert by_label.keys() == {"Landowner", "Tech", "Supplies", "Social Security", "Staff", "Maintenance"}
    assert by_label["Landowner"].amount == summary.total_landowner_costs
    assert by_label["Supplies"].amount == summary.fixed_costs.supplies_per_stay
    assert by_label["Social Security"].amount == summary.fixed_costs.social_security
    assert by_label["Tech"].amount == round(
        summary.fixed_costs.total - summary.fixed_costs.social_security - summary.fixed_costs.supplies_per_stay, 2
    )
    assert by_label["Staff"].amount == 200.0
    assert by_label["Maintenance"].amount == 150.0


def test_cost_breakdown_by_month_shares_plus_profit_equals_revenue(db_session):
    _seed(db_session)
    db_session.add(Expense(month=date(2026, 8, 1), category="other", description="misc", amount=999.0))
    db_session.commit()
    for m in cost_breakdown_by_month(db_session, 2026, 8):
        assert round(sum(s.amount for s in m.shares) + m.profit, 2) == round(m.revenue, 2)


def test_cost_breakdown_profit_always_matches_real_financial_summary_profit(db_session):
    _seed(db_session)
    db_session.add(Expense(month=date(2026, 8, 1), category="other", description="misc", amount=999.0))
    db_session.add(Expense(month=date(2026, 8, 1), category="custom_bucket", description="x", amount=40.0))
    db_session.commit()

    august = next(m for m in cost_breakdown_by_month(db_session, 2026, 8) if (m.year, m.month) == (2026, 8))
    summary = financial_summary(db_session, 2026, 8)

    # Every Expense category (including "Other" and an ad-hoc custom one) is
    # broken out as its own share, so nothing is hidden -- the chart's profit
    # is exactly the same figure shown on the Dashboard/Monthly pages. Supplies
    # shows the smoothed rolling-average share, not the raw "supplies" Expense.
    assert {"Landowner", "Tech", "Supplies", "Other", "Custom_Bucket"} <= {s.label for s in august.shares}
    assert august.profit == summary.profit


def test_cost_breakdown_assigns_a_color_to_every_share_including_unknown_categories(db_session):
    _seed(db_session)
    db_session.add(Expense(month=date(2026, 8, 1), category="weird_new_category", description="x", amount=10.0))
    db_session.commit()

    august = next(m for m in cost_breakdown_by_month(db_session, 2026, 8) if (m.year, m.month) == (2026, 8))
    for share in august.shares:
        assert share.color


def test_occupancy_by_cabin_and_month_spans_three_before_and_three_after(db_session):
    _seed(db_session)
    months = occupancy_by_cabin_and_month(db_session, 2026, 8, months_before=3, months_after=3)
    assert [(m.year, m.month) for m in months] == [
        (2026, 6), (2026, 7), (2026, 8), (2026, 9), (2026, 10), (2026, 11),
    ]


def test_occupancy_by_cabin_and_month_computes_rate_per_cabin(db_session):
    cabin1, cabin2, _ = _seed(db_session)
    months = occupancy_by_cabin_and_month(db_session, 2026, 8, months_before=1, months_after=0)
    august = months[0]
    rates = {c.cabin_name: c.rate for c in august.cabins}

    # Cabin 1: R-1 (Aug1-4, 3 nights) + R-3's Aug30-31 portion (2 nights) = 5 / 31 days
    assert round(rates["Cabin 1"], 4) == round(5 / 31, 4)
    # Cabin 2: R-2 (Aug3-5, 2 nights) / 31 days
    assert round(rates["Cabin 2"], 4) == round(2 / 31, 4)


def test_occupancy_by_cabin_and_month_uses_the_same_colors_as_the_calendar(db_session):
    from app.calendar_view import cabin_colors

    _seed(db_session)  # Cabin 1 / Cabin 2 -- not named Olivia/Santiago, so palette-assigned
    months = occupancy_by_cabin_and_month(db_session, 2026, 8, months_before=1, months_after=0)
    expected_colors = cabin_colors(db_session)
    for cabin_rate in months[0].cabins:
        cabin = db_session.query(Cabin).filter(Cabin.name == cabin_rate.cabin_name).first()
        assert cabin_rate.color == expected_colors[cabin.id]


def test_landowner_justification_lists_every_individual_night_and_cleaning_date(db_session):
    _seed(db_session)
    august = landowner_justification(db_session, 2026, 8)
    by_cabin = {c.cabin_name: c for c in august.by_cabin}

    # Cabin 1: R-1 (Aug1-4, guest A) contributes nights Aug1-3, plus R-3's
    # Aug30-31 portion (guest C) -- 5 individual night dates, sorted.
    cabin1_nights = [(n.date, n.guest_name) for n in by_cabin["Cabin 1"].nights]
    assert cabin1_nights == [
        (date(2026, 8, 1), "A"), (date(2026, 8, 2), "A"), (date(2026, 8, 3), "A"),
        (date(2026, 8, 30), "C"), (date(2026, 8, 31), "C"),
    ]
    # Only R-1 checks out in August for Cabin 1 -- R-3 checks out in September.
    assert [(c.date, c.guest_name) for c in by_cabin["Cabin 1"].cleanings] == [(date(2026, 8, 4), "A")]

    # Cabin 2: R-2 (Aug3-5, guest B) -- 2 nights, 1 cleaning.
    cabin2_nights = [(n.date, n.guest_name) for n in by_cabin["Cabin 2"].nights]
    assert cabin2_nights == [(date(2026, 8, 3), "B"), (date(2026, 8, 4), "B")]
    assert [(c.date, c.guest_name) for c in by_cabin["Cabin 2"].cleanings] == [(date(2026, 8, 5), "B")]


def test_landowner_justification_september_only_has_the_cross_month_stay(db_session):
    _seed(db_session)
    september = landowner_justification(db_session, 2026, 9)
    by_cabin = {c.cabin_name: c for c in september.by_cabin}

    assert "Cabin 2" not in by_cabin  # no September activity at all for Cabin 2
    assert [(n.date, n.guest_name) for n in by_cabin["Cabin 1"].nights] == [(date(2026, 9, 1), "C")]
    assert [(c.date, c.guest_name) for c in by_cabin["Cabin 1"].cleanings] == [(date(2026, 9, 2), "C")]


def test_landowner_justification_cleaning_amount_matches_fee_calculation(db_session):
    _seed(db_session)
    august = landowner_justification(db_session, 2026, 8)
    cabin1 = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")
    assert cabin1.cleanings[0].amount in (33.0, 40.0)  # standard or PT-holiday rate


def test_landowner_statement_bills_the_overridden_cabin_not_the_synced_one(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1 = next(b for b in bookings if b.external_id == "R-1")
    r1.cabin_override_id = cabin2.id
    db_session.commit()

    august = landowner_statement(db_session, 2026, 8)
    cabin1_entry = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")
    cabin2_entry = next(c for c in august.by_cabin if c.cabin_name == "Cabin 2")

    # R-1 (3 nights, 1 cleaning) moves entirely to Cabin 2; only R-3's 2 August
    # nights remain under Cabin 1, with no cleaning (it checks out in September).
    assert cabin1_entry.nights == 2
    assert cabin1_entry.cleanings == 0
    assert cabin2_entry.nights == 3 + 2  # R-1's 3 nights now attributed to Cabin 2, plus R-2's own 2
    assert cabin2_entry.cleanings == 2  # both R-1 and R-2 now bill their cleaning under Cabin 2


def test_landowner_statement_excludes_a_no_show_from_both_land_and_cleaning_fee(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1 = next(b for b in bookings if b.external_id == "R-1")
    r1.skip_cleaning_fee = True
    db_session.commit()

    august = landowner_statement(db_session, 2026, 8)
    cabin1_entry = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")

    assert cabin1_entry.cleanings == 0
    assert cabin1_entry.cleaning_total == 0.0
    # R-1's 3 nights are excluded (no-show, cabin never used) -- only R-3's 2
    # August nights remain, and its own land fee is 0.
    assert cabin1_entry.nights == 2
    assert cabin1_entry.overnight_total == round(2 * 19.8, 2)


def test_landowner_justification_excludes_a_no_shows_nights(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1 = next(b for b in bookings if b.external_id == "R-1")
    r1.skip_cleaning_fee = True
    db_session.commit()

    august = landowner_justification(db_session, 2026, 8)
    cabin1_entry = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")

    # Only R-3's Aug30-31 nights remain -- R-1's (guest A) are excluded entirely.
    assert [(n.date, n.guest_name) for n in cabin1_entry.nights] == [
        (date(2026, 8, 30), "C"), (date(2026, 8, 31), "C"),
    ]
    assert cabin1_entry.cleanings == []


def test_landowner_statement_bills_fewer_nights_when_checkout_is_overridden(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1 = next(b for b in bookings if b.external_id == "R-1")  # Aug 1 -> Aug 4, 3 nights
    r1.check_out_override = date(2026, 8, 2)  # guest actually left after 1 night
    db_session.commit()

    august = landowner_statement(db_session, 2026, 8)
    cabin1_entry = next(c for c in august.by_cabin if c.cabin_name == "Cabin 1")

    # R-1 now contributes 1 night instead of 3, plus R-3's 2 August nights = 3.
    assert cabin1_entry.nights == 3
    # The cleaning is still billed (checkout month unchanged), just on the earlier date.
    assert cabin1_entry.cleanings == 1


def test_landowner_justification_uses_the_overridden_cabin_and_checkout_date(db_session):
    cabin1, cabin2, bookings = _seed(db_session)
    r1 = next(b for b in bookings if b.external_id == "R-1")
    r1.cabin_override_id = cabin2.id
    r1.check_out_override = date(2026, 8, 2)
    db_session.commit()

    august = landowner_justification(db_session, 2026, 8)
    by_cabin = {c.cabin_name: c for c in august.by_cabin}

    assert [(n.date, n.guest_name) for n in by_cabin["Cabin 2"].nights if n.guest_name == "A"] == [
        (date(2026, 8, 1), "A")
    ]
    assert [(c.date, c.guest_name) for c in by_cabin["Cabin 2"].cleanings if c.guest_name == "A"] == [
        (date(2026, 8, 2), "A")
    ]


def test_pnl_rows_for_month_only_includes_bookings_closing_that_month(db_session):
    _seed(db_session)  # R-1, R-2 close in August; R-3 closes in September

    rows = pnl_rows_for_month(db_session, 2026, 8)

    assert {r.external_id for r in rows} == {"R-1", "R-2"}


def test_pnl_rows_for_month_computes_revenue_minus_land_and_cleaning_fee(db_session):
    _seed(db_session)

    rows = pnl_rows_for_month(db_session, 2026, 8)
    r1 = next(r for r in rows if r.external_id == "R-1")

    assert r1.guest_name == "A"
    assert r1.cabin_name == "Cabin 1"
    assert r1.check_out == date(2026, 8, 4)
    assert r1.revenue == 320
    assert r1.land_fee == round(3 * 19.8, 2)
    assert r1.cleaning_fee == 33.0
    assert r1.net == round(320 - 3 * 19.8 - 33.0, 2)


def test_pnl_rows_for_month_empty_when_nothing_closes(db_session):
    assert pnl_rows_for_month(db_session, 2026, 1) == []


def test_pnl_rows_net_reconciles_with_financial_summary_profit_without_cross_month_stays(db_session):
    cabin = Cabin(name="Cabin 1")
    db_session.add(cabin)
    db_session.flush()
    db_session.add(
        Booking(external_id="R-1", cabin=cabin, guest_name="A",
                check_in=date(2026, 8, 1), check_out=date(2026, 8, 4), total_price=320)
    )
    db_session.commit()

    rows = pnl_rows_for_month(db_session, 2026, 8)
    bookings_net = round(sum(r.net for r in rows), 2)
    summary = financial_summary(db_session, 2026, 8)

    # With no stay crossing a month boundary, the per-booking net rolls up
    # exactly to the official Profit figure once the non-booking P&L lines
    # (extra revenue, other costs, fixed costs) are added back in.
    computed_total = round(
        bookings_net + summary.extra_revenue - summary.total_other_costs - summary.fixed_costs.total, 2
    )
    assert computed_total == summary.profit


def test_cumulative_profit_through_starts_from_earliest_activity_not_january(db_session):
    _seed(db_session)  # earliest activity is August 2026, not January

    cumulative = cumulative_profit_through(db_session, 2026, 9)

    expected = round(
        financial_summary(db_session, 2026, 8).profit + financial_summary(db_session, 2026, 9).profit, 2
    )
    assert cumulative == expected

    # profit_year_to_date sums January through September -- six extra months
    # of fixed costs with zero activity -- so it's necessarily lower.
    ytd = profit_year_to_date(db_session, 2026, 9)
    assert cumulative > ytd


def test_cumulative_profit_through_with_no_data_defaults_to_the_current_month_only(db_session):
    today = date.today()
    cumulative = cumulative_profit_through(db_session, today.year, today.month)
    assert cumulative == financial_summary(db_session, today.year, today.month).profit


def test_weekday_weekend_occupancy_splits_nights_by_day_of_week(db_session):
    cabin = Cabin(name="Olivia")
    other = Cabin(name="Santiago")
    db_session.add_all([cabin, other])
    db_session.flush()
    # Aug 1 2026 (Sat) -> Aug 6 2026 (Thu): nights are Sat, Sun, Mon, Tue, Wed
    # -- 2 weekend nights (Sat, Sun) + 3 weekday nights (Mon, Tue, Wed).
    db_session.add(
        Booking(
            external_id="R-1", cabin=cabin, guest_name="Guest",
            check_in=date(2026, 8, 1), check_out=date(2026, 8, 6), total_price=500,
        )
    )
    db_session.commit()

    months = weekday_weekend_occupancy_by_month(db_session, 2026, 8, count=1)
    august = months[0]

    # August 2026 has 14 Fri/Sat/Sun calendar days and 17 Mon-Thu days, x 2 cabins.
    assert august.weekend_rate == round(2 / (14 * 2), 4)
    assert august.weekday_rate == round(3 / (17 * 2), 4)


def test_weekday_weekend_occupancy_excludes_cancelled_bookings(db_session):
    cabin = Cabin(name="Olivia")
    db_session.add(cabin)
    db_session.flush()
    db_session.add(
        Booking(
            external_id="R-1", cabin=cabin, guest_name="Guest", status="cancelled",
            check_in=date(2026, 8, 1), check_out=date(2026, 8, 6), total_price=500,
        )
    )
    db_session.commit()

    august = weekday_weekend_occupancy_by_month(db_session, 2026, 8, count=1)[0]
    assert august.weekend_rate == 0.0
    assert august.weekday_rate == 0.0


def test_weekday_weekend_occupancy_respects_cabin_active_since(db_session):
    cabin = Cabin(name="Santiago", active_since=date(2025, 9, 1))
    db_session.add(cabin)
    db_session.commit()

    months = weekday_weekend_occupancy_by_month(db_session, 2025, 8, count=1)
    # The cabin wasn't active yet in August 2025 -- no nights available at all.
    assert months[0].weekday_rate == 0.0
    assert months[0].weekend_rate == 0.0


def test_revenue_by_stay_type_and_month_splits_by_checkin_weekday(db_session):
    cabin = Cabin(name="Olivia")
    db_session.add(cabin)
    db_session.flush()
    db_session.add_all(
        [
            # Check-in Friday 2026-07-31 -> the weekend package.
            Booking(external_id="R-WEEKEND", cabin=cabin, guest_name="A",
                    check_in=date(2026, 7, 31), check_out=date(2026, 8, 3), total_price=490, status="completed"),
            # Check-in Monday 2026-08-03 -> a weekday package.
            Booking(external_id="R-WEEKDAY", cabin=cabin, guest_name="B",
                    check_in=date(2026, 8, 3), check_out=date(2026, 8, 5), total_price=278, status="completed"),
        ]
    )
    db_session.commit()

    weekday_rev, weekend_rev = revenue_by_stay_type_and_month(db_session, 2026, 8)

    assert weekend_rev == 490.0
    assert weekday_rev == 278.0
    summary = financial_summary(db_session, 2026, 8)
    assert round(weekday_rev + weekend_rev, 2) == round(summary.booking_revenue, 2)


def test_weekday_weekend_occupancy_covers_the_requested_number_of_months(db_session):
    months = weekday_weekend_occupancy_by_month(db_session, 2026, 8, count=12)
    assert [(m.year, m.month) for m in months] == [
        (2025, 9), (2025, 10), (2025, 11), (2025, 12),
        (2026, 1), (2026, 2), (2026, 3), (2026, 4),
        (2026, 5), (2026, 6), (2026, 7), (2026, 8),
    ]
