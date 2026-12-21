# Security Policy — LLM Sentinel Gateway

## Security Posture & Honest Scope

LLM Sentinel Gateway is engineered with defense-in-depth defaults for self-hosted BYOK operation:
- One-way keyed hashing (`HMAC-SHA256` with server pepper) for client API keys (`sgw_...`).
- Strict separation between client inference keys (`Authorization: Bearer`) and administrative access (`X-Admin-Key`).
- External secret resolution by default; opt-in AES-256-GCM encrypted vault with external master keys, AAD binding, and key rotation (applicable to both built-in and custom providers).
- Mandatory structured log redaction (secrets including `AIza`, `sk-or-`, `sk-proj-`, `sk-ant-`, `AKIA/ASIA`, `sgw_`, `Bearer`, and prompt content redacted by default).
- Hardcoded HTTPS host allowlists for built-in providers (`gemini`, `openrouter`, `bedrock`, `openai`, `anthropic`) and DNS-validation + IP-pinning + redirect blocking (`follow_redirects=False`) for admin-configured custom OpenAI-compatible providers.
- Automated dependency auditing (`pip-audit`) in CI and non-root, read-only rootfs container execution.

**Disclaimer:** This open-source project has **not** undergone an independent third-party penetration test or formal security certification. Operators must review [THREAT_MODEL.md](THREAT_MODEL.md) before deploying outside trusted local or private networks.

## Operational Hardening Checklist

1. **Never commit secrets:** Keep `.env`, master keys, and SQLite databases out of version control.
2. **Restrict local file permissions:**
   ```bash
   chmod 600 .env
   chmod 700 data/
   chmod 600 data/sentinel.db
   ```
3. **Generate high-entropy keys:**
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
4. **Protect `/v1/admin/*`:** Bind the gateway to `127.0.0.1` or place `/v1/admin/*` behind an internal network ACL and TLS reverse proxy.
5. **Custom OpenAI-Compatible Provider Network Discipline:**
   - Leave `SENTINEL_ALLOW_LOCAL_HTTP_PROVIDERS=false` and `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS=[]` unless you explicitly need a local HTTP runtime such as Ollama.
   - Scope `SENTINEL_TRUSTED_LOCAL_PROVIDER_HOSTS` and `SENTINEL_TRUSTED_PRIVATE_PROVIDER_CIDRS` strictly to exact hostnames/CIDRs running trusted inference services.
   - Never pass custom provider API keys inside `custom_headers` or SQLite provider config rows — supply them exclusively via `SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY`, mounted secret files, or the AES-256-GCM vault.
   - Cloud metadata ranges (`169.254.0.0/16`, `fe80::/10`, `0.0.0.0/8`) are unconditionally blocked and cannot be allowlisted.
6. **Vault Master-Key Custody:** If enabling `SENTINEL_CREDENTIAL_MODE=vault`, read [docs/security/CREDENTIAL_VAULT_GUIDE.md](docs/security/CREDENTIAL_VAULT_GUIDE.md) first. Losing the external master key permanently makes vaulted provider credentials unrecoverable.
7. **Data Retention:** Prompts and model responses are not stored in SQLite and are redacted from logs by default. Usage metadata, budget reservations, and redacted audit events persist in SQLite until archived or purged by the operator.

## Reporting a Vulnerability

Please **do not** open public GitHub issues for suspected security vulnerabilities.

Instead, report security findings privately through GitHub Security Advisories (Private Vulnerability Reporting) on the repository once published, or directly to the repository maintainer with:
- A clear description of the vulnerability and affected component/file.
- Minimal reproduction steps or proof-of-concept.
- Potential impact assessment.

Reports will be acknowledged promptly, investigated, and coordinated for disclosure after a fix is verified.
