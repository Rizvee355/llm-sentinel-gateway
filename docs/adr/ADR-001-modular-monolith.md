# ADR-001: Modular Monolith Architecture

- **Status:** Accepted (Frozen)
- **Date:** 2026-12-21

## Context

LLM Sentinel Gateway provides authentication, credential resolution, deterministic routing, rate limiting, usage accounting, atomic budget reservations, and multi-provider adapters in a self-hosted BYOK gateway. Introducing microservices, message brokers, or distributed coordination infrastructure for an initial single-instance release adds operational failure modes, deployment friction, and distributed consistency hazards without a validated need.

## Decision

Implement LLM Sentinel Gateway as a **single deployable Python 3.12+ modular monolith** using FastAPI with explicit internal module boundaries:

- `src/sentinel/core/`: Domain primitives, value objects, interfaces/protocols, fixed-precision money arithmetic, and domain errors. Must not import FastAPI, SQLAlchemy, or provider SDKs.
- `src/sentinel/modules/`: Business modules (`auth`, `credentials`, `providers`, `routing`, `budgets`, `rate_limits`, `usage`, `audit`) depending only on `core` contracts and explicit service interfaces.
- `src/sentinel/infrastructure/`: Concrete persistence (`database`), cryptography (`encryption`), structured logging (`logging`), and telemetry (`observability`).
- `src/sentinel/api/`: HTTP routes, request/response schemas, middleware, dependency wiring, and exception-to-HTTP translation. Contains no business rules.
- `src/sentinel/main.py`: Application factory and lifespan composition root only.

## Alternatives Considered

- **Microservices (auth/budget/router services):** Rejected due to unnecessary network hops, distributed transaction complexity for atomic reservations, and poor local developer ergonomics.
- **Flat script/route-centric FastAPI app:** Rejected because mixing HTTP handlers, SQL queries, and provider SDKs destroys testability and obscures security boundaries.

## Consequences

- Clean unit and contract testing without standing up external services.
- Single binary/container deployment via `uvicorn --workers 1` or Docker Compose.
- Strict import discipline must be maintained so `core/` stays framework-agnostic.
