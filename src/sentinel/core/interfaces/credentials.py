"""Credential resolution protocol and redacted-safe credential container."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from sentinel.core.models import ProviderId


@dataclass(frozen=True, slots=True)
class ResolvedCredential:
    """Provider credential resolved for a single upstream request.

    ``__repr__`` deliberately omits secret values to prevent accidental exposure
    in tracebacks, debugger output, or logs.
    """

    provider: ProviderId
    source: str  # e.g. "external_env", "external_file", "vault", "aws_default_chain"
    api_key: str | None = field(default=None, repr=False)
    aws_region: str | None = None
    aws_profile: str | None = None
    aws_access_key_id: str | None = field(default=None, repr=False)
    aws_secret_access_key: str | None = field(default=None, repr=False)
    aws_session_token: str | None = field(default=None, repr=False)
    use_default_aws_chain: bool = False
    key_version: str | None = None

    def __str__(self) -> str:
        return (
            f"ResolvedCredential(provider={self.provider.value}, "
            f"source={self.source}, has_api_key={self.api_key is not None})"
        )


class CredentialResolver(Protocol):
    """Single interface implemented by external and encrypted-vault resolvers."""

    def resolve(self, provider: ProviderId, *, label: str = "default") -> ResolvedCredential:
        """Resolve credentials required to invoke ``provider``."""
        ...
