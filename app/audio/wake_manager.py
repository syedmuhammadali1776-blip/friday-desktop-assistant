"""
Wake detection and the standby↔active listening state machine.

Two independent wake triggers, both always running while in standby:

1. Wake phrase ("Hey Friday") — every VAD-segmented utterance while in
   standby is transcribed by the (already-preloaded) Whisper model and
   fuzzy-matched against a small set of phrasings. This avoids adding a
   separate wake-word engine dependency, at the cost of a bit more CPU than
   a dedicated keyword spotter — acceptable for a first version; swapping in
   openWakeWord/Porcupine later is a drop-in replacement for `_matches_wake_phrase`.
2. Double clap — a lightweight energy-spike detector that runs on raw frames
   directly (no transcription needed), so it's essentially free.

`WakeManager.run()` drives the whole loop and calls back into the app via
`on_wake`, `on_command`, and `on_transcript_preview` — it does not know
anything about the AI provider, TTS, or the UI, keeping this module testable in
isolation.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from app.audio.microphone import Microphone
from app.audio.speech_to_text import SpeechToText
from app.audio.vad import SegmenterConfig, SpeechSegmenter, Utterance, VoiceActivityDetector

logger = logging.getLogger("friday.audio.wake")

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

WAKE_PHRASES = (
    "hey friday",
    "hi friday",
    "ok friday",
    "okay friday",
    "the friday",  # common Whisper substitution for "hey friday"
    "friday",  # bare "Friday" alone still counts if it's a short, isolated utterance
)

STOP_PHRASES = (
    "friday stop",
    "friday, stop",
    "never mind",
    "cancel",
    "friday turn off",
    "friday, turn off",
    "stop",
)

_WORD_RE = re.compile(r"[a-z']+")


def _normalize(text: str) -> str:
    return " ".join(_WORD_RE.findall(text.lower()))


def _matches_wake_phrase(text: str, duration_ms: int = 1000) -> bool:
    normalized = _normalize(text)
    if not normalized:
        return False
    # Bare "friday" only counts as a wake if it's the (near) entire utterance
    # AND the utterance was long enough to plausibly be a real spoken word
    # rather than a short noise blip Whisper hallucinated a word for. Whisper
    # (even tiny.en) can hallucinate short common words from silence/noise —
    # "Friday" being a very ordinary word makes this the single biggest
    # source of false wake triggers, so it gets the strictest gate.
    if normalized == "friday":
        return duration_ms >= 350
    return any(normalized.startswith(p) or p in normalized for p in WAKE_PHRASES if p != "friday")


def _matches_stop_phrase(text: str) -> bool:
    normalized = _normalize(text)
    return any(p.replace(",", "") in normalized for p in STOP_PHRASES)


def _strip_wake_prefix(text: str) -> tuple[bool, str]:
    """Return (had_wake_phrase, trailing_command).

    This lets the natural one-shot form ``Hey Friday, open WhatsApp`` execute
    immediately instead of throwing away ``open WhatsApp`` and waiting for a
    second utterance. It also absorbs common STT variants such as ``The Friday``.
    """
    raw = text.strip()
    m = re.match(
        r"^(?:hey|hi|hello|ok|okay|the)?\s*friday\b[\s,.:;!\-]*(.*)$",
        raw,
        flags=re.I,
    )
    if not m:
        return False, raw
    return True, m.group(1).strip()


@dataclass
class ClapDetectorConfig:
    spike_multiplier: float = 4.0     # spike must exceed ambient_rms * this
    min_gap_ms: int = 80
    max_gap_ms: int = 600
    refractory_ms: int = 1000  # ignore new claps for this long after a detection


class ClapDetector:
    """Detects a double-clap pattern (quiet → spike → brief quiet → spike)
    directly from frame RMS energy, calibrated against the mic's ambient
    baseline. No transcription involved, so this is cheap to run continuously."""

    def __init__(self, ambient_rms: float, config: Optional[ClapDetectorConfig] = None):
        self._threshold = max(ambient_rms, 10.0) * (config or ClapDetectorConfig()).spike_multiplier
        self._config = config or ClapDetectorConfig()
        self._last_spike_time: Optional[float] = None
        self._last_detection_time: float = 0.0

    def feed(self, frame: "np.ndarray") -> bool:
        rms = float(np.sqrt(np.mean(frame.astype(np.float64) ** 2))) if np is not None else 0.0
        now = time.monotonic()

        if now - self._last_detection_time < self._config.refractory_ms / 1000:
            return False

        if rms < self._threshold:
            return False

        # This frame is a spike.
        if self._last_spike_time is None:
            self._last_spike_time = now
            return False

        gap_ms = (now - self._last_spike_time) * 1000
        self._last_spike_time = now

        if self._config.min_gap_ms <= gap_ms <= self._config.max_gap_ms:
            self._last_detection_time = now
            self._last_spike_time = None
            return True
        return False


OnWakeCallback = Callable[[], Awaitable[None]]
OnCommandCallback = Callable[[str], Awaitable[None]]
OnTranscriptPreview = Callable[[str], None]


class WakeManager:
    def __init__(
        self,
        microphone: Microphone,
        stt: SpeechToText,
        *,
        on_wake: OnWakeCallback,
        on_command: OnCommandCallback,
        on_transcript_preview: Optional[OnTranscriptPreview] = None,
        on_stop: Optional[Callable[[], None]] = None,
        on_timeout: Optional[Callable[[], None]] = None,
        silence_timeout_seconds: float = 12.0,
    ):
        self._mic = microphone
        self._stt = stt
        self._on_wake = on_wake
        self._on_command = on_command
        self._on_transcript_preview = on_transcript_preview
        self._on_stop = on_stop
        self._on_timeout = on_timeout
        self._silence_timeout = silence_timeout_seconds

        self._vad = VoiceActivityDetector(SegmenterConfig())
        self._segmenter = SpeechSegmenter(self._vad)
        self._clap_detector: Optional[ClapDetector] = None
        self._active = False  # True while waiting for the post-wake command
        self._running = False
        self._timeout_task: Optional[asyncio.Task] = None

    def start_clap_detector(self) -> None:
        self._clap_detector = ClapDetector(self._mic.ambient_rms)

    async def run(self) -> None:
        """Main loop: standby, listening for wake phrase / clap, then a
        command capture round-trip, forever, until cancelled."""
        self._running = True
        self.start_clap_detector()

        frame_queue: asyncio.Queue = asyncio.Queue(maxsize=200)

        async def _fanout():
            async for frame in self._mic.frames():
                if self._clap_detector is not None and not self._active:
                    if self._clap_detector.feed(frame):
                        logger.info("Double-clap detected.")
                        await self._trigger_wake()
                await frame_queue.put(frame)

        fanout_task = asyncio.create_task(_fanout())

        async def _frame_stream():
            while self._running:
                yield await frame_queue.get()

        try:
            async for utterance in self._segmenter.segments(_frame_stream()):
                if not self._running:
                    break
                await self._handle_utterance(utterance)
        finally:
            fanout_task.cancel()

    async def _handle_utterance(self, utterance: Utterance) -> None:
        if self._active:
            # We're mid-command capture: this IS the deliberate command, so
            # use the full-accuracy pass — the user already got instant
            # feedback ("Yes?") when they woke Friday, so the priority here
            # shifts from latency to getting the words right.
            text = (await self._stt.transcribe(utterance.audio)).strip()
            if not text:
                return

            # If the user naturally repeats the wake name ("Hey Friday, open
            # Word"), strip it instead of sending the wake phrase itself to
            # the AI.
            self._cancel_timeout()
            had_wake, command = _strip_wake_prefix(text)

            if had_wake and not command:
                # They only repeated "Hey Friday". Stay armed and wait for the
                # real command rather than treating it as a chatbot message.
                self._active = True
                self._start_timeout()
                return

            self._active = False
            effective = command if had_wake else text
            if _matches_stop_phrase(effective) and self._on_stop:
                self._on_stop()
                return
            await self._on_command(effective)
            return

        # Standby: use the fast, latency-optimized pass just to spot the
        # wake phrase quickly — this is what makes saying "Friday" feel snappy.
        text = (await self._stt.transcribe(utterance.audio, fast=True)).strip()
        if not text:
            return

        # Standby: detect the wake phrase. Support both:
        #   "Hey Friday" -> arm and wait for a command
        #   "Hey Friday, open WhatsApp" -> wake + execute in one utterance
        if self._on_transcript_preview:
            self._on_transcript_preview(text)

        had_wake, command = _strip_wake_prefix(text)
        if had_wake and _matches_wake_phrase(text, utterance.duration_ms):
            if command:
                # One-shot form: "Hey Friday, open WhatsApp" — the fast pass
                # confirmed the wake phrase, but the trailing command is the
                # part that actually matters for correctness (it's what gets
                # executed), so re-transcribe just this utterance with the
                # accurate pass before acting on it. This costs one extra
                # transcription only for the one-shot case — bare "Hey
                # Friday" with no trailing command never pays this cost and
                # stays maximally fast.
                await self._on_wake()
                accurate_text = (await self._stt.transcribe(utterance.audio)).strip()
                _, accurate_command = _strip_wake_prefix(accurate_text)
                await self._on_command(accurate_command or command)
            else:
                await self._trigger_wake()

    async def _trigger_wake(self) -> None:
        self._active = True
        await self._on_wake()
        self._start_timeout()

    def _start_timeout(self) -> None:
        self._cancel_timeout()

        async def _timeout_watch():
            await asyncio.sleep(self._silence_timeout)
            if self._active:
                self._active = False
                if self._on_timeout:
                    self._on_timeout()

        self._timeout_task = asyncio.create_task(_timeout_watch())

    def _cancel_timeout(self) -> None:
        if self._timeout_task is not None and not self._timeout_task.done():
            self._timeout_task.cancel()
        self._timeout_task = None

    def stop(self) -> None:
        self._running = False
        self._cancel_timeout()
