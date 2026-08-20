from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

from app.tools.system_tools import SystemStatusTool
from app.tools.windows_control import WindowsControlTool
from app.tools.file_work import FileWorkTool
from app.tools.internet_tool import InternetTool
from app.tools.browser_automation import BrowserAutomationTool
from app.tools.google_account import GoogleAccountTool
from app.tools.whatsapp_control import WhatsAppTool


@dataclass
class RouterResult:
    handled: bool
    spoken_text: str = ""
    data: dict | None = None


class CommandRouter:
    def __init__(self):
        self._system = SystemStatusTool()
        self._win = WindowsControlTool()
        self._files = FileWorkTool()
        self._internet = InternetTool()
        self._browser = BrowserAutomationTool()
        self._google = GoogleAccountTool()
        self._whatsapp = WhatsAppTool()
        self._recent_whatsapp_sender: str | None = None
        self._recent_whatsapp_call = False
        self._pending_power: str | None = None
        self._pending_file_action: dict | None = None

    @staticmethod
    def _clean(text: str) -> str:
        """Normalize common wake-word/filler variants before routing."""
        t = text.strip()
        # Whisper may hear "Hey Friday" as "The Friday".  Treat the wake name
        # as a prefix and keep the actual command that follows it.
        t = re.sub(
            r"^(?:hey|hi|hello|the)?\s*friday\b[,.:;\s-]*",
            "",
            t,
            flags=re.I,
        ).strip()
        # Remove polite lead-ins that should not prevent a local command match.
        t = re.sub(
            r"^(?:(?:please|can you|could you|would you|will you)\s+)+",
            "",
            t,
            flags=re.I,
        ).strip()
        return t.strip(" \t\r\n.,!?;:")

    def note_whatsapp_event(self, event: dict) -> None:
        """Remember the latest proactive event so natural follow-ups work."""
        kind = str(event.get("kind", "")).lower()
        sender = event.get("sender")
        if kind == "call":
            self._recent_whatsapp_call = True
            if sender:
                self._recent_whatsapp_sender = str(sender)
        elif kind == "message":
            self._recent_whatsapp_call = False
            if sender:
                self._recent_whatsapp_sender = str(sender)

    def close(self) -> None:
        """Release long-lived tool resources such as the Playwright browser."""
        try:
            self._browser.close()
        except Exception:
            pass

    def route(self, text: str) -> RouterResult:
        t = self._clean(text)
        low = t.lower().strip()
        if not t:
            return RouterResult(False)

        # Pending WhatsApp send has priority so a bare "yes" cannot be sent to
        # the AI or interpreted as another system confirmation.
        if self._whatsapp.has_pending_send:
            if low in {"yes", "yes send it", "send it", "confirm", "do it", "go ahead", "proceed"}:
                r = self._whatsapp.confirm_send()
                return RouterResult(True, r.message, r.data)
            if low in {"no", "cancel", "don't send", "do not send", "never mind", "nevermind", "stop"}:
                r = self._whatsapp.cancel_send()
                return RouterResult(True, r.message, r.data)
            return RouterResult(True, "Please say yes to send the WhatsApp message or cancel to stop.")

        if self._pending_file_action:
            if low in {"yes", "yes do it", "confirm", "do it", "go ahead", "proceed"}:
                pending = self._pending_file_action
                self._pending_file_action = None
                kind = pending.get("kind")
                if kind == "delete":
                    r = self._files.delete_to_recycle_bin(pending["path"])
                elif kind == "clean_temp":
                    r = self._files.clean_temp(pending.get("cutoff"))
                elif kind == "organize_downloads":
                    r = self._files.organize_downloads()
                else:
                    return RouterResult(True, "That pending file action is no longer valid.")
                return RouterResult(True, r.message, r.data)
            if low in {"no", "cancel", "never mind", "nevermind", "don't", "do not", "stop"}:
                self._pending_file_action = None
                return RouterResult(True, "Cancelled.")
            # Don't silently execute a destructive action when the answer is unclear.
            return RouterResult(True, "Please say yes to continue or cancel to stop.")

        if self._pending_power:
            if low in {"yes", "yes do it", "confirm", "do it", "go ahead"}:
                action = self._pending_power
                self._pending_power = None
                r = self._win.power(action)
                return RouterResult(True, r.message)
            if low in {"no", "cancel", "never mind", "nevermind", "don't", "do not"}:
                self._pending_power = None
                return RouterResult(True, "Cancelled.")
            self._pending_power = None

        # "Friday, go to sleep" means sleep/exit FRIDAY itself, NOT Windows.
        # The tiny startup clap launcher remains alive and will relaunch FRIDAY
        # after the next valid double clap.
        if re.fullmatch(
            r"(?:go to sleep|go sleep|sleep now|standby|stand by|go offline|power down friday)",
            low,
            flags=re.I,
        ):
            return RouterResult(
                True,
                "Going to sleep. Double clap to wake me.",
                {"app_action": "friday_sleep"},
            )

        # Read-only local status.
        if re.search(r"\b(time is it|current time|what(?:'s| is) the time)\b", low):
            return RouterResult(True, f"It's {_dt.datetime.now().strftime('%I:%M %p').lstrip('0')}.")
        if re.search(r"\b(today'?s date|what day is it|what(?:'s| is) the date)\b", low):
            return RouterResult(True, f"Today is {_dt.datetime.now().strftime('%A, %B %d')}.")
        if "battery" in low or "charging" in low:
            return RouterResult(True, self._system.battery().speak())

        # Storage/free-space questions are local read-only system queries.
        # Handle them here so the LLM never invents a fake get_storage tool call.
        if re.search(
            r"\b(?:how much|what(?:'s| is)|check|tell me)\s+(?:disk\s+|storage\s+)?(?:space\s+)?(?:is\s+)?(?:left|free|available)\b"
            r"|\b(?:free|available|remaining)\s+(?:disk\s+|storage\s+)?space\b"
            r"|\bhow much storage(?: space)?(?: do i have)?(?: left| free| available)?\b",
            low,
        ):
            reason = self._system.unavailable_reason()
            if reason:
                return RouterResult(True, f"I can't read storage information: {reason}")
            r = self._system.resources()
            used = r.disk_total_gb - r.disk_free_gb
            return RouterResult(
                True,
                f"You have {r.disk_free_gb:.0f} gigabytes free out of {r.disk_total_gb:.0f} gigabytes on drive C. "
                f"About {used:.0f} gigabytes are used."
            )

        if re.search(r"\b(system status|cpu|ram|memory usage|disk usage|storage usage)\b", low):
            reason = self._system.unavailable_reason()
            if reason:
                return RouterResult(True, f"I can't read system stats: {reason}")
            return RouterResult(True, self._system.resources().speak(), self._system.summary())

        if re.search(r"\b(how many|what) (?:apps|applications).*(?:open|access|see)|\bhow many things.*(?:access|open)\b", low):
            return RouterResult(True, self._win.app_count().message)

        # Browser/search actions.
        m = re.match(r"^(?:search(?: the)? (?:web|internet|google) for|google)\s+(.+)$", t, re.I)
        if m:
            r = self._win.web_search(m.group(1).strip())
            return RouterResult(True, r.message)

        # Music: execute a real browser action rather than letting the LLM claim it did.
        m = re.match(r"^(?:play|put on)\s+(?:some\s+)?(?:music|a song|song)(?:\s+(?:called|named|by|from)?\s*(.*))?$", t, re.I)
        if m:
            query = (m.group(1) or "music mix").strip()
            r = self._win.play_music(query)
            return RouterResult(True, r.message)
        if low in {"play any song", "play a music", "play music", "any song"}:
            return RouterResult(True, self._win.play_music("music mix").message)

        # Folder shortcuts MUST be routed before generic app opening.
        # Otherwise commands such as "Open Downloads" are misread as an app name.
        m = re.match(
            r"^(?:open|show|go to|go into|take me to)\s+(?:my\s+)?(?:the\s+)?"
            r"(?:folder[\s,]+)?"
            r"(desktop|documents|downloads|pictures|music|videos|home|user folder|this pc|pc|pc folder|computer|computer folder)"
            r"(?:\s+folder)?$",
            low,
            re.I,
        )
        if m:
            folder = m.group(1).strip()
            if folder in {"pc", "pc folder", "computer", "computer folder"}:
                folder = "this pc"
            return RouterResult(True, self._win.open_folder(folder).message)

        # ----- Phase 3C browser automation -----
        if re.search(r"\b(?:do you|can you|have you).*(?:internet|web).*(?:access|search)|\bdo you have internet access\b", low):
            r = self._browser.capabilities()
            return RouterResult(True, r.message, r.data)

        # Natural follow-ups after proactive WhatsApp announcements.
        if low in {"answer it", "accept it", "pick it up", "pickup", "answer"} and self._recent_whatsapp_call:
            r = self._whatsapp.answer_call()
            if r.ok:
                self._recent_whatsapp_call = False
            return RouterResult(True, r.message, r.data)

        if low in {"decline it", "reject it", "ignore it", "decline", "reject"} and self._recent_whatsapp_call:
            r = self._whatsapp.decline_call()
            if r.ok:
                self._recent_whatsapp_call = False
            return RouterResult(True, r.message, r.data)

        if low in {"read it", "read the message", "read that message", "open it"} and self._recent_whatsapp_sender:
            r = self._whatsapp.open_and_read(self._recent_whatsapp_sender, 5)
            return RouterResult(True, r.message, r.data)

        # ----- WhatsApp Desktop -----
        if re.search(
            r"\b(?:connect|link|check)\b.*\bwhatsapp\b"
            r"|\bwhatsapp\b.*\b(?:connected|connection|status)\b",
            low,
        ):
            r = self._whatsapp.status()
            return RouterResult(True, r.message, r.data)

        if low in {"open whatsapp", "launch whatsapp", "start whatsapp"}:
            r = self._whatsapp.open()
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^(?:open|show|go to)\s+(?:my\s+)?whatsapp\s+chat\s+(?:with\s+)?(.+)$", t, re.I)
        if m:
            r = self._whatsapp.open_chat(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^(?:read|show|tell me)\s+(?:the\s+)?(?:latest|recent)\s+(?:whatsapp\s+)?messages?\s+(?:from|with)\s+(.+)$", t, re.I)
        if m:
            r = self._whatsapp.open_and_read(m.group(1).strip(), 5)
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:read|show|tell me).*(?:latest|recent|visible).*(?:whatsapp messages)\b", low):
            r = self._whatsapp.read_visible_messages(5)
            return RouterResult(True, r.message, r.data)

        # Sending is confirmation-based.
        m = re.match(
            r"^(?:send|message|text)\s+(?:a\s+)?(?:whatsapp\s+)?(?:message\s+)?(?:to\s+)?(.+?)\s+"
            r"(?:saying|that says|message|says)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._whatsapp.prepare_send(m.group(1).strip(), m.group(2).strip())
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:check|is there|do i have).*(?:incoming|whatsapp).*(?:call)\b|\bcheck whatsapp call\b", low):
            r = self._whatsapp.call_status()
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:answer|accept|pick up|pickup)\b.*\b(?:whatsapp\s+)?call\b", low):
            r = self._whatsapp.answer_call()
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:decline|reject|ignore)\b.*\b(?:whatsapp\s+)?call\b", low):
            r = self._whatsapp.decline_call()
            return RouterResult(True, r.message, r.data)

        # ----- Google account OAuth/API connection -----
        # This connects Gmail/YouTube/Calendar/Drive/Contacts through Google's
        # official OAuth APIs. It is different from simply logging into a browser.
        if re.search(
            r"\b(?:connect|link|authorize|sign\s*in|log\s*in)\b.*\b(?:my\s+)?google\s+account\b"
            r"|\bgoogle\s+account\b.*\b(?:connect|link|authorize|sign\s*in|log\s*in)\b",
            low,
        ):
            r = self._google.connect()
            return RouterResult(True, r.message, r.data)

        if re.search(
            r"\b(?:is|are|check|show|what).*(?:connected|connection|status).*(?:google account)\b"
            r"|\b(?:is|are).*(?:google account).*(?:connected|linked)\b"
            r"|\bgoogle account status\b"
            r"|\bare you connected to (?:my )?google account\b",
            low,
        ):
            r = self._google.account_status()
            return RouterResult(True, r.message, r.data)

        if re.search(r"^(?:disconnect|unlink|remove)\s+(?:my\s+)?google\s+account$", low):
            r = self._google.disconnect()
            return RouterResult(True, r.message, r.data)

        # Gmail
        if re.search(r"\bhow many\s+(?:unread\s+)?(?:emails|gmail|messages).*(?:unread|in gmail)\b|\bunread gmail\b", low):
            r = self._google.gmail_unread_count()
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^(?:read|show|tell me|check)\s+(?:my\s+)?(?:latest|recent)\s+(?:(\d+)\s+)?(?:emails|gmail messages|messages)$",
            low,
            re.I,
        )
        if m:
            r = self._google.gmail_messages(limit=int(m.group(1) or 5))
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^(?:search|find)\s+(?:my\s+)?(?:gmail|emails?)\s+(?:for\s+)?(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._google.gmail_messages(limit=5, query=m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # YouTube account data
        if re.search(r"\b(?:show|check|what is|what's)\s+(?:my\s+)?youtube\s+(?:account|channel|profile)\b", low):
            r = self._google.youtube_profile()
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:show|list|what are)\s+(?:some of\s+)?(?:my\s+)?youtube subscriptions\b", low):
            r = self._google.youtube_subscriptions()
            return RouterResult(True, r.message, r.data)

        # Calendar
        if re.search(
            r"\b(?:what(?:'s| is)|show|check|read|tell me).*(?:calendar|upcoming events|schedule)\b",
            low,
        ):
            r = self._google.calendar_upcoming()
            return RouterResult(True, r.message, r.data)

        # Google Drive
        if re.search(r"\b(?:show|list|what are)\s+(?:my\s+)?(?:recent|latest)\s+(?:google\s+)?drive files\b", low):
            r = self._google.drive_recent()
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^(?:search|find)\s+(?:my\s+)?(?:google\s+)?drive\s+(?:for\s+)?(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._google.drive_search(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Google Contacts
        m = re.match(
            r"^(?:find|search)\s+(?:my\s+)?(?:google\s+)?contacts?\s+(?:for\s+)?(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._google.contacts_search(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Opening the web Google Account page remains a browser action.
        if re.search(r"^(?:open|show|go to)\s+(?:my\s+)?google\s+account$", low):
            r = self._browser.open_google_account()
            return RouterResult(True, r.message, r.data)

        # Connect/sign in to the user's own YouTube account. Credentials and
        # 2FA are completed manually in FRIDAY's persistent Chromium window.
        if re.search(
            r"\b(?:connect|link|sign\s*in|log\s*in)\b.*\b(?:my\s+)?(?:youtube|yt)\b"
            r"|\b(?:youtube|yt)\b.*\b(?:account|sign\s*in|log\s*in)\b",
            low,
        ):
            r = self._browser.connect_youtube_account()
            return RouterResult(True, r.message, r.data)

        # Natural YouTube commands, including common voice-transcription variants.
        m = re.match(
            r"^(?:play|put on|turn on|start)\s+(?:an?\s+)?(?:episode|video)?\s*(?:of\s+)?(.+?)\s+on\s+youtube$",
            t,
            re.I,
        )
        if m:
            r = self._browser.youtube_search(m.group(1).strip(), play_first=True)
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^(?:open|go to|turn on)\s+youtube\s+(?:and\s+)?(?:play|put on|put|watch|start)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._browser.youtube_search(m.group(1).strip(), play_first=True)
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^(?:open|go to|turn on)\s+youtube\s+(?:and\s+)?(?:search|search for|find)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._browser.youtube_search(m.group(1).strip(), play_first=False)
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^(?:search|find)\s+(?:youtube\s+)?(?:for\s+)?(.+)\s+on\s+youtube$", t, re.I)
        if m:
            r = self._browser.youtube_search(m.group(1).strip(), play_first=False)
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^(?:play|put on)\s+(.+)\s+on\s+youtube$", t, re.I)
        if m:
            r = self._browser.youtube_search(m.group(1).strip(), play_first=True)
            return RouterResult(True, r.message, r.data)

        # Browser-based Google search when the user explicitly wants the browser.
        m = re.match(r"^(?:open google and|google)\s+(?:search\s+(?:for\s+)?)?(.+)$", t, re.I)
        if m and m.group(1).strip().lower() not in {"", "google"}:
            r = self._browser.google_search(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Use the Playwright browser for common websites.
        m = re.match(r"^(?:open|go to)\s+(youtube|google|gmail|github|chatgpt)(?:\s+website)?$", low, re.I)
        if m:
            r = self._browser.open_site(m.group(1))
            return RouterResult(True, r.message, r.data)

        # Basic page navigation/control.
        if low in {"scroll down", "go down", "page down"}:
            r = self._browser.scroll("down")
            return RouterResult(True, r.message, r.data)
        if low in {"scroll up", "go up", "page up"}:
            r = self._browser.scroll("up")
            return RouterResult(True, r.message, r.data)
        if low in {"go back", "browser back", "back"}:
            r = self._browser.back()
            return RouterResult(True, r.message, r.data)
        if low in {"go forward", "browser forward", "forward"}:
            r = self._browser.forward()
            return RouterResult(True, r.message, r.data)
        if low in {"refresh", "refresh page", "reload", "reload page"}:
            r = self._browser.refresh()
            return RouterResult(True, r.message, r.data)

        if low in {
            "stop video", "stop the video", "stop youtube", "turn off youtube",
            "turn off the video", "turn the video off", "stop playing"
        }:
            r = self._browser.video_play_pause("pause")
            return RouterResult(True, r.message, r.data)

        if low in {"pause video", "pause the video", "pause youtube", "pause"}:
            r = self._browser.video_play_pause("pause")
            return RouterResult(True, r.message, r.data)
        if low in {"play video", "play the video", "resume video", "resume", "play"}:
            r = self._browser.video_play_pause("play")
            return RouterResult(True, r.message, r.data)

        # Generic, non-consequential visible button/link clicking.
        m = re.match(r"^(?:click|press)\s+(?:the\s+)?(.+?)(?:\s+(?:button|link))?$", t, re.I)
        if m:
            r = self._browser.click_named(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # ----- Live internet + browser -----
        # Explicit live-news requests.
        m = re.match(
            r"^(?:search|check|find|tell me|show me)\s+(?:the\s+)?(?:latest\s+)?(?:news|updates)\s+(?:about|on|for)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._internet.news(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Natural "what's the latest on X" phrasing.
        m = re.match(r"^(?:what(?:'s| is)\s+the\s+latest\s+(?:on|about)|latest\s+on)\s+(.+)$", t, re.I)
        if m:
            r = self._internet.news(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # General web search. Keep this before AI fallback so FRIDAY actually searches.
        m = re.match(
            r"^(?:search|search the (?:web|internet)|look up|google|find online)\s+(?:for\s+)?(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._internet.search(m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Follow-up commands after a search.
        m = re.match(r"^open\s+(?:the\s+)?(?:search\s+)?result\s*(\d+)?$", low, re.I)
        if m:
            r = self._internet.open_result(int(m.group(1) or 1))
            return RouterResult(True, r.message, r.data)

        if low in {"open the first result", "open first result", "open it"}:
            r = self._internet.open_result(1)
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^read\s+(?:the\s+)?(?:search\s+)?result\s*(\d+)?$", low, re.I)
        if m:
            r = self._internet.read_result(int(m.group(1) or 1))
            return RouterResult(True, r.message, r.data)

        if low in {"read the first result", "read first result", "read that page"}:
            r = self._internet.read_result(1)
            return RouterResult(True, r.message, r.data)

        # Open common websites or an explicit domain/URL.
        m = re.match(r"^open\s+(?:website\s+)?((?:https?://\S+)|(?:[\w.-]+\.[a-z]{2,})(?:/\S*)?)$", t, re.I)
        if m:
            r = self._internet.open_website(m.group(1))
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^open\s+(google|youtube|gmail|github|chatgpt|openrouter)$", low, re.I)
        if m:
            r = self._internet.open_website(m.group(1))
            return RouterResult(True, r.message, r.data)

        # ----- File + work automation -----
        # Create a Word document and optionally write content into it.
        m = re.match(
            r"^(?:create|make|write)\s+(?:a\s+)?(?:word\s+)?(?:document|doc|file)\s+"
            r"(?:called|named)\s+(.+?)(?:\s+(?:and|then)\s+(?:write|put|add)\s+(.+))?$",
            t,
            re.I,
        )
        if m:
            title = m.group(1).strip()
            content = (m.group(2) or "").strip()
            r = self._files.create_word_document(title, content)
            return RouterResult(True, r.message, r.data)

        # "Create a Word document about X" produces a sensible file with X as its first paragraph.
        m = re.match(r"^(?:create|make)\s+(?:a\s+)?word\s+(?:document|doc)\s+about\s+(.+)$", t, re.I)
        if m:
            topic = m.group(1).strip()
            r = self._files.create_word_document(topic[:80], topic)
            return RouterResult(True, r.message, r.data)

        # Append explicit dictated text to an existing Word file.
        m = re.match(
            r"^(?:add|append|write)\s+(.+?)\s+to\s+(?:the\s+)?(?:word\s+)?(?:document|doc|file)\s+(.+)$",
            t,
            re.I,
        )
        if m:
            r = self._files.append_to_word_document(m.group(2).strip(), m.group(1).strip())
            return RouterResult(True, r.message, r.data)

        # Create folders only in the user's normal folders.
        m = re.match(
            r"^(?:create|make)\s+(?:a\s+)?(?:new\s+)?folder\s+(?:called|named)\s+(.+?)(?:\s+in\s+(desktop|documents|downloads|pictures|music|videos))?$",
            t,
            re.I,
        )
        if m:
            r = self._files.create_folder(m.group(1).strip(), (m.group(2) or "documents").lower())
            return RouterResult(True, r.message, r.data)

        # Latest file/image/document in a known folder.
        m = re.match(
            r"^(?:find|show|open)\s+(?:me\s+)?(?:the\s+)?latest\s+"
            r"(image|picture|photo|document|pdf|video|music|audio|file)"
            r"(?:\s+in\s+(desktop|documents|downloads|pictures|music|videos))?$",
            low,
            re.I,
        )
        if m:
            r = self._files.latest_file((m.group(2) or "downloads"), m.group(1))
            return RouterResult(True, r.message, r.data)

        # Open a specific file. This is checked before generic "open app".
        m = re.match(
            r"^open\s+(?:the\s+)?(?:file|document|pdf|image|photo)\s+(.+?)(?:\s+in\s+(desktop|documents|downloads|pictures|music|videos))?$",
            t,
            re.I,
        )
        if m:
            r = self._files.open_file(m.group(1).strip(), (m.group(2) or None))
            return RouterResult(True, r.message, r.data)

        # Move/copy/rename files.
        m = re.match(
            r"^move\s+(?:the\s+)?(?:file\s+)?(.+?)\s+to\s+(desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?$",
            t,
            re.I,
        )
        if m:
            r = self._files.move_file(m.group(1).strip(), m.group(2).lower())
            return RouterResult(True, r.message, r.data)

        m = re.match(
            r"^copy\s+(?:the\s+)?(?:file\s+)?(.+?)\s+to\s+(desktop|documents|downloads|pictures|music|videos)(?:\s+folder)?$",
            t,
            re.I,
        )
        if m:
            r = self._files.copy_file(m.group(1).strip(), m.group(2).lower())
            return RouterResult(True, r.message, r.data)

        m = re.match(r"^rename\s+(?:the\s+)?(?:file\s+)?(.+?)\s+to\s+(.+)$", t, re.I)
        if m:
            r = self._files.rename_file(m.group(1).strip(), m.group(2).strip())
            return RouterResult(True, r.message, r.data)

        # Safe deletion: preview first, then require a clear yes.
        m = re.match(
            r"^(?:delete|remove)\s+(?:the\s+)?(?:file\s+)?(.+?)(?:\s+from\s+(desktop|documents|downloads|pictures|music|videos))?$",
            t,
            re.I,
        )
        if m:
            r = self._files.deletion_preview(m.group(1).strip(), (m.group(2) or None))
            if r.ok and r.data and r.data.get("path"):
                self._pending_file_action = {"kind": "delete", "path": r.data["path"]}
            return RouterResult(True, r.message, r.data)

        # Read-only storage/file maintenance.
        m = re.search(
            r"\b(?:largest|biggest)\s+files?(?:\s+in\s+(downloads|documents|desktop|pictures|videos|music))?\b",
            low,
        )
        if m:
            r = self._files.largest_files((m.group(1) or "downloads"))
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:clean|clear|remove)\s+(?:my\s+)?(?:temporary|temp)\s+files\b|\bclean up (?:my )?pc\b", low):
            r = self._files.temp_cleanup_preview()
            if r.ok and r.data:
                self._pending_file_action = {"kind": "clean_temp", "cutoff": r.data.get("cutoff")}
            return RouterResult(True, r.message, r.data)

        if re.search(r"\b(?:organize|sort|clean up)\s+(?:my\s+)?downloads(?:\s+folder)?\b", low):
            r = self._files.organize_downloads_preview()
            if r.ok:
                self._pending_file_action = {"kind": "organize_downloads"}
            return RouterResult(True, r.message, r.data)

        # Open / close installed apps. Get-StartApps discovery handles nearly every
        # app shown in Windows Settings without maintaining executable paths.
        m = re.match(r"^(?:open|launch|start)\s+(.+)$", t, re.I)
        if m:
            thing = m.group(1).strip()
            if re.match(r"https?://|www\.", thing, re.I):
                r = self._win.open_url(thing)
            else:
                r = self._win.open_app(thing)
            return RouterResult(True, r.message)
        m = re.match(r"^(?:close|quit|exit)\s+(.+)$", t, re.I)
        if m:
            r = self._win.close_app(m.group(1).strip())
            return RouterResult(True, r.message)

        # Exact percentage volume must be checked before generic up/down wording.
        m = re.search(r"\b(?:set|change|increase|decrease|lower|raise)?\s*(?:the\s+)?volume(?:\s+(?:to|at))?\s+(\d{1,3})\s*(?:percent|%)\b", low)
        if m:
            return RouterResult(True, self._win.set_volume(int(m.group(1))).message)
        if re.search(r"\b(mute|unmute)\b.*\b(volume|sound|audio)\b|\b(volume|sound|audio)\b.*\b(mute|unmute)\b", low):
            return RouterResult(True, self._win.volume("mute").message)
        if re.search(r"\b(volume|sound)\s+(up|increase|higher)\b|\b(increase|raise|turn up)\s+(the\s+)?volume\b", low):
            return RouterResult(True, self._win.volume("up").message)
        if re.search(r"\b(volume|sound)\s+(down|decrease|lower)\b|\b(decrease|lower|turn down)\s+(the\s+)?volume\b", low):
            return RouterResult(True, self._win.volume("down").message)

        # Brightness percentage and relative controls.
        m = re.search(r"\bbrightness(?:\s+(?:to|at))?\s+(\d{1,3})\s*(?:percent|%)?", low)
        if m:
            return RouterResult(True, self._win.brightness(int(m.group(1))).message)
        if re.search(r"\b(increase|raise|turn up|brightness up)\b.*\bbrightness\b|^increase brightness$|^brightness up$", low):
            return RouterResult(True, self._win.brightness_adjust(+10).message)
        if re.search(r"\b(decrease|lower|turn down|brightness down)\b.*\bbrightness\b|^decrease brightness$|^brightness down$", low):
            return RouterResult(True, self._win.brightness_adjust(-10).message)

        if re.search(r"\block (?:my |the )?(?:pc|computer|laptop)\b", low):
            return RouterResult(True, self._win.lock().message)

        # Wi-Fi: 'disconnect' does not disable the adapter; explicit off/on does.
        if re.search(r"\b(disconnect|disconnect me) (?:from )?(?:the )?wi-?fi\b|^disconnect wi-?fi$", low):
            return RouterResult(True, self._win.wifi_disconnect().message)
        if re.search(r"\bturn (?:off|disable) (?:the )?wi-?fi\b|\bwi-?fi off\b", low):
            return RouterResult(True, self._win.wifi(False).message)
        if re.search(r"\bturn (?:on|enable) (?:the )?wi-?fi\b|\bwi-?fi on\b", low):
            return RouterResult(True, self._win.wifi(True).message)

        # Direct Bluetooth toggling varies by hardware/driver and can require elevation.
        # Never fake it: open the correct settings page when asked about Bluetooth control.
        if re.search(r"\b(?:open|show) bluetooth(?: settings)?\b", low):
            return RouterResult(True, self._win.open_bluetooth_settings().message)
        # Media controls use Windows media keys and do not require an AI call.
        if re.search(r"\b(play|pause|resume)(?:\s+(?:the\s+)?(?:music|media|song))?\b", low):
            return RouterResult(True, self._win.media("play_pause").message)
        if re.search(r"\b(next|skip)(?:\s+(?:track|song|music))?\b", low):
            return RouterResult(True, self._win.media("next").message)
        if re.search(r"\b(previous|last)(?:\s+(?:track|song))\b", low):
            return RouterResult(True, self._win.media("previous").message)
        if re.search(r"\bstop (?:the )?(?:music|media|song|playback)\b", low):
            return RouterResult(True, self._win.media("stop").message)

        # Screenshot.
        if re.search(r"\b(?:take|capture|make) (?:a )?screenshot\b|^screenshot$", low):
            return RouterResult(True, self._win.screenshot().message)

        # Search only inside the current user's profile.
        m = re.match(r"^(?:find|search for|locate)\s+(?:my\s+)?(?:file|folder)?\s*(.+)$", t, re.I)
        if m and m.group(1).strip():
            return RouterResult(True, self._win.find_file(m.group(1).strip()).message)

        # Try a real Bluetooth toggle. If Windows blocks it, the tool says so and
        # opens Settings instead of claiming success.
        m = re.search(r"\b(?:turn|switch)\s+(on|off)\s+(?:the\s+)?bluetooth\b|\bbluetooth\s+(on|off)\b", low)
        if m:
            state = m.group(1) or m.group(2)
            return RouterResult(True, self._win.bluetooth(state == "on").message)

        # Destructive/power actions require explicit confirmation.
        for action, pat in [
            ("shutdown", r"\b(?:shut ?down|shutdown|power off|turn off) (?:my |the )?(?:pc|computer|laptop)\b"),
            ("restart", r"\brestart (?:my |the )?(?:pc|computer|laptop)\b"),
            ("sleep", r"\b(?:put (?:my |the )?(?:pc|computer|laptop) to sleep|sleep (?:my |the )?(?:pc|computer|laptop))\b"),
        ]:
            if re.search(pat, low):
                self._pending_power = action
                return RouterResult(True, f"Confirm {action}: say yes to continue or cancel to stop.")

        return RouterResult(False)
