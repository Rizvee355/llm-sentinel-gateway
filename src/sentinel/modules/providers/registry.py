"""Provider adapter registry resolving built-in and dynamic custom providers deterministically."""

from __future__ import annotations

from sentinel.core.exceptions import NotFoundError
from sentinel.core.interfaces.providers import ProviderAdapter, ProviderHealthStatus
from sentinel.core.models import ModelCapabilities, validate_provider_key


class ProviderRegistry:
    """In-memory registry of active built-in and custom provider adapters."""

    def __init__(self, adapters: list[ProviderAdapter] | None = None) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        key = validate_provider_key(str(adapter.provider_id))
        self._adapters[key] = adapter

    def unregister(self, provider_id: str) -> None:
        key = validate_provider_key(str(provider_id))
        self._adapters.pop(key, None)

    def has_provider(self, provider_id: str) -> bool:
        try:
            key = validate_provider_key(str(provider_id))
        except Exception:
            return False
        return key in self._adapters

    def get(self, provider_id: str) -> ProviderAdapter:
        key = validate_provider_key(str(provider_id))
        adapter = self._adapters.get(key)
        if adapter is None:
            raise NotFoundError(f"Provider '{key}' is not registered")
        return adapter

    def list_providers(self) -> list[str]:
        return list(self._adapters.keys())

    def list_models(self) -> list[ModelCapabilities]:
        models: list[ModelCapabilities] = []
        for adapter in self._adapters.values():
            models.extend(adapter.list_models())
        return models

    def find_provider_for_model(self, model_id: str) -> tuple[str, ModelCapabilities] | None:
        """Deterministically resolve explicit `provider:model` or registered model ID.

        Handles model identifiers containing colons (e.g. ``qwen3:8b`` or Bedrock
        ``amazon.nova-lite-v1:0``) by checking if the prefix before ``:`` is a
        registered provider ID before falling back to scanning registered catalogs.
        """
        if ":" in model_id:
            prefix, _, inner = model_id.partition(":")
            normalized_prefix = prefix.strip().lower()
            if normalized_prefix in self._adapters and inner:
                caps = self._adapters[normalized_prefix].get_model_metadata(inner)
                if caps is not None:
                    return normalized_prefix, caps
                return None

        for pid, adapter in self._adapters.items():
            caps = adapter.get_model_metadata(model_id)
            if caps is not None:
                return pid, caps
        return None

    def health_summary(self) -> list[ProviderHealthStatus]:
        return [adapter.health_check() for adapter in self._adapters.values()]
