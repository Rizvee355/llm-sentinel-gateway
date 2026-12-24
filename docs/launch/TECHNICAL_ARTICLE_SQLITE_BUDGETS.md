# Technical Article Draft: Atomic Pre-Dispatch LLM Budget Reservations in SQLite Without Floating-Point Drift

*Draft for personal engineering blog / Dev.to / Medium / Hashnode. Do not publish without author review.*

---

Most LLM proxies track spending *after* the provider responds: wait for `usage.total_tokens`, multiply by a float price per token, and add it to a counter. That pattern works for dashboards—until a retry storm or 16 concurrent agent calls hit a `$0.10` budget simultaneously, all pass the `spent < limit` read before any response returns, and overspend by an order of magnitude.

When building **LLM Sentinel Gateway** (an Apache-2.0, single-instance FastAPI + SQLite BYOK gateway), I wanted budget enforcement to behave like a ledger reservation rather than an after-the-fact counter—without requiring PostgreSQL or Redis. Here are the three design choices that made it work cleanly on SQLite, plus the real concurrency bug we hit and fixed along the way.

## 1. Integer `micro-USD` Accounting + Immutable Versioned Pricing

All monetary values in Sentinel are stored and computed as exact 64-bit integers where `1 USD = 1,000,000 micro-USD`:

```python
cost_micro_usd = (
    (input_tokens * input_price_per_million_micro_usd + 999_999) // 1_000_000
    + (output_tokens * output_price_per_million_micro_usd + 999_999) // 1_000_000
)
```

Notice two intentional properties:
- **Conservative ceiling rounding** (`+ 999_999 // 1_000_000`) ensures small calls never round down to `$0` when a non-zero price is configured.
- **No implicit `$0` fallback for missing pricing:** Every `(provider, model_id)` must have an active row in `pricing_versions` (with provenance and effective timestamps). If pricing is absent, Sentinel fails closed with HTTP `422 pricing_unavailable` before dispatching upstream.

## 2. Two-Phase Reservation Under SQLite `BEGIN IMMEDIATE`

Every billable request executes a two-phase lifecycle:

1. **Pre-dispatch admission (`BEGIN IMMEDIATE`):** Compute a conservative upper-bound input token estimate (including serialized `tools` schemas and `tool_calls` history) plus `max_tokens`. Inside a single `BEGIN IMMEDIATE` write transaction, sum `committed_micro_usd + active_reserved_micro_usd` across every applicable budget (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`). If every budget has headroom, insert a `budget_reservations` row in state `reserved` and commit. Otherwise roll back and return `402 budget_exceeded` **before** calling any provider (and `402` never triggers fallback).
2. **Idempotent post-dispatch settlement:**
   - **Normal completion with valid usage:** Transition the reservation from `reserved → settled` and commit reconciled integer `micro-USD`. Duplicate settlement calls are no-ops.
   - **Pre-dispatch failure (e.g., `ConnectTimeout`, `401` before execution):** Release the reservation (`reserved → released`) so headroom returns immediately.
   - **Ambiguous outcome (post-dispatch `ReadTimeout`, mid-stream client disconnect before final usage, or missing/malformed provider usage metadata):** Mark `reserved → unknown_outcome` and **retain** the reserved amount against the budget. Because the provider may have billed tokens we cannot verify, Sentinel refuses to pretend the call cost `$0`.

## 3. The Real SQLite Concurrency Bug We Caught Under a 16-Way Burst

Early on, our unit tests passed—until we fired 16 simultaneous HTTP requests at a live Uvicorn process with a `1,000 micro-USD` budget. Two subtle SQLite traps showed up immediately:

1. **Per-connection `PRAGMA journal_mode = WAL` contention:** With SQLAlchemy `NullPool`, running `PRAGMA journal_mode = WAL` inside the connection `connect` hook caused concurrent connections to contend for a write lock on the DB header *even for pure reads*. Moving `journal_mode = WAL` to a one-time initialization at engine startup eliminated the contention while keeping `busy_timeout` and `foreign_keys = ON` per connection.
2. **Deferred read-to-write lock upgrades:** SQLite's default `BEGIN DEFERRED` lets two transactions take a shared `READ` lock and then deadlock with `SQLITE_BUSY` (ignoring `busy_timeout`) when both upgrade to `WRITE`. Switching standalone write paths (`UsageAndPricingService`, `AuditService`, debounced `last_used_at` updates, and `BudgetService`) to explicit `BEGIN IMMEDIATE` fixed the burst cleanly.

With both fixes in place, the live-process 16-way HTTP test deterministically admits `3` requests (`200 OK`, `600 micro-USD` committed) and denies `13` (`402 budget_exceeded`, `0` extra upstream calls).

## Honest Boundaries

SQLite `BEGIN IMMEDIATE` does not magically turn a single process into a distributed cluster, and gateway reservations are **not** a hard upstream provider billing cap (character-heuristic input estimates and provider price changes still exist, so set provider-side billing alerts too). Within its intended scope—a single-instance, single-worker (`--workers 1`) self-hosted BYOK gateway—it delivers deterministic spend admission with zero external infrastructure.

Code & reproducible E2E script (`uv run python scripts/verify_e2e_terminal.py`):  
https://github.com/Rizvee355/llm-sentinel-gateway
