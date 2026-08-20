"""
Typed data models shared by every AI provider implementation, so swapping
OpenAI for another model later doesn't touch the rest of the app.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


@dataclass
class ToolCall:
    """A structured request from the model to run a named, allowlisted tool.

    The AI layer only ever *emits* these. It never executes anything itself —
    that's the ToolExecutor's job (Phase 3+), which validates `name` against
    the tool registry allowlist before running anything.
    """

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolResult:
    tool_call_id: str
    name: str
    output: Any
    ok: bool = True
    error: str | None = None


@dataclass
class Message:
    role: Role
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_results: list[ToolResult] = field(default_factory=list)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "role": self.role.value,
            "content": self.content,
            "timestamp": self.timestamp,
            "tool_calls": [tc.__dict__ for tc in self.tool_calls],
        }


@dataclass
class Conversation:
    """In-memory chat history for the active session.

    Phase 8 persists selected parts of this to SQLite; for Phase 1 it just
    lives in memory for the duration of the app process.
    """

    messages: list[Message] = field(default_factory=list)
    max_messages: int = 200

    def add(self, message: Message) -> None:
        self.messages.append(message)
        if len(self.messages) > self.max_messages:
            # Keep the first system message (if any) plus the most recent turns.
            system = [m for m in self.messages if m.role == Role.SYSTEM][:1]
            rest = [m for m in self.messages if m.role != Role.SYSTEM][-(self.max_messages - 1):]
            self.messages = system + rest

    def add_user(self, content: str) -> Message:
        msg = Message(role=Role.USER, content=content)
        self.add(msg)
        return msg

    def add_assistant(self, content: str, tool_calls: list[ToolCall] | None = None) -> Message:
        msg = Message(role=Role.ASSISTANT, content=content, tool_calls=tool_calls or [])
        self.add(msg)
        return msg

    def clear(self) -> None:
        self.messages.clear()

    def as_provider_messages(self) -> list[dict]:
        """Generic role/content pairs; providers translate to their own wire format."""
        return [{"role": m.role.value, "content": m.content} for m in self.messages]


@dataclass
class ToolSchema:
    """Declares a tool's name/description/JSON-schema parameters to the model.

    This is the *only* thing the model ever sees about a tool — never actual
    executable code. Populated from `app/tools/registry.py` in Phase 3.
    """

    name: str
    description: str
    parameters: dict[str, Any]  # JSON schema for the tool's arguments


@dataclass
class AIResponse:
    """Normalized response from any AIProvider."""

    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finished: bool = True
    raw: Any = None
