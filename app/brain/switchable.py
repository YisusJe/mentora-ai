"""Hot-switchable brain across providers (Antigravity `agy`, Claude Code, and OpenAI-compatible)."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from app.brain.base import AgentSession, AgentTools, Brain, BrainSession
from app.config import VALID_BRAIN_PROVIDERS

PROVIDER_LABELS: dict[str, str] = {
    "agy": "Antigravity (agy)",
    "claude": "Claude Code",
    "openai": "OpenAI-compatible",
}


@dataclass(frozen=True)
class ProviderSpec:
    """Descriptor for a brain provider that can be registered in `SwitchableBrain`."""

    id: str
    label: str
    brain: Brain
    is_available: Callable[[], bool]


def resolve_initial_provider(
    stored: str | None,
    configured: str,
    explicit: bool,
    availability: Mapping[str, bool],
) -> str:
    """Choose the initial provider combining explicit env override, saved preference, and actual availability."""
    fallback = configured if configured in VALID_BRAIN_PROVIDERS else VALID_BRAIN_PROVIDERS[0]
    if explicit:
        return fallback
    if stored in VALID_BRAIN_PROVIDERS and availability.get(stored, False):
        return stored
    if configured in VALID_BRAIN_PROVIDERS and availability.get(configured, False):
        return configured
    for provider in VALID_BRAIN_PROVIDERS:
        if availability.get(provider, False):
            return provider
    return fallback


class SwitchableBrain:
    """Delegates sessions and agents to the active provider and allows switching it at runtime."""

    def __init__(self, providers: Sequence[ProviderSpec], initial: str) -> None:
        if not providers:
            raise ValueError("At least one brain provider is required.")
        by_id: dict[str, ProviderSpec] = {}
        for spec in providers:
            if spec.id in by_id:
                raise ValueError(f"Duplicate brain provider: {spec.id!r}.")
            by_id[spec.id] = spec
        if initial not in by_id:
            raise ValueError(
                f"Invalid initial brain provider: {initial!r}. "
                f"Valid values: {', '.join(by_id)}."
            )
        self._providers = by_id
        self._active = initial

    @property
    def active_provider(self) -> str:
        return self._active

    def set_provider(self, provider: str) -> None:
        """Switch the active provider for new sessions and agents."""
        if provider not in self._providers:
            raise ValueError(
                f"Invalid brain provider: {provider!r}. "
                f"Valid values: {', '.join(self._providers)}."
            )
        self._active = provider

    def is_available(self, provider: str) -> bool:
        """Return whether the provider is registered and available in the current environment."""
        spec = self._providers.get(provider)
        return bool(spec.is_available()) if spec is not None else False

    def status(self) -> dict:
        """Current state of the brain selector for the API and UI."""
        return {
            "provider": self._active,
            "providers": [
                {
                    "id": spec.id,
                    "label": spec.label,
                    "available": bool(spec.is_available()),
                }
                for spec in self._providers.values()
            ],
        }

    async def open_session(self, system_prompt: str, model: str, effort: str) -> BrainSession:
        return await self._providers[self._active].brain.open_session(system_prompt, model, effort)

    async def open_agent(
        self,
        name: str,
        system_prompt: str,
        model: str,
        effort: str,
        tools: AgentTools,
        timeout_s: float,
    ) -> AgentSession:
        return await self._providers[self._active].brain.open_agent(
            name, system_prompt, model, effort, tools, timeout_s
        )
