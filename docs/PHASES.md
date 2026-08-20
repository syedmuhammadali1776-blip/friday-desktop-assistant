# Build Phases

| Phase | Scope | Status |
|-------|-------|--------|
| 1 | Architecture, config, UI shell, OpenAI provider, ElevenLabs TTS, typed conversation, system status | **Done — verified live on Windows** |
| 2 | Wake phrase, double-clap, microphone, Faster-Whisper STT, continuous conversation, interruption, low latency | **Structurally done — untested with real audio hardware** |
| 3 | Command router, Windows app/file/system control tools | Not started |
| 4 | Tool calling, planner, agent loop, multi-step tasks | Not started |
| 5 | Web search, weather, notifications | Not started |
| 6 | Gmail | Not started |
| 7 | WhatsApp, call notifications | Not started |
| 8 | Memory (SQLite), proactive suggestions, UI polish, packaging | Not started |

## Definition of "done" for a phase

A phase is only marked done when:

1. Every new file compiles (`python -m py_compile`).
2. Every new module can be imported without raising (checked with stub/mocked
   env vars where real credentials aren't available).
3. The README's "current status" section is updated to say honestly what runs
   vs. what is still a stub.
4. Nothing is claimed to work end-to-end unless it was actually exercised —
   and if it couldn't be exercised (e.g. Windows-only API, no network in the
   build environment), that limitation is stated explicitly rather than implied away.

## Next phase entry point

Phase 3 should start from `app/tools/` and add `app_tools.py` (open/close/
switch/focus apps — discover installed apps rather than hardcoding paths),
`file_tools.py` (open/search/create/rename/move, with Level-2 confirmation
for anything risky, Recycle Bin preferred over permanent delete), and expand
`system_tools.py` with the write-side actions (volume, brightness, lock,
sleep, restart, shutdown). Every new tool must get an entry in
`app/security/permissions.py`'s `DEFAULT_POLICIES` — that's how the
(not-yet-built) Phase 4 ToolExecutor will decide whether to run it
automatically, ask first, or refuse outright.
