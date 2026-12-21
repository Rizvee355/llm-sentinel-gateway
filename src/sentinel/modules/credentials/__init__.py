"""Credential resolution module exports."""

from sentinel.modules.credentials.external import ExternalCredentialResolver
from sentinel.modules.credentials.factory import build_credential_resolver
from sentinel.modules.credentials.vault import VaultCredentialMetadata, VaultCredentialResolver

__all__ = [
    "ExternalCredentialResolver",
    "VaultCredentialMetadata",
    "VaultCredentialResolver",
    "build_credential_resolver",
]
