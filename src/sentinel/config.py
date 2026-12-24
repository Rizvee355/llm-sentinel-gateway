"""Validated application settings with safe-by-default security configuration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated configuration for LLM Sentinel Gateway.

    All secret-bearing settings use ``SecretStr`` so accidental stringification or
    repr output never leaks raw credential material.
    """

    model_config = SettingsConfigDict(
        env_prefix="SENTINEL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core runtime
    env: Literal["development", "test", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    log_prompt_content: bool = False

    # SQLite-first persistence (single-instance MVP)
    database_url: str = "sqlite:///./data/sentinel.db"
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    sqlite_wal_mode: bool = True

    # Authentication & admin isolation
    admin_api_key: SecretStr | None = None
    api_key_pepper: SecretStr | None = None

    # Credential resolution mode ("external" is default and simplest; "vault" is opt-in)
    credential_mode: Literal["external", "vault"] = "external"
    external_secrets_dir: Path | None = None

    # Vault mode master keys (kept strictly outside SQLite)
    vault_master_keys_json: SecretStr | None = None
    vault_active_key_version: str = "v1"

    # External provider configuration (also reads standard provider env vars in resolver)
    openrouter_site_url: str = "https://localhost"
    openrouter_app_name: str = "llm-sentinel-gateway"
    bedrock_region: str = "us-east-1"
    bedrock_profile: str | None = None
    openai_organization: str | None = None
    openai_project: str | None = None
    anthropic_api_version: str = "2023-06-01"

    # Custom OpenAI-compatible provider network security controls (safe-by-default)
    # Local HTTP and private-network targets are DENIED by default and require explicit opt-in
    # plus explicit administrative host/CIDR allowlisting.
    allow_local_http_providers: bool = False
    trusted_local_provider_hosts: list[str] = Field(default_factory=list)
    trusted_private_provider_cidrs: list[str] = Field(default_factory=list)

    # Request validation & safety bounds
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)
    max_output_tokens_ceiling: int = Field(default=8192, ge=1, le=131_072)
    default_max_output_tokens: int = Field(default=1024, ge=1, le=131_072)
    default_provider_timeout_seconds: float = Field(default=30.0, gt=0.1, le=300.0)
    max_total_request_timeout_seconds: float = Field(default=60.0, gt=0.1, le=600.0)
    default_rate_limit_rpm: int = Field(default=60, ge=1, le=100_000)
    default_max_concurrency: int = Field(default=10, ge=1, le=1000)

    # Restrictive CORS by default
    cors_allowed_origins: list[str] = Field(default_factory=list)

    # Observability (OpenTelemetry opt-in)
    otel_enabled: bool = False
    otel_service_name: str = "llm-sentinel-gateway"

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        if not value.startswith("sqlite:///") and value != "sqlite:///:memory:":
            raise ValueError(
                "Only SQLite database URLs (sqlite:///...) are supported in the initial release."
            )
        return value

    @field_validator("admin_api_key")
    @classmethod
    def validate_admin_api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        normalized = value.get_secret_value().strip()
        if not normalized:
            return None
        if "\r" in normalized or "\n" in normalized:
            raise ValueError("SENTINEL_ADMIN_API_KEY must not contain embedded line breaks")
        return SecretStr(normalized)

    @model_validator(mode="after")
    def validate_cross_field_invariants(self) -> Settings:
        if self.default_max_output_tokens > self.max_output_tokens_ceiling:
            raise ValueError("default_max_output_tokens cannot exceed max_output_tokens_ceiling")
        if self.default_provider_timeout_seconds > self.max_total_request_timeout_seconds:
            raise ValueError(
                "default_provider_timeout_seconds cannot exceed max_total_request_timeout_seconds"
            )
        if self.credential_mode == "vault":
            if self.vault_master_keys_json is None:
                raise ValueError(
                    "SENTINEL_VAULT_MASTER_KEYS_JSON is required when "
                    "SENTINEL_CREDENTIAL_MODE=vault. "
                    "Vault mode never downgrades to plaintext storage."
                )
            raw = self.vault_master_keys_json.get_secret_value()
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    "SENTINEL_VAULT_MASTER_KEYS_JSON must be valid JSON mapping "
                    "key versions to base64 keys"
                ) from exc
            if not isinstance(parsed, dict) or self.vault_active_key_version not in parsed:
                raise ValueError(
                    f"Active vault key version '{self.vault_active_key_version}' must exist in "
                    "SENTINEL_VAULT_MASTER_KEYS_JSON"
                )
        return self
