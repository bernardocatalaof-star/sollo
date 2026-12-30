"""A single CSV combining five views of the business's finances for a given
year, ready to paste or import into a spreadsheet:

  1. Manually entered Ledger revenue, by month and category.
  2. Manually entered Ledger expenses, by month and category.
  3. Monthly Close-out's landowner payout, split into Night fee vs Cleaning
     fee (the only two components of what's owed -- see CabinOwed).
  4. The other fixed/variable operating costs applied automatically each
     month (website fees, tech tools, accounting, social security, the
     supplies rolling average) -- see FixedCosts.
  5. The full monthly Profit breakdown (the exact numbers the Dashboard and
     Monthly Close-out use) -- booking revenue through to Profit and
     occupancy, with no external estimation needed for any of it.

Exposed via GET /ledger/export/relatorio.csv (see app/routers/ledger.py).
"""

import csv
import io
from collections import defaultdict
from datetime import date

from sqlalchemy.orm import Session

from app.analytics import (
    cost_breakdown_by_month,
    financial_summary,
    fixed_costs_for_month,
    landowner_statement,
    revenue_by_stay_type_and_month,
)
from app.models import Expense, ExtraRevenue


def _months_of_year(year: int) -> list[date]:
    return [date(year, m, 1) for m in range(1, 13)]


def ledger_totals_by_month_and_category(db: Session, model, year: int) -> list[tuple[str, str, float]]:
    """Sums a Ledger model's (Expense or ExtraRevenue) rows by (month, category)
    for the given year, returned as sorted (month-label, category, amount) rows."""
    start, end = date(year, 1, 1), date(year, 12, 31)
    totals: dict[tuple[date, str], float] = defaultdict(float)
    for row in db.query(model).filter(model.month >= start, model.month <= end).all():
        totals[(row.month, row.category)] += row.amount
    return sorted(
        (month.strftime("%Y-%m"), category, round(amount, 2)) for (month, category), amount in totals.items()
    )


def monthly_closeout_fee_split(db: Session, year: int) -> list[tuple[str, float, float, float]]:
    """For every month of `year`: total Night (overnight) fee and total
    Cleaning fee owed to the landowner, summed across all cabins."""
    rows = []
    for month in _months_of_year(year):
        statement = landowner_statement(db, month.year, month.month)
        night = round(sum(c.overnight_total for c in statement.by_cabin), 2)
        cleaning = round(sum(c.cleaning_total for c in statement.by_cabin), 2)
        rows.append((month.strftime("%Y-%m"), night, cleaning, round(night + cleaning, 2)))
    return rows


def other_operating_costs(db: Session, year: int) -> list[tuple[str, float, float, float, float, float, float]]:
    """For every month of `year`: the automatic fixed/variable costs other
    than the landowner payout -- website (fixed + variable), tech tools,
    accounting, social security, and the supplies rolling average applied to
    that month's closing stays."""
    rows = []
    for month in _months_of_year(year):
        fc = fixed_costs_for_month(db, month.year, month.month)
        rows.append(
            (
                month.strftime("%Y-%m"),
                round(fc.website_fixed, 2),
                round(fc.website_percentage + fc.website_per_transaction, 2),
                round(fc.tech_tools, 2),
                round(fc.accounting, 2),
                round(fc.social_security, 2),
                round(fc.supplies_per_stay, 2),
            )
        )
    return rows


def monthly_profit_summary(
    db: Session, year: int
) -> list[tuple[str, float, float, float, float, float, float, float, float, int, float]]:
    """For every month of `year`, the exact FinancialSummary breakdown the
    Dashboard and Monthly Close-out are built from -- booking revenue through
    to Profit and occupancy -- so nothing here needs to be estimated from the
    Sheet or guessed from a fixed-cost model."""
    rows = []
    for month in _months_of_year(year):
        s = financial_summary(db, month.year, month.month)
        rows.append(
            (
                month.strftime("%Y-%m"),
                round(s.booking_revenue, 2),
                round(s.extra_revenue, 2),
                s.total_revenue,
                round(s.total_landowner_costs, 2),
                round(s.total_other_costs, 2),
                round(s.fixed_costs.total, 2),
                s.total_costs,
                s.profit,
                s.stays_closed,
                round(s.occupancy_rate * 100, 1),
            )
        )
    return rows


_EXTRA_REVENUE_ROW_LABELS = {"gift_card": "Extra revenue — Gift cards", "booking": "Extra revenue — Bookings"}


def monthly_breakdown_matrix(db: Session, year: int) -> tuple[list[str], list[tuple[str, list[float]]]]:
    """One row per revenue/cost category, one column per month of `year`,
    ending with Profit -- the same numbers as the Dashboard/Monthly Close-out
    (financial_summary, cost_breakdown_by_month), laid out with months across
    instead of down. Revenue is split into weekday vs weekend stays (see
    revenue_by_stay_type_and_month); costs follow the exact categories shown
    in the Revenue breakdown chart (Landowner, Tech, Supplies, Social
    Security, plus whichever Ledger Expense categories have entries that
    month), so a category only appears as a row if some month actually has it."""
    months = _months_of_year(year)

    revenue_rows: dict[str, list[float]] = {
        "Revenue — Estadias semana": [0.0] * 12,
        "Revenue — Estadias fim-de-semana": [0.0] * 12,
    }
    cost_rows: dict[str, list[float]] = {}
    profit_row = [0.0] * 12

    for i, month in enumerate(months):
        year_i, month_i = month.year, month.month

        weekday_rev, weekend_rev = revenue_by_stay_type_and_month(db, year_i, month_i)
        revenue_rows["Revenue — Estadias semana"][i] = weekday_rev
        revenue_rows["Revenue — Estadias fim-de-semana"][i] = weekend_rev

        for extra in db.query(ExtraRevenue).filter(ExtraRevenue.month == month).all():
            label = _EXTRA_REVENUE_ROW_LABELS.get(extra.category, f"Extra revenue — {extra.category.title()}")
            revenue_rows.setdefault(label, [0.0] * 12)
            revenue_rows[label][i] = round(revenue_rows[label][i] + extra.amount, 2)

        breakdown = cost_breakdown_by_month(db, year_i, month_i, count=1)[0]
        for share in breakdown.shares:
            label = f"Custos — {share.label}"
            cost_rows.setdefault(label, [0.0] * 12)
            cost_rows[label][i] = share.amount

        profit_row[i] = breakdown.profit

    month_labels = [m.strftime("%Y-%m") for m in months]
    rows = list(revenue_rows.items()) + list(cost_rows.items()) + [("Profit", profit_row)]
    return month_labels, rows


def build_monthly_matrix_csv(db: Session, year: int) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    month_labels, rows = monthly_breakdown_matrix(db, year)
    writer.writerow(["Categoria", *month_labels])
    for label, values in rows:
        writer.writerow([label, *values])

    return buffer.getvalue()


def build_financial_report_csv(db: Session, year: int) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    writer.writerow([f"Revenue mensal (Ledger, manual) — {year}"])
    writer.writerow(["Mês", "Categoria", "Valor (EUR)"])
    writer.writerows(ledger_totals_by_month_and_category(db, ExtraRevenue, year))
    writer.writerow([])

    writer.writerow([f"Expenses mensais (Ledger, manual), por categoria — {year}"])
    writer.writerow(["Mês", "Categoria", "Valor (EUR)"])
    writer.writerows(ledger_totals_by_month_and_category(db, Expense, year))
    writer.writerow([])

    writer.writerow([f"Monthly Close-out {year} — Night fee vs Cleaning fee"])
    writer.writerow(["Mês", "Night fee (EUR)", "Cleaning fee (EUR)", "Total (EUR)"])
    writer.writerows(monthly_closeout_fee_split(db, year))
    writer.writerow([])

    writer.writerow([f"Outros custos operacionais, fixos e variáveis — {year}"])
    writer.writerow(
        [
            "Mês",
            "Website fixo (EUR)",
            "Website variável (EUR)",
            "Tech tools (EUR)",
            "Contabilidade (EUR)",
            "Segurança Social (EUR)",
            "Supplies, média móvel (EUR)",
        ]
    )
    writer.writerows(other_operating_costs(db, year))
    writer.writerow([])

    writer.writerow([f"Profit mensal completo (exato, igual à Dashboard) — {year}"])
    writer.writerow(
        [
            "Mês",
            "Booking revenue (EUR)",
            "Extra revenue (EUR)",
            "Total revenue (EUR)",
            "Landowner costs (EUR)",
            "Other costs (EUR)",
            "Fixed/variable costs (EUR)",
            "Total costs (EUR)",
            "Profit (EUR)",
            "Stays closed",
            "Occupancy (%)",
        ]
    )
    writer.writerows(monthly_profit_summary(db, year))

    return buffer.getvalue()
