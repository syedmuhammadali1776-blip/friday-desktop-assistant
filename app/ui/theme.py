"""Black / neon-green JARVIS-style theme."""

NEON_GREEN = "#39FF88"
NEON_GREEN_DIM = "#1F8F4E"
BG_BLACK = "#050705"
PANEL_BG = "#0A100C"
BORDER = "#123320"
ERROR_RED = "#FF4444"
WARNING_AMBER = "#FFB000"

QSS = f"""
QWidget {{
    background-color: {BG_BLACK};
    color: {NEON_GREEN};
    font-family: 'Consolas', 'Cascadia Mono', monospace;
    font-size: 12pt;
}}

QMainWindow {{
    background-color: {BG_BLACK};
}}

#Panel {{
    background-color: {PANEL_BG};
    border: 1px solid {BORDER};
    border-radius: 6px;
}}

QLabel#PanelTitle {{
    color: {NEON_GREEN_DIM};
    font-weight: bold;
    letter-spacing: 2px;
    text-transform: uppercase;
    font-size: 9pt;
}}

QLabel#StateLabel {{
    color: {NEON_GREEN};
    font-size: 14pt;
    font-weight: bold;
    letter-spacing: 3px;
}}

QTextEdit, QLineEdit {{
    background-color: #060A07;
    color: {NEON_GREEN};
    border: 1px solid {BORDER};
    border-radius: 4px;
    padding: 6px;
    selection-background-color: {NEON_GREEN_DIM};
}}

QPushButton {{
    background-color: transparent;
    color: {NEON_GREEN};
    border: 1px solid {NEON_GREEN_DIM};
    border-radius: 4px;
    padding: 6px 14px;
}}

QPushButton:hover {{
    background-color: {NEON_GREEN_DIM};
    color: {BG_BLACK};
}}

QPushButton:pressed {{
    background-color: {NEON_GREEN};
    color: {BG_BLACK};
}}

QProgressBar {{
    border: 1px solid {BORDER};
    border-radius: 3px;
    background-color: #060A07;
    text-align: center;
    color: {NEON_GREEN};
}}

QProgressBar::chunk {{
    background-color: {NEON_GREEN_DIM};
}}

QScrollBar:vertical {{
    background: {BG_BLACK};
    width: 8px;
}}

QScrollBar::handle:vertical {{
    background: {NEON_GREEN_DIM};
    border-radius: 4px;
}}
"""
