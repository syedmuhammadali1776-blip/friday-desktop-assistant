"""
Local speech-to-text via Faster-Whisper.

The model is loaded once, eagerly, at startup (`preload()`) — never lazily on
the first command — per the spec's latency requirement. English is the only
language enabled for now; `language` is a constructor parameter specifically
so Urdu support (mentioned in the spec as a future target) is a one-line
change later rather than a redesign.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from app.config import Settings

logger = logging.getLogger("friday.audio.stt")

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    from faster_whisper import WhisperModel
except ImportError:
    WhisperModel = None  # type: ignore[assignment]


class SpeechToTextUnavailableError(RuntimeError):
    pass


class SpeechToText:
    def __init__(self, settings: Settings, *, language: str = "en"):
        self._settings = settings
        self._language = language
        self._model: Optional["WhisperModel"] = None
        self._loading_lock = asyncio.Lock()

    @property
    def ready(self) -> bool:
        return self._model is not None

    async def preload(self) -> None:
        """Load the Whisper model into memory. Call this once at app startup,
        before the mic starts streaming, so the very first "Hey Friday"
        doesn't stall on a multi-second model load."""
        if WhisperModel is None:
            raise SpeechToTextUnavailableError(
                "faster-whisper is not installed; voice input is disabled."
            )
        async with self._loading_lock:
            if self._model is not None:
                return

            def _load():
                # CPU + int8 is the safe default: works everywhere without a
                # CUDA setup. Users with a GPU can change compute_type later.
                return WhisperModel(
                    self._settings.whisper_model,
                    device="cpu",
                    compute_type="int8",
                )

            logger.info("Preloading Whisper model '%s'...", self._settings.whisper_model)
            self._model = await asyncio.to_thread(_load)
            logger.info("Whisper model preloaded.")

    async def transcribe(self, audio_int16: "np.ndarray", *, fast: bool = False) -> str:
        """Transcribe a captured utterance.

        fast=True: greedy single-pass decoding (beam_size=1, no temperature
        fallback ladder). Used for standby wake-phrase spotting, where "Hey
        Friday" needs to register with minimal delay and doesn't need
        maximum accuracy — the wake matcher already tolerates a handful of
        phrasings/mis-hearings.

        fast=False (default): the full accuracy pipeline with beam search
        and temperature fallback. Used once Friday is actually listening for
        the real command, where getting the words right matters more than
        shaving off a few hundred milliseconds.
        """
        if self._model is None:
            raise SpeechToTextUnavailableError("Whisper model not preloaded; call preload() first.")

        audio_float32 = audio_int16.astype(np.float32) / 32768.0

        def _run() -> str:
            if fast:
                # Single greedy pass, no fallback ladder — this is the
                # latency-optimized path for spotting the wake phrase.
                segments, _info = self._model.transcribe(
                    audio_float32,
                    language=self._language,
                    vad_filter=False,
                    beam_size=1,
                    temperature=0.0,
                    condition_on_previous_text=False,
                    no_speech_threshold=0.6,
                    initial_prompt="Hey Friday.",
                )
            else:
                # Phase 3 prioritizes command accuracy over the tiny latency
                # win from greedy decoding. The prompt biases Whisper toward
                # the names/phrases FRIDAY actually needs to understand on
                # Windows.
                #
                # temperature is a fallback LADDER, not a fixed value: Whisper
                # tries greedy/beam decoding at 0.0 first, and only if that
                # result fails the quality checks below (too repetitive, too low
                # confidence) does it retry with more randomness at 0.2, 0.4,
                # etc. This was previously hardcoded to temperature=0.0, which
                # silently disabled the fallback ladder entirely AND made
                # best_of=5 a no-op (best_of only applies to temperature>0
                # sampling passes) — so difficult/noisy audio had no recovery
                # path. Passing the ladder explicitly restores both.
                segments, _info = self._model.transcribe(
                    audio_float32,
                    language=self._language,
                    vad_filter=False,  # VAD segmentation already happens upstream
                    beam_size=5,
                    best_of=5,
                    temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
                    condition_on_previous_text=False,
                    compression_ratio_threshold=2.4,  # reject repetitive/garbled decodes
                    log_prob_threshold=-1.0,          # reject low-confidence decodes
                    no_speech_threshold=0.6,          # reject segments that are likely silence/noise
                    initial_prompt=(
                        "Hey Friday. Open WhatsApp. Open Chrome. Open Brave. "
                        "Open Word. Open ChatGPT. Increase volume. Decrease volume. "
                        "Set volume to fifty percent. Increase brightness. "
                        "Decrease brightness. Turn Wi-Fi on. Turn Wi-Fi off. "
                        "Search Google. Close the app."
                    ),
                )

            # Belt-and-suspenders: even with the thresholds above, keep any
            # segment that individually reports very low confidence out of
            # the final text. This is what stops Friday from "hearing" and
            # acting on a word it hallucinated from background noise.
            words: list[str] = []
            for seg in segments:
                avg_logprob = getattr(seg, "avg_logprob", 0.0)
                no_speech_prob = getattr(seg, "no_speech_prob", 0.0)
                if avg_logprob < -1.2 or no_speech_prob > 0.75:
                    logger.debug(
                        "Dropping low-confidence segment (avg_logprob=%.2f, "
                        "no_speech_prob=%.2f): %r",
                        avg_logprob, no_speech_prob, seg.text,
                    )
                    continue
                text = seg.text.strip()
                if text:
                    words.append(text)

            # Collapse any doubled whitespace Whisper occasionally emits
            # between segments so downstream matching sees clean text.
            return " ".join(words).strip()

        return await asyncio.to_thread(_run)
