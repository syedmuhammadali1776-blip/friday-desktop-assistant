"""
Voice activity detection.

Wraps `webrtcvad` for per-frame speech/silence classification, and provides
`SpeechSegmenter`, which turns a stream of frames into complete "utterances":
it starts buffering as soon as speech begins (so the start of the command
isn't clipped) and stops quickly after a short run of silence (so latency
stays low without cutting off trailing words).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional

from app.audio.microphone import FRAME_MS, SAMPLE_RATE

logger = logging.getLogger("friday.audio.vad")

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

try:
    import webrtcvad
except ImportError:
    webrtcvad = None  # type: ignore[assignment]


@dataclass
class SegmenterConfig:
    # 0 (least aggressive, more false positives) .. 3 (most aggressive)
    # Deliberately 2, not 3: this project briefly ran at 3 to suppress false
    # wake triggers from background noise, but that also clipped the start
    # of soft-spoken words and dropped syllables from real commands. Level 2
    # plus the pre-roll buffer below (which recovers clipped onsets) and the
    # confidence-based filtering in speech_to_text.py (which rejects
    # hallucinated noise transcriptions) together give better completeness
    # for real speech without reintroducing the false-trigger problem.
    aggressiveness: int = 2
    # How many consecutive silent frames end an utterance. 30ms frames, so
    # 24 frames ≈ 720ms of trailing silence — long enough that a natural
    # pause between words/clauses in a longer command or question doesn't
    # get cut off mid-sentence, while still feeling responsive.
    silence_frames_to_stop: int = 24
    # Require at least this many speech frames before an utterance counts,
    # to reject clicks/coughs. Raised from 4 to 8 (~240ms): short noise
    # blips were passing this bar and getting sent to Whisper, which can
    # hallucinate words (including, unhelpfully, things that match the wake
    # phrase) on very short or noisy clips.
    min_speech_frames: int = 6
    # Hard cap so a stuck-open mic can't record forever.
    max_utterance_frames: int = 1000  # ~30s at 30ms/frame


@dataclass
class Utterance:
    audio: "np.ndarray"  # int16 mono, SAMPLE_RATE
    duration_ms: int


class VoiceActivityDetector:
    def __init__(self, config: Optional[SegmenterConfig] = None):
        if webrtcvad is None:
            raise RuntimeError("webrtcvad is not installed; voice input is disabled.")
        self.config = config or SegmenterConfig()
        self._vad = webrtcvad.Vad(self.config.aggressiveness)

    def is_speech(self, frame: "np.ndarray") -> bool:
        return self._vad.is_speech(frame.tobytes(), SAMPLE_RATE)


class SpeechSegmenter:
    """Consumes a frame stream and yields complete Utterance objects."""

    def __init__(self, vad: VoiceActivityDetector):
        self._vad = vad
        self._config = vad.config

    async def segments(self, frame_stream: AsyncIterator["np.ndarray"]) -> AsyncIterator[Utterance]:
        # Keep a short pre-roll so the first consonant is not lost while VAD
        # decides that speech has started.  Clipped beginnings were a major
        # source of command errors such as "WhatsApp" becoming "watch that".
        from collections import deque

        pre_roll = deque(maxlen=13)  # about 390 ms at 30 ms/frame
        buffer: list["np.ndarray"] = []
        speech_frames = 0
        silence_run = 0
        recording = False

        async for frame in frame_stream:
            is_speech = self._vad.is_speech(frame)

            if not recording:
                pre_roll.append(frame)
                if is_speech:
                    recording = True
                    buffer = list(pre_roll)
                    speech_frames = 1
                    silence_run = 0
                    pre_roll.clear()
                continue

            buffer.append(frame)
            if is_speech:
                speech_frames += 1
                silence_run = 0
            else:
                silence_run += 1

            stop_on_silence = silence_run >= self._config.silence_frames_to_stop
            stop_on_length = len(buffer) >= self._config.max_utterance_frames

            if stop_on_silence or stop_on_length:
                recording = False
                if speech_frames >= self._config.min_speech_frames:
                    audio = np.concatenate(buffer)
                    duration_ms = int(len(buffer) * FRAME_MS)
                    yield Utterance(audio=audio, duration_ms=duration_ms)
                else:
                    logger.debug("Discarded short noise blip (%d speech frames)", speech_frames)
                buffer = []
                speech_frames = 0
                silence_run = 0
                pre_roll.clear()

