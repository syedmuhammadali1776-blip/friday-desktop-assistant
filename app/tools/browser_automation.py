from __future__ import annotations

import queue
import re
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError
except ImportError:
    sync_playwright = None
    PlaywrightTimeoutError = Exception


@dataclass
class BrowserResult:
    ok: bool
    message: str
    data: dict | None = None


class BrowserAutomationTool:
    """Controlled Playwright browser automation for FRIDAY.

    IMPORTANT:
    FRIDAY's GUI uses asyncio/qasync. Playwright's Sync API cannot run on that
    asyncio thread, so this class owns Playwright in a dedicated worker thread.
    Every browser operation is executed on that same thread.

    A persistent Chromium profile is stored under data/browser-profile.
    """

    RISKY_WORDS = {
        "buy", "purchase", "checkout", "pay", "payment", "order",
        "delete", "remove", "send", "submit", "transfer", "unsubscribe",
    }

    def __init__(self):
        project_root = Path(__file__).resolve().parents[2]
        self.profile_dir = project_root / "data" / "browser-profile"
        self.profile_dir.mkdir(parents=True, exist_ok=True)

        self._jobs: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._worker_error: str | None = None

        self._pw = None
        self._context = None
        self._page = None

        self._thread = threading.Thread(
            target=self._worker_main,
            name="FridayPlaywrightWorker",
            daemon=True,
        )
        self._thread.start()
        self._ready.wait(timeout=3)

    # ------------------------------------------------------------------
    # Worker/thread plumbing
    # ------------------------------------------------------------------

    def _worker_main(self):
        self._ready.set()
        while True:
            item = self._jobs.get()
            if item is None:
                try:
                    self._close_worker()
                finally:
                    return

            fn_name, args, kwargs, future = item
            if future.cancelled():
                continue

            try:
                fn = getattr(self, fn_name)
                result = fn(*args, **kwargs)
            except Exception as exc:
                result = BrowserResult(False, f"Browser control failed: {exc}")

            if not future.cancelled():
                future.set_result(result)

    def _call(self, worker_method: str, *args, timeout: float = 35, **kwargs) -> BrowserResult:
        if not self._thread.is_alive():
            return BrowserResult(False, "The browser-control worker is not running.")
        future: Future = Future()
        self._jobs.put((worker_method, args, kwargs, future))
        try:
            return future.result(timeout=timeout)
        except Exception as exc:
            return BrowserResult(False, f"The browser action timed out or failed: {exc}")

    def _ensure_worker(self):
        """Runs ONLY on the Playwright worker thread."""
        if sync_playwright is None:
            raise RuntimeError(
                "Playwright isn't installed. Run 'python -m pip install playwright' "
                "and then 'python -m playwright install chromium'."
            )

        if self._context is not None:
            try:
                # A Playwright object can still exist in Python even after the
                # user manually closes the browser window. Probe the context
                # and always create a fresh page if no live page remains.
                pages = [p for p in self._context.pages if not p.is_closed()]
                if pages:
                    self._page = pages[-1]
                    return

                # If the context is still alive, this succeeds. If the whole
                # browser/context was closed, it throws and we relaunch below.
                self._page = self._context.new_page()
                return
            except Exception:
                try:
                    if self._context:
                        self._context.close()
                except Exception:
                    pass
                try:
                    if self._pw:
                        self._pw.stop()
                except Exception:
                    pass
                self._context = None
                self._page = None
                self._pw = None

        self._pw = sync_playwright().start()
        self._context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=False,
            viewport=None,
            args=["--start-maximized"],
        )
        self._page = self._context.pages[-1] if self._context.pages else self._context.new_page()

    def _active_page_worker(self):
        self._ensure_worker()
        if self._context.pages:
            self._page = self._context.pages[-1]
        return self._page

    # ------------------------------------------------------------------
    # Public API used by CommandRouter
    # ------------------------------------------------------------------

    def capabilities(self) -> BrowserResult:
        return BrowserResult(
            True,
            "Yes. I have live internet search and browser control. I can open websites, "
            "search Google and YouTube, play or pause videos, scroll pages, navigate back "
            "and forward, refresh, and click ordinary visible links or buttons.",
        )

    def open_url(self, url: str) -> BrowserResult:
        return self._call("_open_url_worker", url)

    def open_site(self, site: str) -> BrowserResult:
        return self._call("_open_site_worker", site)

    def connect_youtube_account(self) -> BrowserResult:
        """Open YouTube in FRIDAY's persistent browser profile for manual sign-in.

        FRIDAY never asks for or stores the user's Google password itself.
        Once the user signs in in this Chromium window, Playwright's persistent
        profile normally retains the authenticated session for later runs.
        """
        return self._call("_connect_youtube_account_worker", timeout=35)

    def google_search(self, query: str) -> BrowserResult:
        return self._call("_google_search_worker", query)

    def youtube_search(self, query: str, play_first: bool = False) -> BrowserResult:
        return self._call("_youtube_search_worker", query, play_first, timeout=45)

    def video_play_pause(self, action: str) -> BrowserResult:
        return self._call("_video_play_pause_worker", action)

    def scroll(self, direction: str, amount: int = 650) -> BrowserResult:
        return self._call("_scroll_worker", direction, amount)

    def back(self) -> BrowserResult:
        return self._call("_back_worker")

    def forward(self) -> BrowserResult:
        return self._call("_forward_worker")

    def refresh(self) -> BrowserResult:
        return self._call("_refresh_worker")

    def click_named(self, label: str) -> BrowserResult:
        return self._call("_click_named_worker", label)

    def close(self):
        if self._thread.is_alive():
            self._jobs.put(None)

    # ------------------------------------------------------------------
    # Actual Playwright operations — worker thread ONLY
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_url(url: str) -> str:
        if not re.match(r"^https?://", url, re.I):
            return "https://" + url
        return url

    def _open_url_worker(self, url: str) -> BrowserResult:
        page = self._active_page_worker()
        url = self._normalize_url(url)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            return BrowserResult(True, f"Opened {url}.", {"url": page.url})
        except Exception as exc:
            return BrowserResult(False, f"I couldn't open that website: {exc}")

    def _open_site_worker(self, site: str) -> BrowserResult:
        aliases = {
            "youtube": "https://www.youtube.com",
            "google": "https://www.google.com",
            "gmail": "https://mail.google.com",
            "github": "https://github.com",
            "chatgpt": "https://chatgpt.com",
            "openrouter": "https://openrouter.ai",
        }
        url = aliases.get(site.strip().lower())
        if not url:
            return BrowserResult(False, f"I don't have a browser shortcut for {site}.")
        return self._open_url_worker(url)

    def _connect_youtube_account_worker(self) -> BrowserResult:
        page = self._active_page_worker()
        try:
            page.goto(
                "https://www.youtube.com/account",
                wait_until="domcontentloaded",
                timeout=20000,
            )

            # If already signed in, YouTube account pages normally expose an
            # avatar/account button. We keep the test deliberately lightweight.
            signed_in = False
            try:
                avatar = page.locator(
                    "button#avatar-btn, ytd-topbar-menu-button-renderer button, "
                    "button[aria-label*='Account']"
                ).first
                signed_in = avatar.count() > 0 and avatar.is_visible()
            except Exception:
                signed_in = False

            if signed_in:
                return BrowserResult(
                    True,
                    "Your FRIDAY browser appears to already be signed in to YouTube.",
                    {"url": page.url},
                )

            # Open Google's normal sign-in flow in the visible browser. The user
            # completes credentials/2FA manually; FRIDAY does not capture them.
            page.goto(
                "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F",
                wait_until="domcontentloaded",
                timeout=20000,
            )
            return BrowserResult(
                True,
                "I opened the YouTube sign-in page in FRIDAY's browser. "
                "Sign in manually there once. I will keep using this same browser profile afterward.",
                {"url": page.url},
            )
        except Exception as exc:
            return BrowserResult(False, f"I couldn't open YouTube sign-in: {exc}")

    def _google_search_worker(self, query: str) -> BrowserResult:
        page = self._active_page_worker()
        try:
            page.goto(
                "https://www.google.com/search?q=" + quote_plus(query),
                wait_until="domcontentloaded",
                timeout=20000,
            )
            return BrowserResult(True, f"Google search opened for {query}.", {"url": page.url})
        except Exception as exc:
            return BrowserResult(False, f"I couldn't search Google: {exc}")

    def _youtube_search_worker(self, query: str, play_first: bool = False) -> BrowserResult:
        page = self._active_page_worker()
        query = query.strip()
        if query.lower() in {"any video", "anything", "something", "a video"}:
            query = "popular videos"

        try:
            page.goto(
                "https://www.youtube.com/results?search_query=" + quote_plus(query),
                wait_until="domcontentloaded",
                timeout=20000,
            )

            if not play_first:
                return BrowserResult(True, f"I opened YouTube search results for {query}.")

            selectors = [
                "ytd-video-renderer a#video-title",
                "a#video-title-link",
            ]
            first = None
            for selector in selectors:
                loc = page.locator(selector).first
                try:
                    loc.wait_for(state="visible", timeout=8000)
                    first = loc
                    break
                except Exception:
                    continue

            if first is None:
                return BrowserResult(
                    False,
                    "YouTube opened, but I couldn't identify a normal video result. "
                    "If Chromium is showing a consent or sign-in screen, handle it once and try again.",
                )

            title = (
                first.get_attribute("title")
                or first.get_attribute("aria-label")
                or first.inner_text()
                or query
            ).strip()

            first.click()
            try:
                page.wait_for_url(re.compile(r"youtube\.com/watch"), timeout=15000)
            except Exception:
                page.wait_for_load_state("domcontentloaded", timeout=15000)

            # Wait for an actual video element and start playback when allowed.
            try:
                page.locator("video").first.wait_for(state="attached", timeout=10000)
                page.evaluate(
                    """() => {
                        const v = document.querySelector('video');
                        if (v) { v.play().catch(() => {}); }
                    }"""
                )
            except Exception:
                pass

            return BrowserResult(True, f"Playing {title}.", {"url": page.url, "title": title})

        except PlaywrightTimeoutError:
            return BrowserResult(False, "YouTube took too long to respond.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't search YouTube: {exc}")

    def _video_play_pause_worker(self, action: str) -> BrowserResult:
        page = self._active_page_worker()
        action = action.lower().strip()
        if action not in {"play", "pause"}:
            return BrowserResult(False, "Video action must be play or pause.")

        try:
            result = page.evaluate(
                """(desired) => {
                    const v = document.querySelector('video');
                    if (!v) return 'none';
                    if (desired === 'pause') {
                        v.pause();
                        return v.paused ? 'paused' : 'failed';
                    }
                    const p = v.play();
                    if (p && p.catch) p.catch(() => {});
                    return 'playing';
                }""",
                action,
            )
            if result == "none":
                return BrowserResult(False, "I couldn't find a video on the current browser page.")
            if result == "failed":
                return BrowserResult(False, "I found the video, but the page refused the playback command.")
            return BrowserResult(True, "Video paused." if action == "pause" else "Video playing.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't control the video: {exc}")

    def _scroll_worker(self, direction: str, amount: int = 650) -> BrowserResult:
        page = self._active_page_worker()
        try:
            delta = -abs(amount) if direction.lower() == "up" else abs(amount)
            page.mouse.wheel(0, delta)
            return BrowserResult(True, f"Scrolled {direction.lower()}.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't scroll the page: {exc}")

    def _back_worker(self) -> BrowserResult:
        page = self._active_page_worker()
        try:
            page.go_back(wait_until="domcontentloaded", timeout=15000)
            return BrowserResult(True, "Went back.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't go back: {exc}")

    def _forward_worker(self) -> BrowserResult:
        page = self._active_page_worker()
        try:
            page.go_forward(wait_until="domcontentloaded", timeout=15000)
            return BrowserResult(True, "Went forward.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't go forward: {exc}")

    def _refresh_worker(self) -> BrowserResult:
        page = self._active_page_worker()
        try:
            page.reload(wait_until="domcontentloaded", timeout=15000)
            return BrowserResult(True, "Refreshed the page.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't refresh the page: {exc}")

    def _click_named_worker(self, label: str) -> BrowserResult:
        label = label.strip()
        low = label.lower()
        if any(word in low for word in self.RISKY_WORDS):
            return BrowserResult(
                False,
                "I won't perform payment, sending, deletion, or other consequential website "
                "actions through a generic click command.",
            )

        page = self._active_page_worker()
        try:
            # Common spoken shortcut: "click the video" / "click video".
            if low in {"video", "the video", "play button", "the play button"}:
                video = page.locator("video").first
                try:
                    video.wait_for(state="visible", timeout=3000)
                    video.click()
                    return BrowserResult(True, "Clicked the video.")
                except Exception:
                    pass

            candidates = [
                page.get_by_role("button", name=re.compile(re.escape(label), re.I)),
                page.get_by_role("link", name=re.compile(re.escape(label), re.I)),
                page.get_by_text(label, exact=False),
            ]
            for loc in candidates:
                try:
                    item = loc.first
                    item.wait_for(state="visible", timeout=2500)
                    item.click()
                    return BrowserResult(True, f"Clicked {label}.")
                except Exception:
                    continue

            return BrowserResult(False, f"I couldn't find a visible button or link called {label}.")
        except Exception as exc:
            return BrowserResult(False, f"I couldn't click {label}: {exc}")

    def _close_worker(self):
        try:
            if self._context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._context = None
        self._page = None
        self._pw = None
