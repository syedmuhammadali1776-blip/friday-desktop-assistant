from __future__ import annotations

import html
import math
from datetime import datetime
from enum import Enum
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

from PySide6.QtCore import Qt, QTimer, Signal, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)


NEON = "#39ff14"
NEON_SOFT = "#8dff73"
NEON_DIM = "#1c8f16"
BLACK = "#030603"
PANEL = "rgba(2, 10, 3, 215)"
PANEL_2 = "rgba(3, 16, 4, 225)"
TEXT = "#d9ffd3"
MUTED = "#7ea97a"


class AppState(str, Enum):
    STANDBY = "standby"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    SPEAKING = "speaking"
    ERROR = "error"


class HudHero(QWidget):
    """Central neon HUD rings + image. Decorative only."""

    def __init__(self, image_path: Path, parent=None):
        super().__init__(parent)
        self.image_path = image_path
        self.pixmap = QPixmap(str(image_path)) if image_path.exists() else QPixmap()
        self._phase = 0
        self.setMinimumHeight(300)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(50)

    def _tick(self):
        self._phase = (self._phase + 1) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        w = self.width()
        h = self.height()
        cx = w / 2
        cy = h / 2

        # subtle radial-ish horizontal lines
        painter.setPen(QPen(QColor(15, 70, 15, 90), 1))
        for y in range(10, h, 34):
            painter.drawLine(0, y, w, y)

        size = min(w, h) * 0.88
        outer = QRectF(cx - size / 2, cy - size / 2, size, size)

        # concentric circles
        for i, alpha in enumerate((200, 120, 70, 45)):
            inset = i * 20
            r = outer.adjusted(inset, inset, -inset, -inset)
            painter.setPen(QPen(QColor(57, 255, 20, alpha), 1.5 if i == 0 else 1))
            painter.drawEllipse(r)

        # rotating arc/ticks
        painter.setPen(QPen(QColor(57, 255, 20, 190), 2))
        arc_rect = outer.adjusted(8, 8, -8, -8)
        painter.drawArc(arc_rect, int(self._phase * 16), 72 * 16)
        painter.drawArc(arc_rect, int((self._phase + 180) * 16), 46 * 16)

        painter.save()
        painter.translate(cx, cy)
        for angle in range(0, 360, 12):
            length = 10 if angle % 36 == 0 else 5
            a = math.radians(angle)
            radius = size / 2 - 3
            x1 = math.cos(a) * (radius - length)
            y1 = math.sin(a) * (radius - length)
            x2 = math.cos(a) * radius
            y2 = math.sin(a) * radius
            painter.setPen(QPen(QColor(57, 255, 20, 120), 1))
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))
        painter.restore()

        # hero image; black background blends with app background.
        if not self.pixmap.isNull():
            max_w = int(w * 0.58)
            max_h = int(h * 0.88)
            scaled = self.pixmap.scaled(
                max_w,
                max_h,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
            x = int(cx - scaled.width() / 2)
            y = int(cy - scaled.height() / 2 + 7)
            painter.drawPixmap(x, y, scaled)

        # center glow dot
        painter.setBrush(QColor(57, 255, 20, 120))
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(int(cx - 3), int(cy - 3), 6, 6)


class StatCard(QFrame):
    def __init__(self, title: str, value: str = "--", subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("hudCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(4)

        self.title = QLabel(title.upper())
        self.title.setObjectName("cardTitle")
        self.value = QLabel(value)
        self.value.setObjectName("cardValue")
        self.subtitle = QLabel(subtitle)
        self.subtitle.setObjectName("cardSubtitle")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)

        layout.addWidget(self.title)
        layout.addWidget(self.value)
        layout.addWidget(self.subtitle)
        layout.addStretch(1)
        layout.addWidget(self.progress)

    def set_data(self, value: str, subtitle: str = "", percent: int | None = None):
        self.value.setText(value)
        self.subtitle.setText(subtitle)
        if percent is None:
            self.progress.hide()
        else:
            self.progress.show()
            self.progress.setValue(max(0, min(100, int(percent))))


class TextPanel(QFrame):
    def __init__(self, title: str, lines: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("hudCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(5)

        title_label = QLabel(title.upper())
        title_label.setObjectName("cardTitle")
        layout.addWidget(title_label)

        self.body = QLabel()
        self.body.setWordWrap(True)
        self.body.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.body.setObjectName("panelBody")
        self.body.setText("\n".join(lines or []))
        layout.addWidget(self.body, 1)

    def set_lines(self, lines: list[str]):
        self.body.setText("\n".join(lines))


class MainWindow(QMainWindow):
    user_submitted = Signal(str)
    stop_requested = Signal()
    mic_toggle_requested = Signal(bool)

    def __init__(self):
        super().__init__()
        self.state = AppState.STANDBY
        self._ai_ok = False
        self._tts_status = ""
        self._mic_status = "initializing…"

        self.setWindowTitle("FRIDAY // AI ASSISTANT")
        self.resize(1540, 920)
        self.setMinimumSize(1180, 720)

        self._build_ui()
        self._apply_styles()
        self._start_dashboard_updates()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(10, 8, 10, 8)
        outer.setSpacing(8)

        # Header --------------------------------------------------------
        header = QFrame()
        header.setObjectName("header")
        h = QHBoxLayout(header)
        h.setContentsMargins(16, 8, 16, 8)

        self.version_label = QLabel("◈  FRIDAY v3.0")
        self.version_label.setObjectName("headerSmall")
        self.title_label = QLabel("F R I D A Y")
        self.title_label.setObjectName("mainTitle")
        self.online_label = QLabel("● ONLINE")
        self.online_label.setObjectName("online")

        h.addWidget(self.version_label)
        h.addStretch(1)
        h.addWidget(self.title_label)
        h.addStretch(1)
        h.addWidget(self.online_label)
        outer.addWidget(header)

        # Main dashboard ------------------------------------------------
        dashboard = QGridLayout()
        dashboard.setHorizontalSpacing(8)
        dashboard.setVerticalSpacing(8)
        dashboard.setColumnStretch(0, 22)
        dashboard.setColumnStretch(1, 54)
        dashboard.setColumnStretch(2, 30)
        outer.addLayout(dashboard, 1)

        # LEFT
        left = QVBoxLayout()
        left.setSpacing(8)
        self.power_card = StatCard("Power Status")
        self.cpu_card = StatCard("CPU Usage")
        self.ram_card = StatCard("RAM Usage")
        self.disk_card = StatCard("Disk Usage")
        self.time_card = StatCard("Time & Date")
        for card in (self.power_card, self.cpu_card, self.ram_card, self.disk_card, self.time_card):
            left.addWidget(card, 1)

        left_frame = QFrame()
        left_frame.setLayout(left)
        dashboard.addWidget(left_frame, 0, 0, 2, 1)

        # CENTER hero
        hero_frame = QFrame()
        hero_frame.setObjectName("heroFrame")
        hero_layout = QVBoxLayout(hero_frame)
        hero_layout.setContentsMargins(5, 0, 5, 0)
        hero_layout.setSpacing(0)

        hero_head = QHBoxLayout()
        self.system_badge = QLabel("SYSTEM\nOPTIMAL")
        self.system_badge.setObjectName("roundBadge")
        self.friday_badge = QLabel("FRIDAY\nSTANDBY")
        self.friday_badge.setObjectName("roundBadge")
        hero_head.addWidget(self.system_badge)
        hero_head.addStretch(1)
        hero_head.addWidget(self.friday_badge)
        hero_layout.addLayout(hero_head)

        project_root = Path(__file__).resolve().parents[2]
        image_path = project_root / "app" / "assets" / "friday_hud_hero.jpg"
        self.hero = HudHero(image_path)
        hero_layout.addWidget(self.hero, 1)
        dashboard.addWidget(hero_frame, 0, 1)

        # CENTER conversation
        convo = QFrame()
        convo.setObjectName("conversationFrame")
        cv = QVBoxLayout(convo)
        cv.setContentsMargins(14, 10, 14, 10)
        cv.setSpacing(6)

        conv_title_row = QHBoxLayout()
        conv_title = QLabel("CONVERSATION")
        conv_title.setObjectName("cardTitle")
        self.state_label = QLabel("STANDBY")
        self.state_label.setObjectName("stateLabel")
        conv_title_row.addWidget(conv_title)
        conv_title_row.addStretch(1)
        conv_title_row.addWidget(self.state_label)
        cv.addLayout(conv_title_row)

        self.transcript_preview = QLabel("")
        self.transcript_preview.setObjectName("transcriptPreview")
        self.transcript_preview.setWordWrap(True)
        self.transcript_preview.hide()
        cv.addWidget(self.transcript_preview)

        self.conversation = QTextBrowser()
        self.conversation.setObjectName("conversation")
        self.conversation.setOpenExternalLinks(False)
        cv.addWidget(self.conversation, 1)

        dashboard.addWidget(convo, 1, 1)

        # RIGHT
        right = QVBoxLayout()
        right.setSpacing(8)

        self.services_panel = TextPanel(
            "Connected Services",
            ["● Google     checking…", "● Gmail      checking…", "● WhatsApp   desktop", "● Browser    ready"],
        )
        self.notifications_panel = TextPanel(
            "Notifications",
            ["No new proactive notifications."],
        )

        mini_row = QHBoxLayout()
        self.gmail_panel = TextPanel("Gmail", ["Unread: --", "Latest: waiting…"])
        self.whatsapp_panel = TextPanel("WhatsApp", ["Monitor: active", "Unread: --"])
        mini_row.addWidget(self.gmail_panel, 1)
        mini_row.addWidget(self.whatsapp_panel, 1)

        minis = QFrame()
        minis.setLayout(mini_row)

        self.browser_panel = TextPanel("Browser", ["Chromium / Playwright", "Status: ready"])
        self.system_panel = TextPanel("System State", ["Secure", "FRIDAY services active"])

        right.addWidget(self.services_panel, 1)
        right.addWidget(self.notifications_panel, 2)
        right.addWidget(minis, 2)

        bottom_mini = QHBoxLayout()
        bottom_mini.addWidget(self.browser_panel, 1)
        bottom_mini.addWidget(self.system_panel, 1)
        mini_frame = QFrame()
        mini_frame.setLayout(bottom_mini)
        right.addWidget(mini_frame, 1)

        right_frame = QFrame()
        right_frame.setLayout(right)
        dashboard.addWidget(right_frame, 0, 2, 2, 1)

        # Bottom command bar -------------------------------------------
        bottom = QFrame()
        bottom.setObjectName("commandBar")
        b = QHBoxLayout(bottom)
        b.setContentsMargins(14, 8, 14, 8)
        b.setSpacing(10)

        self.wave_left = QLabel("▁▂▃▅▇▅▃▂▁  ▁▃▆▃▁")
        self.wave_left.setObjectName("wave")
        b.addWidget(self.wave_left)

        self.input = QLineEdit()
        self.input.setObjectName("commandInput")
        self.input.setPlaceholderText("COMMAND FRIDAY…")
        self.input.returnPressed.connect(self._submit)
        b.addWidget(self.input, 1)

        self.mic_btn = QPushButton("◉  MUTE MIC")
        self.mic_btn.setObjectName("hudButton")
        self.mic_btn.setCheckable(True)
        self.mic_btn.toggled.connect(self._mic_toggled)
        b.addWidget(self.mic_btn)

        self.send_btn = QPushButton("▶  SEND")
        self.send_btn.setObjectName("sendButton")
        self.send_btn.clicked.connect(self._submit)
        b.addWidget(self.send_btn)

        self.stop_btn = QPushButton("■  STOP")
        self.stop_btn.setObjectName("hudButton")
        self.stop_btn.clicked.connect(self.stop_requested.emit)
        b.addWidget(self.stop_btn)

        self.wave_right = QLabel("▁▃▆▇▆▃▁  ▁▂▅▂▁")
        self.wave_right.setObjectName("wave")
        b.addWidget(self.wave_right)

        outer.addWidget(bottom)

        # Slim status row
        status = QHBoxLayout()
        self.mic_status_label = QLabel("MIC: INITIALIZING")
        self.ai_status_label = QLabel("AI: CHECKING")
        self.tts_status_label = QLabel("VOICE: CHECKING")
        for label in (self.mic_status_label, self.ai_status_label, self.tts_status_label):
            label.setObjectName("footerStatus")
        status.addWidget(self.mic_status_label)
        status.addStretch(1)
        status.addWidget(self.ai_status_label)
        status.addSpacing(20)
        status.addWidget(self.tts_status_label)
        outer.addLayout(status)

    def _apply_styles(self):
        self.setStyleSheet(f"""
            QMainWindow, QWidget#root {{
                background: {BLACK};
                color: {TEXT};
                font-family: "Segoe UI", "Consolas", monospace;
            }}

            QFrame#header, QFrame#commandBar {{
                background: rgba(0, 8, 0, 240);
                border: 1px solid {NEON_DIM};
                border-radius: 2px;
            }}

            QLabel#mainTitle {{
                color: {NEON_SOFT};
                font-size: 30px;
                font-weight: 800;
                letter-spacing: 7px;
            }}

            QLabel#headerSmall, QLabel#online {{
                color: {NEON};
                font-size: 12px;
                font-weight: 700;
            }}

            QFrame#hudCard, QFrame#conversationFrame {{
                background: {PANEL};
                border: 1px solid {NEON_DIM};
                border-radius: 3px;
            }}

            QFrame#heroFrame {{
                background: rgba(0, 4, 0, 80);
                border: none;
            }}

            QLabel#cardTitle {{
                color: {NEON};
                font-size: 11px;
                font-weight: 800;
                letter-spacing: 1px;
            }}

            QLabel#cardValue {{
                color: {NEON_SOFT};
                font-size: 25px;
                font-weight: 500;
            }}

            QLabel#cardSubtitle, QLabel#panelBody {{
                color: {MUTED};
                font-size: 10px;
            }}

            QLabel#roundBadge {{
                color: {NEON};
                background: rgba(0, 12, 0, 180);
                border: 2px solid {NEON_DIM};
                border-radius: 42px;
                min-width: 84px;
                min-height: 84px;
                max-width: 84px;
                max-height: 84px;
                qproperty-alignment: AlignCenter;
                font-size: 11px;
                font-weight: 700;
            }}

            QProgressBar {{
                background: #071107;
                border: 1px solid #173d17;
                border-radius: 2px;
            }}
            QProgressBar::chunk {{
                background: {NEON};
                border-radius: 1px;
            }}

            QTextBrowser#conversation {{
                background: rgba(0, 0, 0, 120);
                color: {TEXT};
                border: none;
                padding: 5px;
                font-size: 12px;
                selection-background-color: {NEON_DIM};
            }}

            QScrollBar:vertical {{
                width: 7px;
                background: #030903;
            }}
            QScrollBar::handle:vertical {{
                background: {NEON_DIM};
                min-height: 25px;
            }}

            QLabel#stateLabel {{
                color: {NEON};
                border: 1px solid {NEON_DIM};
                padding: 3px 8px;
                font-size: 10px;
                font-weight: 800;
            }}

            QLabel#transcriptPreview {{
                color: {NEON_SOFT};
                background: rgba(57,255,20,20);
                border-left: 2px solid {NEON};
                padding: 4px 7px;
                font-size: 11px;
            }}

            QLineEdit#commandInput {{
                background: #020702;
                color: {NEON_SOFT};
                border: 1px solid {NEON_DIM};
                padding: 9px 12px;
                font-size: 12px;
                selection-background-color: {NEON_DIM};
            }}
            QLineEdit#commandInput:focus {{
                border: 1px solid {NEON};
            }}

            QPushButton#hudButton, QPushButton#sendButton {{
                color: {NEON_SOFT};
                background: rgba(3, 18, 4, 220);
                border: 1px solid {NEON_DIM};
                padding: 9px 15px;
                min-width: 105px;
                font-weight: 700;
            }}
            QPushButton#hudButton:hover, QPushButton#sendButton:hover {{
                background: rgba(19, 80, 20, 200);
                border: 1px solid {NEON};
            }}
            QPushButton#sendButton {{
                color: #dfffda;
                border: 1px solid {NEON};
                font-size: 14px;
            }}
            QPushButton#hudButton:checked {{
                background: rgba(57, 255, 20, 45);
                color: {NEON};
            }}

            QLabel#wave {{
                color: {NEON_DIM};
                font-family: "Consolas";
                font-size: 14px;
            }}

            QLabel#footerStatus {{
                color: #407a40;
                font-size: 9px;
            }}
        """)

    # ------------------------------------------------------------------
    # Main-app compatibility API
    # ------------------------------------------------------------------

    def _submit(self):
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.append_user_message(text)
        self.user_submitted.emit(text)

    def _mic_toggled(self, muted: bool):
        self.mic_btn.setText("◉  MIC MUTED" if muted else "◉  MUTE MIC")
        self.mic_toggle_requested.emit(muted)

    def set_state(self, state: AppState | str):
        try:
            self.state = state if isinstance(state, AppState) else AppState(str(state))
        except ValueError:
            self.state = AppState.STANDBY

        display = self.state.value.upper()
        self.state_label.setText(display)
        self.friday_badge.setText(f"FRIDAY\n{display}")

        colors = {
            AppState.STANDBY: NEON_DIM,
            AppState.LISTENING: NEON,
            AppState.TRANSCRIBING: "#c9ff5c",
            AppState.THINKING: "#8dff73",
            AppState.SPEAKING: "#52ffcf",
            AppState.ERROR: "#ff4b4b",
        }
        color = colors.get(self.state, NEON)
        self.state_label.setStyleSheet(
            f"color:{color}; border:1px solid {color}; padding:3px 8px; font-size:10px; font-weight:800;"
        )

    def set_mic_status(self, text: str):
        self._mic_status = text
        self.mic_status_label.setText(f"MIC: {text.upper()}")

    def set_ai_status(self, connected: bool, provider: str, detail: str = ""):
        self._ai_ok = bool(connected)
        if connected:
            self.ai_status_label.setText(f"AI: {provider.upper()} ONLINE")
        else:
            short = detail[:45] if detail else "OFFLINE"
            self.ai_status_label.setText(f"AI: {provider.upper()} / {short}")

        lines = [
            "● Google APIs   configured",
            f"● AI Brain      {'online' if connected else 'offline'}",
            "● WhatsApp      desktop",
            "● Browser       Playwright",
        ]
        self.services_panel.set_lines(lines)

    def set_elevenlabs_status(self, status):
        self._tts_status = str(status)
        text = str(status)
        if len(text) > 55:
            text = text[:52] + "…"
        self.tts_status_label.setText(f"VOICE: {text.upper()}")

    def set_transcript_preview(self, text: str):
        text = (text or "").strip()
        self.transcript_preview.setText(text)
        self.transcript_preview.setVisible(bool(text))

    def append_user_message(self, text: str):
        self._append_conversation("YOU", text, NEON_SOFT)

    def append_assistant_message(self, text: str):
        self._append_conversation("FRIDAY", text, NEON)

    def append_system_note(self, text: str):
        self._append_conversation("SYSTEM", text, "#70966d")
        # Surface the newest proactive event in the notification box too.
        current = self.notifications_panel.body.text().splitlines()
        line = text.strip()
        if line:
            new_lines = [f"• {line}"] + [x for x in current if x and x != "No new proactive notifications."]
            self.notifications_panel.set_lines(new_lines[:5])

    def _append_conversation(self, speaker: str, text: str, color: str):
        now = datetime.now().strftime("%H:%M:%S")
        safe = html.escape(str(text)).replace("\n", "<br>")
        block = (
            f'<div style="margin:5px 0 9px 0;">'
            f'<span style="color:{color}; font-weight:700;">{speaker} [{now}]</span><br>'
            f'<span style="color:{TEXT};">{safe}</span>'
            f'</div>'
        )
        self.conversation.append(block)
        bar = self.conversation.verticalScrollBar()
        bar.setValue(bar.maximum())

    # ------------------------------------------------------------------
    # Live dashboard cards
    # ------------------------------------------------------------------

    def _start_dashboard_updates(self):
        self._dash_timer = QTimer(self)
        self._dash_timer.timeout.connect(self._refresh_dashboard)
        self._dash_timer.start(1500)
        self._refresh_dashboard()

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._refresh_clock)
        self._clock_timer.start(1000)
        self._refresh_clock()

    def _refresh_clock(self):
        now = datetime.now()
        self.time_card.set_data(
            now.strftime("%H:%M:%S"),
            now.strftime("%A, %d %B %Y"),
            None,
        )

    def _refresh_dashboard(self):
        if psutil is None:
            self.cpu_card.set_data("--", "psutil unavailable", None)
            self.ram_card.set_data("--", "psutil unavailable", None)
            return

        try:
            cpu = float(psutil.cpu_percent(interval=None))
            self.cpu_card.set_data(f"{cpu:.0f}%", "Processor load", int(cpu))
        except Exception:
            pass

        try:
            ram = psutil.virtual_memory()
            used = (ram.total - ram.available) / (1024 ** 3)
            total = ram.total / (1024 ** 3)
            self.ram_card.set_data(
                f"{ram.percent:.0f}%",
                f"{used:.1f} / {total:.1f} GB",
                int(ram.percent),
            )
        except Exception:
            pass

        try:
            root = Path.home().anchor or "C:\\"
            disk = psutil.disk_usage(root)
            used = disk.used / (1024 ** 3)
            total = disk.total / (1024 ** 3)
            self.disk_card.set_data(
                f"{disk.percent:.0f}%",
                f"{used:.0f} / {total:.0f} GB",
                int(disk.percent),
            )
        except Exception:
            pass

        try:
            battery = psutil.sensors_battery()
            if battery:
                status = "Charging" if battery.power_plugged else "On battery"
                self.power_card.set_data(f"{battery.percent:.0f}%", status, int(battery.percent))
            else:
                self.power_card.set_data("AC", "Battery not reported", None)
        except Exception:
            pass
