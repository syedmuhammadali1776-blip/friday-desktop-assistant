"""
Level-1 (automatic, no confirmation, no AI call needed) system status queries.

These are wired directly into the command router so "what's my battery" never
round-trips through the AI provider — it's answered locally and instantly.

Full Windows control tools (open/close apps, volume, brightness, lock/sleep/
shutdown, etc.) land in Phase 3's `app/tools/` modules; this file only covers
read-only status queries, which is deliberately the safest possible slice to
ship first.
"""
from __future__ import annotations

import platform
from dataclasses import dataclass
from typing import Optional

try:
    import psutil
except ImportError:  # allows this module to at least import on a bare environment
    psutil = None  # type: ignore[assignment]


@dataclass
class BatteryStatus:
    percent: Optional[float]
    charging: Optional[bool]
    plugged_in: Optional[bool]
    seconds_left: Optional[int]

    def speak(self) -> str:
        if self.percent is None:
            return "I couldn't detect a battery on this device."
        state = "charging" if self.charging else "on battery"
        return f"Battery is at {round(self.percent)} percent and {state}."


@dataclass
class ResourceStatus:
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    disk_percent: float
    disk_free_gb: float
    disk_total_gb: float

    def speak(self) -> str:
        return (
            f"CPU is at {round(self.cpu_percent)} percent, memory is at "
            f"{round(self.ram_percent)} percent, and disk is "
            f"{round(self.disk_percent)} percent full with "
            f"{self.disk_free_gb:.0f} gigabytes free."
        )


class SystemStatusTool:
    """Read-only system status. Safe to call from the command router with
    zero permission prompts — this is Level 1 by definition (see
    `app/security/permissions.py`)."""

    def unavailable_reason(self) -> Optional[str]:
        if psutil is None:
            return "psutil is not installed; run `pip install -r requirements.txt`."
        return None

    def battery(self) -> BatteryStatus:
        if psutil is None or not hasattr(psutil, "sensors_battery"):
            return BatteryStatus(None, None, None, None)
        info = psutil.sensors_battery()
        if info is None:
            return BatteryStatus(None, None, None, None)
        return BatteryStatus(
            percent=info.percent,
            charging=bool(info.power_plugged),
            plugged_in=bool(info.power_plugged),
            seconds_left=None if info.secsleft in (-1, -2) else info.secsleft,
        )

    def resources(self) -> ResourceStatus:
        if psutil is None:
            raise RuntimeError(self.unavailable_reason())
        cpu = psutil.cpu_percent(interval=0.2)
        vm = psutil.virtual_memory()
        disk_path = "C:\\" if platform.system() == "Windows" else "/"
        disk = psutil.disk_usage(disk_path)
        return ResourceStatus(
            cpu_percent=cpu,
            ram_percent=vm.percent,
            ram_used_gb=vm.used / (1024**3),
            ram_total_gb=vm.total / (1024**3),
            disk_percent=disk.percent,
            disk_free_gb=disk.free / (1024**3),
            disk_total_gb=disk.total / (1024**3),
        )

    def summary(self) -> dict:
        """Structured snapshot for the UI panels (battery/CPU/RAM widgets)."""
        battery = self.battery()
        try:
            resources = self.resources()
        except RuntimeError:
            resources = None
        return {
            "battery_percent": battery.percent,
            "battery_charging": battery.charging,
            "cpu_percent": resources.cpu_percent if resources else None,
            "ram_percent": resources.ram_percent if resources else None,
            "disk_percent": resources.disk_percent if resources else None,
            "disk_free_gb": resources.disk_free_gb if resources else None,
        }
