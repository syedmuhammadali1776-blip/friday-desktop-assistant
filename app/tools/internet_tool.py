from __future__ import annotations

import re
import webbrowser
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

try:
    from ddgs import DDGS
except ImportError:
    DDGS = None


@dataclass
class InternetResult:
    ok: bool
    message: str
    data: dict | None = None


class InternetTool:
    """Controlled live-web access for FRIDAY.

    Search uses DDGS. Page reading uses ordinary HTTP GET and BeautifulSoup.
    The tool does not log into websites, bypass CAPTCHAs, or execute arbitrary
    browser JavaScript.
    """

    def __init__(self):
        self.last_results: list[dict[str, Any]] = []
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/124 Safari/537.36"
            )
        })

    @staticmethod
    def _clean(text: str) -> str:
        return re.sub(r"\s+", " ", (text or "")).strip()

    @staticmethod
    def _safe_url(url: str) -> bool:
        try:
            parsed = urlparse(url)
            return parsed.scheme in {"http", "https"} and bool(parsed.netloc)
        except Exception:
            return False

    def search(self, query: str, max_results: int = 5) -> InternetResult:
        if DDGS is None:
            return InternetResult(False, "Internet search support isn't installed. Run python -m pip install ddgs.")
        try:
            rows = list(DDGS(timeout=8).text(query, max_results=max_results))
            self.last_results = []
            for row in rows:
                url = row.get("href") or row.get("url") or ""
                self.last_results.append({
                    "title": self._clean(row.get("title", "")),
                    "body": self._clean(row.get("body", "")),
                    "url": url,
                })
            if not self.last_results:
                return InternetResult(False, f"I couldn't find web results for {query}.")
            spoken = []
            for i, item in enumerate(self.last_results[:3], start=1):
                snippet = item["body"][:220]
                spoken.append(f"{i}. {item['title']}. {snippet}")
            return InternetResult(
                True,
                "I found these live web results: " + " ".join(spoken),
                {"results": self.last_results},
            )
        except Exception as exc:
            return InternetResult(False, f"I couldn't search the web right now: {exc}")

    def news(self, query: str, max_results: int = 5) -> InternetResult:
        if DDGS is None:
            return InternetResult(False, "Internet search support isn't installed. Run python -m pip install ddgs.")
        try:
            rows = list(DDGS(timeout=8).news(query, max_results=max_results))
            self.last_results = []
            for row in rows:
                url = row.get("url") or ""
                self.last_results.append({
                    "title": self._clean(row.get("title", "")),
                    "body": self._clean(row.get("body", "")),
                    "url": url,
                    "source": self._clean(row.get("source", "")),
                    "date": self._clean(row.get("date", "")),
                })
            if not self.last_results:
                return InternetResult(False, f"I couldn't find recent news for {query}.")
            spoken = []
            for i, item in enumerate(self.last_results[:3], start=1):
                source = f" from {item['source']}" if item.get("source") else ""
                spoken.append(f"{i}. {item['title']}{source}. {item['body'][:180]}")
            return InternetResult(
                True,
                "Here are the latest results I found: " + " ".join(spoken),
                {"results": self.last_results},
            )
        except Exception as exc:
            return InternetResult(False, f"I couldn't retrieve live news right now: {exc}")

    def open_result(self, index: int = 1) -> InternetResult:
        if not self.last_results:
            return InternetResult(False, "I don't have any recent search results to open.")
        if index < 1 or index > len(self.last_results):
            return InternetResult(False, f"I only have {len(self.last_results)} search results.")
        item = self.last_results[index - 1]
        url = item.get("url", "")
        if not self._safe_url(url):
            return InternetResult(False, "That search result doesn't have a usable web address.")
        try:
            webbrowser.open(url)
            return InternetResult(True, f"Opening result {index}: {item.get('title') or url}.", {"url": url})
        except Exception as exc:
            return InternetResult(False, f"I couldn't open that result: {exc}")

    def open_website(self, target: str) -> InternetResult:
        target = self._clean(target)
        aliases = {
            "google": "https://www.google.com",
            "youtube": "https://www.youtube.com",
            "gmail": "https://mail.google.com",
            "github": "https://github.com",
            "chatgpt": "https://chatgpt.com",
            "openrouter": "https://openrouter.ai",
        }
        url = aliases.get(target.lower(), target)
        if not re.match(r"^https?://", url, re.I):
            if "." in url and " " not in url:
                url = "https://" + url
            else:
                return InternetResult(False, f"I don't recognize {target} as a website.")
        if not self._safe_url(url):
            return InternetResult(False, "That doesn't look like a safe web address.")
        try:
            webbrowser.open(url)
            return InternetResult(True, f"Opening {target}.", {"url": url})
        except Exception as exc:
            return InternetResult(False, f"I couldn't open {target}: {exc}")

    def read_url(self, url: str, max_chars: int = 3500) -> InternetResult:
        if not self._safe_url(url):
            return InternetResult(False, "That doesn't look like a valid HTTP or HTTPS page.")
        try:
            response = self.session.get(url, timeout=12, allow_redirects=True)
            response.raise_for_status()
            ctype = response.headers.get("content-type", "")
            if "text/html" not in ctype:
                return InternetResult(False, "That page isn't normal HTML, so I won't try to read it as a webpage.")
            soup = BeautifulSoup(response.text, "html.parser")
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            title = self._clean(soup.title.get_text(" ", strip=True) if soup.title else "")
            text = self._clean(soup.get_text(" ", strip=True))
            if not text:
                return InternetResult(False, "I opened the page but couldn't extract readable text.")
            excerpt = text[:max_chars]
            return InternetResult(
                True,
                f"{title + '. ' if title else ''}{excerpt}",
                {"url": response.url, "title": title, "text": excerpt},
            )
        except requests.RequestException as exc:
            return InternetResult(False, f"I couldn't read that webpage: {exc}")

    def read_result(self, index: int = 1) -> InternetResult:
        if not self.last_results:
            return InternetResult(False, "I don't have any recent search results to read.")
        if index < 1 or index > len(self.last_results):
            return InternetResult(False, f"I only have {len(self.last_results)} search results.")
        url = self.last_results[index - 1].get("url", "")
        return self.read_url(url)
