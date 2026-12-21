"""External credential resolver reading mounted secret files, env vars, and AWS IAM chain."""

from __future__ import annotations

import os
import re

from sentinel.config import Settings
from sentinel.core.exceptions import ErrorCategory, ProviderError
from sentinel.core.interfaces.credentials import ResolvedCredential
from sentinel.core.models import ProviderId, validate_provider_key

_BUILTIN_ENV_VARS: dict[str, str] = {
    ProviderId.GEMINI.value: "GEMINI_API_KEY",
    ProviderId.OPENROUTER.value: "OPENROUTER_API_KEY",
    ProviderId.OPENAI.value: "OPENAI_API_KEY",
    ProviderId.ANTHROPIC.value: "ANTHROPIC_API_KEY",
}

_BUILTIN_SECRET_FILES: dict[str, str] = {
    ProviderId.GEMINI.value: "gemini_api_key",
    ProviderId.OPENROUTER.value: "openrouter_api_key",
    ProviderId.OPENAI.value: "openai_api_key",
    ProviderId.ANTHROPIC.value: "anthropic_api_key",
}


def _custom_env_var_name(provider_key: str) -> str:
    safe_upper = re.sub(r"[^A-Za-z0-9]+", "_", provider_key).upper().strip("_")
    return f"SENTINEL_CUSTOM_PROVIDER_{safe_upper}_API_KEY"


def _custom_secret_filename(provider_key: str) -> str:
    safe_lower = re.sub(r"[^a-z0-9]+", "_", provider_key.lower()).strip("_")
    return f"{safe_lower}_api_key"


class ExternalCredentialResolver:
    """Default, simplest BYOK credential resolver.

    Resolution order:
    1. Mounted secret file in ``SENTINEL_EXTERNAL_SECRETS_DIR`` (e.g. Docker secrets / tmpfs)
    2. Standard provider environment variable (``GEMINI_API_KEY``, ``OPENROUTER_API_KEY``,
       ``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``, or ``SENTINEL_CUSTOM_PROVIDER_<ID>_API_KEY``)
    3. For AWS Bedrock: standard AWS SDK default credential chain / IAM role with
       ``SENTINEL_BEDROCK_REGION`` (and optional ``SENTINEL_BEDROCK_PROFILE``).
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def resolve(
        self,
        provider: str,
        *,
        label: str = "default",
        required: bool = True,
    ) -> ResolvedCredential:
        provider_key = validate_provider_key(str(provider))

        if provider_key == ProviderId.BEDROCK.value:
            region = os.environ.get("AWS_REGION") or self._settings.bedrock_region
            profile = os.environ.get("AWS_PROFILE") or self._settings.bedrock_profile
            return ResolvedCredential(
                provider=ProviderId.BEDROCK.value,
                source="aws_default_chain",
                aws_region=region,
                aws_profile=profile,
                use_default_aws_chain=True,
            )

        # 1. Mounted external secret file (never traverse outside configured directory)
        secret_dir = self._settings.external_secrets_dir
        if secret_dir is not None:
            base_filename = _BUILTIN_SECRET_FILES.get(
                provider_key, _custom_secret_filename(provider_key)
            )
            if label != "default":
                safe_label = "".join(ch for ch in label if ch.isalnum() or ch in ("_", "-"))
                candidate_path = (secret_dir / f"{base_filename}_{safe_label}").resolve()
            else:
                candidate_path = (secret_dir / base_filename).resolve()
            resolved_root = secret_dir.resolve()
            if candidate_path.is_relative_to(resolved_root) and candidate_path.is_file():
                value = candidate_path.read_text(encoding="utf-8").strip()
                if value:
                    return ResolvedCredential(
                        provider=provider_key,
                        source="external_file",
                        api_key=value,
                    )

        # 2. Environment variable
        env_var = _BUILTIN_ENV_VARS.get(provider_key, _custom_env_var_name(provider_key))
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return ResolvedCredential(
                provider=provider_key,
                source="external_env",
                api_key=env_val,
            )

        if not required:
            return ResolvedCredential(
                provider=provider_key,
                source="none",
                api_key=None,
            )

        raise ProviderError(
            f"Credentials for provider '{provider_key}' are not configured in external mode",
            provider=provider_key,
            category=ErrorCategory.PROVIDER_AUTH,
            code="provider_credentials_missing",
            retryable=False,
            fallback_eligible=False,
            dispatch_confirmed=False,
        )
