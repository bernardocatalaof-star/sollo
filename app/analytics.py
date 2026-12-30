"""Monthly close-out: landowner payout + revenue/cost/occupancy/profit summary.

Attribution rules:
  - Revenue is booked to the calendar month of a stay's CHECK-OUT date -- that's
    when the platform/sheet records the payment as settled.
  - Land (overnight) fee is split across calendar months by nights actually slept
    in each one -- a stay spanning a month boundary owes part of its land fee to
    each month, matching a night-by-night occupancy log.
  - Cleaning fee is booked entirely to the calendar month of CHECK-OUT, since
    that's when the clean (and the charge) actually happens.
  - Supplies cost (a Ledger expense category) is smoothed into a trailing
    rolling average per stay rather than expensed in full the month it was
    purchased, since real purchases arrive in lumpy, irregular batches -- see
    FixedCosts and supplies_cost_per_stay_rate.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session, joinedload

from app.config import settings
from app.fees import calculate_booking_fees
from app.models import Booking, Cabin, Expense, ExtraRevenue


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    days_in_month = calendar.monthrange(year, month)[1]
    end = date(year, month, days_in_month)
    return start, end


def _available_days_in_month(cabin: Cabin, year: int, month: int) -> int:
    """How many days of this month count towards the occupancy denominator for
    `cabin` -- the whole month, unless the cabin's active_since (when it
    actually became bookable, e.g. Santiago only from Sep 2025) falls inside
    or after it, in which case only the days from then on count. A cabin
    with no active_since set (unknown launch date) is always fully available."""
    start, end = _month_bounds(year, month)
    if cabin.active_since and cabin.active_since > end:
        return 0
    if cabin.active_since and cabin.active_since > start:
        start = cabin.active_since
    return (end - start).days + 1


def _effective_check_out_col():
    """SQL-side equivalent of Booking.effective_check_out, for use in query
    filters where a Python property can't be evaluated."""
    return func.coalesce(Booking.check_out_override, Booking.check_out)


def bookings_closing_in_month(db: Session, year: int, month: int) -> list[Booking]:
    start, end = _month_bounds(year, month)
    effective_check_out = _effective_check_out_col()
    return (
        db.query(Booking)
        .options(joinedload(Booking.cabin), joinedload(Booking.cabin_override))
        .filter(effective_check_out >= start, effective_check_out <= end)
        .order_by(effective_check_out)
        .all()
    )


def revenue_by_stay_type_and_month(db: Session, year: int, month: int) -> tuple[float, float]:
    """Booking revenue closing this month (same bookings and amounts as
    financial_summary.booking_revenue), split into the weekday package vs the
    Friday-Monday weekend package -- identified by the stay's check-in day of
    week, since the business only ever checks guests in on Monday, Wednesday
    or Friday, and Friday is the one weekend check-in day."""
    weekday_total = 0.0
    weekend_total = 0.0
    for booking in bookings_closing_in_month(db, year, month):
        if booking.check_in.weekday() == 4:  # Friday
            weekend_total += booking.total_price
        else:
            weekday_total += booking.total_price
    return round(weekday_total, 2), round(weekend_total, 2)


def _nights_in_month(db: Session, year: int, month: int) -> list[tuple[Booking, int]]:
    """Bookings overlapping the month that actually occupied the cabin, paired
    with how many of their nights fall inside it. A night "belongs" to the
    month its start date falls in, so the overlap window uses an EXCLUSIVE end
    (first day of next month). Excludes cancellations -- a no-show still
    counts (the slot was blocked and nobody else could book it, the guest
    just never showed up), but a cancelled stay never happened at all, so it
    counts for nothing, same as any other unbooked night."""
    start, _ = _month_bounds(year, month)
    next_month_start = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    effective_check_out = _effective_check_out_col()

    overlapping = (
        db.query(Booking)
        .options(joinedload(Booking.cabin), joinedload(Booking.cabin_override))
        .filter(Booking.check_in < next_month_start, effective_check_out > start)
        .all()
    )
    result = []
    for booking in overlapping:
        if booking.is_cancelled:
            continue
        overlap_start = max(booking.check_in, start)
        overlap_end = min(booking.effective_check_out, next_month_start)
        nights = max((overlap_end - overlap_start).days, 0)
        if nights:
            result.append((booking, nights))
    return result


@dataclass
class CabinOwed:
    cabin_name: str
    nights: int = 0
    cleanings: int = 0
    overnight_total: float = 0.0
    cleaning_total: float = 0.0

    @property
    def total_owed(self) -> float:
        return round(self.overnight_total + self.cleaning_total, 2)


@dataclass
class LandownerStatement:
    year: int
    month: int
    by_cabin: list[CabinOwed] = field(default_factory=list)

    @property
    def total_owed(self) -> float:
        return round(sum(c.total_owed for c in self.by_cabin), 2)


def landowner_statement(db: Session, year: int, month: int) -> LandownerStatement:
    by_cabin: dict[str, CabinOwed] = {}

    # Land (overnight) fee: nights actually slept in THIS calendar month. A
    # no-show or cancelled booking never actually used the cabin, so it owes
    # no land fee either -- only its revenue still counts (elsewhere).
    for booking, nights_in_month in _nights_in_month(db, year, month):
        if booking.skip_landowner_fees:
            continue
        cabin_name = booking.effective_cabin.name
        entry = by_cabin.setdefault(cabin_name, CabinOwed(cabin_name=cabin_name))
        entry.nights += nights_in_month
        entry.overnight_total = round(
            entry.overnight_total + nights_in_month * settings.overnight_fee_per_night, 2
        )

    # Cleaning fee: one per stay, charged when the clean happens -- the calendar
    # month containing check-out. A no-show or cancelled booking never got
    # cleaned, so it doesn't count as a cleaning at all.
    for booking in bookings_closing_in_month(db, year, month):
        if booking.skip_landowner_fees:
            continue
        fees = calculate_booking_fees(booking)
        cabin_name = booking.effective_cabin.name
        entry = by_cabin.setdefault(cabin_name, CabinOwed(cabin_name=cabin_name))
        entry.cleanings += 1
        entry.cleaning_total = round(entry.cleaning_total + fees.cleaning_fee, 2)

    return LandownerStatement(year=year, month=month, by_cabin=sorted(by_cabin.values(), key=lambda c: c.cabin_name))


@dataclass
class CleaningEntry:
    date: date
    guest_name: str
    amount: float


@dataclass
class NightEntry:
    date: date
    guest_name: str


@dataclass
class CabinJustification:
    cabin_name: str
    cleanings: list[CleaningEntry] = field(default_factory=list)
    nights: list[NightEntry] = field(default_factory=list)


@dataclass
class LandownerJustification:
    year: int
    month: int
    by_cabin: list[CabinJustification] = field(default_factory=list)


def landowner_justification(db: Session, year: int, month: int) -> LandownerJustification:
    """Day-by-day backup for the landowner statement: every individual cleaning
    date and every individual night-slept date this month, per cabin -- so a
    specific charge can be pointed at a specific guest/date if questioned."""
    by_cabin: dict[str, CabinJustification] = {}

    for booking, nights_in_month in _nights_in_month(db, year, month):
        if booking.skip_landowner_fees:
            continue
        cabin_name = booking.effective_cabin.name
        entry = by_cabin.setdefault(cabin_name, CabinJustification(cabin_name=cabin_name))
        month_start, _ = _month_bounds(year, month)
        next_month_start = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        overlap_start = max(booking.check_in, month_start)
        overlap_end = min(booking.effective_check_out, next_month_start)
        d = overlap_start
        while d < overlap_end:
            entry.nights.append(NightEntry(date=d, guest_name=booking.guest_name))
            d += timedelta(days=1)

    for booking in bookings_closing_in_month(db, year, month):
        if booking.skip_landowner_fees:
            continue
        fees = calculate_booking_fees(booking)
        cabin_name = booking.effective_cabin.name
        entry = by_cabin.setdefault(cabin_name, CabinJustification(cabin_name=cabin_name))
        entry.cleanings.append(
            CleaningEntry(date=booking.effective_check_out, guest_name=booking.guest_name, amount=fees.cleaning_fee)
        )

    for entry in by_cabin.values():
        entry.nights.sort(key=lambda n: n.date)
        entry.cleanings.sort(key=lambda c: c.date)

    return LandownerJustification(
        year=year, month=month, by_cabin=sorted(by_cabin.values(), key=lambda c: c.cabin_name)
    )


def supplies_cost_per_stay_rate(db: Session, year: int, month: int) -> float:
    """Average €/stay cost of "supplies" Ledger expenses, over a trailing window
    of settings.supplies_rolling_window_months (ending at and including this
    month). Supplies are bought in irregular, lumpy batches -- one Amazon order
    can cover several months -- so expensing each purchase in full the month it
    happens would make that one month look artificially bad and the following
    ones artificially good. Averaging actual spend against actual stays over a
    longer window smooths that out into a steady per-stay estimate."""
    window = settings.supplies_rolling_window_months
    total_amount = 0.0
    total_stays = 0
    for i in range(-(window - 1), 1):
        y, m = _shift_month(year, month, i)
        month_start, _ = _month_bounds(y, m)
        total_amount += sum(
            e.amount
            for e in db.query(Expense).filter(Expense.month == month_start, Expense.category == "supplies").all()
        )
        total_stays += len(bookings_closing_in_month(db, y, m))
    return total_amount / total_stays if total_stays else 0.0


@dataclass
class FixedCosts:
    """Recurring monthly operating costs, deducted from Profit alongside the
    landowner costs. Website costs mirror a typical payment processor: a flat
    monthly fee plus a percentage + flat fee per transaction, charged on
    bookings synced from the Sheet (not manual Extra Revenue entries),
    attributed to the same month as Revenue (checkout). Supplies is a rolling
    per-stay average (see supplies_cost_per_stay_rate) applied to stays
    closing this month, rather than the raw Ledger "supplies" expenses for
    this month specifically -- those are excluded from FinancialSummary's
    other costs to avoid double-counting (see financial_summary)."""

    website_fixed: float = 0.0
    website_percentage: float = 0.0
    website_per_transaction: float = 0.0
    tech_tools: float = 0.0
    accounting: float = 0.0
    social_security: float = 0.0
    supplies_rate_per_stay: float = 0.0  # informational: the €/stay rate applied this month
    supplies_per_stay: float = 0.0  # supplies_rate_per_stay x stays closing this month

    @property
    def website_total(self) -> float:
        return round(self.website_fixed + self.website_percentage + self.website_per_transaction, 2)

    @property
    def total(self) -> float:
        return round(
            self.website_total + self.tech_tools + self.accounting + self.social_security + self.supplies_per_stay, 2
        )


def fixed_costs_for_month(db: Session, year: int, month: int) -> FixedCosts:
    closing_bookings = bookings_closing_in_month(db, year, month)
    net_paid_total = sum(b.total_price for b in closing_bookings)
    supplies_rate = supplies_cost_per_stay_rate(db, year, month)

    return FixedCosts(
        website_fixed=settings.website_fixed_fee,
        website_percentage=round(net_paid_total * settings.website_percentage_fee, 2),
        website_per_transaction=round(len(closing_bookings) * settings.website_per_transaction_fee, 2),
        tech_tools=settings.tech_tools_fee,
        accounting=settings.accounting_fee,
        social_security=settings.social_security_fee,
        supplies_rate_per_stay=round(supplies_rate, 2),
        supplies_per_stay=round(len(closing_bookings) * supplies_rate, 2),
    )


@dataclass
class FinancialSummary:
    year: int
    month: int
    booking_revenue: float = 0.0
    extra_revenue: float = 0.0
    total_landowner_costs: float = 0.0
    total_other_costs: float = 0.0  # Ledger expenses excluding "supplies" -- see fixed_costs for that
    fixed_costs: FixedCosts = field(default_factory=FixedCosts)
    stays_closed: int = 0
    nights_occupied: int = 0
    nights_available: int = 0
    flagged_stays: int = 0

    @property
    def total_revenue(self) -> float:
        return round(self.booking_revenue + self.extra_revenue, 2)

    @property
    def total_costs(self) -> float:
        return round(self.total_landowner_costs + self.total_other_costs + self.fixed_costs.total, 2)

    @property
    def profit(self) -> float:
        return round(self.total_revenue - self.total_costs, 2)

    @property
    def occupancy_rate(self) -> float:
        if self.nights_available == 0:
            return 0.0
        return round(self.nights_occupied / self.nights_available, 4)


def financial_summary(db: Session, year: int, month: int) -> FinancialSummary:
    start, _ = _month_bounds(year, month)
    summary = FinancialSummary(year=year, month=month)

    closing_bookings = bookings_closing_in_month(db, year, month)
    summary.stays_closed = len(closing_bookings)
    summary.booking_revenue = round(sum(b.total_price for b in closing_bookings), 2)
    summary.flagged_stays = sum(1 for b in closing_bookings if b.flags)

    extra_revenue_entries = db.query(ExtraRevenue).filter(ExtraRevenue.month == start).all()
    summary.extra_revenue = round(sum(e.amount for e in extra_revenue_entries), 2)

    statement = landowner_statement(db, year, month)
    summary.total_landowner_costs = statement.total_owed

    # "supplies" Ledger expenses are excluded here -- they're smoothed into
    # fixed_costs.supplies_per_stay via a rolling average instead of being
    # expensed in full the month they were purchased (see FixedCosts).
    other_expenses = db.query(Expense).filter(Expense.month == start, Expense.category != "supplies").all()
    summary.total_other_costs = round(sum(e.amount for e in other_expenses), 2)

    summary.fixed_costs = fixed_costs_for_month(db, year, month)

    summary.nights_occupied = sum(nights for _, nights in _nights_in_month(db, year, month))
    summary.nights_available = sum(
        _available_days_in_month(cabin, year, month) for cabin in db.query(Cabin).all()
    )

    return summary


def profit_year_to_date(db: Session, year: int, month: int) -> float:
    """Sum of each month's Profit from January through `month` of `year`."""
    return round(sum(financial_summary(db, year, m).profit for m in range(1, month + 1)), 2)


def cumulative_profit_through(db: Session, year: int, month: int) -> float:
    """Running total of Profit from the earliest month with any activity
    through year/month (inclusive) -- unlike profit_year_to_date, this never
    resets at a year boundary, for a true since-inception P&L view."""
    (start_year, start_month), _ = _activity_month_range(db)
    total = 0.0
    y, m = start_year, start_month
    while (y, m) <= (year, month):
        total += financial_summary(db, y, m).profit
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return round(total, 2)


@dataclass
class BookingPnLRow:
    booking_id: int
    external_id: str
    guest_name: str
    cabin_name: str
    check_out: date
    revenue: float
    land_fee: float
    cleaning_fee: float

    @property
    def net(self) -> float:
        return round(self.revenue - self.land_fee - self.cleaning_fee, 2)


def pnl_rows_for_month(db: Session, year: int, month: int) -> list[BookingPnLRow]:
    """Per-booking P&L contribution for bookings closing this month: Revenue
    (already status-aware -- completed/pending/cancelled each use their own
    column, see _resolve_total_price in sheets_sync.py) minus that stay's OWN
    land and cleaning fee. Uses the whole-stay fee (BookingFees), not the
    month-split land fee landowner_statement uses for a stay spanning a month
    boundary -- each booking appears exactly once here, attributed fully to
    its checkout month, so for a rare cross-month stay the bookings subtotal
    on the P&L page can differ slightly from the landowner statement's split
    total (see the page's reconciliation line)."""
    rows = []
    for booking in bookings_closing_in_month(db, year, month):
        fees = calculate_booking_fees(booking)
        rows.append(
            BookingPnLRow(
                booking_id=booking.id,
                external_id=booking.external_id,
                guest_name=booking.guest_name or "Guest",
                cabin_name=booking.effective_cabin.name,
                check_out=booking.effective_check_out,
                revenue=booking.total_price,
                land_fee=fees.overnight_fee,
                cleaning_fee=fees.cleaning_fee,
            )
        )
    return rows


@dataclass
class SalesSummary:
    year: int
    month: int
    total_amount: float = 0.0
    count: int = 0


def sales_in_month(db: Session, year: int, month: int) -> SalesSummary:
    """Bookings actually MADE (reservation date, not check-in/check-out) this
    month -- a different question from Revenue, which is booked to the
    checkout month regardless of when the reservation happened."""
    start, end = _month_bounds(year, month)
    bookings = (
        db.query(Booking)
        .filter(Booking.booked_at.isnot(None), Booking.booked_at >= start, Booking.booked_at <= end)
        .all()
    )
    return SalesSummary(
        year=year,
        month=month,
        total_amount=round(sum(b.total_price for b in bookings), 2),
        count=len(bookings),
    )


def _activity_month_range(db: Session) -> tuple[tuple[int, int], tuple[int, int]]:
    """(start_year, start_month), (end_year, end_month) spanning every month with
    any booking or Extra Revenue activity -- from the earliest entry on record
    through the latest, which naturally includes future months for stays already
    booked ahead. Falls back to just the current month when there's no data yet."""
    effective_check_out = _effective_check_out_col()
    min_checkout = db.query(func.min(effective_check_out)).scalar()
    max_checkout = db.query(func.max(effective_check_out)).scalar()
    min_extra = db.query(func.min(ExtraRevenue.month)).scalar()
    max_extra = db.query(func.max(ExtraRevenue.month)).scalar()

    starts = [d for d in (min_checkout, min_extra) if d]
    ends = [d for d in (max_checkout, max_extra) if d]

    if not starts:
        today = date.today()
        return (today.year, today.month), (today.year, today.month)

    start, end = min(starts), max(ends)
    return (start.year, start.month), (end.year, end.month)


@dataclass
class MonthRevenue:
    year: int
    month: int
    label: str
    amount: float


def revenue_by_month(db: Session) -> list[MonthRevenue]:
    """Revenue (bookings + extra) for every month with any activity."""
    (start_year, start_month), (end_year, end_month) = _activity_month_range(db)

    results = []
    y, m = start_year, start_month
    while (y, m) <= (end_year, end_month):
        month_start, _ = _month_bounds(y, m)
        booking_revenue = sum(b.total_price for b in bookings_closing_in_month(db, y, m))
        extra_revenue = sum(
            e.amount for e in db.query(ExtraRevenue).filter(ExtraRevenue.month == month_start).all()
        )
        results.append(
            MonthRevenue(
                year=y, month=m, label=date(y, m, 1).strftime("%b %Y"),
                amount=round(booking_revenue + extra_revenue, 2),
            )
        )
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return results


@dataclass
class MonthProfit:
    year: int
    month: int
    label: str
    amount: float


def profit_by_month(db: Session) -> list[MonthProfit]:
    """Profit (Revenue minus all costs, including fixed monthly costs) for every
    month with any activity -- same range as revenue_by_month. Since fixed costs
    apply every month regardless of bookings, a month with no activity still
    shows up as a loss equal to that month's fixed costs."""
    (start_year, start_month), (end_year, end_month) = _activity_month_range(db)

    results = []
    y, m = start_year, start_month
    while (y, m) <= (end_year, end_month):
        profit = financial_summary(db, y, m).profit
        results.append(MonthProfit(year=y, month=m, label=date(y, m, 1).strftime("%b %Y"), amount=profit))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return results


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, total % 12 + 1


_COST_SHARE_COLORS = {
    "Landowner": "#4f8cff",
    "Tech": "#3ac1c9",
    "Supplies": "#e8b339",
    "Social Security": "#d4a373",
    "Maintenance": "#a97ff0",
    "Staff": "#f0955d",
    "Other": "#8d99ae",
}
_COST_SHARE_FALLBACK_PALETTE = ["#3ecf8e", "#c774e8", "#6ad1e3", "#ef5a5a"]


@dataclass
class CostShare:
    label: str
    amount: float
    color: str
    pct: float  # percentage of that month's Revenue -- can push the stack past
    # 100% in a loss month, since costs aren't capped to what Revenue can cover


@dataclass
class MonthCostBreakdown:
    year: int
    month: int
    label: str
    revenue: float
    shares: list[CostShare]  # every cost category that reduces Profit
    profit: float  # revenue minus the shares above -- always exact, can be negative
    profit_pct: float


def cost_breakdown_by_month(db: Session, year: int, month: int, count: int = 6) -> list[MonthCostBreakdown]:
    """Last `count` months (ending at year/month): each month's Revenue split into
    every cost category that reduces Profit, plus Profit itself, as percentages
    that always add up to exactly 100% -- Landowner, Tech (website + tech tools
    + accounting), Social Security and Supplies (the rolling per-stay average)
    come from the automatic calculations; every OTHER category is whatever
    Ledger Expense categories actually have entries that month (Maintenance,
    Staff, Other, or any custom category -- the raw "supplies" Expense entries
    themselves are excluded here, since the Supplies share above already
    reflects the smoothed rolling average, not the lumpy raw purchases), so
    nothing is silently left out or double-counted."""
    fallback_idx = 0
    fallback_colors: dict[str, str] = {}

    def _color_for(label: str) -> str:
        nonlocal fallback_idx
        if label in _COST_SHARE_COLORS:
            return _COST_SHARE_COLORS[label]
        if label not in fallback_colors:
            fallback_colors[label] = _COST_SHARE_FALLBACK_PALETTE[fallback_idx % len(_COST_SHARE_FALLBACK_PALETTE)]
            fallback_idx += 1
        return fallback_colors[label]

    results = []
    for i in range(-(count - 1), 1):
        y, m = _shift_month(year, month, i)
        summary = financial_summary(db, y, m)
        month_start, _ = _month_bounds(y, m)
        revenue = summary.total_revenue

        category_totals: dict[str, float] = {}
        for expense in db.query(Expense).filter(Expense.month == month_start).all():
            if expense.category == "supplies":
                continue  # shown via the smoothed Supplies share below instead
            label = expense.category.title()
            category_totals[label] = category_totals.get(label, 0.0) + expense.amount

        amounts = {
            "Landowner": summary.total_landowner_costs,
            "Tech": round(
                summary.fixed_costs.total - summary.fixed_costs.social_security - summary.fixed_costs.supplies_per_stay,
                2,
            ),
            "Social Security": summary.fixed_costs.social_security,
            "Supplies": summary.fixed_costs.supplies_per_stay,
        }
        for label, total in sorted(category_totals.items()):
            amounts[label] = round(total, 2)

        def _pct(amount: float) -> float:
            return round(amount / revenue * 100, 1) if revenue else 0.0

        shares = [
            CostShare(label=label, amount=amount, color=_color_for(label), pct=_pct(amount))
            for label, amount in amounts.items()
        ]
        # By construction (landowner + every Expense category + fixed costs are
        # exactly the terms financial_summary() subtracts from Revenue), this
        # always equals the real Profit shown elsewhere -- not a separate figure.
        profit = summary.profit

        results.append(
            MonthCostBreakdown(
                year=y, month=m, label=date(y, m, 1).strftime("%b %Y"),
                revenue=revenue, shares=shares, profit=profit, profit_pct=_pct(profit),
            )
        )
    return results


@dataclass
class CabinRate:
    cabin_name: str
    color: str
    rate: float


@dataclass
class MonthCabinOccupancy:
    year: int
    month: int
    label: str
    cabins: list[CabinRate]


def occupancy_by_cabin_and_month(
    db: Session, year: int, month: int, months_before: int = 3, months_after: int = 3
) -> list[MonthCabinOccupancy]:
    """Per-cabin occupancy rate for the `months_before` months up to and
    including year/month, plus the `months_after` months following it."""
    from app.calendar_view import cabin_colors

    colors = cabin_colors(db)
    cabins = db.query(Cabin).order_by(Cabin.name).all()

    results = []
    for i in range(-(months_before - 1), months_after + 1):
        y, m = _shift_month(year, month, i)

        nights_by_cabin = {cabin.id: 0 for cabin in cabins}
        for booking, nights in _nights_in_month(db, y, m):
            effective_cabin_id = booking.cabin_override_id or booking.cabin_id
            if effective_cabin_id in nights_by_cabin:
                nights_by_cabin[effective_cabin_id] += nights

        cabin_rates = [
            CabinRate(
                cabin_name=cabin.name,
                color=colors.get(cabin.id, "#8b90a0"),
                rate=(
                    nights_by_cabin[cabin.id] / _available_days_in_month(cabin, y, m)
                    if _available_days_in_month(cabin, y, m)
                    else 0.0
                ),
            )
            for cabin in cabins
        ]
        results.append(
            MonthCabinOccupancy(year=y, month=m, label=date(y, m, 1).strftime("%b %Y"), cabins=cabin_rates)
        )
    return results


# Friday, Saturday and Sunday nights are sold as the "weekend" package
# (check in Friday, check out Monday); Monday-Thursday nights are the
# "weekday" package (a 2-night midweek stay) -- date.weekday(): Mon=0..Sun=6.
_WEEKEND_PYWEEKDAYS = {4, 5, 6}


@dataclass
class WeekdayWeekendOccupancy:
    year: int
    month: int
    label: str
    weekday_rate: float
    weekend_rate: float


def weekday_weekend_occupancy_by_month(
    db: Session, year: int, month: int, count: int = 12
) -> list[WeekdayWeekendOccupancy]:
    """Last `count` months (ending at year/month): average occupancy rate
    across both cabins, split into weekday nights vs weekend nights -- sold as
    different packages at different prices, so a single blended occupancy
    number hides how differently each one is actually doing."""
    cabins = db.query(Cabin).all()
    results = []
    for i in range(-(count - 1), 1):
        y, m = _shift_month(year, month, i)
        start, end = _month_bounds(y, m)

        available = {"weekday": 0, "weekend": 0}
        day = start
        while day <= end:
            bucket = "weekend" if day.weekday() in _WEEKEND_PYWEEKDAYS else "weekday"
            for cabin in cabins:
                if not cabin.active_since or cabin.active_since <= day:
                    available[bucket] += 1
            day += timedelta(days=1)

        occupied = {"weekday": 0, "weekend": 0}
        for booking, nights in _nights_in_month(db, y, m):
            overlap_start = max(booking.check_in, start)
            for n in range(nights):
                night = overlap_start + timedelta(days=n)
                bucket = "weekend" if night.weekday() in _WEEKEND_PYWEEKDAYS else "weekday"
                occupied[bucket] += 1

        results.append(
            WeekdayWeekendOccupancy(
                year=y,
                month=m,
                label=date(y, m, 1).strftime("%b %Y"),
                weekday_rate=round(occupied["weekday"] / available["weekday"], 4) if available["weekday"] else 0.0,
                weekend_rate=round(occupied["weekend"] / available["weekend"], 4) if available["weekend"] else 0.0,
            )
        )
    return results
