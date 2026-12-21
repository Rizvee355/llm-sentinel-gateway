"""External credential resolver reading mounted secret files, env vars, and AWS IAM chain."""

from __future__ import annotations

import os

from sentinel.config import Settings
from sentinel.core.exceptions import ErrorCategory, ProviderError
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.models import ProviderId

_PROVIDER_ENV_VARS: dict[ProviderId, str] = {
    ProviderId.GEMINI: "GEMINI_API_KEY",
    ProviderId.OPENROUTER: "OPENROUTER_API_KEY",
}

_PROVIDER_SECRET_FILES: dict[ProviderId, str] = {
    ProviderId.GEMINI: "gemini_api_key",
    ProviderId.OPENROUTER: "openrouter_api_key",
}


class ExternalCredentialResolver:
    """Default, simplest BYOK credential resolver.

    Resolution order:
    1. Mounted secret file in ``SENTINEL_EXTERNAL_SECRETS_DIR`` (e.g. Docker secrets / tmpfs)
    2. Standard provider environment variable (``GEMINI_API_KEY``, ``OPENROUTER_API_KEY``)
    3. For AWS Bedrock: standard AWS SDK default credential chain / IAM role with
       ``SENTINEL_BEDROCK_REGION`` (and optional ``SENTINEL_BEDROCK_PROFILE``).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def resolve(self, provider: ProviderId, *, label: str = "default") -> ResolvedCredential:
        if provider == ProviderId.BEDROCK:
            region = os.environ.get("AWS_REGION") or self._settings.bedrock_region
            profile = os.environ.get("AWS_PROFILE") or self._settings.bedrock_profile
            return ResolvedCredential(
                provider=ProviderId.BEDROCK,
                source="aws_default_chain",
                aws_region=region,
                aws_profile=profile,
                use_default_aws_chain=True,
            )

        # 1. Mounted external secret file (never traverse outside configured directory)
        secret_dir = self._settings.external_secrets_dir
        if secret_dir is not None:
            filename = _PROVIDER_SECRET_FILES[provider]
            if label != "default":
                safe_label = "".join(ch for ch in label if ch.isalnum() or ch in ("_", "-"))
                candidate_path = (secret_dir / f"{filename}_{safe_label}").resolve()
            else:
                candidate_path = (secret_dir / filename).resolve()
            resolved_root = secret_dir.resolve()
            if candidate_path.is_relative_to(resolved_root) and candidate_path.is_file():
                value = candidate_path.read_text(encoding="utf-8").strip()
                if value:
                    return ResolvedCredential(
                        provider=provider,
                        source="external_file",
                        api_key=value,
                    )

        # 2. Environment variable
        env_var = _PROVIDER_ENV_VARS[provider]
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return ResolvedCredential(
                provider=provider,
                source="external_env",
                api_key=env_val,
            )

        raise ProviderError(
            f"Credentials for provider '{provider.value}' are not configured in external mode",
            provider=provider.value,
            category=ErrorCategory.PROVIDER_AUTH,
            code="provider_credentials_missing",
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=False,
        )
