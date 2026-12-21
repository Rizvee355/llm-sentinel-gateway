"""Adversarial concurrency, idempotency, and fail-closed tests for BudgetService."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from sentinel.config import Settings
from sentinel.core.exceptions import BudgetExceededError, BudgetVerificationError
from sentinel.core.models import BudgetPeriod, BudgetScope, ProviderId, ReservationStatus
from sentinel.infrastructure.database import DatabaseManager
from sentinel.modules.audit import AuditService
from sentinel.modules.auth import AuthService
from sentinel.modules.budgets import BudgetService
from sentinel.modules.usage import UsageAndPricingService


def _bootstrap_services(db_url: str, *, busy_timeout_ms: int = 5000):
    settings = Settings(
        env="test",
        database_url=db_url,
        sqlite_busy_timeout_ms=busy_timeout_ms,
        sqlite_wal_mode=True,
    )
    db = DatabaseManager(settings)
    audit = AuditService(db)
    auth = AuthService(db, settings, audit)
    usage = UsageAndPricingService(db, audit)
    budgets = BudgetService(db, audit)
    user = auth.create_user(name="BudgetTester")
    key = auth.issue_api_key(user_id=user.id, name="budget-key")
    pricing = usage.register_pricing(
        provider=ProviderId.GEMINI,
        model_id="gemini-2.5-flash",
        input_price_per_million_micro_usd=150_000,
        output_price_per_million_micro_usd=600_000,
        source="test-fixture",
    )
    return db, budgets, user.id, key.metadata.id, pricing.id


@pytest.mark.integration
def test_concurrent_requests_cannot_overspend_remaining_budget(tmp_db_url: str) -> None:
    """24 concurrent threads race for a 30_000 micro-USD budget at 10_000 per request.

    SQLite BEGIN IMMEDIATE must serialize all 24 attempts so EXACTLY 3 succeed and 21
    are rejected with BudgetExceededError.
    """
    db, budgets, user_id, key_id, pricing_id = _bootstrap_services(tmp_db_url)
    try:
        policy = budgets.create_budget(
            name="Shared Daily Cap",
            scope=BudgetScope.API_KEY,
            scope_id=key_id,
            period=BudgetPeriod.DAILY,
            limit_micro_usd=30_000,
        )

        barrier = threading.Barrier(24)
        admitted: list[str] = []
        denied = 0
        lock = threading.Lock()

        def worker(idx: int) -> None:
            nonlocal denied
            barrier.wait()
            try:
                res = budgets.reserve(
                    request_id=f"req_race_{idx}",
                    idempotency_key=f"idem_race_{idx}",
                    user_id=user_id,
                    api_key_id=key_id,
                    provider="gemini",
                    model_id="gemini-2.5-flash",
                    pricing_version_id=pricing_id,
                    estimated_cost_micro_usd=10_000,
                )
                with lock:
                    admitted.append(res.id)
            except BudgetExceededError:
                with lock:
                    denied += 1

        with ThreadPoolExecutor(max_workers=24) as pool:
            futures = [pool.submit(worker, i) for i in range(24)]
            for f in futures:
                f.result()

        assert len(admitted) == 3
        assert denied == 21
        st = budgets.get_budget_status(policy.id)
        assert st.committed_micro_usd == 30_000
        assert st.remaining_micro_usd == 0
    finally:
        db.dispose()


@pytest.mark.integration
def test_reservation_idempotency_settlement_release_and_conservative_unknown_hold(
    tmp_db_url: str,
) -> None:
    db, budgets, user_id, key_id, pricing_id = _bootstrap_services(tmp_db_url)
    try:
        policy = budgets.create_budget(
            name="User Monthly Cap",
            scope=BudgetScope.USER,
            scope_id=user_id,
            period=BudgetPeriod.MONTHLY,
            limit_micro_usd=100_000,
        )

        # 1. Duplicate reservation with same idempotency key does NOT double-charge
        r1 = budgets.reserve(
            request_id="req_1",
            idempotency_key="idem_1",
            user_id=user_id,
            api_key_id=key_id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=pricing_id,
            estimated_cost_micro_usd=25_000,
        )
        r1_dup = budgets.reserve(
            request_id="req_1",
            idempotency_key="idem_1",
            user_id=user_id,
            api_key_id=key_id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=pricing_id,
            estimated_cost_micro_usd=25_000,
        )
        assert r1.id == r1_dup.id
        assert budgets.get_budget_status(policy.id).committed_micro_usd == 25_000

        # 2. Idempotent settlement adjusts committed spend from 25_000 down to reconciled 8_000
        s1 = budgets.settle(r1.id, reconciled_cost_micro_usd=8_000)
        s2 = budgets.settle(r1.id, reconciled_cost_micro_usd=8_000)
        assert s1.status == ReservationStatus.SETTLED.value
        assert s1.effective_charged_micro_usd == 8_000
        assert s2.effective_charged_micro_usd == 8_000
        assert budgets.get_budget_status(policy.id).committed_micro_usd == 8_000

        # 3. Release with dispatch_confirmed=False refunds to 0
        r2 = budgets.reserve(
            request_id="req_2",
            idempotency_key="idem_2",
            user_id=user_id,
            api_key_id=key_id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=pricing_id,
            estimated_cost_micro_usd=20_000,
        )
        rel = budgets.release(r2.id, dispatch_confirmed=False, reason="connect_timeout")
        assert rel.status == ReservationStatus.RELEASED.value
        assert rel.effective_charged_micro_usd == 0
        assert budgets.get_budget_status(policy.id).committed_micro_usd == 8_000

        # 4. Attempting release when dispatch_confirmed=True MUST NOT refund (conservative hold!)
        r3 = budgets.reserve(
            request_id="req_3",
            idempotency_key="idem_3",
            user_id=user_id,
            api_key_id=key_id,
            provider="gemini",
            model_id="gemini-2.5-flash",
            pricing_version_id=pricing_id,
            estimated_cost_micro_usd=30_000,
        )
        ambig = budgets.release(r3.id, dispatch_confirmed=True, reason="read_timeout")
        assert ambig.status == ReservationStatus.UNKNOWN_OUTCOME.value
        assert ambig.settled_cost_micro_usd is None
        assert ambig.effective_charged_micro_usd == 30_000
        assert budgets.get_budget_status(policy.id).committed_micro_usd == 38_000
    finally:
        db.dispose()


@pytest.mark.integration
def test_budget_fails_closed_when_sqlite_is_locked_or_unavailable(tmp_db_url: str) -> None:
    db_file = tmp_db_url.removeprefix("sqlite:///")
    db, budgets, user_id, key_id, pricing_id = _bootstrap_services(tmp_db_url, busy_timeout_ms=150)

    # Hold an exclusive SQLite write lock from a separate raw connection to simulate DB lock
    blocker = sqlite3.connect(db_file, isolation_level=None)
    try:
        blocker.execute("BEGIN EXCLUSIVE")
        with pytest.raises(BudgetVerificationError, match="failing closed"):
            budgets.reserve(
                request_id="req_locked",
                idempotency_key="idem_locked",
                user_id=user_id,
                api_key_id=key_id,
                provider="gemini",
                model_id="gemini-2.5-flash",
                pricing_version_id=pricing_id,
                estimated_cost_micro_usd=5_000,
            )
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
        db.dispose()
