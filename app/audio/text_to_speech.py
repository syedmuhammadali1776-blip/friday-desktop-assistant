"""
Text-to-speech: ElevenLabs primary, Windows SAPI (pyttsx3) fallback.

Design notes:
- API keys are read from Settings only, never logged (see Settings.redacted()).
- `speak()` supports cancellation via an asyncio.Event so a new wake / "stop"
  command can interrupt mid-sentence.
- Streaming: ElevenLabs' streaming endpoint lets audio start playing before
  the full text/response has been generated upstream, when the caller feeds
  `speak_stream()` chunks as they arrive from the AI provider.
"""
from __future__ import annotations

import asyncio
import io
import logging
from typing import AsyncIterator, Optional

from app.config import Settings

logger = logging.getLogger("friday.audio.tts")

try:
    from elevenlabs.client import ElevenLabs
except ImportError:
    ElevenLabs = None  # type: ignore[assignment]

try:
    import pyttsx3
except ImportError:
    pyttsx3 = None  # type: ignore[assignment]

try:
    import sounddevice as sd
    import numpy as np
except (ImportError, OSError):
    # ImportError: package not installed. OSError: package installed but the
    # native PortAudio library isn't available on this system (e.g. this
    # sandbox, or a bare Windows box before the PortAudio DLL is present).
    # Either way, degrade gracefully instead of crashing the whole app.
    sd = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]


class TextToSpeech:
    """Facade used by the rest of the app. Hides which backend actually spoke."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._cancel_event = asyncio.Event()
        self._elevenlabs_client = None
        if settings.has_elevenlabs and ElevenLabs is not None:
            self._elevenlabs_client = ElevenLabs(api_key=settings.elevenlabs_api_key)
        self._sapi_engine = None  # created lazily; pyttsx3 engines aren't thread-safe to share
        self.last_error: str | None = None

    @property
    def elevenlabs_ready(self) -> bool:
        return self._elevenlabs_client is not None

    def interrupt(self) -> None:
        """Signal any in-flight speak() call to stop as soon as possible."""
        self._cancel_event.set()

    async def speak(self, text: str) -> bool:
        """Returns True if audio actually played, False if every backend
        failed (in which case `last_error` explains why)."""
        if not text.strip():
            return False
        self._cancel_event.clear()
        self.last_error = None

        if self._elevenlabs_client is not None:
            try:
                await self._speak_elevenlabs(text)
                return True
            except Exception as exc:
                logger.exception("ElevenLabs TTS failed, falling back to Windows SAPI")
                self.last_error = f"ElevenLabs failed: {exc}"

        try:
            ok = await self._speak_sapi(text)
            if ok:
                self.last_error = None
            return ok
        except Exception as exc:
            logger.exception("Windows SAPI TTS also failed")
            self.last_error = (self.last_error + "; " if self.last_error else "") + f"SAPI failed: {exc}"
            return False

    async def speak_stream(self, text_chunks: AsyncIterator[str]) -> None:
        """Speak text as it arrives. Buffers into sentence-ish chunks to reduce
        latency to first audio while still sounding natural."""
        buffer = ""
        async for chunk in text_chunks:
            if self._cancel_event.is_set():
                return
            buffer += chunk
            if any(buffer.rstrip().endswith(p) for p in (".", "!", "?", ",")) and len(buffer) > 20:
                await self.speak(buffer)
                buffer = ""
        if buffer.strip() and not self._cancel_event.is_set():
            await self.speak(buffer)

    # -- backends ------------------------------------------------------

    async def _speak_elevenlabs(self, text: str) -> None:
        def _generate() -> bytes:
            audio_iter = self._elevenlabs_client.text_to_speech.convert(
                voice_id=self._settings.elevenlabs_voice_id,
                text=text,
                model_id="eleven_turbo_v2_5",
                output_format="pcm_24000",
            )
            return b"".join(audio_iter)

        audio_bytes = await asyncio.to_thread(_generate)
        if self._cancel_event.is_set():
            return
        await self._play_pcm(audio_bytes, sample_rate=24000)

    async def _play_pcm(self, audio_bytes: bytes, *, sample_rate: int) -> None:
        if sd is None or np is None:
            raise RuntimeError("sounddevice/numpy unavailable; cannot play raw PCM audio")

        samples = np.frombuffer(audio_bytes, dtype=np.int16)
        if samples.size == 0:
            raise RuntimeError("ElevenLabs returned empty audio")

        def _play():
            sd.play(samples, samplerate=sample_rate)
            sd.wait()

        # Poll the cancel event while playing so "Friday, stop" can cut it off.
        play_task = asyncio.to_thread(_play)
        cancel_task = asyncio.create_task(self._cancel_event.wait())
        done, pending = await asyncio.wait(
            {asyncio.ensure_future(play_task), cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_task in done and sd is not None:
            sd.stop()
        for t in pending:
            t.cancel()

    async def _speak_sapi(self, text: str) -> bool:
        if pyttsx3 is None:
            logger.warning("Neither ElevenLabs nor pyttsx3 (Windows SAPI) is available; "
                            "cannot speak. Response will be text-only.")
            self.last_error = (self.last_error + "; " if self.last_error else "") + \
                "pyttsx3 not installed, no fallback voice available"
            return False

        def _speak_blocking():
            engine = pyttsx3.init()
            engine.say(text)
            engine.runAndWait()
            engine.stop()

        await asyncio.to_thread(_speak_blocking)
        return True

    def status(self) -> str:
        if self._elevenlabs_client is not None:
            return "elevenlabs"
        if pyttsx3 is not None:
            return "windows_sapi_fallback"
        return "unavailable"
