# Budget Accounting & Atomic Reservations — LLM Sentinel Gateway

> **Critical Honest Boundary:** LLM Sentinel Gateway enforces **gateway-side admission controls**, NOT provider-side hard billing caps. Upstream providers may tokenize prompts differently from pre-dispatch heuristics, update prices before the operator registers a new pricing version, emit delayed or omitted usage metadata, or still charge for requests that time out mid-flight. Always configure billing alerts/caps in your upstream provider consoles as a second line of defense.

---

## 1. Fixed-Precision Integer Arithmetic (`micro-USD`)

All monetary values are stored and calculated as **exact 64-bit integers** in `micro-USD`:
- `1 USD = 1,000,000 micro-USD` (`$0.000001` per unit).
- Pricing rates are stored as integer `micro-USD` per `1,000,000` tokens (e.g., `$0.15 / 1M tokens` = `150,000`).
- Cost calculation (`compute_cost_micro_usd` in `src/sentinel/core/models.py`):
  ```python
  total_pico_usd = (
      input_tokens * input_price_per_million_micro_usd
      + output_tokens * output_price_per_million_micro_usd
  )
  cost_micro_usd = (total_pico_usd + 999_999) // 1_000_000
  ```
- Single-step **ceiling rounding** guarantees zero floating-point drift and ensures positive token usage is never rounded down to `$0`.

---

## 2. Five Distinct Cost Concepts

LLM Sentinel Gateway never conflates estimates with actual spend:

| Concept | Field / Table | Meaning |
| --- | --- | --- |
| **Estimated Cost** | `estimated_cost_micro_usd` | Conservative upper-bound pre-dispatch estimate from `estimate_input_tokens(messages)` + `max_tokens` × active versioned pricing. |
| **Reserved Cost** | `reserved_cost_micro_usd` | Amount atomically locked against all applicable budgets inside SQLite `BEGIN IMMEDIATE` before provider dispatch. |
| **Reported Usage** | `reported_prompt_tokens`, `reported_completion_tokens` | Exact token counts returned by the upstream provider (`None` if omitted or malformed). |
| **Reconciled Cost** | `reconciled_cost_micro_usd` | Fixed-precision cost computed from reported usage and the **locked** `pricing_version_id` captured at admission (`None` if usage was unavailable). |
| **Unknown Outcome** | `status='unknown_outcome'`, `billing_certainty='unknown'` | Request may have executed upstream (read timeout, mid-stream error, client disconnect, or missing usage metadata). Reservation remains conservatively held at `reserved_cost_micro_usd`. |

---

## 3. Versioned Pricing & Unknown Pricing Policy

- Updating a model's price via `POST /v1/admin/pricing` deactivates the prior version (`effective_to = now`) and appends a new immutable version (`version = N + 1`). Historical usage records retain their original `pricing_version_id` so in-flight and historical reconciliations never silently drift.
- **Unknown pricing fails closed:** If no active pricing record exists for `(provider, model_id)`, the gateway returns `422 pricing_unavailable` before dispatch. Unknown pricing is **never** treated as `$0`.

---

## 4. Multi-Scope Atomic Reservations & Settlement State Machine

Budgets support `scope ∈ {global, user, api_key}` and `period ∈ {daily, monthly, per_request}` with explicit IANA `reset_timezone` windows.

```mermaid
stateDiagram-v2
    [*] --> reserved : BEGIN IMMEDIATE (all scopes pass)
    reserved --> settled : Provider returns valid usage\n(effective_charged = reconciled_cost)
    reserved --> released : Failure BEFORE dispatch\n(dispatch_confirmed=False -> effective_charged = 0)
    reserved --> unknown_outcome : Post-dispatch timeout / disconnect /\nmissing usage (effective_charged = reserved_cost)
    settled --> settled : Duplicate settle() (idempotent)
    released --> released : Duplicate release() (idempotent)
    unknown_outcome --> unknown_outcome : Idempotent hold
```

- **Concurrency guarantee (single-instance SQLite):** `BudgetService.reserve()` runs inside `BEGIN IMMEDIATE`, serializing concurrent requests via SQLite's write lock + `busy_timeout`. Verified with a 24-thread barrier race test (`tests/integration/test_budgets_concurrency.py`).
- **Fail-closed on DB errors:** If SQLite is locked past `busy_timeout` or unavailable, `reserve()` raises `BudgetVerificationError` (`503`) and blocks provider dispatch.
- **No fallback on budget denial:** `BudgetExceededError` (`402`) immediately aborts the request with zero provider calls and zero fallback attempts.
