"""
OpenRouter implementation of AIProvider using OpenRouter's OpenAI-compatible API.

Uses the official `openai` Python SDK (AsyncOpenAI client — matches this
app's async architecture, no thread-pool wrapping needed). Tool calling is
expressed via OpenAI-compatible function-calling format, built from our
provider-agnostic `ToolSchema` list — so the model only ever sees
names/descriptions/JSON-schema parameters, never actual executable code, and
can only *request* a tool by name. Executing it (or not) is entirely the
ToolExecutor's decision (Phase 3+).

Error handling: every raised `OpenRouterProviderError` carries a short
`user_message` meant to be spoken aloud (per the "never read a raw API error
aloud" requirement) separately from `str(error)`, which keeps the full detail
for logs/on-screen text.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Optional

from app.ai.provider_base import AIProvider
from app.ai.prompts import build_system_prompt
from app.ai.schemas import AIResponse, Conversation, ToolCall, ToolSchema
from app.config import Settings

logger = logging.getLogger("friday.ai.openrouter")

try:
    from openai import (
        AsyncOpenAI,
        APIConnectionError,
        APIStatusError,
        AuthenticationError,
        BadRequestError,
        RateLimitError,
    )
except ImportError:  # SDK not installed in this environment
    AsyncOpenAI = None  # type: ignore[assignment]
    APIConnectionError = APIStatusError = AuthenticationError = BadRequestError = RateLimitError = Exception  # type: ignore[assignment,misc]


class OpenRouterProviderError(RuntimeError):
    """Raised for any OpenRouter failure. `user_message` is short and safe to
    speak aloud; the full exception text (via str()) is for logs/UI text."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(detail or user_message)
        self.user_message = user_message


class OpenRouterProvider(AIProvider):
    name = "openrouter"

    def __init__(self, settings: Settings):
        if not settings.has_openrouter:
            raise OpenRouterProviderError(
                "My AI service isn't configured.",
                "OPENROUTER_API_KEY is not set. Add it to your .env before starting Friday.",
            )
        if AsyncOpenAI is None:
            raise OpenRouterProviderError(
                "My AI service isn't installed.",
                "The 'openai' package is not installed. Run `pip install -r requirements.txt`.",
            )
        self._settings = settings
        self._model = settings.openrouter_model
        self._client = AsyncOpenAI(api_key=settings.openrouter_api_key, base_url="https://openrouter.ai/api/v1")

    # -- helpers -----------------------------------------------------------

    def _to_openai_tools(self, tools: Optional[list[ToolSchema]]):
        if not tools:
            return None
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                },
            }
            for t in tools
        ]

    def _to_openai_messages(self, conversation: Conversation, system_prompt: Optional[str]):
        messages = [{"role": "system", "content": system_prompt or build_system_prompt()}]
        for msg in conversation.messages:
            if msg.role.value == "system" or not msg.content:
                continue
            role = "assistant" if msg.role.value == "assistant" else "user"
            messages.append({"role": role, "content": msg.content})
        return messages

    def _extract_tool_calls(self, message) -> list[ToolCall]:
        calls: list[ToolCall] = []
        for tc in getattr(message, "tool_calls", None) or []:
            try:
                args = json.loads(tc.function.arguments) if tc.function.arguments else {}
            except (json.JSONDecodeError, AttributeError):
                args = {}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return calls

    def _map_error(self, exc: Exception) -> OpenRouterProviderError:
        """Translates SDK exceptions into short, speakable messages. This is
        the single place raw API errors get turned into something Friday can
        actually say out loud instead of reading a stack trace/JSON blob."""
        if isinstance(exc, RateLimitError):
            return OpenRouterProviderError(
                "I've temporarily hit my AI service limit. Please try again shortly.",
                str(exc),
            )
        if isinstance(exc, AuthenticationError):
            return OpenRouterProviderError(
                "There's a problem with my AI service credentials.",
                str(exc),
            )
        if isinstance(exc, APIConnectionError):
            return OpenRouterProviderError(
                "I'm having trouble reaching my AI service right now.",
                str(exc),
            )
        if isinstance(exc, BadRequestError):
            return OpenRouterProviderError(
                "I couldn't process that request with my AI service.",
                str(exc),
            )
        if isinstance(exc, APIStatusError):
            return OpenRouterProviderError(
                "My AI service returned an unexpected error.",
                str(exc),
            )
        return OpenRouterProviderError(
            "I hit an unexpected error talking to my AI service.",
            str(exc),
        )

    # -- AIProvider interface ----------------------------------------------

    async def respond(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AIResponse:
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=self._to_openai_messages(conversation, system_prompt),
                tools=self._to_openai_tools(tools),
            )
        except Exception as exc:  # network/auth/rate-limit/etc — never crash the app
            logger.exception("OpenRouter request failed")
            raise self._map_error(exc) from exc

        message = response.choices[0].message
        text = message.content or ""
        tool_calls = self._extract_tool_calls(message)
        return AIResponse(content=text, tool_calls=tool_calls, raw=response)

    async def stream(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        try:
            stream = await self._client.chat.completions.create(
                model=self._model,
                messages=self._to_openai_messages(conversation, system_prompt),
                tools=self._to_openai_tools(tools),
                stream=True,
            )
        except Exception as exc:
            logger.exception("OpenRouter streaming failed to start")
            raise self._map_error(exc) from exc

        try:
            async for chunk in stream:
                delta = chunk.choices[0].delta if chunk.choices else None
                text = getattr(delta, "content", None) if delta else None
                if text:
                    yield text
        except Exception:
            # Mid-stream failures degrade to silence rather than crashing —
            # the caller (TTS) will just speak whatever was yielded so far.
            logger.exception("OpenRouter streaming failed mid-response")

    async def summarize(self, text: str, *, max_sentences: int = 4) -> str:
        prompt = (
            f"Summarize the following in at most {max_sentences} sentences, in plain "
            f"spoken language suitable for text-to-speech:\n\n{text}"
        )
        try:
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as exc:
            logger.exception("OpenRouter summarize failed")
            raise self._map_error(exc) from exc
        return response.choices[0].message.content or ""

    async def is_available(self) -> bool:
        return AsyncOpenAI is not None and self._settings.has_openrouter
