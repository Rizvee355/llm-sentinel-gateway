# Architecture — LLM Sentinel Gateway

## Architectural Style

LLM Sentinel Gateway is a **single deployable modular monolith** written in Python 3.12+ using FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic, and SQLite. See [ADR-001](docs/adr/ADR-001-modular-monolith.md).

### Module Boundaries and Dependency Direction

```mermaid
flowchart TD
    API["api/ (FastAPI routes, middleware, schemas, HTTP error map)"]
    MOD["modules/ (auth, credentials, providers, routing, budgets, rate_limits, usage, audit)"]
    CORE["core/ (domain models, fixed-precision money, protocols, domain exceptions)"]
    INFRA["infrastructure/ (database, encryption, logging, observability)"]
    MAIN["main.py (application factory & lifespan composition root)"]

    MAIN --> API
    MAIN --> MOD
    MAIN --> INFRA
    API --> MOD
    API --> CORE
    MOD --> CORE
    MOD --> INFRA
    INFRA --> CORE
```

**Enforced dependency invariants** (verified automatically by `tests/security/test_hardening_adversarial.py`):
- `src/sentinel/core/` **never** imports `fastapi`, `starlette`, `sqlalchemy`, `alembic`, `httpx`, `boto3`, or `botocore`.
- `src/sentinel/api/` contains transport wiring, input validation, and HTTP error mapping only — no budget, routing, or cryptographic business rules.
- Provider adapters (`modules/providers/`) never make budget decisions; budget logic (`modules/budgets/`) never invokes provider SDKs.

---

## End-to-End Inference Request Lifecycle

```mermaid
sequenceDiagram
    participant C as Client
    participant MW as Middleware + API
    participant Auth as AuthService
    participant RL as RateLimitService
    participant Rt as RoutingService
    participant Use as UsageAndPricingService
    participant Bud as BudgetService (SQLite)
    participant Cred as CredentialResolver
    participant Prov as ProviderAdapter

    C->>MW: POST /v1/chat/completions (Bearer sgw_...)
    MW->>MW: Bind X-Request-ID & enforce max_request_body_bytes
    MW->>Auth: Authenticate hashed key + verify scope (inference:chat)
    MW->>RL: Acquire per-key RPM + in-flight ConcurrencyLease
    MW->>Rt: Resolve deterministic RoutePlan (policy alias or direct model)
    loop For each ordered target (and bounded retries)
        MW->>MW: Verify API-key allowed_models + provider capabilities
        MW->>Use: Load active PricingVersion + conservative upper-bound CostEstimate
        MW->>MW: Enforce fallback cost-increase guard (if fallback attempt)
        MW->>Bud: BEGIN IMMEDIATE -> check all active budgets -> INSERT reservation
        alt Budget Exceeded or DB Unavailable
            Bud-->>C: 402 budget_exceeded / 503 budget_unverifiable (NO dispatch, NO fallback)
        end
        MW->>Cred: Resolve provider credential (external or AES-256-GCM vault)
        MW->>Prov: Dispatch bounded-timeout generate() or stream()
        alt Provider Succeeds
            Prov-->>MW: Normalized response + TokenUsage
            MW->>Use: Reconcile usage against locked pricing_version_id
            MW->>Bud: Idempotent settle() (or mark_unknown_outcome if usage missing)
            MW->>Use: Write UsageRecord + AuditEvent + Metrics
            MW-->>C: 200 OK (JSON or SSE) + X-RateLimit-* + X-Sentinel-* headers
        else Provider Fails
            alt dispatch_confirmed == False (e.g. ConnectTimeout, 429, 503, 401)
                MW->>Bud: release(dispatch_confirmed=False) -> effective_charged = 0
            else dispatch_confirmed == True (e.g. ReadTimeout, 500/502/504, mid-stream err)
                MW->>Bud: mark_unknown_outcome() -> conservative hold retained
            end
            Note over MW: Retry/fallback ONLY if error is classified retryable/fallback_eligible & within deadline
        end
    end
    MW->>RL: Release ConcurrencyLease (always in finally)
```

---

## Persistence Design (SQLite-First)

See [ADR-002](docs/adr/ADR-002-sqlite-first-persistence.md).

All persistent state resides in SQLite managed through SQLAlchemy 2.x ORM models (`src/sentinel/infrastructure/database/models.py`) and Alembic migrations (`migrations/versions/0001` through `0005`):

| Table | Purpose |
| --- | --- |
| `gateway_users` | Logical owner identities for keys and user-scoped budgets |
| `gateway_api_keys` | Irreversible keyed hashes (`hmac-sha256$v1$...`), prefixes, scopes, model allowlists, RPM/concurrency overrides, revocation state |
| `provider_credentials` | Opt-in AES-256-GCM ciphertext, nonces, and key versions (never plaintext) |
| `pricing_versions` | Immutable versioned model pricing rates (`micro-USD` per 1M tokens) with provenance and effective dates |
| `budgets` | Multi-scope spending limits (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) with IANA timezone reset windows |
| `budget_reservations` | Atomic pre-dispatch holds (`reserved` → `settled` / `released` / `unknown_outcome`) keyed by unique `idempotency_key` |
| `usage_records` | Auditable ledger recording estimated, reserved, reported, and reconciled costs plus routing traces |
| `routing_policies` | Deterministic ordered target lists, bounded retry counts, fallback flags, and cost-increase guards |
| `audit_events` | Immutable redacted security and operational audit trail |

### Concurrency Serialization in SQLite

Every connection executes `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = <ms>`, and (for file-backed DBs) `PRAGMA journal_mode = WAL` + `PRAGMA synchronous = NORMAL`. Write transactions for budget admission (`BudgetService.reserve`), settlement, and pricing updates use `DatabaseManager.immediate_transaction()`, which sets `isolation_level = None` on the DBAPI connection and emits explicit `BEGIN IMMEDIATE`. This acquires SQLite's write lock up front so concurrent threads wait cleanly on `busy_timeout` instead of encountering deferred-to-write lock-upgrade deadlocks.

### Deployment Model Constraint

LLM Sentinel Gateway `v0.1.0` targets **single-instance, single-worker (`uvicorn --workers 1`) deployment**. Rate limits and concurrency leases are held in process memory (no Redis). Running multiple gateway processes against one SQLite file is unsupported and untested.
