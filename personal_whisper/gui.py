"""
PyQt6 GUI for Personal Whisper.
Includes: system tray icon, floating recording indicator, and settings window.
"""

import sys
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QComboBox, QCheckBox, QGroupBox,
    QSystemTrayIcon, QMenu, QSlider, QFrame, QTabWidget,
    QTextEdit, QSizePolicy, QScrollArea, QListWidget, QListWidgetItem,
    QDialog, QLineEdit,
)
from PyQt6.QtCore import (
    Qt, QTimer, pyqtSignal, QObject, QSize, QPoint, QPropertyAnimation,
    QEasingCurve, pyqtProperty, QRect,
)
from PyQt6.QtGui import (
    QIcon, QPixmap, QPainter, QColor, QBrush, QPen, QFont,
    QAction, QLinearGradient, QRadialGradient,
)


# ─── Color Palette (Dark Theme) ─────────────────────────────────────────────
COLORS = {
    "bg_primary": "#1a1a2e",
    "bg_secondary": "#16213e",
    "bg_card": "#1f2b47",
    "accent": "#4fc3f7",
    "accent_hover": "#81d4fa",
    "recording": "#ef5350",
    "recording_glow": "#ff8a80",
    "text_primary": "#e0e0e0",
    "text_secondary": "#90a4ae",
    "border": "#2a3a5c",
    "success": "#66bb6a",
    "processing": "#ffa726",
    "error": "#ef5350",
}


def create_circle_icon(color: str, size: int = 64) -> QIcon:
    """Create a simple circular icon with the given color."""
    pixmap = QPixmap(size, size)
    pixmap.fill(QColor(0, 0, 0, 0))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QBrush(QColor(color)))
    painter.setPen(QPen(QColor(color).darker(120), 2))
    painter.drawEllipse(4, 4, size - 8, size - 8)
    painter.end()
    return QIcon(pixmap)


# ─── Signals Bridge ──────────────────────────────────────────────────────────

class SignalBridge(QObject):
    """Thread-safe signal bridge for updating UI from background threads."""
    recording_started = pyqtSignal()
    recording_stopped = pyqtSignal()
    transcription_ready = pyqtSignal(str)
    transcription_error = pyqtSignal(str)
    status_message = pyqtSignal(str)
    audio_level = pyqtSignal(float)
    model_status = pyqtSignal(str)


# ─── Floating Recording Indicator ────────────────────────────────────────────

class FloatingIndicator(QWidget):
    """Small always-on-top floating bubble showing recording/processing state."""

    # Signals for click actions
    left_clicked = pyqtSignal()      # single left-click -> open history
    settings_requested = pyqtSignal()  # right-click -> Settings
    quit_requested = pyqtSignal()      # right-click -> Quit

    def __init__(self):
        super().__init__()
        self._audio_level = 0.0
        self._state = "idle"  # idle, recording, processing
        self._pulse_opacity = 1.0
        # Wispr-Flow-style dancing dots (7/22/26): animation clock + smoothed
        # mic level. The dots idle-bounce on a phase-offset sine wave and jump
        # with the voice; smoothing stops them looking jittery.
        self._anim_t = 0.0
        self._level_smooth = 0.0

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)

        # Resizable — set min/max instead of fixed
        self._min_w, self._min_h = 120, 30
        self._max_w, self._max_h = 320, 64
        self.setMinimumSize(self._min_w, self._min_h)
        self.setMaximumSize(self._max_w, self._max_h)
        self.resize(180, 40)

        # Resize edge detection
        self._resize_margin = 8  # pixels from edge that trigger resize
        self._resize_edge = None  # which edge/corner is being dragged
        self._resize_start_pos = None
        self._resize_start_geo = None

        # Position in bottom-right of screen
        self._reposition()

        # Animation timer (pulse + dancing dots) — ~30fps while active
        self._pulse_timer = QTimer()
        self._pulse_timer.timeout.connect(self._update_pulse)
        self._pulse_timer.setInterval(33)

        # Label
        self._label = QLabel("Personal Whisper", self)
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._update_label()

    def _update_label(self):
        """Update label geometry and font size to match current size."""
        w, h = self.width(), self.height()
        scale = w / 180  # ratio relative to default width
        circle_space = int(36 * scale)
        self._label.setGeometry(circle_space, 0, w - circle_space - 4, h)
        font_size = max(9, int(12 * scale))
        self._label.setStyleSheet(f"""
            QLabel {{
                color: {COLORS['text_primary']};
                font-size: {font_size}px;
                font-weight: 600;
                font-family: 'Segoe UI', sans-serif;
                background: transparent;
            }}
        """)

    def _reposition(self):
        """Position the indicator at bottom-right of the primary screen."""
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            x = geo.right() - self.width() - 20
            y = geo.bottom() - self.height() - 20
            self.move(x, y)

    def _get_resize_edge(self, pos):
        """Determine which edge/corner the mouse is near. Returns a string or None."""
        m = self._resize_margin
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        on_left = x < m
        on_right = x > w - m
        on_top = y < m
        on_bottom = y > h - m

        if on_top and on_left:
            return "top-left"
        elif on_top and on_right:
            return "top-right"
        elif on_bottom and on_left:
            return "bottom-left"
        elif on_bottom and on_right:
            return "bottom-right"
        elif on_left:
            return "left"
        elif on_right:
            return "right"
        elif on_top:
            return "top"
        elif on_bottom:
            return "bottom"
        return None

    def _update_cursor(self, edge):
        """Set the cursor shape based on which edge we're hovering."""
        if edge in ("left", "right"):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edge in ("top", "bottom"):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        elif edge in ("top-left", "bottom-right"):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edge in ("top-right", "bottom-left"):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def paintEvent(self, event):
        """Custom paint for the rounded pill shape with status indicator."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Scale factor based on current width
        s = self.width() / 180

        # Background pill
        bg_color = QColor(COLORS["bg_card"])
        bg_color.setAlpha(230)
        painter.setBrush(QBrush(bg_color))
        painter.setPen(QPen(QColor(COLORS["border"]), 1))
        radius = int(24 * s)
        painter.drawRoundedRect(0, 0, self.width(), self.height(), radius, radius)
        circle_x = int(16 * s)
        circle_y = self.height() // 2
        circle_r = int(8 * s)
        if self._state == "recording":
            # ── Wispr-Flow-style dancing dots ──
            # Five dots bounce on phase-offset sine waves; the mic level
            # throws them higher (center dots respond most, like a
            # waveform). A pulsing red rim marks the pill as LIVE.
            import math
            rim = QColor(COLORS["recording"])
            rim.setAlpha(int(90 + 130 * self._pulse_opacity))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(rim, max(2, int(2 * s))))
            painter.drawRoundedRect(1, 1, self.width() - 2, self.height() - 2,
                                    radius, radius)

            n = 5
            dot_r = max(3, int(3.2 * s))
            gap = int(13 * s)
            cx0 = self.width() // 2 - gap * (n - 1) // 2
            cy = self.height() // 2
            idle_amp = 1.6 * s
            level_amp = 9.0 * s * self._level_smooth
            weights = (0.5, 0.8, 1.0, 0.8, 0.5)   # center dots jump most
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                bounce = math.sin(self._anim_t * 7.0 + i * 0.9)
                dy = bounce * (idle_amp + level_amp * weights[i])
                dot = QColor(COLORS["text_primary"])
                dot.setAlpha(235)
                painter.setBrush(QBrush(dot))
                painter.drawEllipse(int(cx0 + i * gap - dot_r), int(cy + dy - dot_r),
                                    dot_r * 2, dot_r * 2)
        elif self._state == "processing":
            # ── Thinking: the same dots, opacity sweeping left→right ──
            import math
            n = 5
            dot_r = max(3, int(3.2 * s))
            gap = int(13 * s)
            cx0 = self.width() // 2 - gap * (n - 1) // 2
            cy = self.height() // 2
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(n):
                phase = math.sin(self._anim_t * 5.0 - i * 0.75)
                alpha = int(90 + 150 * (phase + 1) / 2)
                dot = QColor(COLORS["processing"])
                dot.setAlpha(alpha)
                painter.setBrush(QBrush(dot))
                painter.drawEllipse(int(cx0 + i * gap - dot_r), int(cy - dot_r),
                                    dot_r * 2, dot_r * 2)
        else:
            color = QColor(COLORS["accent"])
            color.setAlpha(150)
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(
                circle_x - circle_r, circle_y - circle_r,
                circle_r * 2, circle_r * 2,
            )

        painter.end()

    def set_state(self, state: str, message: str = ""):
        """Update the indicator state: 'idle', 'recording', 'processing'.

        While recording/processing the text label hides and the dancing
        dots ARE the status (Wispr-Flow style); idle shows the label again.
        """
        self._state = state
        if state == "recording":
            self._label.setVisible(False)
            self._anim_t = 0.0
            self._level_smooth = 0.0
            self._pulse_timer.start()
        elif state == "processing":
            self._label.setVisible(False)
            self._pulse_timer.start()   # keep the clock running for the sweep
        else:
            self._label.setText(message or "Personal Whisper")
            self._label.setVisible(True)
            self._pulse_timer.stop()
            self._audio_level = 0.0
            self._level_smooth = 0.0
        self.update()

    def set_audio_level(self, level: float):
        """Update the audio level visualization (0.0-1.0)."""
        self._audio_level = level
        # Exponential smoothing so the dots ride the voice instead of
        # twitching on every block. Attack faster than release.
        if level > self._level_smooth:
            self._level_smooth = 0.5 * self._level_smooth + 0.5 * level
        else:
            self._level_smooth = 0.85 * self._level_smooth + 0.15 * level
        if self._state == "recording":
            self.update()

    def _update_pulse(self):
        """Advance the animation clock (dots + pulsing rim)."""
        self._anim_t += 0.033
        self._pulse_opacity = max(0.3, min(1.0, self._pulse_opacity - 0.05))
        if self._pulse_opacity <= 0.3:
            self._pulse_opacity = 1.0
        self.update()

    # ── Mouse interaction: resize edges, drag to move, click for history ──

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._get_resize_edge(event.position().toPoint())
            if edge:
                # Start resizing
                self._resize_edge = edge
                self._resize_start_pos = event.globalPosition().toPoint()
                self._resize_start_geo = self.geometry()
                self._was_dragged = True
            else:
                # Start dragging
                self._resize_edge = None
                self._drag_pos = event.globalPosition().toPoint() - self.pos()
                self._was_dragged = False
        elif event.button() == Qt.MouseButton.RightButton:
            self._show_context_menu(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self._resize_edge:
                # Handle resize
                self._do_resize(event.globalPosition().toPoint())
            elif hasattr(self, '_drag_pos'):
                self._was_dragged = True
                self.move(event.globalPosition().toPoint() - self._drag_pos)
        else:
            # Just hovering — update cursor to show resize handles
            edge = self._get_resize_edge(event.position().toPoint())
            self._update_cursor(edge)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            if self._resize_edge:
                self._resize_edge = None
            elif not getattr(self, '_was_dragged', False):
                self.left_clicked.emit()

    def _do_resize(self, global_pos):
        """Resize the widget based on which edge is being dragged."""
        dx = global_pos.x() - self._resize_start_pos.x()
        dy = global_pos.y() - self._resize_start_pos.y()
        geo = self._resize_start_geo
        edge = self._resize_edge

        x, y, w, h = geo.x(), geo.y(), geo.width(), geo.height()

        if "right" in edge:
            w = max(self._min_w, min(self._max_w, geo.width() + dx))
        if "left" in edge:
            new_w = max(self._min_w, min(self._max_w, geo.width() - dx))
            x = geo.x() + geo.width() - new_w
            w = new_w
        if "bottom" in edge:
            h = max(self._min_h, min(self._max_h, geo.height() + dy))
        if "top" in edge:
            new_h = max(self._min_h, min(self._max_h, geo.height() - dy))
            y = geo.y() + geo.height() - new_h
            h = new_h

        # Keep aspect ratio (pill shape)
        h = max(self._min_h, min(self._max_h, int(w * 40 / 180)))

        self.resize(int(w), int(h))
        self.move(int(x), int(y))
        self._update_label()
        self.update()

    def _show_context_menu(self, pos):
        """Show right-click context menu on the floating indicator."""
        menu = QMenu()
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {COLORS['bg_card']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 4px;
                font-family: 'Segoe UI', sans-serif;
            }}
            QMenu::item {{
                padding: 8px 24px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background-color: {COLORS['accent']};
                color: {COLORS['bg_primary']};
            }}
        """)

        history_action = QAction("Transcription History", menu)
        history_action.triggered.connect(self.left_clicked.emit)
        menu.addAction(history_action)

        settings_action = QAction("Settings", menu)
        settings_action.triggered.connect(self.settings_requested.emit)
        menu.addAction(settings_action)

        menu.addSeparator()

        quit_action = QAction("Quit Personal Whisper", menu)
        quit_action.triggered.connect(self.quit_requested.emit)
        menu.addAction(quit_action)

        menu.exec(pos)


# ─── Settings Window ─────────────────────────────────────────────────────────

class SettingsWindow(QMainWindow):
    """Main settings and control window."""

    settings_changed = pyqtSignal(dict)

    def __init__(self, config: dict):
        super().__init__()
        self._config = config
        self.setWindowTitle("Personal Whisper — Settings")
        # Tabbed layout — one section per tab — so the whole dialog fits
        # comfortably on a laptop screen and the Save button is always
        # visible at the bottom. Resizable in case content grows.
        self.resize(600, 600)
        self.setMinimumSize(560, 560)
        self.setStyleSheet(f"""
            QMainWindow {{
                background-color: {COLORS['bg_primary']};
            }}
            QWidget {{
                color: {COLORS['text_primary']};
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }}
            QGroupBox {{
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                margin-top: 18px;
                padding: 26px 20px 20px 20px;
                font-weight: 600;
                font-size: 14px;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
                color: {COLORS['accent']};
            }}
            QComboBox {{
                background-color: {COLORS['bg_secondary']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                padding: 6px 10px;
                min-width: 140px;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 24px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {COLORS['bg_secondary']};
                border: 1px solid {COLORS['border']};
                selection-background-color: {COLORS['accent']};
            }}
            QCheckBox {{
                spacing: 8px;
            }}
            QCheckBox::indicator {{
                width: 18px;
                height: 18px;
                border-radius: 4px;
                border: 1px solid {COLORS['border']};
                background-color: {COLORS['bg_secondary']};
            }}
            QCheckBox::indicator:checked {{
                background-color: {COLORS['accent']};
                border-color: {COLORS['accent']};
            }}
            QPushButton {{
                background-color: {COLORS['accent']};
                color: {COLORS['bg_primary']};
                border: none;
                border-radius: 6px;
                padding: 8px 20px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {COLORS['accent_hover']};
            }}
            QLabel {{
                color: {COLORS['text_secondary']};
            }}
            QTabWidget::pane {{
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                background-color: {COLORS['bg_secondary']};
                padding: 16px;
                top: -1px;
            }}
            QTabBar {{
                qproperty-drawBase: 0;
            }}
            QTabBar::tab {{
                background-color: {COLORS['bg_primary']};
                color: {COLORS['text_secondary']};
                padding: 8px 18px;
                border: 1px solid {COLORS['border']};
                border-bottom: none;
                border-top-left-radius: 6px;
                border-top-right-radius: 6px;
                margin-right: 2px;
                font-weight: 500;
            }}
            QTabBar::tab:selected {{
                background-color: {COLORS['bg_secondary']};
                color: {COLORS['accent']};
                font-weight: 600;
            }}
            QTabBar::tab:hover:!selected {{
                background-color: {COLORS['bg_card']};
            }}
        """)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(10)

        # Title
        title = QLabel("Personal Whisper")
        title.setStyleSheet(f"""
            font-size: 22px;
            font-weight: 700;
            color: {COLORS['accent']};
            margin-bottom: 4px;
        """)
        layout.addWidget(title)

        subtitle = QLabel("Hold Ctrl+Space to dictate anywhere")
        subtitle.setStyleSheet(f"font-size: 12px; color: {COLORS['text_secondary']};")
        layout.addWidget(subtitle)

        # Status
        self._status_label = QLabel("Status: Loading model...")
        self._status_label.setStyleSheet(f"""
            font-size: 12px;
            color: {COLORS['processing']};
            padding: 4px 0;
        """)
        layout.addWidget(self._status_label)

        # Tabbed settings — one section per tab so the dialog fits on a
        # laptop screen and the Save button is always visible. Was a long
        # vertical stack of QGroupBoxes; KG could not even reach the Save
        # button on his monitor.
        tabs = QTabWidget()

        # ── Tab 1: Speech Recognition ────────────────────────────────
        tab_speech = QWidget()
        speech_layout = QVBoxLayout(tab_speech)
        speech_layout.setSpacing(14)
        speech_layout.setContentsMargins(4, 10, 4, 4)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        row1.addWidget(QLabel("Model:"))
        self._model_combo = QComboBox()
        self._model_combo.addItems(["tiny", "base", "small", "medium"])
        self._model_combo.setCurrentText(config.get("model_size", "base"))
        row1.addWidget(self._model_combo)
        row1.addStretch()
        speech_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(QLabel("Language:"))
        self._lang_combo = QComboBox()
        self._lang_combo.addItems([
            "en - English", "es - Spanish", "fr - French", "de - German",
            "it - Italian", "pt - Portuguese", "nl - Dutch", "ja - Japanese",
            "ko - Korean", "zh - Chinese", "ru - Russian", "ar - Arabic",
            "hi - Hindi", "auto - Auto-detect",
        ])
        current_lang = config.get("language", "en")
        for i in range(self._lang_combo.count()):
            if self._lang_combo.itemText(i).startswith(current_lang):
                self._lang_combo.setCurrentIndex(i)
                break
        row2.addWidget(self._lang_combo)
        row2.addStretch()
        speech_layout.addLayout(row2)
        speech_layout.addStretch()
        tabs.addTab(tab_speech, "Speech")

        # ── Tab 2: Text Cleanup ──────────────────────────────────────
        tab_text = QWidget()
        fmt_layout = QVBoxLayout(tab_text)
        fmt_layout.setSpacing(12)
        fmt_layout.setContentsMargins(4, 10, 4, 4)

        note = QLabel("Punctuation is added automatically by Whisper.")
        note.setStyleSheet(f"font-size: 11px; color: {COLORS['accent']}; margin-bottom: 4px;")
        fmt_layout.addWidget(note)

        self._chk_fillers = QCheckBox("Remove filler words (um, uh, like...)")
        self._chk_fillers.setChecked(config.get("remove_fillers", True))
        fmt_layout.addWidget(self._chk_fillers)

        self._chk_capitalize = QCheckBox("Fix capitalization after sentences")
        self._chk_capitalize.setChecked(config.get("smart_capitalize", True))
        fmt_layout.addWidget(self._chk_capitalize)

        self._chk_voice_cmds = QCheckBox("Voice commands (say 'new line', 'comma', etc.)")
        self._chk_voice_cmds.setChecked(config.get("apply_voice_commands", False))
        fmt_layout.addWidget(self._chk_voice_cmds)

        self._chk_numbers = QCheckBox("Convert number words to digits (e.g. 'three' -> 3)")
        self._chk_numbers.setChecked(config.get("format_numbers", False))
        fmt_layout.addWidget(self._chk_numbers)

        fmt_layout.addSpacing(8)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        custom_note = QLabel("Teach it your names and jargon:")
        custom_note.setStyleSheet(f"font-size: 12px; color: {COLORS['text_secondary']};")
        custom_row.addWidget(custom_note)
        custom_btn = QPushButton("Edit Custom Words")
        custom_btn.setFixedWidth(160)
        custom_btn.clicked.connect(self._open_custom_words)
        custom_row.addWidget(custom_btn)
        custom_row.addStretch()
        fmt_layout.addLayout(custom_row)

        profile_row = QHBoxLayout()
        profile_row.setSpacing(8)
        profile_note = QLabel("Help it learn how you speak:")
        profile_note.setStyleSheet(f"font-size: 12px; color: {COLORS['text_secondary']};")
        profile_row.addWidget(profile_note)
        profile_btn = QPushButton("Edit Speech Profile")
        profile_btn.setFixedWidth(160)
        profile_btn.clicked.connect(self._open_speech_profile)
        profile_row.addWidget(profile_btn)
        profile_row.addStretch()
        fmt_layout.addLayout(profile_row)
        fmt_layout.addStretch()
        tabs.addTab(tab_text, "Text Cleanup")

        # ── Tab 3: AI Cleanup ────────────────────────────────────────
        # Optional LLM polish pass that fixes proper-noun casing,
        # leading hallucinations, brand mishears that the rule-based
        # formatter cannot reason about.
        tab_ai = QWidget()
        ai_layout = QVBoxLayout(tab_ai)
        ai_layout.setSpacing(12)
        ai_layout.setContentsMargins(4, 10, 4, 4)

        ai_note = QLabel(
            "Runs a small LLM after the rule-based formatter to fix "
            "proper-noun caps, leading hallucinations, and brand mishears "
            "(e.g. 'Clark Time' → 'Claude Code'). Falls back gracefully "
            "if the LLM is down."
        )
        ai_note.setStyleSheet(f"font-size: 11px; color: {COLORS['text_secondary']}; margin-bottom: 4px;")
        ai_note.setWordWrap(True)
        ai_layout.addWidget(ai_note)

        self._chk_ai_cleanup = QCheckBox("Enable AI cleanup pass")
        self._chk_ai_cleanup.setChecked(config.get("ai_cleanup_enabled", False))
        self._chk_ai_cleanup.stateChanged.connect(self._on_ai_settings_changed)
        ai_layout.addWidget(self._chk_ai_cleanup)

        ai_layout.addSpacing(6)

        prov_row = QHBoxLayout()
        prov_row.setSpacing(10)
        prov_row.addWidget(QLabel("Provider:"))
        self._ai_provider_combo = QComboBox()
        self._ai_provider_labels = [
            ("ollama",     "Ollama  (local, free, ~2-3s)"),
            ("groq",       "Groq  (cloud, free tier, ~0.5-1s)"),
            ("openrouter", "OpenRouter  (cloud, has free models)"),
            ("custom",     "Custom OpenAI-compatible endpoint"),
        ]
        for key, label in self._ai_provider_labels:
            self._ai_provider_combo.addItem(label, key)
        current_provider = config.get("ai_cleanup_provider", "ollama")
        idx = max(0, self._ai_provider_combo.findData(current_provider))
        self._ai_provider_combo.setCurrentIndex(idx)
        self._ai_provider_combo.currentIndexChanged.connect(self._on_ai_provider_changed)
        # Track the provider that was selected when the dialog was built so
        # we can detect a real change (not just the initial set) and clear
        # stale model values that belong to a different provider.
        self._last_ai_provider = current_provider
        prov_row.addWidget(self._ai_provider_combo, 1)
        ai_layout.addLayout(prov_row)

        model_row = QHBoxLayout()
        model_row.setSpacing(10)
        model_row.addWidget(QLabel("Model:"))
        self._ai_model_field = QLineEdit(config.get("ai_cleanup_model", ""))
        self._ai_model_field.setPlaceholderText("(blank = use provider default)")
        self._style_lineedit(self._ai_model_field)
        model_row.addWidget(self._ai_model_field, 1)
        ai_layout.addLayout(model_row)

        key_row = QHBoxLayout()
        key_row.setSpacing(10)
        key_row.addWidget(QLabel("API key:"))
        self._ai_key_field = QLineEdit(config.get("ai_cleanup_api_key", ""))
        self._ai_key_field.setEchoMode(QLineEdit.EchoMode.Password)
        self._ai_key_field.setPlaceholderText("(not needed for Ollama)")
        self._style_lineedit(self._ai_key_field)
        key_row.addWidget(self._ai_key_field, 1)
        ai_layout.addLayout(key_row)

        self._ai_status_label = QLabel("")
        self._ai_status_label.setStyleSheet(f"font-size: 11px; color: {COLORS['text_secondary']}; padding-top: 4px;")
        self._ai_status_label.setWordWrap(True)
        ai_layout.addWidget(self._ai_status_label)
        ai_layout.addStretch()
        tabs.addTab(tab_ai, "AI Cleanup")

        # Trigger the status update once so it reflects current state.
        self._on_ai_settings_changed()

        # ── Tab 4: General ───────────────────────────────────────────
        tab_gen = QWidget()
        gen_layout = QVBoxLayout(tab_gen)
        gen_layout.setSpacing(12)
        gen_layout.setContentsMargins(4, 10, 4, 4)

        self._chk_indicator = QCheckBox("Show floating recording indicator")
        self._chk_indicator.setChecked(config.get("show_floating_indicator", True))
        gen_layout.addWidget(self._chk_indicator)

        self._chk_minimized = QCheckBox("Start minimized to system tray")
        self._chk_minimized.setChecked(config.get("start_minimized", False))
        gen_layout.addWidget(self._chk_minimized)

        self._chk_startup = QCheckBox("Start with Windows (launch on boot)")
        try:
            from personal_whisper.startup import is_in_startup
            self._chk_startup.setChecked(is_in_startup())
        except Exception:
            self._chk_startup.setChecked(False)
        self._chk_startup.stateChanged.connect(self._toggle_startup)
        gen_layout.addWidget(self._chk_startup)

        # Clipboard-only mode — opt-in, designed for remote-desktop workflows
        # like RustDesk / TeamViewer. Dictation copies text to the clipboard
        # but does NOT auto-paste (and does NOT restore the previous
        # clipboard), so the text lives on the clipboard until the user
        # pastes manually in the remote session.
        self._chk_clipboard_only = QCheckBox(
            "Copy to clipboard only - don't auto-paste (for RustDesk / remote desktop)"
        )
        self._chk_clipboard_only.setChecked(config.get("clipboard_only", False))
        self._chk_clipboard_only.setToolTip(
            "When ON, dictation is copied to your clipboard but nothing is "
            "pasted automatically. Use this when you want to dictate locally "
            "and then paste into a remote-desktop session (e.g. RustDesk) "
            "yourself with Ctrl+V."
        )
        gen_layout.addWidget(self._chk_clipboard_only)

        gen_layout.addStretch()
        tabs.addTab(tab_gen, "General")

        layout.addWidget(tabs, 1)  # the tab widget gets all the vertical room

        # ── Save button — always visible at the bottom ──
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        save_btn = QPushButton("Save Settings")
        save_btn.clicked.connect(self._save_settings)
        btn_layout.addWidget(save_btn)
        layout.addLayout(btn_layout)

        # ── Version / update footer ──────────────────────────────────────
        # Shows exactly what build is running + when this machine last synced,
        # plus a "Check for updates" button. This is how you tell at a glance
        # whether a given PC actually pulled the latest code (the recurring
        # laptop-vs-desktop confusion).
        ver_row = QHBoxLayout()
        try:
            from personal_whisper.version import version_line
            ver_text = version_line()
        except Exception:
            ver_text = "Version unknown"
        self._version_label = QLabel(ver_text)
        self._version_label.setStyleSheet(
            f"font-size: 11px; color: {COLORS['text_secondary']}; padding: 6px 0;"
        )
        self._version_label.setWordWrap(True)
        ver_row.addWidget(self._version_label, 1)

        self._diag_btn = QPushButton("Copy troubleshooting info")
        self._diag_btn.setToolTip(
            "Copies a privacy-scrubbed report (version, device, settings, recent "
            "errors) to your clipboard and saves diagnostics.txt. Your dictated "
            "words, API keys and passwords are redacted. Nothing is uploaded — "
            "you choose where to paste/send it."
        )
        self._diag_btn.clicked.connect(self._on_copy_diagnostics)
        ver_row.addWidget(self._diag_btn, 0)

        self._check_updates_btn = QPushButton("Check for updates")
        self._check_updates_btn.clicked.connect(self._on_check_updates)
        ver_row.addWidget(self._check_updates_btn, 0)
        layout.addLayout(ver_row)

    def _on_copy_diagnostics(self):
        """Build the scrubbed diagnostics report, copy it to the clipboard, and
        save it to diagnostics.txt — so a user on any machine can share exactly
        what's needed to troubleshoot without remoting in or reading raw logs."""
        try:
            from personal_whisper.diagnostics import (
                build_diagnostics, write_diagnostics_file,
            )
            report = build_diagnostics()
            QApplication.clipboard().setText(report)
            path = write_diagnostics_file()
            msg = f"Troubleshooting info copied to clipboard (also saved to {path})."
            color = COLORS["success"]
        except Exception as e:
            msg, color = f"Couldn't build diagnostics: {e}", COLORS.get("recording",
                                                                        COLORS["text_secondary"])
        self._status_label.setText(msg)
        self._status_label.setStyleSheet(
            f"font-size: 12px; color: {color}; padding: 4px 0;")

    def _on_check_updates(self):
        """Fetch from GitHub (off the GUI thread) and report status. Reveals
        whether THIS machine can reach the repo and whether it's behind."""
        self._check_updates_btn.setEnabled(False)
        self._check_updates_btn.setText("Checking...")
        self._update_check_result = None

        def _worker():
            try:
                from personal_whisper.version import check_for_updates
                self._update_check_result = check_for_updates()
            except Exception as e:
                self._update_check_result = {"status": "error", "detail": str(e)}

        import threading
        threading.Thread(target=_worker, daemon=True).start()

        # Poll for the result on the GUI thread so all widget updates are safe.
        self._update_poll = QTimer(self)
        self._update_poll.setInterval(250)
        self._update_poll.timeout.connect(self._poll_update_check)
        self._update_poll.start()

    def _poll_update_check(self):
        res = getattr(self, "_update_check_result", None)
        if res is None:
            return  # still working
        self._update_poll.stop()
        self._check_updates_btn.setEnabled(True)
        self._check_updates_btn.setText("Check for updates")

        status = res.get("status")
        if status == "current":
            msg, color = "You're on the latest version.", COLORS["success"]
        elif status == "behind":
            msg = (f"Update available ({res.get('behind')} change(s)) - "
                   f"restart Personal Whisper to apply.")
            color = COLORS.get("warning", COLORS["text_secondary"])
        elif status == "no_git":
            msg, color = ("Manual install - update by re-downloading.",
                          COLORS["text_secondary"])
        else:
            msg = (f"Couldn't check: {res.get('detail', 'no GitHub access on this PC')}")
            color = COLORS.get("recording", COLORS["text_secondary"])
        self._status_label.setText(msg)
        self._status_label.setStyleSheet(
            f"font-size: 12px; color: {color}; padding: 4px 0;")
        # Refresh the version line (last-sync time changes after a fetch).
        try:
            from personal_whisper.version import version_line
            self._version_label.setText(version_line())
        except Exception:
            pass

    def _save_settings(self):
        """Collect all settings and emit the signal."""
        lang_text = self._lang_combo.currentText()
        lang_code = lang_text.split(" - ")[0].strip() if " - " in lang_text else lang_text

        new_config = {
            "model_size": self._model_combo.currentText(),
            "language": lang_code,
            "remove_fillers": self._chk_fillers.isChecked(),
            "apply_voice_commands": self._chk_voice_cmds.isChecked(),
            "smart_capitalize": self._chk_capitalize.isChecked(),
            "format_numbers": self._chk_numbers.isChecked(),
            "show_floating_indicator": self._chk_indicator.isChecked(),
            "start_minimized": self._chk_minimized.isChecked(),
            "clipboard_only": self._chk_clipboard_only.isChecked(),

            # AI cleanup settings
            "ai_cleanup_enabled":  self._chk_ai_cleanup.isChecked(),
            "ai_cleanup_provider": self._ai_provider_combo.currentData(),
            "ai_cleanup_model":    self._ai_model_field.text().strip(),
            "ai_cleanup_api_key":  self._ai_key_field.text().strip(),
        }
        self.settings_changed.emit(new_config)
        self._status_label.setText("Settings saved!")
        self._status_label.setStyleSheet(f"font-size: 12px; color: {COLORS['success']}; padding: 4px 0;")
        QTimer.singleShot(2000, lambda: self._status_label.setText(""))

    # ── AI cleanup widgets ──────────────────────────────────────────

    def _style_lineedit(self, w: QLineEdit):
        """Match the QComboBox / QCheckBox styling so the AI cleanup
        section looks consistent with the rest of the dialog."""
        w.setStyleSheet(f"""
            QLineEdit {{
                background-color: {COLORS['bg_secondary']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                padding: 6px 10px;
            }}
        """)

    def _on_ai_provider_changed(self):
        """User changed the provider dropdown. Clear the model field so
        the LLMClient falls back to the NEW provider's default model
        (each provider has its own model namespace — Ollama uses
        llama3.2:3b, Groq uses llama-3.1-8b-instant, etc.). Without
        this clearing step, a user who set up Ollama with model
        "llama3.2:3b" and then switched to Groq would silently end up
        asking Groq for a model it doesn't have, and every cleanup
        call would return empty content. (Bit KG on first try.)"""
        new_provider = self._ai_provider_combo.currentData()
        if new_provider != getattr(self, "_last_ai_provider", new_provider):
            self._ai_model_field.setText("")
            self._last_ai_provider = new_provider
        self._on_ai_settings_changed()

    def _on_ai_settings_changed(self):
        """Update the live status indicator and adjust which fields are
        relevant when the user picks a provider. Called on provider change
        and on initial dialog open.
        """
        provider = self._ai_provider_combo.currentData()
        enabled = self._chk_ai_cleanup.isChecked()

        # API key only matters for cloud providers. Disable it for Ollama
        # so the user doesn't get confused trying to paste a key it won't use.
        needs_key = provider in ("groq", "openrouter", "custom")
        self._ai_key_field.setEnabled(needs_key)
        self._ai_key_field.setPlaceholderText(
            "(not needed for Ollama)" if not needs_key
            else "paste your provider key"
        )

        # Live status line — only meaningful if cleanup is enabled.
        if not enabled:
            self._ai_status_label.setText("(disabled)")
            self._ai_status_label.setStyleSheet(
                f"font-size: 11px; color: {COLORS['text_secondary']}; padding-top: 4px;"
            )
            return

        if provider == "ollama":
            # Live probe of the daemon — same call our runtime uses.
            try:
                from personal_whisper.llm_client import (
                    detect_ollama_running, list_ollama_models, find_ollama_executable,
                )
                if detect_ollama_running():
                    models = list_ollama_models()
                    msg = (f"✓ Ollama daemon reachable — {len(models)} model(s) "
                           f"pulled: {', '.join(models[:4]) or '(none — pull one with `ollama pull llama3.2:3b`)'}.")
                    color = COLORS["success"]
                elif find_ollama_executable():
                    msg = ("⚠ Ollama is installed but the daemon is not running. "
                           "Personal Whisper will try to start it on next dictation.")
                    color = COLORS["processing"]
                else:
                    msg = ("✗ Ollama is not installed. Install from "
                           "ollama.com or run `winget install Ollama.Ollama`, "
                           "then pull a model: `ollama pull llama3.2:3b`. "
                           "Or pick a cloud provider above.")
                    color = COLORS["error"]
            except Exception as e:
                msg = f"(status probe failed: {e})"
                color = COLORS["text_secondary"]
        elif provider == "groq":
            has_key = bool(self._ai_key_field.text().strip())
            if has_key:
                msg = ("✓ Groq selected — fast (~0.5-1s/dictation). "
                       "Free tier is plenty for personal dictation.")
                color = COLORS["success"]
            else:
                msg = ("Need a Groq API key — sign up at console.groq.com, "
                       "create a key, paste it above. Free tier is enough.")
                color = COLORS["processing"]
        elif provider == "openrouter":
            has_key = bool(self._ai_key_field.text().strip())
            msg = ("OpenRouter routes to many models including free ones."
                   if has_key else
                   "Need an OpenRouter API key — sign up at openrouter.ai.")
            color = COLORS["success"] if has_key else COLORS["processing"]
        else:
            msg = "Custom: provide your model + key + base URL via config.json."
            color = COLORS["text_secondary"]
        self._ai_status_label.setText(msg)
        self._ai_status_label.setStyleSheet(
            f"font-size: 11px; color: {color}; padding-top: 4px;"
        )

    def update_status(self, message: str, color: str = ""):
        """Update the status label text."""
        c = color or COLORS["text_secondary"]
        self._status_label.setText(message)
        self._status_label.setStyleSheet(f"font-size: 12px; color: {c}; padding: 4px 0;")

    def _toggle_startup(self, state):
        """Add or remove Personal Whisper from Windows startup."""
        try:
            from personal_whisper.startup import add_to_startup, remove_from_startup
            if state:
                success = add_to_startup()
                if success:
                    self._status_label.setText("Added to Windows startup!")
                    self._status_label.setStyleSheet(f"font-size: 12px; color: {COLORS['success']}; padding: 4px 0;")
                else:
                    self._chk_startup.setChecked(False)
                    self._status_label.setText("Could not add to startup")
                    self._status_label.setStyleSheet(f"font-size: 12px; color: {COLORS['recording']}; padding: 4px 0;")
            else:
                remove_from_startup()
                self._status_label.setText("Removed from Windows startup")
                self._status_label.setStyleSheet(f"font-size: 12px; color: {COLORS['text_secondary']}; padding: 4px 0;")
            QTimer.singleShot(2000, lambda: self._status_label.setText(""))
        except Exception as e:
            self._status_label.setText(f"Startup error: {e}")

    def _open_custom_words(self):
        """Open the custom_words.json file in the user's default text editor."""
        import os
        custom_path = os.path.join(os.path.dirname(__file__), "custom_words.json")
        if not os.path.exists(custom_path):
            import json
            starter = {
                "_instructions": "Add your own word replacements below. Format: \"heard word\": \"correct word\". Case-insensitive matching. Restart the app after editing.",
            }
            with open(custom_path, "w", encoding="utf-8") as f:
                json.dump(starter, f, indent=4)
        os.startfile(custom_path)

    def _open_speech_profile(self):
        """Open the speech_profile.txt file in the user's default text editor."""
        import os
        profile_path = os.path.join(os.path.dirname(__file__), "speech_profile.txt")
        if not os.path.exists(profile_path):
            with open(profile_path, "w", encoding="utf-8") as f:
                f.write("Write example sentences here to help Whisper learn your voice.\n"
                        "Include names, jargon, and phrases you use often.\n"
                        "Restart the app after editing.\n")
        os.startfile(profile_path)

    def closeEvent(self, event):
        """Minimize to tray instead of closing."""
        event.ignore()
        self.hide()


# ─── Word Correction Dialog ─────────────────────────────────────────────────

class FeedbackDialog(QDialog):
    """One-stop 'Send Feedback to KG' box (7/22/26 rollout of the comp-tool
    lesson): the user types what happened — a crash, a soft bug, or just a
    suggestion — and ONE click puts their note + the privacy-scrubbed
    diagnostics report on the clipboard, ready to paste to KG in Slack.
    No hunting for log files, no describing the environment."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Send Feedback to KG")
        self.setMinimumSize(520, 380)
        self.setStyleSheet(f"""
            QDialog {{ background: {COLORS['bg_primary']}; }}
            QLabel {{ color: {COLORS['text_primary']}; font-size: 13px; }}
            QTextEdit {{
                background: {COLORS['bg_card']}; color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']}; border-radius: 8px;
                font-size: 13px; padding: 8px;
            }}
            QPushButton {{
                background: {COLORS['accent']}; color: white; border: none;
                border-radius: 8px; padding: 10px 18px;
                font-size: 13px; font-weight: 600;
            }}
            QPushButton:hover {{ background: {COLORS['accent_hover']}; }}
        """)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("What happened — or what should work better?\n"
                             "(A privacy-scrubbed tech report is attached "
                             "automatically; your dictated words are NOT included.)"))
        self._note = QTextEdit()
        self._note.setPlaceholderText(
            "e.g. It typed the wrong first word twice today…  or  "
            "It won't start on this computer…")
        lay.addWidget(self._note, stretch=1)
        self._btn = QPushButton("COPY REPORT FOR KG")
        self._btn.clicked.connect(self._copy_report)
        lay.addWidget(self._btn)
        self._status = QLabel("")
        self._status.setStyleSheet(
            f"color: {COLORS['text_secondary']}; font-size: 12px;")
        lay.addWidget(self._status)

    def _copy_report(self):
        try:
            from personal_whisper.diagnostics import (
                build_diagnostics, write_diagnostics_file,
            )
            note = self._note.toPlainText().strip() or "(no note typed)"
            report = ("===== FEEDBACK FOR KG — Personal Whisper =====\n"
                      "WHAT THE USER SAYS:\n" + note + "\n\n" + build_diagnostics())
            QApplication.clipboard().setText(report)
            write_diagnostics_file()
            self._status.setText("✓ Copied — paste it to KG in Slack (Ctrl+V). "
                                 "You can close this window.")
            self._btn.setText("COPIED ✓")
        except Exception as e:
            self._status.setText(f"Could not build the report: {e}")


class CorrectionDialog(QDialog):
    """Simple dialog: user types the wrong word and the correct word."""

    def __init__(self, parent=None, wrong_word=""):
        super().__init__(parent)
        self.setWindowTitle("Teach Personal Whisper")
        self.setFixedSize(520, 320)
        self.setStyleSheet(f"""
            QDialog {{
                background-color: {COLORS['bg_primary']};
            }}
            QWidget {{
                color: {COLORS['text_primary']};
                font-family: 'Segoe UI', sans-serif;
                font-size: 14px;
            }}
            QLineEdit {{
                background-color: {COLORS['bg_secondary']};
                border: 1px solid {COLORS['border']};
                border-radius: 6px;
                padding: 10px 14px;
                font-size: 16px;
                color: {COLORS['text_primary']};
            }}
            QPushButton {{
                background-color: {COLORS['accent']};
                color: {COLORS['bg_primary']};
                border: none;
                border-radius: 6px;
                padding: 10px 24px;
                font-size: 14px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {COLORS['accent_hover']};
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setSpacing(14)

        title = QLabel("Teach it a correction")
        title.setStyleSheet(f"font-size: 18px; font-weight: 700; color: {COLORS['accent']};")
        layout.addWidget(title)

        # Wrong word
        heard_label = QLabel("Whisper heard:")
        heard_label.setStyleSheet(f"font-size: 14px; color: {COLORS['text_secondary']};")
        layout.addWidget(heard_label)
        self.wrong_input = QLineEdit(wrong_word)
        self.wrong_input.setPlaceholderText("e.g. Voorbeeld")
        layout.addWidget(self.wrong_input)

        # Correct word
        should_label = QLabel("Should be (leave blank to delete the word):")
        should_label.setStyleSheet(f"font-size: 14px; color: {COLORS['text_secondary']};")
        layout.addWidget(should_label)
        self.correct_input = QLineEdit()
        self.correct_input.setPlaceholderText("e.g. for example  (or leave empty to remove it)")
        layout.addWidget(self.correct_input)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(f"""
            background-color: {COLORS['bg_card']};
            color: {COLORS['text_primary']};
            border: 1px solid {COLORS['border']};
        """)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        save_btn = QPushButton("Save")
        save_btn.clicked.connect(self.accept)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

        # Focus the correct input if wrong word is pre-filled
        if wrong_word:
            self.correct_input.setFocus()
        else:
            self.wrong_input.setFocus()

    def get_correction(self):
        """Return (wrong_word, correct_word) tuple."""
        return self.wrong_input.text().strip(), self.correct_input.text().strip()


# ─── Transcription History Window ───────────────────────────────────────────

class TranscriptionHistory(QMainWindow):
    """Window showing a scrollable history of all dictations in this session."""

    def __init__(self):
        super().__init__()
        self._entries = []  # list of (timestamp_str, text)
        self.setWindowTitle("Personal Whisper — Transcription History")
        self.setMinimumSize(500, 400)
        self.resize(560, 520)
        self.setStyleSheet(f"""
            QMainWindow {{
                background-color: {COLORS['bg_primary']};
            }}
            QWidget {{
                color: {COLORS['text_primary']};
                font-family: 'Segoe UI', sans-serif;
                font-size: 13px;
            }}
            QPushButton {{
                background-color: {COLORS['accent']};
                color: {COLORS['bg_primary']};
                border: none;
                border-radius: 6px;
                padding: 8px 20px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background-color: {COLORS['accent_hover']};
            }}
        """)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        # Title row
        title_row = QHBoxLayout()
        title = QLabel("Transcription History")
        title.setStyleSheet(f"""
            font-size: 18px;
            font-weight: 700;
            color: {COLORS['accent']};
        """)
        title_row.addWidget(title)
        title_row.addStretch()

        correct_btn = QPushButton("Correct a Word")
        correct_btn.setFixedWidth(160)
        correct_btn.clicked.connect(lambda: self._open_correction())
        title_row.addWidget(correct_btn)

        clear_btn = QPushButton("Clear All")
        clear_btn.setFixedWidth(90)
        clear_btn.clicked.connect(self._clear_history)
        title_row.addWidget(clear_btn)

        layout.addLayout(title_row)

        # Hint
        hint = QLabel("See a wrong word? Highlight it and click \"Correct a Word\" to teach it.")
        hint.setStyleSheet(f"font-size: 11px; color: {COLORS['text_secondary']};")
        layout.addWidget(hint)

        # Scrollable text area for entries
        self._history_area = QTextEdit()
        self._history_area.setReadOnly(True)
        self._history_area.setStyleSheet(f"""
            QTextEdit {{
                background-color: {COLORS['bg_secondary']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 12px;
                font-size: 13px;
                line-height: 1.5;
            }}
        """)
        self._history_area.setPlaceholderText("Your dictations will appear here...")
        layout.addWidget(self._history_area)

        # Bottom buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        copy_btn = QPushButton("Copy All to Clipboard")
        copy_btn.clicked.connect(self._copy_all)
        btn_row.addWidget(copy_btn)
        layout.addLayout(btn_row)

    def add_entry(self, text: str):
        """Add a new transcription entry to the history."""
        from datetime import datetime
        timestamp = datetime.now().strftime("%I:%M %p")
        self._entries.append((timestamp, text.strip()))
        self._refresh_display()

    def _refresh_display(self):
        """Rebuild the display from entries."""
        html_parts = []
        for i, (ts, text) in enumerate(self._entries):
            bg = COLORS['bg_card'] if i % 2 == 0 else COLORS['bg_secondary']
            html_parts.append(
                f'<div style="background:{bg}; padding:8px 12px; border-radius:6px; margin-bottom:6px;">'
                f'<span style="color:{COLORS["text_secondary"]}; font-size:11px;">{ts}</span><br/>'
                f'<span style="color:{COLORS["text_primary"]};">{text}</span>'
                f'</div>'
            )
        if html_parts:
            self._history_area.setHtml("".join(html_parts))
            # Scroll to bottom
            sb = self._history_area.verticalScrollBar()
            sb.setValue(sb.maximum())
        else:
            self._history_area.clear()

    def _open_correction(self, wrong_word=""):
        """Open the correction dialog, pre-filled with any highlighted text."""
        # Grab highlighted text from the history area as the wrong word
        selected = self._history_area.textCursor().selectedText().strip()
        if selected:
            wrong_word = selected

        dialog = CorrectionDialog(self, wrong_word=wrong_word)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            wrong, correct = dialog.get_correction()
            if wrong:
                # correct can be empty — means "delete this word"
                self._save_correction(wrong, correct)

    def _save_correction(self, wrong: str, correct: str):
        """Save the correction to custom_words.json automatically."""
        import json
        import os
        custom_path = os.path.join(os.path.dirname(__file__), "custom_words.json")

        # Load existing
        data = {}
        try:
            with open(custom_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            data = {"_instructions": "Word replacements. Format: \"heard\": \"correct\". Restart app after manual edits."}

        # Add the new correction
        data[wrong.lower()] = correct

        # Save back
        with open(custom_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)

        # Show confirmation
        from PyQt6.QtWidgets import QToolTip
        if correct:
            msg = f'Saved: "{wrong}" will now become "{correct}"'
        else:
            msg = f'Saved: "{wrong}" will be removed'
        QToolTip.showText(
            self.mapToGlobal(self.rect().center()),
            msg,
            self,
        )

    def _clear_history(self):
        """Clear all history entries."""
        self._entries.clear()
        self._history_area.clear()

    def _copy_all(self):
        """Copy all transcriptions to clipboard."""
        if not self._entries:
            return
        full_text = "\n\n".join(f"[{ts}] {text}" for ts, text in self._entries)
        clipboard = QApplication.clipboard()
        clipboard.setText(full_text)

    def closeEvent(self, event):
        """Hide instead of close."""
        event.ignore()
        self.hide()
