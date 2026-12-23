# Storyboard — LLM Sentinel Gateway Launch Video

- **Format**: 1920 × 1080 (16:9), 30 FPS, 68.0 seconds (2,040 frames)
- **Visual Identity Source of Truth**: `docs/assets/hero-banner.svg` and `docs/assets/demo-video-placeholder.svg`
- **Palette**: Obsidian Black `#101010` (`#0D0D0D`–`#161616`), Graphite `#393939` (`#1B1B1B`–`#6E6E6E`), Wine Red `#9B0000` (`#B81414` / `#C91D1D` accents), Crisp White `#FFFFFF`, Muted Gray `#BDBDBD` / `#8C8C8C`
- **Typography**: `Inter` (UI & display) + `JetBrains Mono` (endpoints, headers, JSON, terminal)
- **Audio**: Subtle cinematic ambient sound design (low atmospheric sub/air bed, soft digital node pulses, restrained air transition swells, crisp interface ticks). No musical song or loud soundtrack.

---

## Scene Breakdown & Transitions

### Scene 1 — The Identity (`0.0s – 8.0s`, duration `8.0s`)
- **Visuals**: Opens in near darkness with subtle deep-field neural points visible on frame 0. Fine graphite and selective wine-red neural wave ribbons emerge across the frame with slow depth parallax. Center-stage, the exact hexagonal neural-network brand mark (verbatim geometry from `hero-banner.svg`) constructs sequentially: recessed back-plane lattice → perimeter & inner structural links draw in → translucent dimensional facets appear → outer & relay spheres illuminate → active wine-red Y-routing pathways ignite → central Sentinel Nexus core activates. At `3.2s`, the mark settles to the left of the lockup as `OPEN-SOURCE · SELF-HOSTED · BYOK`, **LLM SENTINEL** / **GATEWAY**, the wine accent bar, and **YOUR KEYS. YOUR PROVIDERS. YOUR GATEWAY.** reveal with crisp blur-sharpen typography.
- **Transition out (`7.4s – 8.0s`)**: Lockup dissolves with subtle blur-out as camera glides forward through the neural wave field into Scene 2.

### Scene 2 — The Problem (`8.0s – 17.0s`, duration `9.0s`)
- **Visuals**: Five minimal frosted-glass provider cards (`16px` radius, translucent graphite, hairline border, soft shadows) materialize separated across the dark digital field:
  1. `OPENAI` — `POST /v1/chat/completions` · Bearer + Org
  2. `ANTHROPIC` — `POST /v1/messages` · `x-api-key` + version
  3. `GOOGLE GEMINI` — `v1beta generateContent` · `x-goog-api-key`
  4. `AWS BEDROCK` — `Converse / ConverseStream` · IAM SigV4
  5. `OPENROUTER & CUSTOM` — distinct base URLs · headers
- Faint disconnected dashed lines and four concise operational-friction pills reveal cleanly beside the scattered field: `Scattered Provider Keys`, `Divergent Auth & Schemas`, `Uncoordinated Rate Limits`, `No Unified Budget Admission`.
- Headline locks at upper title-safe anchor: **MULTIPLE PROVIDERS. ONE CONTROL POINT.**
- **Transition out (`16.4s – 17.0s`)**: Scattered cards draw inward toward a unified horizontal architecture axis, handing off directly into Scene 3.

### Scene 3 — The Gateway (`17.0s – 30.0s`, duration `13.0s`)
- **Visuals**: Preserves the exact spatial request-flow diagram from `demo-video-placeholder.svg` at full 1080p clarity inside a large frosted-glass panel (`CONTROLLED REQUEST FLOW`):
  - Left node: **YOUR APP** (`Bearer sgw_...`)
  - Illuminated wine-red conduit labeled **OpenAI-Compatible API** (`POST /v1/chat/completions`)
  - Elevated central wine-tinted glass node: **SENTINEL GATEWAY** (`AUTH · POLICY · ROUTING · USAGE`) with subtle wine-red environmental bloom behind it
  - Precision routing tree branching to three configured provider nodes: **OPENAI · ANTHROPIC**, **GEMINI · BEDROCK**, **OPENROUTER · CUSTOM**
- Step-by-step light-pulse flow animation travels cleanly along:
  `Client → OpenAI-compatible API → Gateway → Configured Provider` (and returns response back to Client), illuminating each stage tag along a clean flow legend beneath the panel.
- On-screen message: **ONE SELF-HOSTED GATEWAY. YOUR CONFIGURED PROVIDERS.**
- **Transition out (`29.4s – 30.0s`)**: Central Gateway panel expands smoothly into the structured capability workspace of Scene 4.

### Scene 4 — Core Capabilities (`30.0s – 48.0s`, duration `18.0s`)
- **Visuals**: A clean two-column frosted-glass developer workspace: left rail shows the 7 numbered capabilities with an active wine-red indicator smoothly stepping down; right stage displays a crisp, authentic visual demonstration for each capability (~2.55s each, zero invented metrics or fake dashboards):
  1. `30.0–32.5s` **OpenAI-Compatible API** — `POST /v1/chat/completions` (Sync & SSE) + `GET /v1/models` with normalized schema & headers.
  2. `32.5–35.0s` **Multiple Provider Configurations** — Six provider integrations (`openai`, `anthropic`, `gemini`, `bedrock`, `openrouter`, custom OpenAI-compatible).
  3. `35.0–37.6s` **Deterministic Provider Routing** — Explicit admin policy (`POST /v1/admin/routing-policies`): ordered targets `[target_1 → target_2]`, no automatic model substitution.
  4. `37.6–40.2s` **Provider-Level Fallback** — Transient `429` / `503` steps cleanly to next configured target; `401` auth & `402` budget denials fail closed without fallback.
  5. `40.2–42.8s` **Rate Limits & Budget Admission** — Per-key RPM & concurrency leases (`X-RateLimit-*`) + atomic SQLite `BEGIN IMMEDIATE` integer `micro-USD` pre-dispatch reservation (`402` fail-closed).
  6. `42.8–45.4s` **Usage Accounting & Observability** — Auditable usage ledger (`GET /v1/admin/usage`), `reconciled_cost_micro_usd`, `/health`, `/ready`, JSON & Prometheus metrics, redacted `structlog`.
  7. `45.4–48.0s` **Security Controls & Audit Logging** — HMAC-SHA256 `sgw_...` keys, BYOK external secrets or opt-in AES-256-GCM vault, SSRF/IP-pinning, immutable `/v1/admin/audit-events`.
- **Transition out (`47.4s – 48.0s`)**: Workspace clears with subtle blur-out into the live developer terminal environment of Scene 5.

### Scene 5 — Developer Control (`48.0s – 60.0s`, duration `12.0s`)
- **Visuals**: Split frosted-glass technical showcase:
  - Left frosted terminal card: authentic `curl` request to `http://127.0.0.1:8000/v1/chat/completions` with `Authorization: Bearer sgw_live_••••••••`, `"model": "openai:gpt-4.1-mini"`, `"max_tokens": 64`.
  - Right frosted gateway trace card: compact live transit visualizer (`Client → Sentinel Gateway → openai:gpt-4.1-mini → Client`) stepping cleanly through `1. Auth & Scope` → `2. RPM & Lease` → `3. Budget Reserved` → `4. Provider Dispatch` → `5. 200 OK · Settled`.
  - Terminal receives real response headers (`HTTP/1.1 200 OK`, `X-Request-ID`, `X-Sentinel-Provider: openai`, `X-RateLimit-Remaining: 59`) and authentic JSON payload containing `"usage"` (`prompt_tokens: 12`, `completion_tokens: 2`) and `"sentinel"` (`provider: "openai"`, `reconciled_cost_micro_usd: 8`, `billing_certainty: "reconciled"`, `fallback_used: false`).
  - Subtle note confirms gateway-side admission & accounting while upstream provider credentials and billing remain under operator ownership.
- On-screen message: **YOUR INFRASTRUCTURE. YOUR CREDENTIALS. YOUR CONTROL.**
- **Transition out (`59.4s – 60.0s`)**: Terminal and trace cards gently blur and recede into the dark neural wave field.

### Scene 6 — Closing Identity (`60.0s – 68.0s`, duration `8.0s`)
- **Visuals**: Full return to the dark dimensional neural-network wave environment. The wave motion smoothly decelerates and settles into calm stillness by `66.0s`. Centered, the exact hexagonal neural-network brand mark emerges cleanly with its restrained wine-red aura, paired with:
  - **LLM SENTINEL GATEWAY**
  - Wine-red accent rule
  - **YOUR KEYS. YOUR PROVIDERS. YOUR GATEWAY.**
  - Subtle bottom architectural divider and quiet metadata line: `APACHE-2.0 · SELF-HOSTED · PYTHON · FASTAPI`
- Holds dead still on the clean dark identity frame for the final 2.5 seconds (`65.5s – 68.0s`).
