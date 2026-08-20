"""
Bytez implementation of AIProvider.

Uses the official `bytez` Python package (PyPI: `bytez`, `from bytez import
Bytez`), per Bytez's own docs at https://docs.bytez.com/model-api/docs/task/chat:

    sdk = Bytez(api_key)
    model = sdk.model(model_name)
    result = model.run(messages)          # result.output, result.error
    for token in model.run(messages, stream=True): ...

The SDK is synchronous (no async client is documented), so calls are wrapped
in `asyncio.to_thread`, matching the pattern already used for the synchronous
Gemini SDK in `gemini_provider.py`.

Bytez's basic chat docs don't document a structured function/tool-calling
mechanism (unlike OpenAI/Gemini's `tools=` parameter), so `tools` is accepted
for interface compatibility but not sent to the API — this costs nothing
functionally today since no ToolExecutor exists yet to run tool calls from
any provider (see app/security/permissions.py).

Error handling mirrors OpenAIProviderError/GeminiProviderError: every raised
`BytezProviderError` carries a short `user_message` meant to be spoken aloud,
separate from the full detail kept in `str(error)` for logs/on-screen text —
Friday must never read a raw API error aloud.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Optional

from app.ai.provider_base import AIProvider
from app.ai.prompts import build_system_prompt
from app.ai.schemas import AIResponse, Conversation, ToolSchema
from app.config import Settings

logger = logging.getLogger("friday.ai.bytez")

try:
    from bytez import Bytez
except ImportError:  # SDK not installed in this environment
    Bytez = None  # type: ignore[assignment]


class BytezProviderError(RuntimeError):
    """Raised for any Bytez failure. `user_message` is short and safe to
    speak aloud; the full exception text (via str()) is for logs/UI text."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(detail or user_message)
        self.user_message = user_message


class BytezProvider(AIProvider):
    name = "bytez"

    def __init__(self, settings: Settings):
        if not settings.has_bytez:
            # Exact terminal message requested: clear, not a stack trace.
            logger.error("BYTEZ_API_KEY is missing from .env")
            raise BytezProviderError(
                "My Bytez API key isn't configured correctly.",
                "BYTEZ_API_KEY is missing from .env",
            )
        if Bytez is None:
            raise BytezProviderError(
                "My AI service isn't installed.",
                "The 'bytez' package is not installed. Run `pip install -r requirements.txt`.",
            )
        self._settings = settings
        self._model_name = settings.bytez_model
        self._sdk = Bytez(settings.bytez_api_key)
        self._model = self._sdk.model(self._model_name)

    # -- helpers -----------------------------------------------------------

    def _to_bytez_messages(self, conversation: Conversation, system_prompt: Optional[str]):
        messages = [{"role": "system", "content": system_prompt or build_system_prompt()}]
        for msg in conversation.messages:
            if msg.role.value == "system" or not msg.content:
                continue
            role = "assistant" if msg.role.value == "assistant" else "user"
            messages.append({"role": role, "content": msg.content})
        return messages

    def _extract_text(self, output) -> str:
        """Bytez's basic chat docs show `result.output` used directly as the
        reply text. Defensively handle a couple of plausible alternate shapes
        (a message dict, or a list of messages) rather than assuming only
        the documented case, without inventing undocumented behavior."""
        if output is None:
            return ""
        if isinstance(output, str):
            return output
        if isinstance(output, dict):
            return output.get("content") or output.get("text") or str(output)
        if isinstance(output, list) and output:
            last = output[-1]
            if isinstance(last, dict):
                return last.get("content") or last.get("text") or str(last)
        return str(output)

    def _map_error(self, error_or_exc) -> BytezProviderError:
        """Translates SDK/API errors into short, speakable messages — the
        single place raw API errors get turned into something Friday can
        actually say out loud instead of reading a stack trace/JSON blob."""
        message = str(error_or_exc)
        lowered = message.lower()

        if any(kw in lowered for kw in ("rate limit", "quota", "429", "too many requests")):
            return BytezProviderError(
                "I've temporarily hit my AI service limit. Try again shortly.",
                message,
            )
        if any(kw in lowered for kw in ("unauthorized", "401", "forbidden", "403", "invalid api key", "api key")):
            return BytezProviderError(
                "My Bytez API key isn't configured correctly.",
                message,
            )
        if any(kw in lowered for kw in ("timeout", "connection", "network", "unreachable")):
            return BytezProviderError(
                "I'm having trouble reaching my AI service right now.",
                message,
            )
        return BytezProviderError(
            "I hit an unexpected error talking to my AI service.",
            message,
        )

    # -- AIProvider interface ----------------------------------------------

    async def respond(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        messages = self._to_bytez_messages(conversation, system_prompt)

        def _call():
            return self._model.run(messages)

        try:
            result = await asyncio.to_thread(_call)
        except Exception as exc:  # network/auth/rate-limit/etc — never crash the app
            logger.exception("Bytez request failed")
            raise self._map_error(exc) from exc

        if getattr(result, "error", None):
            logger.error("Bytez returned an error: %s", result.error)
            raise self._map_error(result.error)

        text = self._extract_text(getattr(result, "output", None))
        # No structured tool-calling support in Bytez's documented chat API,
        # so tool_calls is always empty here (see module docstring).
        return AIResponse(content=text, tool_calls=[], raw=result)

    async def stream(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        messages = self._to_bytez_messages(conversation, system_prompt)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        def _produce():
            try:
                for token in self._model.run(messages, stream=True):
                    if token:
                        loop.call_soon_threadsafe(queue.put_nowait, token)
            except Exception:
                logger.exception("Bytez streaming failed")
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        loop.run_in_executor(None, _produce)

        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk

    async def summarize(self, text: str, *, max_sentences: int = 4) -> str:
        prompt = (
            f"Summarize the following in at most {max_sentences} sentences, in plain "
            f"spoken language suitable for text-to-speech:\n\n{text}"
        )
        messages = [{"role": "user", "content": prompt}]

        def _call():
            return self._model.run(messages)

        try:
            result = await asyncio.to_thread(_call)
        except Exception as exc:
            logger.exception("Bytez summarize failed")
            raise self._map_error(exc) from exc

        if getattr(result, "error", None):
            raise self._map_error(result.error)

        return self._extract_text(getattr(result, "output", None))

    async def is_available(self) -> bool:
        return Bytez is not None and self._settings.has_bytez
