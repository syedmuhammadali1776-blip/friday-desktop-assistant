"""
Friday's three-tier permission model.

This exists in Phase 1 (before most tools do) on purpose: every tool added in
later phases must be registered here with a PermissionLevel, and the
(not-yet-built) ToolExecutor will refuse to run anything that isn't
registered. There is no "just run it" path for the AI layer — the AI model can only
ever *request* a tool name; whether it executes, and whether it needs
confirmation, is decided here, not by the model.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class PermissionLevel(str, Enum):
    AUTOMATIC = "automatic"          # Level 1 — runs immediately, no prompt
    CONFIRM = "confirm"              # Level 2 — user must confirm before it runs
    BLOCKED_UNLESS_ENABLED = "blocked_unless_enabled"  # Level 3 — off unless the user opts in


@dataclass(frozen=True)
class ToolPolicy:
    tool_name: str
    level: PermissionLevel
    reason: str = ""


# Seed policy table. Phase 3+ tool modules should add their own entries here
# rather than inventing a parallel mechanism. Nothing in `tools/registry.py`
# should be runnable without a matching entry.
DEFAULT_POLICIES: dict[str, ToolPolicy] = {
    # Level 1 — automatic
    "get_time": ToolPolicy("get_time", PermissionLevel.AUTOMATIC),
    "get_date": ToolPolicy("get_date", PermissionLevel.AUTOMATIC),
    "get_battery": ToolPolicy("get_battery", PermissionLevel.AUTOMATIC),
    "get_system_status": ToolPolicy("get_system_status", PermissionLevel.AUTOMATIC),
    "get_weather": ToolPolicy("get_weather", PermissionLevel.AUTOMATIC),
    "web_search": ToolPolicy("web_search", PermissionLevel.AUTOMATIC),
    "open_app": ToolPolicy("open_app", PermissionLevel.AUTOMATIC),
    "set_volume": ToolPolicy("set_volume", PermissionLevel.AUTOMATIC),
    # Level 2 — confirm
    "close_app": ToolPolicy(
        "close_app", PermissionLevel.CONFIRM, "may discard unsaved work"
    ),
    "send_email": ToolPolicy("send_email", PermissionLevel.CONFIRM),
    "send_whatsapp_message": ToolPolicy("send_whatsapp_message", PermissionLevel.CONFIRM),
    "answer_call": ToolPolicy("answer_call", PermissionLevel.CONFIRM),
    "move_file": ToolPolicy("move_file", PermissionLevel.CONFIRM),
    "rename_file": ToolPolicy("rename_file", PermissionLevel.CONFIRM),
    "take_screenshot": ToolPolicy("take_screenshot", PermissionLevel.CONFIRM),
    "change_network_settings": ToolPolicy("change_network_settings", PermissionLevel.CONFIRM),
    # Level 3 — blocked unless explicitly enabled
    "delete_file": ToolPolicy(
        "delete_file", PermissionLevel.BLOCKED_UNLESS_ENABLED, "destructive"
    ),
    "run_powershell": ToolPolicy(
        "run_powershell", PermissionLevel.BLOCKED_UNLESS_ENABLED, "arbitrary shell access"
    ),
    "run_cmd": ToolPolicy(
        "run_cmd", PermissionLevel.BLOCKED_UNLESS_ENABLED, "arbitrary shell access"
    ),
    "install_software": ToolPolicy("install_software", PermissionLevel.BLOCKED_UNLESS_ENABLED),
    "uninstall_software": ToolPolicy(
        "uninstall_software", PermissionLevel.BLOCKED_UNLESS_ENABLED
    ),
    "disable_antivirus": ToolPolicy(
        "disable_antivirus", PermissionLevel.BLOCKED_UNLESS_ENABLED, "security-critical"
    ),
    "change_firewall": ToolPolicy(
        "change_firewall", PermissionLevel.BLOCKED_UNLESS_ENABLED, "security-critical"
    ),
    "access_saved_passwords": ToolPolicy(
        "access_saved_passwords", PermissionLevel.BLOCKED_UNLESS_ENABLED, "credential access"
    ),
    "make_payment": ToolPolicy(
        "make_payment", PermissionLevel.BLOCKED_UNLESS_ENABLED, "financial"
    ),
    "mass_message": ToolPolicy(
        "mass_message", PermissionLevel.BLOCKED_UNLESS_ENABLED, "spam risk"
    ),
    "hidden_recording": ToolPolicy(
        "hidden_recording", PermissionLevel.BLOCKED_UNLESS_ENABLED, "privacy-critical"
    ),
}


class PermissionRegistry:
    """Runtime-mutable view over DEFAULT_POLICIES, so a user can explicitly
    enable a normally-blocked Level 3 tool for their own session, and Friday
    can look up whether a given tool call needs to prompt first."""

    def __init__(self, policies: dict[str, ToolPolicy] | None = None):
        self._policies = dict(policies or DEFAULT_POLICIES)
        self._user_enabled: set[str] = set()

    def policy_for(self, tool_name: str) -> ToolPolicy | None:
        return self._policies.get(tool_name)

    def register(self, policy: ToolPolicy) -> None:
        self._policies[policy.tool_name] = policy

    def enable_for_session(self, tool_name: str) -> None:
        """Explicit user opt-in for a Level 3 tool, for this session only."""
        self._user_enabled.add(tool_name)

    def disable(self, tool_name: str) -> None:
        self._user_enabled.discard(tool_name)

    def requires_confirmation(self, tool_name: str) -> bool:
        policy = self.policy_for(tool_name)
        return bool(policy and policy.level == PermissionLevel.CONFIRM)

    def is_runnable(self, tool_name: str) -> tuple[bool, str]:
        """Returns (runnable, reason_if_not)."""
        policy = self.policy_for(tool_name)
        if policy is None:
            return False, f"'{tool_name}' is not a registered tool."
        if policy.level == PermissionLevel.BLOCKED_UNLESS_ENABLED:
            if tool_name in self._user_enabled:
                return True, ""
            return False, (
                f"'{tool_name}' is blocked by default ({policy.reason or 'high risk'}). "
                "Enable it explicitly first if you really want Friday to do this."
            )
        return True, ""
