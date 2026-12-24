"""Atomic gateway-side budget admission, reservation, idempotent settlement, and reconciliation.

Correctness invariants:
1. All monetary math uses fixed-precision integer micro-USD (zero floats).
2. Budget check-and-reserve runs inside SQLite ``BEGIN IMMEDIATE`` so concurrent requests
   serialize cleanly within the supported single-instance deployment model.
3. Budget denial occurs strictly BEFORE provider dispatch and NEVER triggers fallback.
4. If database state cannot be verified, admission FAILS CLOSED (``BudgetVerificationError``).
5. Settlement, release, and unknown-outcome transitions are idempotent.
6. A reservation can ONLY be released to 0 when ``dispatch_confirmed=False``; ambiguous
   post-dispatch outcomes remain conservatively charged at ``reserved_cost_micro_usd``.

Important boundary: gateway-side budget enforcement is an admission control, not an
absolute provider billing cap. Providers may bill differently from estimates, usage
metadata may arrive late or be omitted, and network timeouts may leave outcomes ambiguous.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from sentinel.core.exceptions import (
    BudgetExceededError,
    BudgetVerificationError,
    DatabaseUnavailableError,
    NotFoundError,
    ValidationError,
)
from sentinel.core.models import BudgetPeriod, BudgetScope, ReservationStatus
from sentinel.infrastructure.database import DatabaseManager
from sentinel.infrastructure.database.models import BudgetModel, BudgetReservationModel
from sentinel.modules.audit import AuditService


@dataclass(frozen=True, slots=True)
class BudgetPolicyView:
    id: str
    name: str
    scope: str
    scope_id: str | None
    period: str
    currency: str
    reset_timezone: str
    limit_micro_usd: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class BudgetStatusView:
    budget: BudgetPolicyView
    window_start_utc: datetime | None
    window_end_utc: datetime | None
    committed_micro_usd: int
    remaining_micro_usd: int


@dataclass(frozen=True, slots=True)
class ReservationView:
    id: str
    request_id: str
    idempotency_key: str
    user_id: str
    api_key_id: str
    provider: str
    model_id: str
    pricing_version_id: str
    status: str
    estimated_cost_micro_usd: int
    reserved_cost_micro_usd: int
    settled_cost_micro_usd: int | None
    effective_charged_micro_usd: int
    reason: str | None
    created_at: datetime
    settled_at: datetime | None


def compute_window_bounds_utc(
    period: BudgetPeriod,
    reset_timezone: str,
    *,
    now_utc: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Compute exact UTC [start, end) boundaries for daily or monthly budget windows."""
    if period == BudgetPeriod.PER_REQUEST:
        return None, None

    tz = ZoneInfo(reset_timezone)
    ref_utc = now_utc or datetime.now(UTC)
    local_now = ref_utc.astimezone(tz)

    if period == BudgetPeriod.DAILY:
        local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        local_end = local_start + timedelta(days=1)
        return local_start.astimezone(UTC), local_end.astimezone(UTC)

    # MONTHLY
    local_start = local_now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if local_start.month == 12:
        local_end = local_start.replace(year=local_start.year + 1, month=1)
    else:
        local_end = local_start.replace(month=local_start.month + 1)
    return local_start.astimezone(UTC), local_end.astimezone(UTC)


class BudgetService:
    """Enforce multi-scope gateway budgets with atomic SQLite reservations."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self._db = db
        self._audit = audit

    def create_budget(
        self,
        *,
        name: str,
        scope: BudgetScope,
        period: BudgetPeriod,
        limit_micro_usd: int,
        scope_id: str | None = None,
        currency: str = "USD",
        reset_timezone: str = "UTC",
        request_id: str | None = None,
    ) -> BudgetPolicyView:
        if currency != "USD":
            raise ValidationError("Only 'USD' budget currency is currently supported")
        if limit_micro_usd < 0:
            raise ValidationError("Budget limit must be a non-negative integer micro-USD amount")
        if scope == BudgetScope.GLOBAL and scope_id is not None:
            raise ValidationError("Global budgets must not specify a scope_id")
        if scope in (BudgetScope.USER, BudgetScope.API_KEY) and not scope_id:
            raise ValidationError(f"Budget scope '{scope.value}' requires a scope_id")
        try:
            ZoneInfo(reset_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValidationError(f"Invalid IANA timezone: '{reset_timezone}'") from exc

        with self._db.session() as session:
            record = BudgetModel(
                name=name,
                scope=scope.value,
                scope_id=scope_id,
                period=period.value,
                currency=currency,
                reset_timezone=reset_timezone,
                limit_micro_usd=limit_micro_usd,
                is_active=True,
            )
            session.add(record)
            session.flush()
            self._audit.record(
                event_type="budget.policy.created",
                actor_type="admin",
                outcome="success",
                request_id=request_id,
                resource_type="budget",
                resource_id=record.id,
                metadata={
                    "scope": scope.value,
                    "scope_id": scope_id,
                    "period": period.value,
                    "limit_micro_usd": limit_micro_usd,
                    "reset_timezone": reset_timezone,
                },
                session=session,
            )
            return self._to_budget_view(record)

    def list_budgets(self, *, active_only: bool = True) -> list[BudgetPolicyView]:
        with self._db.session() as session:
            stmt = select(BudgetModel).order_by(BudgetModel.created_at.desc())
            if active_only:
                stmt = stmt.where(BudgetModel.is_active.is_(True))
            return [self._to_budget_view(r) for r in session.scalars(stmt).all()]

    def get_budget_status(
        self,
        budget_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> BudgetStatusView:
        with self._db.session() as session:
            budget = session.get(BudgetModel, budget_id)
            if budget is None:
                raise NotFoundError(f"Budget '{budget_id}' not found")
            period = BudgetPeriod(budget.period)
            win_start, win_end = compute_window_bounds_utc(
                period, budget.reset_timezone, now_utc=now_utc
            )
            if period == BudgetPeriod.PER_REQUEST:
                committed = 0
            else:
                committed = self._sum_committed_in_window(
                    session=session,
                    scope=BudgetScope(budget.scope),
                    scope_id=budget.scope_id,
                    window_start=win_start,
                    window_end=win_end,
                )
            remaining = max(0, budget.limit_micro_usd - committed)
            return BudgetStatusView(
                budget=self._to_budget_view(budget),
                window_start_utc=win_start,
                window_end_utc=win_end,
                committed_micro_usd=committed,
                remaining_micro_usd=remaining,
            )

    def reserve(
        self,
        *,
        request_id: str,
        idempotency_key: str,
        user_id: str,
        api_key_id: str,
        provider: str,
        model_id: str,
        pricing_version_id: str,
        estimated_cost_micro_usd: int,
        reserved_cost_micro_usd: int | None = None,
        now_utc: datetime | None = None,
    ) -> ReservationView:
        """Atomically verify ALL applicable budgets and commit a reservation BEFORE dispatch.

        Executes inside SQLite ``BEGIN IMMEDIATE`` so concurrent requests cannot race past
        a shared remaining budget. Fails closed on any database/verification failure.
        """
        reserve_amount = (
            reserved_cost_micro_usd
            if reserved_cost_micro_usd is not None
            else estimated_cost_micro_usd
        )
        if estimated_cost_micro_usd < 0 or reserve_amount < 0:
            raise ValidationError("Reservation amounts must be non-negative integers")

        ref_now = now_utc or datetime.now(UTC)

        try:
            with self._db.immediate_transaction() as session:
                # 1. Idempotency check: duplicate reserve call returns existing reservation
                existing = session.scalar(
                    select(BudgetReservationModel).where(
                        BudgetReservationModel.idempotency_key == idempotency_key
                    )
                )
                if existing is not None:
                    return self._to_reservation_view(existing)

                # 2. Fetch all active budgets governing this request
                applicable = session.scalars(
                    select(BudgetModel).where(
                        BudgetModel.is_active.is_(True),
                        or_(
                            BudgetModel.scope == BudgetScope.GLOBAL.value,
                            and_(
                                BudgetModel.scope == BudgetScope.USER.value,
                                BudgetModel.scope_id == user_id,
                            ),
                            and_(
                                BudgetModel.scope == BudgetScope.API_KEY.value,
                                BudgetModel.scope_id == api_key_id,
                            ),
                        ),
                    )
                ).all()

                # 3. Verify every applicable budget strictly before reserving
                for budget in applicable:
                    period = BudgetPeriod(budget.period)
                    if period == BudgetPeriod.PER_REQUEST:
                        if reserve_amount > budget.limit_micro_usd:
                            self._record_denial_and_raise(
                                session=session,
                                budget=budget,
                                remaining=budget.limit_micro_usd,
                                reserve_amount=reserve_amount,
                                request_id=request_id,
                                api_key_id=api_key_id,
                                provider=provider,
                                model_id=model_id,
                            )
                        continue

                    win_start, win_end = compute_window_bounds_utc(
                        period, budget.reset_timezone, now_utc=ref_now
                    )
                    committed = self._sum_committed_in_window(
                        session=session,
                        scope=BudgetScope(budget.scope),
                        scope_id=budget.scope_id,
                        window_start=win_start,
                        window_end=win_end,
                    )
                    remaining = max(0, budget.limit_micro_usd - committed)
                    if committed + reserve_amount > budget.limit_micro_usd:
                        self._record_denial_and_raise(
                            session=session,
                            budget=budget,
                            remaining=remaining,
                            reserve_amount=reserve_amount,
                            request_id=request_id,
                            api_key_id=api_key_id,
                            provider=provider,
                            model_id=model_id,
                        )

                # 4. All budgets allow admission -> create reservation atomically
                reservation = BudgetReservationModel(
                    request_id=request_id,
                    idempotency_key=idempotency_key,
                    user_id=user_id,
                    api_key_id=api_key_id,
                    provider=provider,
                    model_id=model_id,
                    pricing_version_id=pricing_version_id,
                    status=ReservationStatus.RESERVED.value,
                    estimated_cost_micro_usd=estimated_cost_micro_usd,
                    reserved_cost_micro_usd=reserve_amount,
                    settled_cost_micro_usd=None,
                    effective_charged_micro_usd=reserve_amount,
                    created_at=ref_now,
                )
                session.add(reservation)
                session.flush()

                self._audit.record(
                    event_type="budget.reservation.created",
                    actor_type="client",
                    actor_id=api_key_id,
                    outcome="allowed",
                    request_id=request_id,
                    resource_type="budget_reservation",
                    resource_id=reservation.id,
                    metadata={
                        "provider": provider,
                        "model_id": model_id,
                        "reserved_cost_micro_usd": reserve_amount,
                    },
                    session=session,
                )
                return self._to_reservation_view(reservation)
        except (BudgetExceededError, ValidationError):
            raise
        except (DatabaseUnavailableError, SQLAlchemyError) as exc:
            raise BudgetVerificationError(
                "Unable to verify gateway budget state due to database error; failing closed"
            ) from exc

    def settle(
        self,
        reservation_id: str,
        *,
        reconciled_cost_micro_usd: int,
        reason: str = "reconciled",
    ) -> ReservationView:
        """Idempotently settle a reservation to its reconciled fixed-precision cost."""
        if reconciled_cost_micro_usd < 0:
            raise ValidationError("Reconciled cost must be a non-negative integer")

        with self._db.immediate_transaction() as session:
            record = session.get(BudgetReservationModel, reservation_id)
            if record is None:
                raise NotFoundError(f"Reservation '{reservation_id}' not found")

            # Idempotent re-settlement guard
            if record.status == ReservationStatus.SETTLED.value:
                return self._to_reservation_view(record)

            if record.status == ReservationStatus.RELEASED.value:
                return self._to_reservation_view(record)

            record.status = ReservationStatus.SETTLED.value
            record.settled_cost_micro_usd = reconciled_cost_micro_usd
            record.effective_charged_micro_usd = reconciled_cost_micro_usd
            record.reason = reason
            record.settled_at = datetime.now(UTC)

            self._audit.record(
                event_type="budget.reservation.settled",
                actor_type="system",
                actor_id=record.api_key_id,
                outcome="settled",
                request_id=record.request_id,
                resource_type="budget_reservation",
                resource_id=record.id,
                metadata={
                    "reserved_cost_micro_usd": record.reserved_cost_micro_usd,
                    "reconciled_cost_micro_usd": reconciled_cost_micro_usd,
                    "reason": reason,
                },
                session=session,
            )
            return self._to_reservation_view(record)

    def release(
        self,
        reservation_id: str,
        *,
        dispatch_confirmed: bool,
        reason: str,
    ) -> ReservationView:
        """Release a reservation ONLY when no billable upstream dispatch occurred.

        Safety invariant: if ``dispatch_confirmed=True``, this refuses to refund and
        instead marks the reservation ``unknown_outcome`` retaining the conservative hold.
        """
        if dispatch_confirmed:
            return self.mark_unknown_outcome(
                reservation_id,
                reason=f"release_blocked_post_dispatch:{reason}",
            )

        with self._db.immediate_transaction() as session:
            record = session.get(BudgetReservationModel, reservation_id)
            if record is None:
                raise NotFoundError(f"Reservation '{reservation_id}' not found")

            if record.status == ReservationStatus.RELEASED.value:
                return self._to_reservation_view(record)
            if record.status != ReservationStatus.RESERVED.value:
                return self._to_reservation_view(record)

            record.status = ReservationStatus.RELEASED.value
            record.settled_cost_micro_usd = 0
            record.effective_charged_micro_usd = 0
            record.reason = reason
            record.settled_at = datetime.now(UTC)

            self._audit.record(
                event_type="budget.reservation.released",
                actor_type="system",
                actor_id=record.api_key_id,
                outcome="released",
                request_id=record.request_id,
                resource_type="budget_reservation",
                resource_id=record.id,
                metadata={
                    "reserved_cost_micro_usd": record.reserved_cost_micro_usd,
                    "reason": reason,
                },
                session=session,
            )
            return self._to_reservation_view(record)

    def mark_unknown_outcome(
        self,
        reservation_id: str,
        *,
        reason: str,
    ) -> ReservationView:
        """Conservatively retain reservation hold when upstream billing outcome is ambiguous."""
        with self._db.immediate_transaction() as session:
            record = session.get(BudgetReservationModel, reservation_id)
            if record is None:
                raise NotFoundError(f"Reservation '{reservation_id}' not found")

            if record.status == ReservationStatus.UNKNOWN_OUTCOME.value:
                return self._to_reservation_view(record)
            if record.status != ReservationStatus.RESERVED.value:
                return self._to_reservation_view(record)

            record.status = ReservationStatus.UNKNOWN_OUTCOME.value
            record.settled_cost_micro_usd = None
            record.effective_charged_micro_usd = record.reserved_cost_micro_usd
            record.reason = reason
            record.settled_at = datetime.now(UTC)

            self._audit.record(
                event_type="budget.reservation.unknown_outcome",
                actor_type="system",
                actor_id=record.api_key_id,
                outcome="unknown_outcome",
                request_id=record.request_id,
                resource_type="budget_reservation",
                resource_id=record.id,
                metadata={
                    "held_micro_usd": record.reserved_cost_micro_usd,
                    "reason": reason,
                },
                session=session,
            )
            return self._to_reservation_view(record)

    def list_reservations(
        self,
        *,
        status: str | None = None,
        api_key_id: str | None = None,
        limit: int = 100,
    ) -> list[ReservationView]:
        bounded = max(1, min(limit, 500))
        with self._db.session() as session:
            stmt = select(BudgetReservationModel).order_by(BudgetReservationModel.created_at.desc())
            if status:
                stmt = stmt.where(BudgetReservationModel.status == status)
            if api_key_id:
                stmt = stmt.where(BudgetReservationModel.api_key_id == api_key_id)
            stmt = stmt.limit(bounded)
            return [self._to_reservation_view(r) for r in session.scalars(stmt).all()]

    def _record_denial_and_raise(
        self,
        *,
        session: Session,
        budget: BudgetModel,
        remaining: int,
        reserve_amount: int,
        request_id: str,
        api_key_id: str,
        provider: str,
        model_id: str,
    ) -> None:
        # Commit denial audit event before raising BudgetExceededError so denials are auditable
        self._audit.record(
            event_type="budget.admission.denied",
            actor_type="client",
            actor_id=api_key_id,
            outcome="denied",
            request_id=request_id,
            resource_type="budget",
            resource_id=budget.id,
            metadata={
                "budget_scope": budget.scope,
                "budget_period": budget.period,
                "limit_micro_usd": budget.limit_micro_usd,
                "remaining_micro_usd": remaining,
                "requested_reserve_micro_usd": reserve_amount,
                "provider": provider,
                "model_id": model_id,
            },
            session=session,
        )
        session.commit()
        raise BudgetExceededError(
            f"Request denied by {budget.scope} {budget.period} budget '{budget.name}' "
            f"(required {reserve_amount} micro-USD, remaining {remaining} micro-USD)",
            budget_id=budget.id,
            remaining_micro_usd=remaining,
            estimated_micro_usd=reserve_amount,
        )

    @staticmethod
    def _sum_committed_in_window(
        *,
        session: Session,
        scope: BudgetScope,
        scope_id: str | None,
        window_start: datetime | None,
        window_end: datetime | None,
    ) -> int:
        stmt = select(
            func.coalesce(func.sum(BudgetReservationModel.effective_charged_micro_usd), 0)
        ).where(BudgetReservationModel.status != ReservationStatus.RELEASED.value)

        if scope == BudgetScope.USER and scope_id is not None:
            stmt = stmt.where(BudgetReservationModel.user_id == scope_id)
        elif scope == BudgetScope.API_KEY and scope_id is not None:
            stmt = stmt.where(BudgetReservationModel.api_key_id == scope_id)

        if window_start is not None:
            stmt = stmt.where(BudgetReservationModel.created_at >= window_start)
        if window_end is not None:
            stmt = stmt.where(BudgetReservationModel.created_at < window_end)

        result = session.scalar(stmt)
        return int(result or 0)

    @staticmethod
    def _to_budget_view(row: BudgetModel) -> BudgetPolicyView:
        return BudgetPolicyView(
            id=row.id,
            name=row.name,
            scope=row.scope,
            scope_id=row.scope_id,
            period=row.period,
            currency=row.currency,
            reset_timezone=row.reset_timezone,
            limit_micro_usd=row.limit_micro_usd,
            is_active=row.is_active,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_reservation_view(row: BudgetReservationModel) -> ReservationView:
        return ReservationView(
            id=row.id,
            request_id=row.request_id,
            idempotency_key=row.idempotency_key,
            user_id=row.user_id,
            api_key_id=row.api_key_id,
            provider=row.provider,
            model_id=row.model_id,
            pricing_version_id=row.pricing_version_id,
            status=row.status,
            estimated_cost_micro_usd=row.estimated_cost_micro_usd,
            reserved_cost_micro_usd=row.reserved_cost_micro_usd,
            settled_cost_micro_usd=row.settled_cost_micro_usd,
            effective_charged_micro_usd=row.effective_charged_micro_usd,
            reason=row.reason,
            created_at=row.created_at,
            settled_at=row.settled_at,
        )
