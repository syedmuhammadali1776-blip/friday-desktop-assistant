"""
Gemini implementation of AIProvider.

Uses the `google-genai` SDK. Restored as the default provider (see
`app/config/settings.py`'s `ai_provider` setting) because Google's free tier
is genuinely free — no credit card, no expiry, a daily request allowance —
unlike OpenAI, which requires a funded account.

Tool calling is expressed via Gemini's function-declaration format, built
from our provider-agnostic `ToolSchema` list — so Gemini only ever sees
names/descriptions/JSON-schema parameters, never actual executable code, and
can only *request* a tool by name. Executing it (or not) is entirely the
ToolExecutor's decision (Phase 3+).

Error handling mirrors `OpenAIProviderError`: every raised
`GeminiProviderError` carries a short `user_message` meant to be spoken
aloud, separate from the full detail kept in `str(error)` for logs/on-screen
text — Friday must never read a raw API error aloud.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Optional

from app.ai.provider_base import AIProvider
from app.ai.prompts import build_system_prompt
from app.ai.schemas import AIResponse, Conversation, ToolCall, ToolSchema
from app.config import Settings

logger = logging.getLogger("friday.ai.gemini")

try:
    from google import genai
    from google.genai import types as genai_types
    from google.genai import errors as genai_errors
except ImportError:  # SDK not installed in this environment
    genai = None  # type: ignore[assignment]
    genai_types = None  # type: ignore[assignment]
    genai_errors = None  # type: ignore[assignment]


class GeminiProviderError(RuntimeError):
    """Raised for any Gemini failure. `user_message` is short and safe to
    speak aloud; the full exception text (via str()) is for logs/UI text."""

    def __init__(self, user_message: str, detail: str = ""):
        super().__init__(detail or user_message)
        self.user_message = user_message


class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(self, settings: Settings):
        if not settings.has_gemini:
            raise GeminiProviderError(
                "My AI service isn't configured.",
                "GEMINI_API_KEY is not set. Add it to your .env before starting Friday.",
            )
        if genai is None:
            raise GeminiProviderError(
                "My AI service isn't installed.",
                "The 'google-genai' package is not installed. Run `pip install -r requirements.txt`.",
            )
        self._settings = settings
        self._model = settings.gemini_model
        self._client = genai.Client(api_key=settings.gemini_api_key)

    # -- helpers -----------------------------------------------------------

    def _to_gemini_tools(self, tools: Optional[list[ToolSchema]]):
        if not tools:
            return None
        declarations = [
            genai_types.FunctionDeclaration(
                name=t.name,
                description=t.description,
                parameters=t.parameters,
            )
            for t in tools
        ]
        return [genai_types.Tool(function_declarations=declarations)]

    def _to_gemini_contents(self, conversation: Conversation):
        contents = []
        for msg in conversation.messages:
            if msg.role.value == "system":
                continue  # system prompt is passed separately
            role = "model" if msg.role.value == "assistant" else "user"
            if msg.content:
                contents.append(
                    genai_types.Content(role=role, parts=[genai_types.Part(text=msg.content)])
                )
        return contents

    def _extract_tool_calls(self, response) -> list[ToolCall]:
        calls: list[ToolCall] = []
        candidates = getattr(response, "candidates", None) or []
        for cand in candidates:
            parts = getattr(getattr(cand, "content", None), "parts", None) or []
            for part in parts:
                fc = getattr(part, "function_call", None)
                if fc is not None:
                    calls.append(
                        ToolCall(
                            id=f"call_{len(calls)}",
                            name=fc.name,
                            arguments=dict(fc.args) if fc.args else {},
                        )
                    )
        return calls

    def _map_error(self, exc: Exception) -> GeminiProviderError:
        """Translates SDK exceptions into short, speakable messages — the
        single place raw API errors get turned into something Friday can
        actually say out loud instead of reading a stack trace/JSON blob."""
        status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        message = str(exc)

        if status == 429 or "RESOURCE_EXHAUSTED" in message or "quota" in message.lower():
            return GeminiProviderError(
                "I've temporarily hit my AI service limit. Please try again shortly.",
                message,
            )
        if status in (401, 403) or "API_KEY_INVALID" in message or "PERMISSION_DENIED" in message:
            return GeminiProviderError(
                "There's a problem with my AI service credentials.",
                message,
            )
        if status == 404 or "NOT_FOUND" in message:
            return GeminiProviderError(
                "My AI service's model isn't available right now.",
                message,
            )
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return GeminiProviderError(
                "I'm having trouble reaching my AI service right now.",
                message,
            )
        return GeminiProviderError(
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
        def _call():
            config = genai_types.GenerateContentConfig(
                system_instruction=system_prompt or build_system_prompt(),
                tools=self._to_gemini_tools(tools),
            )
            return self._client.models.generate_content(
                model=self._model,
                contents=self._to_gemini_contents(conversation),
                config=config,
            )

        try:
            response = await asyncio.to_thread(_call)
        except Exception as exc:  # network/auth/quota/etc — never crash the app
            logger.exception("Gemini request failed")
            raise self._map_error(exc) from exc

        text = getattr(response, "text", None) or ""
        tool_calls = self._extract_tool_calls(response)
        return AIResponse(content=text, tool_calls=tool_calls, raw=response)

    async def stream(
        self,
        conversation: Conversation,
        *,
        tools: Optional[list[ToolSchema]] = None,
        system_prompt: Optional[str] = None,
    ) -> AsyncIterator[str]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        def _produce():
            try:
                config = genai_types.GenerateContentConfig(
                    system_instruction=system_prompt or build_system_prompt(),
                    tools=self._to_gemini_tools(tools),
                )
                stream = self._client.models.generate_content_stream(
                    model=self._model,
                    contents=self._to_gemini_contents(conversation),
                    config=config,
                )
                for chunk in stream:
                    text = getattr(chunk, "text", None)
                    if text:
                        loop.call_soon_threadsafe(queue.put_nowait, text)
            except Exception:
                logger.exception("Gemini streaming failed")
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        asyncio.get_running_loop().run_in_executor(None, _produce)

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

        def _call():
            return self._client.models.generate_content(model=self._model, contents=prompt)

        try:
            response = await asyncio.to_thread(_call)
        except Exception as exc:
            logger.exception("Gemini summarize failed")
            raise self._map_error(exc) from exc
        return getattr(response, "text", None) or ""

    async def is_available(self) -> bool:
        return genai is not None and self._settings.has_gemini
