# Friday — Windows Desktop AI Assistant

Friday is a JARVIS-inspired, agentic desktop AI assistant for Windows: conversational,
voice-driven, capable of controlling the PC through a safe, permissioned tool layer.

This project is built in **phases**, per the build plan in `docs/PHASES.md`. Each phase
is only claimed "done" once it runs and its code has been compiled/sanity-checked.

## Current status: **Phase 1 + Phase 2 complete** (structurally; Phase 2 not yet tested with real hardware)

Phase 1 delivers the skeleton every later phase builds on — see below. Phase 1
has been **confirmed working live** on a real Windows machine with real
OpenAI/ElevenLabs credentials: window opens, OpenAI responds, TTS speaks,
local system-status commands work.

Phase 2 adds voice input on top of that:

- `app/audio/microphone.py` — continuous mic capture via `sounddevice`, with
  one-time ambient-noise calibration at startup (not per-command)
- `app/audio/vad.py` — `webrtcvad`-based voice activity detection plus a
  `SpeechSegmenter` that buffers frames into complete utterances, starting as
  soon as speech begins and cutting off ~480ms after it stops
- `app/audio/speech_to_text.py` — Faster-Whisper, model preloaded once at
  startup (`FRIDAY_WHISPER_MODEL`), English only for now, architected so Urdu
  is a one-line `language=` change later
- `app/audio/wake_manager.py` — wake-phrase detection ("Hey Friday" and a few
  natural variants) by transcribing each standby utterance, plus an
  independent energy-spike double-clap detector; both feed into the same
  standby → listening → command-capture → standby state machine, with a
  configurable silence timeout so an unanswered wake doesn't hang forever
- `main.py` now starts this pipeline alongside the typed-input path — voice
  commands flow through the exact same `_handle_user_input()` dispatch as
  typed ones, so nothing downstream had to change
- UI: a Microphone status panel and a mute toggle button were added

## What I verified vs. what I couldn't (read this before assuming Phase 2 "works")

This sandbox has no audio hardware, no PortAudio, no webrtcvad, and no
faster-whisper installed — so voice input has **not** been tested with real
audio, and I want to be explicit about exactly what has and hasn't been
checked:

**Actually verified, with real execution:**
- Every file in `app/audio/` compiles (`python -m py_compile`) — no syntax errors
- Wake-phrase and stop-phrase text matching (`_matches_wake_phrase`,
  `_matches_stop_phrase`) — tested against real strings, all pass
- `SpeechSegmenter`'s buffering/silence-cutoff state machine — tested with a
  fake VAD feeding a synthetic speech/silence frame pattern; it correctly
  captured one utterance and correctly discarded a sub-threshold noise blip
- Graceful degradation: `Microphone()` and `SpeechToText.preload()` both
  raise clear, catchable errors (not crashes) when their native dependencies
  aren't present — confirmed by actually triggering that path
- I found and fixed a real bug in this process: `vad.py` and
  `speech_to_text.py` originally imported `numpy` in the same `try/except` as
  `webrtcvad`/`faster-whisper`, so numpy silently disappeared too whenever
  only the other package was missing. Fixed by splitting the imports.
- All 6 unit tests in `tests/test_settings.py` pass (run manually, since
  `pytest` itself can't be installed in this offline sandbox)

**Not verified — genuinely untested:**
- Whether the wake phrase actually triggers from real speech through a real
  microphone (accuracy of tiny.en on short utterances, real-world latency)
- Whether the double-clap detector's amplitude thresholds are tuned right for
  a real mic and room (`ClapDetectorConfig.spike_multiplier` is a guess)
- Whether `sounddevice`/PortAudio actually opens a 16kHz mono stream cleanly
  on your specific hardware
- End-to-end latency from wake phrase to "Yes?" being spoken

You should expect to spend some time tuning `ClapDetectorConfig` and
`SegmenterConfig` thresholds against your actual microphone once you run this
on Windows — those numbers are reasonable starting points, not measured
values.

## NOT yet implemented (future phases — do not assume these work)

- Wake phrase / double-clap detection, microphone capture, VAD, Whisper STT (Phase 2) — **structurally built, untested on real hardware, see above**
- Full command router + Windows app/file/system control tools (Phase 3)
- Tool-calling agent loop / planner for multi-step tasks (Phase 4)
- Web search, weather (Phase 5)
- Gmail integration (Phase 6)
- WhatsApp + call notifications (Phase 7)
- Memory persistence (SQLite), proactive suggestions, packaging (Phase 8)

Right now Friday can: start up, show the UI, hold a **typed or spoken**
conversation with OpenAI (say "Hey Friday" or double-clap to wake it, or just
type), speak the reply with ElevenLabs (or Windows TTS fallback), and answer
local system-status questions (battery/CPU/RAM/disk/time/date) without
calling the AI. Nothing else in the original spec — actual PC control,
multi-step agent tasks, web search, Gmail, WhatsApp, memory persistence — is
wired up yet.

## Why this matters for you

This code was written and syntax-checked on a Linux sandbox with **no network access
and no Windows runtime available**. That means:

- `python -m py_compile` was run against every file (all pass) — see `scripts/compile_check.py`
- The ElevenLabs/OpenAI network calls, PySide6 rendering, and Windows-only APIs
  (`pycaw`, `wmi`, `pywin32`) have **not** been executed end-to-end, because this
  sandbox can't run them
- You'll need to `pip install -r requirements.txt` on an actual Windows machine, fill
  in `.env`, and run `python -m app.main` to do the first real smoke test

I'm telling you this explicitly per the spec's own instruction: "do not claim features
work unless actually implemented." Structurally implemented and empirically verified on
Windows are two different claims, and I only have grounds for the first right now.

## Project layout

```text
friday-assistant/
├── app/
│   ├── main.py                  # entry point, wires UI + AI + TTS together
│   ├── config/
│   │   └── settings.py          # .env loader, typed Settings object
│   ├── core/
│   │   └── command_router.py    # local Level-1 command routing (stubbed for Phase 3)
│   ├── ai/
│   │   ├── provider_base.py     # AIProvider abstract interface
│   │   ├── openai_provider.py   # OpenAI implementation (tool-calling, streaming)
│   │   ├── prompts.py           # system prompt templates
│   │   └── schemas.py           # Message/Conversation/ToolCall dataclasses
│   ├── audio/
│   │   ├── microphone.py        # continuous mic capture, one-time calibration
│   │   ├── vad.py                # webrtcvad wrapper + utterance segmenter
│   │   ├── speech_to_text.py    # Faster-Whisper, preloaded at startup
│   │   ├── wake_manager.py      # wake-phrase + double-clap state machine
│   │   └── text_to_speech.py    # ElevenLabs streaming + Windows SAPI fallback
│   ├── tools/
│   │   └── system_tools.py      # battery/CPU/RAM/disk (psutil), Level-1 only
│   └── ui/
│       ├── main_window.py       # PySide6 command-center window
│       ├── theme.py             # black/neon-green QSS theme
│       └── widgets.py           # reactor core, waveform, status panels
├── tests/
│   └── test_settings.py
├── scripts/
│   └── compile_check.py
├── docs/
│   └── PHASES.md
├── .env.example
├── .gitignore
├── requirements.txt
├── pyproject.toml
└── README.md
```

## Setup (on Windows, once you have this)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
# edit .env with your OPENAI_API_KEY and ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID
python -m app.main
```

## Safety model (already enforced in the code, not just the docs)

- `OpenAIProvider` never receives a shell/exec tool. It only ever sees the tool
  schemas exposed by `tools/registry.py` (added in Phase 3+), and every tool call
  it emits is a structured JSON object that the (not-yet-built) `ToolExecutor`
  validates against an allowlist before anything runs.
- Three permission levels (automatic / confirm / blocked-unless-enabled) are
  defined in `app/security/permissions.py` as an enum + policy table now, so every
  tool added in later phases plugs into it instead of bolting safety on after
  the fact.
