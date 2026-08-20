from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections import deque
from pathlib import Path

try:
    import numpy as np
    import sounddevice as sd
except ImportError as exc:
    raise SystemExit(
        "FRIDAY launcher needs numpy and sounddevice in the project virtual environment. "
        "Run: python -m pip install numpy sounddevice"
    ) from exc

try:
    import psutil
except ImportError:
    psutil = None


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
PID_FILE = DATA_DIR / "friday.pid"
LOG_FILE = DATA_DIR / "launcher.log"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"

DATA_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("friday.launcher")


class DoubleClapDetector:
    """Simple transient detector tuned for two sharp claps, not ordinary speech."""

    MIN_GAP = 0.16
    MAX_GAP = 1.20
    COOLDOWN = 2.0

    def __init__(self, ambient_rms: float):
        self.ambient = max(float(ambient_rms), 0.002)
        self.last_spike: float | None = None
        self.last_detection = 0.0

    def feed(self, samples: "np.ndarray") -> bool:
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return False

        rms = float(np.sqrt(np.mean(x * x) + 1e-12))
        peak = float(np.max(np.abs(x)))
        crest = peak / max(rms, 1e-6)

        rms_threshold = max(0.035, self.ambient * 4.0)
        peak_threshold = max(0.18, self.ambient * 8.0)
        sharp = rms >= rms_threshold and peak >= peak_threshold and crest >= 1.7

        # Track room noise slowly, but never let a loud transient redefine ambient.
        if not sharp and rms < max(0.12, self.ambient * 3.0):
            self.ambient = self.ambient * 0.985 + rms * 0.015

        if not sharp:
            return False

        now = time.monotonic()
        if now - self.last_detection < self.COOLDOWN:
            return False

        if self.last_spike is None or now - self.last_spike > self.MAX_GAP:
            self.last_spike = now
            return False

        gap = now - self.last_spike
        if gap < self.MIN_GAP:
            # Same physical clap can occupy several audio blocks; don't count twice.
            return False

        self.last_spike = None
        if self.MIN_GAP <= gap <= self.MAX_GAP:
            self.last_detection = now
            return True
        return False


def _pid_file_running() -> bool:
    if not PID_FILE.exists() or psutil is None:
        return False
    try:
        info = json.loads(PID_FILE.read_text(encoding="utf-8"))
        pid = int(info["pid"])
        proc = psutil.Process(pid)
        if not proc.is_running():
            return False
        expected = info.get("create_time")
        if expected is not None and abs(proc.create_time() - float(expected)) > 2.0:
            return False
        return True
    except Exception:
        try:
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def friday_running() -> bool:
    if _pid_file_running():
        return True

    # Fallback for a manually started FRIDAY that has not written the pid file yet.
    if psutil is not None:
        try:
            for proc in psutil.process_iter(["pid", "cmdline"]):
                if proc.info["pid"] == os.getpid():
                    continue
                cmdline = " ".join(proc.info.get("cmdline") or []).lower()
                if "app.main" in cmdline and "friday_launcher.py" not in cmdline:
                    return True
        except Exception:
            pass
    return False


def launch_friday() -> None:
    if friday_running():
        return

    pythonw = PYTHONW if PYTHONW.exists() else Path(sys.executable)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    logger.info("Double clap accepted; launching FRIDAY with %s", pythonw)
    subprocess.Popen(
        [str(pythonw), "-m", "app.main"],
        cwd=str(ROOT),
        creationflags=creationflags,
        close_fds=True,
    )

    # Give the GUI time to create data/friday.pid before re-arming the mic.
    deadline = time.time() + 15
    while time.time() < deadline:
        if friday_running():
            return
        time.sleep(0.25)


def calibrate(stream_seconds: float = 1.5) -> tuple[float, int, int]:
    device = sd.query_devices(kind="input")
    samplerate = int(float(device.get("default_samplerate", 48000)) or 48000)
    blocksize = max(256, int(samplerate * 0.02))
    values: list[float] = []

    def callback(indata, frames, time_info, status):
        if status:
            logger.debug("Audio calibration status: %s", status)
        x = np.asarray(indata, dtype=np.float32).reshape(-1)
        values.append(float(np.sqrt(np.mean(x * x) + 1e-12)))

    with sd.InputStream(
        samplerate=samplerate,
        channels=1,
        dtype="float32",
        blocksize=blocksize,
        callback=callback,
    ):
        time.sleep(stream_seconds)

    ambient = float(np.median(values)) if values else 0.005
    return ambient, samplerate, blocksize


def wait_for_double_clap() -> bool:
    """Listen until a double clap occurs or the full FRIDAY app starts elsewhere."""
    ambient, samplerate, blocksize = calibrate()
    detector = DoubleClapDetector(ambient)
    detected = False

    def callback(indata, frames, time_info, status):
        nonlocal detected
        if status:
            logger.debug("Audio input status: %s", status)
        if not detected and detector.feed(indata):
            detected = True

    logger.info("Clap listener armed. ambient_rms=%.5f", ambient)
    with sd.InputStream(
        samplerate=samplerate,
        channels=1,
        dtype="float32",
        blocksize=blocksize,
        callback=callback,
    ):
        while not detected:
            if friday_running():
                return False
            time.sleep(0.05)
    return True


def main() -> int:
    logger.info("FRIDAY clap launcher started from %s", ROOT)
    while True:
        try:
            # Do not compete for the microphone while full FRIDAY is awake.
            while friday_running():
                time.sleep(1.0)

            if wait_for_double_clap():
                launch_friday()
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            logger.exception("Launcher loop error: %s", exc)
            time.sleep(5.0)


if __name__ == "__main__":
    raise SystemExit(main())
