"""
Central configuration for Friday.

Every secret (API keys, OAuth client secrets) is read from environment
variables / a local .env file and *never* hardcoded or logged. Other modules
should import `get_settings()` rather than calling `os.getenv` directly, so
there is exactly one place that knows how config is sourced.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv is a required dep, but keep this
    load_dotenv = None  # type: ignore[assignment]

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # AI brain — which provider to use, and each provider's credentials so
    # switching is a one-line .env change (AI_PROVIDER=openrouter|bytez|gemini|openai).
    # Defaults to OpenRouter for the current FRIDAY build.
    ai_provider: str = "openrouter"
    openrouter_api_key: str | None = None
    openrouter_model: str = "openrouter/free"
    openai_api_key: str | None = None
    openai_model: str = "gpt-5-mini"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.6-flash"
    bytez_api_key: str | None = None
    bytez_model: str = "Qwen/Qwen3-4B"

    # Voice output
    elevenlabs_api_key: str | None = None
    elevenlabs_voice_id: str | None = None

    # Voice input
    whisper_model: str = "tiny.en"
    auto_listen: bool = True

    # General
    log_level: str = "INFO"
    silence_timeout_seconds: float = 12.0

    # Weather
    weather_provider: str | None = None
    weather_api_key: str | None = None
    weather_location: str | None = None

    # Gmail OAuth
    google_oauth_client_id: str | None = None
    google_oauth_client_secret: str | None = None

    # Derived / runtime paths (not secrets)
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")

    def redacted(self) -> dict:
        """Safe-to-log view of settings: secrets are masked, never printed raw."""

        def mask(v: str | None) -> str:
            if not v:
                return "<unset>"
            return f"{'*' * max(len(v) - 4, 0)}{v[-4:]}"

        return {
            "ai_provider": self.ai_provider,
            "openrouter_api_key": mask(self.openrouter_api_key),
            "openrouter_model": self.openrouter_model,
            "openai_api_key": mask(self.openai_api_key),
            "openai_model": self.openai_model,
            "gemini_api_key": mask(self.gemini_api_key),
            "gemini_model": self.gemini_model,
            "bytez_api_key": mask(self.bytez_api_key),
            "bytez_model": self.bytez_model,
            "elevenlabs_api_key": mask(self.elevenlabs_api_key),
            "elevenlabs_voice_id": self.elevenlabs_voice_id or "<unset>",
            "whisper_model": self.whisper_model,
            "auto_listen": self.auto_listen,
            "log_level": self.log_level,
            "silence_timeout_seconds": self.silence_timeout_seconds,
            "weather_provider": self.weather_provider or "<unset>",
            "weather_api_key": mask(self.weather_api_key),
            "weather_location": self.weather_location or "<unset>",
            "google_oauth_client_id": mask(self.google_oauth_client_id),
            "google_oauth_client_secret": mask(self.google_oauth_client_secret),
        }

    @property
    def has_openrouter(self) -> bool:
        return bool(self.openrouter_api_key)

    @property
    def has_openai(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def has_bytez(self) -> bool:
        return bool(self.bytez_api_key)

    @property
    def has_elevenlabs(self) -> bool:
        return bool(self.elevenlabs_api_key and self.elevenlabs_voice_id)


def _load_dotenv_once() -> None:
    if load_dotenv is None:
        return
    # Load FRIDAY's .env reliably even when the app is started from a
    # different working directory. Prefer the project-root file; fall back
    # to the current directory for copied/portable installs.
    candidates = [PROJECT_ROOT / ".env", Path.cwd() / ".env"]
    for env_path in candidates:
        if env_path.is_file():
            load_dotenv(dotenv_path=env_path, override=True)
            return


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load settings once per process. Call `get_settings.cache_clear()` in tests."""
    _load_dotenv_once()

    data_dir = PROJECT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        ai_provider=(os.getenv("AI_PROVIDER") or "openrouter").strip().lower(),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY") or None,
        openrouter_model=os.getenv("OPENROUTER_MODEL", "openrouter/free"),
        openai_api_key=os.getenv("OPENAI_API_KEY") or None,
        openai_model=os.getenv("OPENAI_MODEL", "gpt-5-mini"),
        gemini_api_key=os.getenv("GEMINI_API_KEY") or None,
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.6-flash"),
        bytez_api_key=os.getenv("BYTEZ_API_KEY") or None,
        bytez_model=os.getenv("BYTEZ_MODEL", "Qwen/Qwen3-4B"),
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY") or None,
        elevenlabs_voice_id=os.getenv("ELEVENLABS_VOICE_ID") or None,
        whisper_model=os.getenv("FRIDAY_WHISPER_MODEL", "tiny.en"),
        auto_listen=_bool(os.getenv("FRIDAY_AUTO_LISTEN"), default=True),
        log_level=os.getenv("FRIDAY_LOG_LEVEL", "INFO"),
        silence_timeout_seconds=float(os.getenv("FRIDAY_SILENCE_TIMEOUT", "12")),
        weather_provider=os.getenv("FRIDAY_WEATHER_PROVIDER") or None,
        weather_api_key=os.getenv("FRIDAY_WEATHER_API_KEY") or None,
        weather_location=os.getenv("FRIDAY_WEATHER_LOCATION") or None,
        google_oauth_client_id=os.getenv("GOOGLE_OAUTH_CLIENT_ID") or None,
        google_oauth_client_secret=os.getenv("GOOGLE_OAUTH_CLIENT_SECRET") or None,
        data_dir=data_dir,
    )
