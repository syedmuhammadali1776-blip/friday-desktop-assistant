"""
Continuous microphone capture.

Runs a sounddevice InputStream on a background thread (PortAudio callbacks
are not asyncio-safe) and pushes 16 kHz mono int16 frames into an asyncio
queue via `call_soon_threadsafe`, so the rest of the audio pipeline can just
`async for frame in mic.frames()`.

Calibration happens once at startup (`calibrate()`), not on every command, per
the spec — it measures a couple hundred ms of ambient noise and stores an RMS
baseline that `vad.py`'s energy gate and `wake_manager.py`'s clap detector
both use instead of re-measuring per utterance.
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator, Optional

logger = logging.getLogger("friday.audio.microphone")

try:
    import numpy as np
    import sounddevice as sd
except (ImportError, OSError):
    # OSError covers "package installed but PortAudio native lib missing",
    # which is what happens in a bare/headless environment.
    np = None  # type: ignore[assignment]
    sd = None  # type: ignore[assignment]

SAMPLE_RATE = 16000  # Hz — what Faster-Whisper and webrtcvad both expect
FRAME_MS = 30  # webrtcvad supports 10/20/30 ms frames
FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)


class MicrophoneUnavailableError(RuntimeError):
    pass


class Microphone:
    def __init__(self):
        if sd is None or np is None:
            raise MicrophoneUnavailableError(
                "sounddevice/numpy (or the PortAudio native library) is not available. "
                "Voice input is disabled; typed input still works."
            )
        self._stream: Optional["sd.InputStream"] = None
        self._queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.ambient_rms: float = 0.0
        self._muted = False

    @property
    def muted(self) -> bool:
        return self._muted

    def set_muted(self, muted: bool) -> None:
        """User-facing mic mute — frames still flow (so unmute is instant) but
        the pipeline should ignore them while muted."""
        self._muted = muted

    async def calibrate(self, duration_seconds: float = 0.6) -> float:
        """One-time ambient noise measurement. Must be awaited before frames()
        is consumed for wake/VAD purposes, per the 'calibrate once' requirement."""
        n_samples = int(SAMPLE_RATE * duration_seconds)

        def _record() -> "np.ndarray":
            audio = sd.rec(n_samples, samplerate=SAMPLE_RATE, channels=1, dtype="int16")
            sd.wait()
            return audio

        try:
            # Hard timeout: on some systems a misconfigured default input
            # device makes sd.rec()/sd.wait() block indefinitely instead of
            # raising, which would otherwise hang startup forever with no
            # visible error.
            audio = await asyncio.wait_for(asyncio.to_thread(_record), timeout=5.0)
        except asyncio.TimeoutError:
            logger.error(
                "Microphone calibration timed out after 5s — the default input "
                "device may be misconfigured or unavailable. Using default threshold."
            )
            self.ambient_rms = 50.0
            return self.ambient_rms
        except Exception as exc:
            logger.warning("Microphone calibration failed, using default threshold: %s", exc)
            self.ambient_rms = 50.0
            return self.ambient_rms

        rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2)))
        self.ambient_rms = max(rms, 10.0)
        logger.info("Microphone calibrated. Ambient RMS: %.1f", self.ambient_rms)
        return self.ambient_rms

    def start(self) -> None:
        if self._stream is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue(maxsize=200)

        def _push_frame(frame: "np.ndarray") -> None:
            # Runs on the event loop thread (via call_soon_threadsafe below).
            # If nothing is draining frames() — e.g. because voice pipeline
            # setup failed after the mic was already started — silently drop
            # the oldest frame instead of raising an unhandled QueueFull.
            if self._queue is None:
                return
            try:
                self._queue.put_nowait(frame)
            except asyncio.QueueFull:
                try:
                    self._queue.get_nowait()  # drop oldest
                    self._queue.put_nowait(frame)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    pass

        def _callback(indata, frames, time_info, status):  # runs on PortAudio's thread
            if status:
                logger.debug("Mic stream status: %s", status)
            frame = indata[:, 0].copy()
            if self._loop is not None and self._queue is not None:
                try:
                    self._loop.call_soon_threadsafe(_push_frame, frame)
                except RuntimeError:
                    pass  # loop closing during shutdown

        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            callback=_callback,
        )
        self._stream.start()
        logger.info("Microphone stream started.")

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
            logger.info("Microphone stream stopped.")

    async def frames(self) -> AsyncIterator["np.ndarray"]:
        """Yields int16 mono frames of FRAME_SAMPLES length at SAMPLE_RATE."""
        if self._queue is None:
            raise MicrophoneUnavailableError("start() must be called before frames()")
        while True:
            frame = await self._queue.get()
            if self._muted:
                continue
            yield frame
