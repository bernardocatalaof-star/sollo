from datetime import date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Cabin(Base):
    __tablename__ = "cabins"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    # Unguessable token used in the public guest guidebook URL (/guide/<token>)
    # so the link can be shared with guests without exposing the cabin's DB id
    # or letting them enumerate other cabins' guidebooks.
    guide_token: Mapped[str] = mapped_column(String(32), default="")
    # The date this cabin actually became bookable (Olivia: Jan 2025, Santiago:
    # Sep 2025 -- both well after this app started tracking bookings). Months
    # before it don't owe this cabin any occupancy denominator -- see
    # app.analytics._available_days_in_month. NULL means "always available"
    # (e.g. any cabin added later without a known launch date).
    active_since: Mapped[date | None] = mapped_column(Date, nullable=True)

    bookings: Mapped[list["Booking"]] = relationship(back_populates="cabin", foreign_keys="Booking.cabin_id")
    guidebook_sections: Mapped[list["GuidebookSection"]] = relationship(
        back_populates="cabin", cascade="all, delete-orphan", order_by="GuidebookSection.position"
    )


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (UniqueConstraint("external_id", name="uq_booking_external_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str] = mapped_column(String(120), index=True)

    cabin_id: Mapped[int] = mapped_column(ForeignKey("cabins.id"))
    cabin: Mapped["Cabin"] = relationship(back_populates="bookings", foreign_keys=[cabin_id])

    guest_name: Mapped[str] = mapped_column(String(200), default="")
    phone: Mapped[str] = mapped_column(String(60), default="")
    email: Mapped[str] = mapped_column(String(200), default="")
    check_in: Mapped[date] = mapped_column(Date)
    check_out: Mapped[date] = mapped_column(Date)
    booked_at: Mapped[date | None] = mapped_column(Date, nullable=True)  # date the reservation was made
    total_price: Mapped[float] = mapped_column(Float, default=0.0)
    booking_source: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(60), default="")
    variants: Mapped[str] = mapped_column(String(300), default="")  # free-text add-ons, e.g. "late check-out"

    synced_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Manual corrections for landowner billing. The Sheet sync never sets these
    # (it only assigns the keys it knows about), so they survive re-syncs and
    # always take precedence over the synced values when present.
    cabin_override_id: Mapped[int | None] = mapped_column(ForeignKey("cabins.id"), nullable=True)
    cabin_override: Mapped["Cabin | None"] = relationship(foreign_keys=[cabin_override_id])
    check_out_override: Mapped[date | None] = mapped_column(Date, nullable=True)
    # no-show: not cancelled/refunded (revenue still counts), but the cabin was
    # never actually used -- so neither the cleaning fee nor the land fee is owed.
    skip_cleaning_fee: Mapped[bool] = mapped_column(default=False)
    override_note: Mapped[str] = mapped_column(String(300), default="")

    flags: Mapped[list["StayFlag"]] = relationship(back_populates="booking", cascade="all, delete-orphan")

    @property
    def effective_cabin(self) -> "Cabin":
        return self.cabin_override or self.cabin

    @property
    def effective_check_out(self):
        return self.check_out_override or self.check_out

    @property
    def nights(self) -> int:
        return max((self.effective_check_out - self.check_in).days, 0)

    @property
    def is_cancelled(self) -> bool:
        return (self.status or "").strip().lower() == "cancelled"

    @property
    def skip_landowner_fees(self) -> bool:
        """True when neither the land fee nor the cleaning fee is owed to the
        landowner -- either a manual no-show override, or the Sheet itself
        reporting the booking as cancelled. Revenue still counts in both
        cases (a no-show wasn't refunded; a cancellation may have kept a
        NET_PAID amount) -- only the landowner's cut of an actual stay is
        excluded, since the cabin was never really used."""
        return bool(self.skip_cleaning_fee) or self.is_cancelled

    @property
    def has_late_checkout(self) -> bool:
        """True when the Sheet's "Variants" column (free-text add-ons/options)
        mentions a late check-out, matching either spelling ("late check-out"
        or "late checkout")."""
        return "late checkout" in (self.variants or "").lower().replace("-", "")


class StayFlag(Base):
    """An issue or occurrence noted against a stay (e.g. damage, complaint, late checkout)."""

    __tablename__ = "stay_flags"

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"))
    booking: Mapped["Booking"] = relationship(back_populates="flags")

    category: Mapped[str] = mapped_column(String(60), default="issue")  # issue | damage | complaint | note
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Setting(Base):
    """Small key/value store for app state that must survive redeploys/restarts
    (e.g. the Google OAuth token) -- kept in the database rather than a local
    file since hosting platforms often wipe local disk on every deploy."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


class Expense(Base):
    """Manually entered monthly costs (e.g. supplies) not tied to a single stay."""

    __tablename__ = "expenses"

    id: Mapped[int] = mapped_column(primary_key=True)
    month: Mapped[date] = mapped_column(Date)  # stored as the 1st of the month
    category: Mapped[str] = mapped_column(String(80), default="supplies")
    description: Mapped[str] = mapped_column(String(300), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class GuidebookSection(Base):
    """One section of a cabin's guest-facing digital guidebook (e.g. "Door
    codes", "How to get there") -- shown in order on the public /guide page."""

    __tablename__ = "guidebook_sections"

    id: Mapped[int] = mapped_column(primary_key=True)
    cabin_id: Mapped[int] = mapped_column(ForeignKey("cabins.id"))
    cabin: Mapped["Cabin"] = relationship(back_populates="guidebook_sections", foreign_keys=[cabin_id])

    title: Mapped[str] = mapped_column(String(120), default="")
    icon: Mapped[str] = mapped_column(String(10), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    # Portuguese is the default/primary language (title/body above); these
    # hold the optional English translation shown when a guest switches the
    # language toggle on the public page. Empty means "not translated yet"
    # -- the guest page falls back to the Portuguese text in that case.
    title_en: Mapped[str] = mapped_column(String(120), default="")
    body_en: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ExtraRevenue(Base):
    """Manually entered income received outside the booking Sheet -- e.g. a bank
    transfer for a gift card or a direct booking payment."""

    __tablename__ = "extra_revenue"

    id: Mapped[int] = mapped_column(primary_key=True)
    month: Mapped[date] = mapped_column(Date)  # stored as the 1st of the month
    category: Mapped[str] = mapped_column(String(80), default="booking")  # gift_card | booking
    description: Mapped[str] = mapped_column(String(300), default="")
    amount: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# ---------------------------------------------------------------------------
# Operations: maintenance tasks, shopping list, consumables stock, gas bottles
# and seasonal checklists. Everything here is managed from /tarefas, /compras
# and /stock (see app/ops.py and app/routers/ops.py).
# ---------------------------------------------------------------------------


class OpsTask(Base):
    """A maintenance / operations to-do. `owner` is who does it (Ben, Leo,
    Limpeza...). When `contact` is set (an outside helper such as Carlos), the
    task is shown as "<owner> falar com <contact>" -- the owner is the one who
    has to get in touch, the contact is who actually does the job."""

    __tablename__ = "ops_tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    place: Mapped[str] = mapped_column(String(60), default="Geral")
    owner: Mapped[str] = mapped_column(String(60), default="")
    contact: Mapped[str] = mapped_column(String(60), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="todo")  # todo | doing | done
    urgent: Mapped[bool] = mapped_column(default=False)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Repeating tasks (e.g. clean the water filters every 6 months): marking
    # one done creates the next one, due this many months later.
    recurrence_months: Mapped[int | None] = mapped_column(nullable=True)
    source: Mapped[str] = mapped_column(String(60), default="")  # e.g. "Inverno 2026"
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_by: Mapped[str] = mapped_column(String(60), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class OpsSupply(Base):
    """A consumable that should never run out (kitchen roll, firewood...),
    tracked with a simple traffic light. Marking it low/out puts it on the
    shopping list automatically."""

    __tablename__ = "ops_supplies"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    level: Mapped[str] = mapped_column(String(10), default="ok")  # ok | low | out
    position: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_by: Mapped[str] = mapped_column(String(60), default="")


class OpsPurchase(Base):
    """One line on the shopping list."""

    __tablename__ = "ops_purchases"

    id: Mapped[int] = mapped_column(primary_key=True)
    item: Mapped[str] = mapped_column(String(300), default="")
    place: Mapped[str] = mapped_column(String(60), default="Geral")
    category: Mapped[str] = mapped_column(String(30), default="cabin")  # consumivel | cabin | obra
    notes: Mapped[str] = mapped_column(String(500), default="")
    urgent: Mapped[bool] = mapped_column(default=False)
    bought: Mapped[bool] = mapped_column(default=False)
    bought_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("ops_tasks.id", ondelete="SET NULL"), nullable=True)
    task: Mapped["OpsTask | None"] = relationship()
    supply_id: Mapped[int | None] = mapped_column(ForeignKey("ops_supplies.id", ondelete="SET NULL"), nullable=True)
    supply: Mapped["OpsSupply | None"] = relationship()
    gas: Mapped[bool] = mapped_column(default=False)  # an "order gas bottle" line
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class GasBottle(Base):
    __tablename__ = "gas_bottles"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="check")  # full | in_use | empty | check
    status_since: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    position: Mapped[int] = mapped_column(default=0)


class GasLog(Base):
    """How long a bottle lasted, from "em uso" to "vazia" -- used to estimate
    when the bottle currently in use will run out."""

    __tablename__ = "gas_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    bottle_label: Mapped[str] = mapped_column(String(80), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime)
    emptied_at: Mapped[datetime] = mapped_column(DateTime)


class StaffVacation(Base):
    """A block of days a cleaning-staff member (e.g. Madalena) is away --
    shown with a different background on the Calendar days it covers, and
    flagged on the Dashboard when a booking's check-in or check-out lands on
    one of those days, since that's when the absence actually matters: no
    one lined up to do the turnover clean. Managed from /ferias."""

    __tablename__ = "staff_vacations"

    id: Mapped[int] = mapped_column(primary_key=True)
    staff_name: Mapped[str] = mapped_column(String(80), default="")
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)  # inclusive
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SeasonTemplate(Base):
    """A season change-over checklist (Inverno / Verão). During its reminder
    months the Tarefas page shows a banner until it's activated (creating one
    task per line) or dismissed for that year."""

    __tablename__ = "season_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(60), default="")
    icon: Mapped[str] = mapped_column(String(10), default="")
    months: Mapped[str] = mapped_column(String(30), default="")  # e.g. "10,11"
    items: Mapped[str] = mapped_column(Text, default="")  # one task per line
