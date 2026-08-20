"""Reusable command-center widgets: the reactor/avatar core, waveform, and
a generic labeled status panel."""
from __future__ import annotations

import math

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from app.ui.theme import NEON_GREEN, NEON_GREEN_DIM, ERROR_RED, WARNING_AMBER


class ReactorCore(QWidget):
    """Central glowing circular 'AI core' avatar.

    Visual state changes with Friday's AppState:
    - standby: slow dim pulse
    - listening: waveform-style ripple
    - thinking/planning: faster pulse
    - executing: rotating arc segments
    - speaking: bright pulse synced to a fake amplitude
    - error: red flash
    """

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(220, 220)
        self._phase = 0.0
        self._state = "standby"
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)  # ~30 fps

    def set_state(self, state: str) -> None:
        self._state = state

    def _tick(self) -> None:
        self._phase = (self._phase + 0.05) % (2 * math.pi)
        self.update()

    def _color_for_state(self) -> QColor:
        if self._state == "error":
            return QColor(ERROR_RED)
        if self._state in ("listening", "speaking"):
            return QColor(NEON_GREEN)
        if self._state in ("thinking", "planning", "executing"):
            return QColor(WARNING_AMBER)
        return QColor(NEON_GREEN_DIM)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = w / 2, h / 2
        base_radius = min(w, h) / 2 - 20

        color = self._color_for_state()

        # Outer rings, pulsing with the phase
        for i in range(3):
            pulse = (math.sin(self._phase + i * 0.8) + 1) / 2
            radius = base_radius - i * 22 + pulse * 6
            alpha = 60 + int(pulse * 120)
            pen = QPen(QColor(color.red(), color.green(), color.blue(), alpha))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawEllipse(int(cx - radius), int(cy - radius), int(radius * 2), int(radius * 2))

        # Core
        core_pulse = (math.sin(self._phase * 2) + 1) / 2
        core_radius = base_radius * 0.35 + core_pulse * 4
        painter.setBrush(QColor(color.red(), color.green(), color.blue(), 180))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(int(cx - core_radius), int(cy - core_radius),
                             int(core_radius * 2), int(core_radius * 2))


class Waveform(QWidget):
    """Simple animated waveform shown while listening. Driven by fake
    amplitude in Phase 1; Phase 2 will feed it real mic levels."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(48)
        self._phase = 0.0
        self._active = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    def set_active(self, active: bool) -> None:
        self._active = active

    def _tick(self) -> None:
        if self._active:
            self._phase += 0.25
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(NEON_GREEN))
        pen.setWidth(2)
        painter.setPen(pen)

        w, h = self.width(), self.height()
        mid = h / 2
        bars = 32
        for i in range(bars):
            x = i * (w / bars)
            amp = (math.sin(self._phase + i * 0.5) + 1) / 2 if self._active else 0.05
            bar_h = amp * (h * 0.4)
            painter.drawLine(int(x), int(mid - bar_h), int(x), int(mid + bar_h))


class StatusPanel(QFrame):
    """A titled panel with a single value label, e.g. 'BATTERY: 82%'."""

    def __init__(self, title: str, initial_value: str = "—", parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Panel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)

        self._title_label = QLabel(title.upper())
        self._title_label.setObjectName("PanelTitle")

        self._value_label = QLabel(initial_value)
        self._value_label.setFont(QFont("Consolas", 12))

        layout.addWidget(self._title_label)
        layout.addWidget(self._value_label)

    def set_value(self, value: str) -> None:
        self._value_label.setText(value)
