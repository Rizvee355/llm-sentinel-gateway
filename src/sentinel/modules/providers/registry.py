"""Provider adapter registry resolving providers and capabilities deterministically."""

from __future__ import annotations

from sentinel.core.exceptions import NotFoundError
from sentinel.core.interfaces.providers import ProviderAdapter, ProviderHealthStatus
from sentinel.core.models import ModelCapabilities, ProviderId


class ProviderRegistry:
    """In-memory registry of active provider adapters and their declared models."""

    def __init__(self, adapters: list[ProviderAdapter] | None = None) -> None:
        self._adapters: dict[ProviderId, ProviderAdapter] = {}
        for adapter in adapters or []:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        self._adapters[adapter.provider_id] = adapter

    def get(self, provider_id: ProviderId) -> ProviderAdapter:
        adapter = self._adapters.get(provider_id)
        if adapter is None:
            raise NotFoundError(f"Provider '{provider_id.value}' is not registered")
        return adapter

    def list_providers(self) -> list[ProviderId]:
        return list(self._adapters.keys())

    def list_models(self) -> list[ModelCapabilities]:
        models: list[ModelCapabilities] = []
        for adapter in self._adapters.values():
            models.extend(adapter.list_models())
        return models

    def find_provider_for_model(self, model_id: str) -> tuple[ProviderId, ModelCapabilities] | None:
        """Deterministically resolve explicit `provider:model` or registered model ID."""
        if ":" in model_id:
            prefix, _, inner = model_id.partition(":")
            try:
                pid = ProviderId(prefix)
            except ValueError:
                pid = None
            if pid is not None and pid in self._adapters:
                caps = self._adapters[pid].get_model_metadata(inner)
                if caps is not None:
                    return pid, caps
                return None

        for pid, adapter in self._adapters.items():
            caps = adapter.get_model_metadata(model_id)
            if caps is not None:
                return pid, caps
        return None

    def health_summary(self) -> list[ProviderHealthStatus]:
        return [adapter.health_check() for adapter in self._adapters.values()]
