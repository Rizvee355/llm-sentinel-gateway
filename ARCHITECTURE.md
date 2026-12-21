# Architecture — LLM Sentinel Gateway

## Architectural Style

LLM Sentinel Gateway is a **single deployable modular monolith** written in Python 3.12+ using FastAPI, Pydantic Settings, SQLAlchemy 2.x, Alembic, and SQLite. See [ADR-001](docs/adr/ADR-001-modular-monolith.md) and [ADR-005](docs/adr/ADR-005-provider-expansion-and-custom-ssrf-controls.md).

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

## Provider Registry Architecture

`ProviderRegistry` (`src/sentinel/modules/providers/registry.py`) maps validated lowercase provider slugs (`str`) to `ProviderAdapter` instances:
1. **Five built-in adapters** registered at startup (`main.py`): `gemini`, `openrouter`, `bedrock`, `openai`, `anthropic`.
2. **Dynamic custom OpenAI-compatible adapters** loaded from the `custom_providers` SQLite table on startup via `CustomProviderService.load_all_into_registry()` and updated live when administrators call `POST`/`DELETE /v1/admin/custom-providers`.
3. **Colon-safe model resolution:** `find_provider_for_model()` checks whether the prefix before the first `:` matches a registered provider key before splitting, allowing both qualified (`local-ollama:qwen3:8b`, `bedrock:amazon.nova-lite-v1:0`) and bare colon-containing model IDs (`qwen3:8b`, `amazon.nova-lite-v1:0`) to route deterministically.
4. **Zero duplicated gateway logic:** Every provider—built-in or custom—passes through the exact same `GatewayOrchestrator` pipeline (auth → rate limits → routing → capability checks → versioned pricing → atomic budget reservation → credential resolution → adapter dispatch → settlement → usage/audit/metrics).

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
    MW->>Auth: Read-only key lookup + verify scope (inference:chat) + debounced last_used_at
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
        MW->>Cred: Resolve provider credential (external or AES-256-GCM vault; optional for unauthenticated custom)
        MW->>Prov: Dispatch bounded-timeout generate() or stream() (SSRF/IP-pinned for custom)
        alt Provider Succeeds
            Prov-->>MW: Normalized response + TokenUsage
            MW->>Use: Reconcile usage against locked pricing_version_id
            MW->>Bud: Idempotent settle() (or mark_unknown_outcome if usage missing)
            MW->>Use: Write UsageRecord (BEGIN IMMEDIATE) + AuditEvent + Metrics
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

All persistent state resides in SQLite managed through SQLAlchemy 2.x ORM models (`src/sentinel/infrastructure/database/models.py`) and Alembic migrations (`migrations/versions/0001` through `0006`):

| Table | Purpose |
| --- | --- |
| `gateway_users` | Logical owner identities for keys and user-scoped budgets |
| `gateway_api_keys` | Irreversible keyed hashes (`hmac-sha256$v1$...`), prefixes, scopes, model allowlists, RPM/concurrency overrides, revocation state |
| `provider_credentials` | Opt-in AES-256-GCM ciphertext, nonces, and key versions for built-in or custom providers (never plaintext) |
| `pricing_versions` | Immutable versioned model pricing rates (`micro-USD` per 1M tokens) with provenance and effective dates |
| `budgets` | Multi-scope spending limits (`global`, `user`, `api_key` × `daily`, `monthly`, `per_request`) with IANA timezone reset windows |
| `budget_reservations` | Atomic pre-dispatch holds (`reserved` → `settled` / `released` / `unknown_outcome`) keyed by unique `idempotency_key` |
| `usage_records` | Auditable ledger recording estimated, reserved, reported, and reconciled costs plus routing traces |
| `routing_policies` | Deterministic ordered target lists, bounded retry counts, fallback flags, and cost-increase guards |
| `custom_providers` | Admin-managed OpenAI-compatible provider configurations (base URL, models, sanitized custom headers, capability flags, SSRF opt-in flags; never stores API keys) |
| `audit_events` | Immutable redacted security and operational audit trail |

### Concurrency Serialization in SQLite

- `PRAGMA journal_mode = WAL` is persisted **once** at engine initialization via `engine.raw_connection()` outside any SQLAlchemy transaction (avoiding per-connection `NullPool` header write-lock contention).
- Every connection sets connection-local pragmas: `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = <ms>`, and `PRAGMA synchronous = NORMAL`.
- Write transactions for budget admission (`BudgetService.reserve`), settlement, usage ledger inserts, audit writes, and debounced `last_used_at` updates execute inside `DatabaseManager.immediate_transaction()` (`BEGIN IMMEDIATE`), acquiring SQLite's write lock up front so concurrent requests wait cleanly on `busy_timeout` instead of failing with deferred read-to-write lock-upgrade errors.

### Deployment Model Constraint

LLM Sentinel Gateway targets **single-instance, single-worker (`uvicorn --workers 1`) deployment**. Rate limits and concurrency leases are held in process memory (no Redis). Running multiple gateway processes against one SQLite file is unsupported and untested.
