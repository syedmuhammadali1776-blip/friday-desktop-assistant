"""
Friday entry point — Phase 1 + 2 + Phase 3A.

Wires together: the PySide6 UI, the local command router (system/browser controls),
and the OpenRouter AI provider with ElevenLabs/SAPI speech output, plus wake-word
voice input (Phase 2). Voice commands and typed commands both flow through
the same `_handle_user_input()` dispatch path.

Run with:  python -m app.main
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from PySide6.QtWidgets import QApplication

try:
    import qasync
except ImportError:
    qasync = None  # type: ignore[assignment]

from app.ai.openrouter_provider import OpenRouterProvider, OpenRouterProviderError
from app.ai.schemas import Conversation
from app.audio.microphone import Microphone, MicrophoneUnavailableError
from app.audio.speech_to_text import SpeechToText, SpeechToTextUnavailableError
from app.audio.text_to_speech import TextToSpeech
from app.audio.wake_manager import WakeManager
from app.config import get_settings
from app.core.command_router import CommandRouter
from app.tools.whatsapp_monitor import WhatsAppMonitor
from app.ui.main_window import AppState, MainWindow

logger = logging.getLogger("friday.main")


_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_PID_FILE = _PROJECT_ROOT / "data" / "friday.pid"


def _write_pid_file() -> None:
    """Tell the tiny clap launcher that the full FRIDAY app is running."""
    try:
        _PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        create_time = None
        if psutil is not None:
            try:
                create_time = psutil.Process(os.getpid()).create_time()
            except Exception:
                pass
        _PID_FILE.write_text(
            json.dumps({"pid": os.getpid(), "create_time": create_time}),
            encoding="utf-8",
        )
    except Exception:
        logger.exception("Could not write FRIDAY pid file")


def _remove_pid_file() -> None:
    try:
        if _PID_FILE.exists():
            data = json.loads(_PID_FILE.read_text(encoding="utf-8"))
            if int(data.get("pid", -1)) == os.getpid():
                _PID_FILE.unlink(missing_ok=True)
    except Exception:
        # A stale pid file is harmless; the launcher validates it before use.
        pass


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )


class FridayApp:
    """Owns the top-level services and dispatches user input to the router
    or the AI provider, then speaks the result. This is intentionally thin —
    Phase 4's agent/planner will slot in between "AI decided a tool is
    needed" and "tool actually runs" without changing this class's shape."""

    def __init__(self, window: MainWindow):
        self.window = window
        self.settings = get_settings()
        self.router = CommandRouter()
        self.conversation = Conversation()
        self.tts = TextToSpeech(self.settings)

        self.ai_provider = None
        self._ai_error: str | None = None
        self._ai_provider_name: str = self.settings.ai_provider
        self._init_ai_provider()

        self.window.set_ai_status(
            self.ai_provider is not None, self._ai_provider_name, self._ai_error or ""
        )
        self.window.set_elevenlabs_status(self.tts.status())

        self.window.user_submitted.connect(self._on_user_submitted_sync)
        self.window.stop_requested.connect(self._on_stop)
        self.window.mic_toggle_requested.connect(self._on_mic_toggle)

        # Voice input (Phase 2). This is entirely additive: it feeds the same
        # _handle_user_input() path that the typed input box uses.
        self.microphone: Microphone | None = None
        self.stt: SpeechToText | None = None
        self.wake_manager: WakeManager | None = None
        self._voice_task: asyncio.Task | None = None
        self._cleaned_up = False
        self.whatsapp_monitor = WhatsAppMonitor(auto_start_whatsapp=True)
        self._whatsapp_monitor_task: asyncio.Task | None = None
        self._whatsapp_monitor_task = asyncio.ensure_future(self._proactive_whatsapp_loop())
        # Tracks the user's OWN mute preference (via the Mute Mic button),
        # separate from the mic being auto-muted while Friday is speaking.
        # Without this distinction, un-muting after TTS would incorrectly
        # override a mute the user explicitly asked for.
        self._user_muted = not self.settings.auto_listen
        asyncio.ensure_future(self._init_voice_pipeline())

    # -- Qt signal glue: schedule the async handler on the running loop ----

    def _on_user_submitted_sync(self, text: str) -> None:
        asyncio.ensure_future(self._handle_user_input(text))

    def _on_stop(self) -> None:
        self.tts.interrupt()
        self.window.set_state(AppState.STANDBY)
        self.window.append_system_note("Stopped.")

    def _init_ai_provider(self) -> None:
        """Initialize OpenRouter as FRIDAY's AI brain."""
        if not self.settings.has_openrouter:
            self._ai_error = "OPENROUTER_API_KEY not set"
            return
        try:
            self.ai_provider = OpenRouterProvider(self.settings)
            self._ai_provider_name = "openrouter"
            self._ai_error = None
        except OpenRouterProviderError as exc:
            logger.warning("OpenRouter unavailable: %s", exc)
            self._ai_error = exc.user_message

    def _on_mic_toggle(self, muted: bool) -> None:
        self._user_muted = muted
        if self.microphone is not None:
            self.microphone.set_muted(muted)
        self.window.set_mic_status("muted" if muted else "listening for 'Hey Friday'")

    async def _speak(self, text: str) -> None:
        """Wraps TextToSpeech.speak() and surfaces failures in the UI instead
        of silently producing no audio.

        Mutes the microphone for the duration of playback and restores it
        afterward (unless the user has it explicitly muted). Without this,
        Friday's own voice coming out of the speakers gets picked back up by
        the mic and re-transcribed as if the user said it — a feedback loop
        where Friday responds to itself.

        A short cooldown is added after playback ends before unmuting: with
        open speakers (as opposed to headphones), there's a brief tail of
        room echo/reverb even after software playback stops, and unmuting
        immediately into that tail can still trigger a false capture."""
        if self.microphone is not None:
            self.microphone.set_muted(True)
            self.window.set_mic_status("muted (Friday is speaking)")
        try:
            ok = await self.tts.speak(text)
        finally:
            if self.microphone is not None and not self._user_muted:
                await asyncio.sleep(0.5)  # let room echo settle before re-listening
                self.microphone.set_muted(False)
                self.window.set_mic_status("listening for 'Hey Friday'")

        if not ok:
            reason = self.tts.last_error or "unknown error"
            self.window.append_system_note(f"Couldn't speak that out loud ({reason}).")
            logger.warning("TTS produced no audio: %s", reason)

    # -- voice pipeline (Phase 2) ---------------------------------------

    async def _init_voice_pipeline(self) -> None:
        self.window.set_mic_status("loading speech model…")
        self.stt = SpeechToText(self.settings)
        try:
            await self.stt.preload()
        except SpeechToTextUnavailableError as exc:
            self.window.set_mic_status(f"unavailable ({exc})")
            logger.warning("Speech-to-text unavailable: %s", exc)
            return

        try:
            self.microphone = Microphone()
        except MicrophoneUnavailableError as exc:
            self.window.set_mic_status(f"unavailable ({exc})")
            logger.warning("Microphone unavailable: %s", exc)
            return

        try:
            # Build the WakeManager (which constructs the VAD, requiring
            # webrtcvad) BEFORE starting the mic stream. If this fails, we
            # never start capturing audio into a queue nobody drains.
            self.window.set_mic_status("initializing…")
            self.wake_manager = WakeManager(
                self.microphone,
                self.stt,
                on_wake=self._on_wake,
                on_command=self._on_voice_command,
                on_transcript_preview=self._on_transcript_preview,
                on_stop=self._on_stop,
                on_timeout=self._on_wake_timeout,
                silence_timeout_seconds=self.settings.silence_timeout_seconds,
            )

            self.window.set_mic_status("calibrating…")
            self.microphone.start()
            await self.microphone.calibrate()

            self.microphone.set_muted(self._user_muted)
            self.window.mic_btn.setChecked(self._user_muted)
            self.window.set_mic_status("muted" if self._user_muted else "listening for 'Hey Friday'")

            self._voice_task = asyncio.ensure_future(self.wake_manager.run())
            self._voice_task.add_done_callback(self._on_voice_task_done)
            logger.info("Voice pipeline started (wake phrase + double clap active).")
        except Exception as exc:
            # Anything unexpected here (e.g. webrtcvad failing to init on this
            # system) used to leave the UI stuck on "calibrating…" forever
            # with no visible error. Surface it instead.
            logger.exception("Voice pipeline failed to start")
            self.window.set_mic_status(f"error: {exc}")
            self.window.append_system_note(f"Voice input failed to start: {exc}")
            if self.microphone is not None:
                self.microphone.stop()  # don't leave the stream running into a void

    def _on_voice_task_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("Wake manager loop crashed", exc_info=exc)
            self.window.set_mic_status(f"crashed: {exc}")
            self.window.append_system_note(f"Voice listening stopped unexpectedly: {exc}")


    async def _on_wake(self) -> None:
        self.window.set_state(AppState.LISTENING)
        self.window.append_system_note("Wake detected — listening for a command.")
        # Do not speak "Yes?" here.  Muting the mic for TTS right after the
        # wake word caused the beginning of fast commands to be discarded.
        # The UI immediately shows LISTENING instead, so the user can speak
        # naturally without waiting for FRIDAY to finish talking first.

    async def _on_voice_command(self, text: str) -> None:
        self.window.set_state(AppState.TRANSCRIBING)
        self.window.set_transcript_preview("")
        self.window.append_user_message(text)
        await self._handle_user_input(text)
        if self.microphone is not None and not self.microphone.muted:
            self.window.set_mic_status("listening for 'Hey Friday'")

    def _on_transcript_preview(self, text: str) -> None:
        # Only surface this to the UI while we're actively past the wake
        # trigger — otherwise every ambient sound during standby would spam
        # the transcript label with rejected non-wake utterances.
        if self.window.state in (AppState.LISTENING, AppState.TRANSCRIBING):
            self.window.set_transcript_preview(text)

    def _on_wake_timeout(self) -> None:
        self.window.append_system_note("No command heard — back to standby.")
        self.window.set_state(AppState.STANDBY)

    async def _proactive_whatsapp_loop(self) -> None:
        """Poll WhatsApp UI metadata without blocking the Qt/qasync event loop."""
        await asyncio.sleep(5.0)

        while not self._cleaned_up:
            try:
                events = await asyncio.to_thread(self.whatsapp_monitor.poll)
                for event in events:
                    payload = {
                        "kind": event.kind,
                        "sender": event.sender,
                        "raw_text": event.raw_text,
                    }
                    self.router.note_whatsapp_event(payload)

                    # Surface the event even when TTS is unavailable.
                    self.window.append_system_note(event.spoken_text)

                    # Do not interrupt the user while FRIDAY is already
                    # listening/thinking/speaking. It remains visible in the UI.
                    if self.window.state == AppState.STANDBY:
                        self.window.set_state(AppState.SPEAKING)
                        await self._speak(event.spoken_text)
                        self.window.set_state(AppState.STANDBY)

            except asyncio.CancelledError:
                return
            except Exception as exc:
                logger.warning("WhatsApp proactive monitor error: %s", exc)

            await asyncio.sleep(3.0)

    def cleanup(self) -> None:
        """Release mic/browser resources and allow the clap launcher to re-arm."""
        if self._cleaned_up:
            return
        self._cleaned_up = True

        try:
            self.tts.interrupt()
        except Exception:
            pass
        try:
            if self.wake_manager is not None:
                self.wake_manager.stop()
        except Exception:
            pass
        try:
            if self._voice_task is not None and not self._voice_task.done():
                self._voice_task.cancel()
        except Exception:
            pass
        try:
            if self._whatsapp_monitor_task is not None and not self._whatsapp_monitor_task.done():
                self._whatsapp_monitor_task.cancel()
        except Exception:
            pass
        try:
            if self.microphone is not None:
                self.microphone.stop()
        except Exception:
            pass
        try:
            close_router = getattr(self.router, "close", None)
            if callable(close_router):
                close_router()
        except Exception:
            logger.exception("Router cleanup failed")

        _remove_pid_file()

    async def _friday_go_to_sleep(self, spoken_text: str) -> None:
        """Exit the full assistant while leaving the tiny double-clap launcher alive."""
        message = spoken_text or "Going to sleep. Double clap to wake me."
        self.window.append_assistant_message(message)
        self.window.set_state(AppState.SPEAKING)
        await self._speak(message)
        self.cleanup()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # -- core dispatch -------------------------------------------------

    async def _handle_user_input(self, text: str) -> None:
        lowered = text.lower().strip()
        if lowered in {"friday, stop.", "friday stop", "stop", "never mind", "cancel", "friday, turn off."}:
            self._on_stop()
            return

        # 1. Try the local command router first (Level 1, no AI round-trip).
        result = self.router.route(text)
        if result.handled:
            app_action = (result.data or {}).get("app_action")
            if app_action == "friday_sleep":
                await self._friday_go_to_sleep(result.spoken_text)
                return

            self.window.append_assistant_message(result.spoken_text)
            self.window.set_state(AppState.SPEAKING)
            await self._speak(result.spoken_text)
            self.window.set_state(AppState.STANDBY)
            return

        # 2. Fall through to the AI provider.
        if self.ai_provider is None:
            msg = (
                "I can't reach my AI brain right now "
                f"({self._ai_error or 'no provider configured'}). "
                "I can still answer local commands like battery or system status."
            )
            self.window.append_assistant_message(msg)
            self.window.set_state(AppState.SPEAKING)
            await self._speak(msg)
            self.window.set_state(AppState.STANDBY)
            return

        self.window.set_state(AppState.THINKING)
        self.conversation.add_user(text)
        try:
            response = await self.ai_provider.respond(self.conversation)
        except OpenRouterProviderError as exc:
            self.window.set_state(AppState.ERROR)
            # On-screen text can show full detail; only the short
            # user_message ever gets spoken aloud (never the raw API error).
            self.window.append_assistant_message(f"AI error ({self._ai_provider_name}): {exc}")
            await self._speak(exc.user_message)
            self.window.set_state(AppState.STANDBY)
            return

        # Some free OpenRouter models occasionally emit pseudo tool-call XML
        # in normal text even though no executable tool was supplied.  Never
        # read that garbage aloud or imply an action happened.
        content = response.content or ""
        if "<tool_call>" in content or "</tool_call>" in content:
            logger.warning("Suppressed pseudo tool-call text from model: %s", content)
            content = (
                "I understood that as a computer command, but I couldn't match it "
                "to a local control. Please repeat it clearly."
            )

        self.conversation.add_assistant(content)
        self.window.append_assistant_message(content or "(no response)")

        if response.tool_calls:
            # Phase 1 has no ToolExecutor yet — be honest about that instead
            # of silently dropping the request.
            names = ", ".join(tc.name for tc in response.tool_calls)
            self.window.append_system_note(
                f"Friday wanted to use tool(s) [{names}], but the tool executor "
                "isn't built until Phase 3/4 — nothing was run."
            )

        self.window.set_state(AppState.SPEAKING)
        if content:
            await self._speak(content)
        self.window.set_state(AppState.STANDBY)


def main() -> int:
    settings = get_settings()
    _configure_logging(settings.log_level)
    logger.info("Starting Friday with settings: %s", settings.redacted())

    app = QApplication(sys.argv)

    if qasync is not None:
        loop = qasync.QEventLoop(app)
        asyncio.set_event_loop(loop)
    else:
        logger.warning("qasync not installed; async AI/TTS calls will not integrate with the Qt loop.")
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    window = MainWindow()
    friday = FridayApp(window)  # keeps the app/services alive
    _write_pid_file()
    app.aboutToQuit.connect(friday.cleanup)
    window.show()

    if qasync is not None:
        with loop:
            return loop.run_forever()
    else:
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
