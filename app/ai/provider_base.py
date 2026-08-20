"""
Abstract interface every AI backend must implement.

Keeping this thin and provider-agnostic is what lets the AI backend be swapped for
another model later without touching the UI, agent, or tool layers.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Optional

from app.ai.schemas import AIResponse, Conversation, ToolSchema


class AIProvider(ABC):
    """Contract for a reasoning-engine backend (OpenAI today, others later)."""

    name: str = "base"

    @abstractmethod
    async def respond(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        """Get a single, complete response (used when streaming isn't needed)."""
        raise NotImplementedError

    @abstractmethod
    async def stream(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """Yield response text chunks as they arrive, for low-latency TTS start."""
        raise NotImplementedError

    @abstractmethod
    async def summarize(self, text: str, *, max_sentences: int = 4) -> str:
        """Shortcut used by web-search/notification summarization (Phase 5+)."""
        raise NotImplementedError

    async def is_available(self) -> bool:
        """Cheap health check the UI can poll for the AI status panel."""
        return True
