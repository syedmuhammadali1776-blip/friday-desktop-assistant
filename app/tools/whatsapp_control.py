from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass

try:
    from pywinauto import Desktop
    from pywinauto.keyboard import send_keys
except ImportError:
    Desktop = None
    send_keys = None

try:
    import pyperclip
except ImportError:
    pyperclip = None


@dataclass
class WhatsAppResult:
    ok: bool
    message: str
    data: dict | None = None


class WhatsAppTool:
    """Controlled automation for WhatsApp Desktop on Windows.

    Personal WhatsApp does not expose the same kind of desktop OAuth/API that
    Gmail does, so FRIDAY works through Windows UI Automation. Every action is
    checked and FRIDAY reports failure rather than claiming an action happened.
    """

    def __init__(self):
        self._pending_send: dict | None = None

    def _require(self):
        if Desktop is None or send_keys is None:
            raise RuntimeError(
                "WhatsApp automation isn't installed. Run: "
                "python -m pip install pywinauto pyperclip"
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
            if getattr(info, "name", None):
                values.append(str(info.name))
            if getattr(info, "rich_text", None):
                values.append(str(info.rich_text))
        except Exception:
            pass
        return re.sub(r"\s+", " ", " ".join(values)).strip()

    def _windows(self):
        self._require()
        desk = Desktop(backend="uia")
        result = []
        try:
            for win in desk.windows():
                title = ""
                try:
                    title = win.window_text() or ""
                except Exception:
                    pass
                if "whatsapp" in title.lower():
                    result.append(win)
        except Exception:
            pass
        return result

    def _main_window(self):
        wins = self._windows()
        for win in wins:
            try:
                if win.is_visible():
                    return win
            except Exception:
                pass
        return wins[0] if wins else None

    def open(self) -> WhatsAppResult:
        try:
            win = self._main_window()
            if win is not None:
                try:
                    win.set_focus()
                except Exception:
                    pass
                return WhatsAppResult(True, "WhatsApp is open.")

            os.startfile("whatsapp:")
            deadline = time.time() + 12
            while time.time() < deadline:
                win = self._main_window()
                if win is not None:
                    try:
                        win.set_focus()
                    except Exception:
                        pass
                    return WhatsAppResult(True, "Opening WhatsApp.")
                time.sleep(0.4)
            return WhatsAppResult(False, "WhatsApp launched, but I couldn't detect its window.")
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't open WhatsApp: {exc}")

    def status(self) -> WhatsAppResult:
        try:
            if self._main_window() is None:
                return WhatsAppResult(
                    False,
                    "I don't see WhatsApp Desktop running. Open WhatsApp and make sure your account is already linked.",
                )
            return WhatsAppResult(
                True,
                "WhatsApp Desktop is connected to FRIDAY through Windows automation. "
                "I can open chats, read visible message text, prepare messages for confirmation, "
                "and try to answer or decline visible WhatsApp calls.",
            )
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't inspect WhatsApp: {exc}")

    def _focus(self):
        win = self._main_window()
        if win is None:
            result = self.open()
            if not result.ok:
                return None
            win = self._main_window()
        if win is not None:
            try:
                win.set_focus()
            except Exception:
                pass
        return win

    def open_chat(self, person: str) -> WhatsAppResult:
        person = person.strip()
        if not person:
            return WhatsAppResult(False, "Tell me which WhatsApp chat to open.")
        try:
            win = self._focus()
            if win is None:
                return WhatsAppResult(False, "I couldn't find WhatsApp.")

            # Ctrl+F opens WhatsApp's chat search.
            send_keys("^f")
            time.sleep(0.5)
            send_keys("^a")
            if pyperclip is not None:
                pyperclip.copy(person)
                send_keys("^v")
            else:
                send_keys(person, with_spaces=True, pause=0.03)
            time.sleep(1.2)
            send_keys("{ENTER}")
            time.sleep(0.8)

            return WhatsAppResult(
                True,
                f"Opened the top WhatsApp search result for {person}.",
                {"person": person},
            )
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't open the WhatsApp chat with {person}: {exc}")

    def read_visible_messages(self, limit: int = 5) -> WhatsAppResult:
        try:
            win = self._focus()
            if win is None:
                return WhatsAppResult(False, "I couldn't find WhatsApp.")

            texts = []
            ignore_exact = {
                "whatsapp", "search", "new chat", "menu", "settings",
                "attach", "emoji", "send", "voice message",
            }

            for ctrl in win.descendants():
                try:
                    ctype = (ctrl.element_info.control_type or "").lower()
                except Exception:
                    ctype = ""
                if ctype not in {"text", "listitem", "document"}:
                    continue
                txt = self._text(ctrl)
                if not txt:
                    continue
                if txt.lower() in ignore_exact:
                    continue
                if len(txt) > 500:
                    continue
                texts.append(txt)

            # Preserve order but remove duplicates.
            unique = []
            seen = set()
            for txt in texts:
                key = txt.lower()
                if key not in seen:
                    seen.add(key)
                    unique.append(txt)

            if not unique:
                return WhatsAppResult(
                    False,
                    "WhatsApp is open, but its current interface isn't exposing readable message text to Windows automation.",
                )

            selected = unique[-max(1, min(limit, 10)):]
            return WhatsAppResult(
                True,
                "The latest visible WhatsApp text I can read is: " + " | ".join(selected),
                {"messages": selected},
            )
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't read WhatsApp messages: {exc}")

    def open_and_read(self, person: str, limit: int = 5) -> WhatsAppResult:
        result = self.open_chat(person)
        if not result.ok:
            return result
        time.sleep(0.5)
        return self.read_visible_messages(limit)

    # ---------- message sending: confirmation required ----------

    @property
    def has_pending_send(self) -> bool:
        return self._pending_send is not None

    def prepare_send(self, person: str, message: str) -> WhatsAppResult:
        person = person.strip()
        message = message.strip()
        if not person or not message:
            return WhatsAppResult(False, "I need a contact name and a message.")

        result = self.open_chat(person)
        if not result.ok:
            return result

        self._pending_send = {"person": person, "message": message}
        return WhatsAppResult(
            True,
            f"Send this WhatsApp message to {person}: {message}? Say yes to send or cancel.",
            {"person": person, "message": message, "pending": True},
        )

    def cancel_send(self) -> WhatsAppResult:
        self._pending_send = None
        return WhatsAppResult(True, "WhatsApp message cancelled.")

    def _message_box(self, win):
        candidates = []
        try:
            for ctrl in win.descendants():
                try:
                    ctype = (ctrl.element_info.control_type or "").lower()
                    name = self._text(ctrl).lower()
                    visible = ctrl.is_visible()
                    enabled = ctrl.is_enabled()
                except Exception:
                    continue
                if not (visible and enabled):
                    continue
                if ctype in {"edit", "document"}:
                    score = 0
                    if "message" in name or "type a message" in name:
                        score += 20
                    if ctype == "edit":
                        score += 5
                    candidates.append((score, ctrl))
        except Exception:
            return None

        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0])
        return candidates[-1][1]

    def confirm_send(self) -> WhatsAppResult:
        if not self._pending_send:
            return WhatsAppResult(False, "There is no WhatsApp message waiting for confirmation.")

        pending = self._pending_send
        self._pending_send = None
        person = pending["person"]
        message = pending["message"]

        result = self.open_chat(person)
        if not result.ok:
            return result

        try:
            win = self._main_window()
            if win is None:
                return WhatsAppResult(False, "I lost the WhatsApp window before sending.")

            box = self._message_box(win)
            if box is None:
                return WhatsAppResult(
                    False,
                    "I opened the chat but couldn't locate WhatsApp's message box, so I did not send anything.",
                )

            box.set_focus()
            if pyperclip is not None:
                pyperclip.copy(message)
                send_keys("^v")
            else:
                send_keys(message, with_spaces=True, pause=0.02)
            send_keys("{ENTER}")
            return WhatsAppResult(True, f"WhatsApp message sent to {person}.")
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't send the WhatsApp message: {exc}")

    # ---------- incoming calls ----------

    def _find_call_button(self, terms: tuple[str, ...]):
        for win in self._windows():
            try:
                for ctrl in win.descendants():
                    try:
                        ctype = (ctrl.element_info.control_type or "").lower()
                        txt = self._text(ctrl).lower()
                        if ctype != "button":
                            continue
                        if not ctrl.is_visible() or not ctrl.is_enabled():
                            continue
                    except Exception:
                        continue
                    if any(term in txt for term in terms):
                        return ctrl
            except Exception:
                continue
        return None

    def call_status(self) -> WhatsAppResult:
        try:
            answer = self._find_call_button(("answer", "accept"))
            decline = self._find_call_button(("decline", "reject"))
            if answer is None and decline is None:
                return WhatsAppResult(False, "I don't currently see an incoming WhatsApp call.")
            return WhatsAppResult(
                True,
                "I can see an incoming WhatsApp call. Tell me to answer it or decline it.",
            )
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't inspect WhatsApp calls: {exc}")

    def answer_call(self) -> WhatsAppResult:
        try:
            button = self._find_call_button(("answer", "accept"))
            if button is None:
                return WhatsAppResult(False, "I don't see an Answer or Accept button for a WhatsApp call.")
            button.click_input()
            return WhatsAppResult(True, "Answered the WhatsApp call.")
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't answer the WhatsApp call: {exc}")

    def decline_call(self) -> WhatsAppResult:
        try:
            button = self._find_call_button(("decline", "reject"))
            if button is None:
                return WhatsAppResult(False, "I don't see a Decline or Reject button for a WhatsApp call.")
            button.click_input()
            return WhatsAppResult(True, "Declined the WhatsApp call.")
        except Exception as exc:
            return WhatsAppResult(False, f"I couldn't decline the WhatsApp call: {exc}")
