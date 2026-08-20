from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

try:
    from pywinauto import Desktop
except ImportError:
    Desktop = None

try:
    import pythoncom
except ImportError:
    pythoncom = None


@dataclass
class WhatsAppEvent:
    kind: str                  # "message" | "call"
    spoken_text: str
    sender: str | None = None
    raw_text: str | None = None


class WhatsAppMonitor:
    """Conservative proactive monitor for WhatsApp Desktop.

    Personal WhatsApp does not expose a general desktop API for this use case,
    so the monitor reads Windows UI Automation metadata. It only announces
    message activity when the accessibility text explicitly looks unread/new,
    which intentionally favors avoiding false announcements.

    Incoming-call detection watches for visible Answer/Accept and
    Decline/Reject buttons.
    """

    UNREAD_RE = re.compile(
        r"\b(?:unread|new message|new messages|\d+\s+unread|\d+\s+new)\b",
        re.I,
    )

    def __init__(self, auto_start_whatsapp: bool = True):
        self.auto_start_whatsapp = auto_start_whatsapp
        self._initialized = False
        self._seen_unread: set[str] = set()
        self._call_active = False
        self._last_start_attempt = 0.0

    # ------------------------------------------------------------------
    # UI helpers
    # ------------------------------------------------------------------

    def _coinit(self):
        if pythoncom is not None:
            try:
                pythoncom.CoInitialize()
            except Exception:
                pass

    def _require(self):
        if Desktop is None:
            raise RuntimeError(
                "WhatsApp monitoring requires pywinauto. "
                "Run: python -m pip install pywinauto"
            )

    @staticmethod
    def _text(ctrl) -> str:
        values = []
        try:
            value = ctrl.window_text()
            if value:
                values.append(str(value))
        except Exception:
            pass
        try:
            info = ctrl.element_info
            for value in (getattr(info, "name", None), getattr(info, "rich_text", None)):
                if value:
                    values.append(str(value))
        except Exception:
            pass
        return re.sub(r"\s+", " ", " ".join(values)).strip()

    def _whatsapp_windows(self):
        self._require()
        self._coinit()
        desk = Desktop(backend="uia")
        result = []
        try:
            for win in desk.windows():
                title = self._text(win)
                if "whatsapp" in title.lower():
                    result.append(win)
        except Exception:
            pass
        return result

    def _ensure_running(self):
        windows = self._whatsapp_windows()
        if windows or not self.auto_start_whatsapp:
            return windows

        # Don't repeatedly pop WhatsApp if launch fails.
        now = time.monotonic()
        if now - self._last_start_attempt < 30:
            return []
        self._last_start_attempt = now

        try:
            os.startfile("whatsapp:")
        except Exception:
            return []

        deadline = time.time() + 10
        while time.time() < deadline:
            time.sleep(0.4)
            windows = self._whatsapp_windows()
            if windows:
                # Keep it out of the way when possible.
                for win in windows:
                    try:
                        win.minimize()
                    except Exception:
                        pass
                return windows
        return []

    # ------------------------------------------------------------------
    # Detection
    # ------------------------------------------------------------------

    @staticmethod
    def _sender_from_text(text: str) -> str | None:
        cleaned = re.sub(r"\b(?:unread|new messages?|message)\b", "", text, flags=re.I)
        cleaned = re.sub(r"\b\d{1,2}:\d{2}\s*(?:am|pm)?\b", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\b(?:today|yesterday)\b", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")

        # Accessibility labels often start with the chat/contact name.
        first = re.split(r"[,|:;-]", cleaned, maxsplit=1)[0].strip()
        if 1 < len(first) <= 60 and first.lower() not in {"whatsapp", "search", "chats"}:
            return first
        return None

    def _scan_call(self, windows) -> tuple[bool, str | None]:
        answer_found = False
        decline_found = False
        surrounding_text: list[str] = []

        for win in windows:
            try:
                for ctrl in win.descendants():
                    txt = self._text(ctrl)
                    low = txt.lower()
                    try:
                        ctype = (ctrl.element_info.control_type or "").lower()
                        visible = ctrl.is_visible()
                    except Exception:
                        ctype = ""
                        visible = False

                    if txt and len(txt) <= 100:
                        surrounding_text.append(txt)

                    if ctype == "button" and visible:
                        if "answer" in low or "accept" in low:
                            answer_found = True
                        if "decline" in low or "reject" in low:
                            decline_found = True
            except Exception:
                continue

        active = answer_found or decline_found
        caller = None
        if active:
            banned = {
                "whatsapp", "answer", "accept", "decline", "reject",
                "video", "audio", "call", "incoming call",
            }
            for text in surrounding_text:
                low = text.lower().strip()
                if low in banned:
                    continue
                if 2 <= len(text) <= 50 and not re.search(r"\b(?:button|minutes?|seconds?)\b", low):
                    caller = text
                    break

        return active, caller

    def _scan_unread_labels(self, windows) -> dict[str, tuple[str | None, str]]:
        found: dict[str, tuple[str | None, str]] = {}

        for win in windows:
            try:
                for ctrl in win.descendants():
                    txt = self._text(ctrl)
                    if not txt or len(txt) > 350:
                        continue
                    if not self.UNREAD_RE.search(txt):
                        continue

                    normalized = re.sub(r"\s+", " ", txt).strip().lower()
                    if normalized:
                        found[normalized] = (self._sender_from_text(txt), txt)
            except Exception:
                continue

        return found

    def poll(self) -> list[WhatsAppEvent]:
        """Return only NEW events since the previous poll."""
        windows = self._ensure_running()
        if not windows:
            return []

        events: list[WhatsAppEvent] = []

        # Incoming call transition.
        call_active, caller = self._scan_call(windows)
        if call_active and not self._call_active:
            spoken = (
                f"{caller} is calling you on WhatsApp. Say answer it or decline it."
                if caller
                else "You have an incoming WhatsApp call. Say answer it or decline it."
            )
            events.append(
                WhatsAppEvent(
                    kind="call",
                    spoken_text=spoken,
                    sender=caller,
                )
            )
        self._call_active = call_active

        # New unread accessibility labels.
        unread = self._scan_unread_labels(windows)
        current_keys = set(unread)

        if not self._initialized:
            # Existing unread chats at FRIDAY startup are baseline, not "new".
            self._seen_unread = current_keys
            self._initialized = True
            return events

        new_keys = current_keys - self._seen_unread
        for key in list(new_keys)[:3]:
            sender, raw = unread[key]
            spoken = (
                f"You have a new WhatsApp message from {sender}. Say read it to open the chat."
                if sender
                else "You have a new WhatsApp message. Say read it to open WhatsApp."
            )
            events.append(
                WhatsAppEvent(
                    kind="message",
                    spoken_text=spoken,
                    sender=sender,
                    raw_text=raw,
                )
            )

        # Keep currently-unread items in the seen set. If an unread marker
        # disappears and later reappears as a new notification, it can announce.
        self._seen_unread = current_keys
        return events
