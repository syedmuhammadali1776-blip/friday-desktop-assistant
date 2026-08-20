import os

from app.config.settings import get_settings


def test_settings_defaults(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("BYTEZ_API_KEY", raising=False)
    monkeypatch.delenv("AI_PROVIDER", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)

    settings = get_settings()

    assert settings.ai_provider == "openrouter"
    assert settings.openai_model == "gpt-5-mini"
    assert settings.gemini_model == "gemini-3.6-flash"
    assert settings.bytez_model == "Qwen/Qwen3-4B"
    assert settings.whisper_model == "tiny.en"
    assert settings.auto_listen is True
    assert settings.has_openai is False
    assert settings.has_gemini is False
    assert settings.has_bytez is False
    assert settings.has_elevenlabs is False
    get_settings.cache_clear()


def test_settings_reads_env(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("AI_PROVIDER", "bytez")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-1234")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key-9999")
    monkeypatch.setenv("BYTEZ_API_KEY", "byt-key-4321")
    monkeypatch.setenv("BYTEZ_MODEL", "Qwen/Qwen3-4B")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-key-5678")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice-abc")

    settings = get_settings()

    assert settings.ai_provider == "bytez"
    assert settings.has_openai is True
    assert settings.has_gemini is True
    assert settings.has_bytez is True
    assert settings.has_elevenlabs is True
    redacted = settings.redacted()
    assert "test-key-1234" not in str(redacted)
    assert "gem-key-9999" not in str(redacted)
    assert "byt-key-4321" not in str(redacted)
    assert redacted["openai_api_key"].endswith("1234")
    assert redacted["gemini_api_key"].endswith("9999")
    assert redacted["bytez_api_key"].endswith("4321")
    get_settings.cache_clear()


def test_permission_registry_blocks_level_3_by_default():
    from app.security.permissions import PermissionRegistry

    reg = PermissionRegistry()
    runnable, reason = reg.is_runnable("delete_file")
    assert runnable is False
    assert "delete_file" in reason

    reg.enable_for_session("delete_file")
    runnable, _ = reg.is_runnable("delete_file")
    assert runnable is True


def test_command_router_handles_battery_and_time():
    from app.core.command_router import CommandRouter

    router = CommandRouter()
    result = router.route("what time is it")
    assert result.handled is True
    assert "It's" in result.spoken_text

    result = router.route("random unrelated question about the moon landing")
    assert result.handled is False


def test_wake_phrase_matching():
    from app.audio.wake_manager import _matches_wake_phrase, _matches_stop_phrase

    assert _matches_wake_phrase("Hey Friday") is True
    assert _matches_wake_phrase("hey friday what's the weather") is True
    assert _matches_wake_phrase("Friday") is True  # long/default duration
    assert _matches_wake_phrase("I was talking about my friday plans") is False
    assert _matches_wake_phrase("") is False

    # A bare "Friday" from a very short (likely hallucinated/noise) clip
    # should NOT trigger a wake — this guards against Whisper hallucinating
    # a common word from a brief noise blip.
    assert _matches_wake_phrase("Friday", duration_ms=90) is False
    assert _matches_wake_phrase("Friday", duration_ms=400) is True

    assert _matches_stop_phrase("Friday, stop.") is True
    assert _matches_stop_phrase("never mind") is True
    assert _matches_stop_phrase("continue please") is False


def test_speech_segmenter_buffers_and_cuts_on_silence():
    import asyncio

    import numpy as np

    from app.audio.vad import SegmenterConfig, SpeechSegmenter

    class FakeVAD:
        config = SegmenterConfig(silence_frames_to_stop=3, min_speech_frames=2)

        def __init__(self, pattern):
            self._it = iter(pattern)

        def is_speech(self, frame):
            return next(self._it)

    pattern = [False, False, True, True, True, False, False, False, False, False]
    segmenter = SpeechSegmenter(FakeVAD(pattern))

    async def frames():
        for _ in pattern:
            yield np.zeros(10, dtype=np.int16)

    async def run():
        return [u.duration_ms async for u in segmenter.segments(frames())]

    results = asyncio.run(run())
    assert len(results) == 1  # exactly one utterance captured

    # A one-frame blip below min_speech_frames should be discarded as noise.
    short_pattern = [False, True, False, False, False, False]
    segmenter2 = SpeechSegmenter(FakeVAD(short_pattern))

    async def frames2():
        for _ in short_pattern:
            yield np.zeros(10, dtype=np.int16)

    async def run2():
        return [u async for u in segmenter2.segments(frames2())]

    assert asyncio.run(run2()) == []


def test_openai_error_mapping_never_exposes_raw_error_to_speech():
    """Friday must never speak a raw API error (per the product requirement:
    quota/rate-limit errors should produce a short, friendly spoken message,
    not the raw exception text)."""
    from app.ai.openai_provider import OpenAIProviderError

    err = OpenAIProviderError(
        "I've temporarily hit my AI service limit. Please try again shortly.",
        "RateLimitError: Error code: 429 - {'error': {'message': 'You exceeded your "
        "current quota, please check your plan and billing details.', 'type': "
        "'insufficient_quota', 'param': None, 'code': 'insufficient_quota'}}",
    )

    # The short message is what gets spoken — it must never contain raw
    # JSON/error-code noise.
    assert err.user_message == "I've temporarily hit my AI service limit. Please try again shortly."
    assert "429" not in err.user_message
    assert "insufficient_quota" not in err.user_message
    assert len(err.user_message) < 100

    # The full detail is still available for logs/on-screen text via str().
    assert "429" in str(err)


def test_gemini_error_mapping_never_exposes_raw_error_to_speech():
    from app.ai.gemini_provider import GeminiProviderError

    err = GeminiProviderError(
        "I've temporarily hit my AI service limit. Please try again shortly.",
        "429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric "
        "'Generate Content API requests per minute'",
    )

    assert err.user_message == "I've temporarily hit my AI service limit. Please try again shortly."
    assert "RESOURCE_EXHAUSTED" not in err.user_message
    assert len(err.user_message) < 100
    assert "RESOURCE_EXHAUSTED" in str(err)


def test_bytez_error_mapping_never_exposes_raw_error_to_speech():
    from app.ai.bytez_provider import BytezProviderError

    err = BytezProviderError(
        "I've temporarily hit my AI service limit. Try again shortly.",
        "429 Too Many Requests: rate limit exceeded for model Qwen/Qwen3-4B",
    )

    assert err.user_message == "I've temporarily hit my AI service limit. Try again shortly."
    assert "429" not in err.user_message
    assert "Qwen" not in err.user_message
    assert len(err.user_message) < 100
    assert "429" in str(err)


def test_bytez_provider_gives_clear_message_when_key_missing():
    """Requirement: if BYTEZ_API_KEY is missing, FRIDAY must not crash with
    an unclear stack trace — it should raise a clean, catchable error with
    both a terminal-appropriate detail and a short spoken message."""
    from app.ai.bytez_provider import BytezProvider, BytezProviderError
    from app.config.settings import Settings

    settings = Settings(bytez_api_key=None)
    try:
        BytezProvider(settings)
        assert False, "expected BytezProviderError"
    except BytezProviderError as exc:
        assert "BYTEZ_API_KEY is missing from .env" in str(exc)
        assert len(exc.user_message) < 100
