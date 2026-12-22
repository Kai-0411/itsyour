import sys
from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    Property,
    Signal,
)
from PySide6.QtNetwork import QHostAddress, QTcpServer
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from engine.brain import run_goal_loop
from engine.cursor_overlay import GhostCursorOverlay
from engine.history_dialog import HistoryDialog
from engine.hotkeys import GlobalHotkeyListener
from engine.router import route_local_command
from engine.safety import trigger_halt
from engine.screen import scan_foreground_ui
from engine.settings_dialog import SettingsDialog
from engine.settings_store import AppSettings, SettingsStore, TaskRecord
from engine.voice import VoiceRecorder, prewarm_whisper, speak_async, stop_tts


CANVAS_W = 750
CANVAS_H = 220

STATE_RECTS = {
    "idle": (84, 18, 9),
    "listening": (296, 42, 21),
    "acting": (340, 44, 22),
    "confirm": (360, 84, 22),
    "expanded": (730, 194, 22),
}


class ThoughtCloudBubble(QWidget):
    """Floating Liquid Glass thought-cloud under the Notch showing spoken/active text."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._text = ""
        self._w = 340
        self._h = 56
        screen = QGuiApplication.primaryScreen()
        geo = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        x = geo.x() + (geo.width() - self._w) // 2
        y = geo.y() + 48
        self.setGeometry(x, y, self._w, self._h)

    def show_thought(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            self.hide()
            return
        self._text = f'"{clean}"'
        self.show()
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Two tiny floating thought-cloud dots connecting to the Notch
        p.setPen(QPen(QColor(255, 255, 255, 80), 1.0))
        p.setBrush(QColor(18, 22, 32, 235))
        p.drawEllipse(self._w // 2 - 2, 2, 5, 5)
        p.drawEllipse(self._w // 2 - 4, 9, 8, 8)

        # Frosted cloud pill
        bx, by, bw, bh = 16, 20, self._w - 32, 32
        path = QPainterPath()
        path.addRoundedRect(bx, by, bw, bh, 16, 16)
        grad = QLinearGradient(bx, by, bx, by + bh)
        grad.setColorAt(0.0, QColor(24, 28, 40, 238))
        grad.setColorAt(1.0, QColor(12, 15, 22, 244))
        p.fillPath(path, grad)
        p.setPen(QPen(QColor(56, 189, 248, 120), 1.1))
        p.drawPath(path)

        p.setPen(QColor(241, 245, 249))
        p.setFont(QFont("Segoe UI Variable Text", 9.5))
        p.drawText(bx + 12, by, bw - 24, bh, Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()


class SpinnerWidget(QWidget):
    """Smooth 60fps rotating arc spinner for the Acting pill."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(25)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        self._angle = (self._angle + 12) % 360
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(255, 255, 255, 45), 2.0))
        p.drawEllipse(2, 2, 12, 12)
        pen = QPen(QColor(56, 189, 248, 245), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(2, 2, 12, 12, -self._angle * 16, -110 * 16)
        p.end()


class GlassPill(QWidget):
    """Smoothly animated Liquid Glass Dynamic Island pill."""

    sig_kill = Signal()
    sig_voice = Signal()
    sig_brain_status = Signal(str)
    sig_brain_cursor = Signal(int, int)
    sig_brain_guide = Signal(int, int, str)
    sig_brain_confirm = Signal(str)
    sig_brain_done = Signal(str)
    sig_voice_partial = Signal(str)
    sig_voice_done = Signal(str)
    sig_voice_error = Signal(str)
    sig_tts_done = Signal()
    sig_ws_status = Signal(str)
    sig_ws_state = Signal(bool)
    sig_ws_error = Signal(str)
    sig_ws_transcript = Signal(str, str)
    sig_ws_tool = Signal(str, str, bool, float)
    sig_ws_turn_done = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("ItsYour")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self._state = "idle"
        self._pinned = False
        self._always_on_voice = False
        self._mode = "ask"
        self._look_on = False
        self._status_text = "UIA Ready • Top-Center Notch"
        self._history = [
            "Opened Settings (12 ms local)",
            "Focused Chrome -> Search",
        ]

        w0, h0, r0 = STATE_RECTS["idle"]
        self._pill_w = float(w0)
        self._pill_h = float(h0)
        self._pill_r = float(r0)
        self._wave_phase = 0

        self._leave_timer = QTimer(self)
        self._leave_timer.setSingleShot(True)
        self._leave_timer.setInterval(160)
        self._leave_timer.timeout.connect(self._collapse_if_idle)

        self._wave_timer = QTimer(self)
        self._wave_timer.setInterval(90)
        self._wave_timer.timeout.connect(self._tick_wave)

        self._anim_w = QPropertyAnimation(self, b"pillWidth", self)
        self._anim_h = QPropertyAnimation(self, b"pillHeight", self)
        self._anim_r = QPropertyAnimation(self, b"pillRadius", self)
        for anim in (self._anim_w, self._anim_h, self._anim_r):
            anim.setDuration(220)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._store = SettingsStore()
        self._app_settings = self._store.load_settings()
        self._task_history: list[TaskRecord] = self._store.load_history()
        self._settings_dlg: SettingsDialog | None = None
        self._history_dlg: HistoryDialog | None = None
        self._confirm_event = None
        self._confirm_approved = False
        self._task_queue: list[str] = []
        self._task_running = False
        self._run_gen = 0

        self._topmost_timer = QTimer(self)
        self._topmost_timer.setInterval(250)
        self._topmost_timer.timeout.connect(self._enforce_topmost)
        self._topmost_timer.start()

        self._build_ui()
        self._cursor = GhostCursorOverlay()
        self._thought_cloud = ThoughtCloudBubble()
        self._voice = VoiceRecorder()
        prewarm_whisper(self._app_settings.whisper_model)
        self._apply_settings(self._app_settings)
        self._center_top()
        self._sync_ui_visibility()
        self._start_ipc_server()

        self.sig_kill.connect(self._on_global_kill)
        self.sig_voice.connect(self._on_voice_toggle)
        self.sig_brain_status.connect(self._on_brain_status)
        self.sig_brain_cursor.connect(lambda x, y: self._cursor.move_to_target(x, y))
        self.sig_brain_guide.connect(lambda x, y, lbl: self._cursor.show_guide_target(x, y, lbl))
        self.sig_brain_confirm.connect(self._on_brain_confirm)
        self.sig_brain_done.connect(self._on_brain_done)
        self.sig_voice_partial.connect(self._on_voice_partial)
        self.sig_voice_done.connect(self._on_voice_transcript)
        self.sig_voice_error.connect(self._on_voice_error)
        self.sig_tts_done.connect(self._reopen_mic_after_tts)
        self.sig_ws_status.connect(self._on_ws_status)
        self.sig_ws_state.connect(self._on_ws_state)
        self.sig_ws_error.connect(self._on_ws_error)
        self.sig_ws_transcript.connect(self._on_ws_transcript)
        self.sig_ws_tool.connect(self._on_ws_tool)
        self.sig_ws_turn_done.connect(self._on_ws_turn_done)
        self._hotkeys = GlobalHotkeyListener(
            on_kill=lambda: self.sig_kill.emit(),
            on_voice_toggle=lambda: self.sig_voice.emit(),
            talk_shortcut=self._app_settings.talk_shortcut,
        )
        self._hotkeys.start()

    def _get_pill_w(self) -> float:
        return self._pill_w

    def _set_pill_w(self, val: float) -> None:
        self._pill_w = val
        self._reposition_content()
        self.update()

    def _get_pill_h(self) -> float:
        return self._pill_h

    def _set_pill_h(self, val: float) -> None:
        self._pill_h = val
        self._reposition_content()
        self.update()

    def _get_pill_r(self) -> float:
        return self._pill_r

    def _set_pill_r(self, val: float) -> None:
        self._pill_r = val
        self.update()

    pillWidth = Property(float, _get_pill_w, _set_pill_w)
    pillHeight = Property(float, _get_pill_h, _set_pill_h)
    pillRadius = Property(float, _get_pill_r, _set_pill_r)

    def _center_top(self) -> None:
        screen = QGuiApplication.primaryScreen()
        geo = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        x = geo.x() + (geo.width() - CANVAS_W) // 2
        y = geo.y()
        self.setGeometry(x, y, CANVAS_W, CANVAS_H)

    def _pill_rect(self) -> QRect:
        w = int(round(self._pill_w))
        h = int(round(self._pill_h))
        x = (CANVAS_W - w) // 2
        y = 6 if self._state == "listening" else 0
        return QRect(x, y, w, h)

    def _build_ui(self) -> None:
        self._content = QWidget(self)
        self._content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._content.setMouseTracking(True)

        self._root_layout = QVBoxLayout(self._content)
        self._root_layout.setContentsMargins(12, 4, 12, 6)
        self._root_layout.setSpacing(6)

        # --- Idle row (minimalist top-docked notch) ---
        self._idle_widget = QWidget()
        idle_row = QHBoxLayout(self._idle_widget)
        idle_row.setContentsMargins(0, 0, 0, 0)
        idle_row.setSpacing(0)
        idle_row.addStretch()

        # --- Listening row ---
        self._listen_widget = QWidget()
        listen_row = QHBoxLayout(self._listen_widget)
        listen_row.setContentsMargins(0, 0, 0, 0)
        listen_row.setSpacing(8)
        self._wave_label = QLabel("▂ ▄ ▆ ▄ ▂")
        self._wave_label.setStyleSheet("color: #38bdf8; font-size: 12px; font-weight: 700;")
        self._listen_text = QLabel('Listening... "Open Chrome"')
        self._listen_text.setStyleSheet("color: #e2e8f0; font-size: 12px;")
        stop_listen = self._make_chip("Stop", danger=True)
        stop_listen.clicked.connect(self._stop_listening)
        listen_row.addWidget(self._wave_label)
        listen_row.addWidget(self._listen_text, 1)
        listen_row.addWidget(stop_listen)

        # --- Acting row ---
        self._act_widget = QWidget()
        act_row = QHBoxLayout(self._act_widget)
        act_row.setContentsMargins(0, 0, 0, 0)
        act_row.setSpacing(8)
        self._act_dot = SpinnerWidget()
        self._act_label = QLabel(self._status_text)
        self._act_label.setStyleSheet("color: #e2e8f0; font-size: 12px;")
        stop_act = self._make_chip("Esc×2", danger=True)
        stop_act.clicked.connect(self._on_global_kill)
        act_row.addWidget(self._act_dot)
        act_row.addWidget(self._act_label, 1)
        act_row.addWidget(stop_act)

        # --- Confirm view ---
        self._confirm_widget = QWidget()
        conf_col = QVBoxLayout(self._confirm_widget)
        conf_col.setContentsMargins(4, 4, 4, 4)
        conf_col.setSpacing(8)
        self._confirm_title = QLabel("⚠ Confirm: Click 'Send' (Button) in WhatsApp")
        self._confirm_title.setWordWrap(True)
        self._confirm_title.setStyleSheet("color: #fef08a; font-size: 11.5px; font-weight: 600;")
        conf_btns = QHBoxLayout()
        conf_btns.addStretch()
        yes_btn = self._make_chip("Yes, Allow", ok=True)
        yes_btn.clicked.connect(lambda: self._resolve_confirm(True))
        no_btn = self._make_chip("Cancel")
        no_btn.clicked.connect(lambda: self._resolve_confirm(False))
        conf_btns.addWidget(yes_btn)
        conf_btns.addWidget(no_btn)
        conf_col.addWidget(self._confirm_title)
        conf_col.addLayout(conf_btns)

        # --- Expanded view ---
        self._exp_widget = QWidget()
        exp_col = QVBoxLayout(self._exp_widget)
        exp_col.setContentsMargins(4, 6, 4, 4)
        exp_col.setSpacing(7)

        hdr = QHBoxLayout()
        hdr.setSpacing(5)
        hdr_dot = QLabel("●")
        hdr_dot.setStyleSheet("color: #30d158; font-size: 10px;")
        hdr_title = QLabel("ItsYour")
        hdr_title.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        hdr_title.setStyleSheet("color: #f8fafc;")
        self._always_btn = self._make_chip("Always: OFF")
        self._always_btn.setToolTip("Continuous Hands-Free Listening")
        self._always_btn.clicked.connect(self._toggle_always_on)
        self._hist_btn = self._make_mini("History")
        self._hist_btn.setToolTip("Open Task History & 6-Clock Timings")
        self._hist_btn.clicked.connect(self._open_history)
        self._mode_btn = self._make_chip("Ask Risky", active=True)
        self._mode_btn.clicked.connect(self._toggle_mode)
        self._look_btn = self._make_chip("Look: OFF")
        self._look_btn.setToolTip("Live Vision (capture a fresh frame per step for visual accuracy)")
        self._look_btn.clicked.connect(self._toggle_look)
        self._stream_on = False
        self._stream_btn = self._make_chip("Stream: OFF")
        self._stream_btn.setToolTip("Live Stream Buffer (1 FPS warm frame in RAM — ~0 ms capture wait, auto-fallback)")
        self._stream_btn.clicked.connect(self._toggle_stream)
        self._ws_on = False
        self._ws_ptt_active = False
        self._last_ws_frame_hash = ""
        self._ws_frame_timer = QTimer(self)
        self._ws_frame_timer.setInterval(1000)
        self._ws_frame_timer.timeout.connect(self._tick_ws_stream_frame)
        self._ws_btn = self._make_chip("WS: OFF")
        self._ws_btn.setToolTip("Gemini 4 Live WebSocket (isolated WS brain + own mic stream; OFF = existing models untouched)")
        self._ws_btn.clicked.connect(self._toggle_ws)
        self._vis_btn = self._make_mini("👁")
        self._vis_btn.setToolTip("Toggle Notch visibility in screenshots")
        self._vis_btn.clicked.connect(self._toggle_capture_visibility)
        gear_btn = self._make_mini("⚙")
        gear_btn.setToolTip("Settings & Quit")
        gear_btn.clicked.connect(self._toggle_settings)
        close_btn = self._make_chip("✕")
        close_btn.clicked.connect(lambda: self.set_state("idle", pinned=False))
        hdr.addWidget(hdr_dot)
        hdr.addWidget(hdr_title)
        hdr.addStretch()
        hdr.addWidget(self._always_btn)
        hdr.addWidget(self._hist_btn)
        hdr.addWidget(self._mode_btn)
        hdr.addWidget(self._look_btn)
        hdr.addWidget(self._stream_btn)
        hdr.addWidget(self._ws_btn)
        hdr.addWidget(self._vis_btn)
        hdr.addWidget(gear_btn)
        hdr.addWidget(close_btn)

        cmd_row = QHBoxLayout()
        self._input = QLineEdit()
        self._input.setPlaceholderText("Type a command or hover/click preview...")
        self._input.setStyleSheet(
            "QLineEdit { background: rgba(255,255,255,0.09); border: 1px solid rgba(255,255,255,0.16); "
            "border-radius: 10px; padding: 5px 9px; color: #f8fafc; font-size: 11.5px; }"
        )
        self._input.returnPressed.connect(self._submit_prompt)
        run_btn = self._make_chip("Run", ok=True)
        run_btn.clicked.connect(self._submit_prompt)
        cmd_row.addWidget(self._input, 1)
        cmd_row.addWidget(run_btn)

        self._hist_label = QLabel(self._format_history())
        self._hist_label.setStyleSheet("color: #cbd5e1; font-size: 10.5px;")

        sw_row = QHBoxLayout()
        sw_lbl = QLabel("Preview:")
        sw_lbl.setStyleSheet("color: #94a3b8; font-size: 10px;")
        sw_row.addWidget(sw_lbl)
        for label, target in [("Idle", "idle"), ("Listen", "listening"), ("Act", "acting"), ("Confirm", "confirm")]:
            b = self._make_mini(label)
            if target == "listening":
                b.clicked.connect(self._start_listening)
            else:
                b.clicked.connect(lambda _=False, t=target: self.set_state(t, pinned=(t != "idle")))
            sw_row.addWidget(b)
        sw_row.addStretch()

        self._settings_open = False
        self._settings_panel = QWidget()
        set_row = QHBoxLayout(self._settings_panel)
        set_row.setContentsMargins(0, 2, 0, 2)
        set_row.setSpacing(8)
        set_lbl = QLabel("Settings:")
        set_lbl.setStyleSheet("color: #94a3b8; font-size: 10.5px;")
        recenter_btn = self._make_mini("Re-center Notch")
        recenter_btn.clicked.connect(self._center_top)
        quit_btn = self._make_chip("Quit ItsYour", danger=True)
        quit_btn.clicked.connect(QApplication.quit)
        set_row.addWidget(set_lbl)
        set_row.addWidget(recenter_btn)
        set_row.addStretch()
        set_row.addWidget(quit_btn)
        self._settings_panel.setVisible(False)

        mode_row = QHBoxLayout()
        mode_lbl = QLabel("Mode:")
        mode_lbl.setStyleSheet("color: #94a3b8; font-size: 10px;")
        mode_row.addWidget(mode_lbl)
        self._mode_pills: dict[str, QPushButton] = {}
        for m_id, m_label in [("dry-run", "Dry-Run"), ("guide", "Guide"), ("background", "Background"), ("drive", "Drive")]:
            mb = self._make_mini(m_label)
            mb.clicked.connect(lambda _=False, mid=m_id: self._select_notch_mode(mid))
            self._mode_pills[m_id] = mb
            mode_row.addWidget(mb)
        mode_row.addStretch()

        exp_col.addLayout(hdr)
        exp_col.addWidget(self._settings_panel)
        exp_col.addLayout(mode_row)
        exp_col.addLayout(cmd_row)
        exp_col.addWidget(self._hist_label)
        exp_col.addLayout(sw_row)

        for w in (self._idle_widget, self._listen_widget, self._act_widget, self._confirm_widget, self._exp_widget):
            self._root_layout.addWidget(w)

        self._reposition_content()

    def _make_chip(self, text: str, active: bool = False, ok: bool = False, danger: bool = False) -> QPushButton:
        btn = QPushButton(text)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        bg = "rgba(255,255,255,0.10)"
        bd = "rgba(255,255,255,0.16)"
        if active:
            bg, bd = "rgba(56,189,248,0.24)", "rgba(56,189,248,0.55)"
        elif ok:
            bg, bd = "rgba(48,209,88,0.24)", "rgba(48,209,88,0.55)"
        elif danger:
            bg, bd = "rgba(255,69,58,0.24)", "rgba(255,69,58,0.55)"
        btn.setStyleSheet(
            f"QPushButton {{ background: {bg}; border: 1px solid {bd}; color: #f8fafc; "
            "border-radius: 10px; padding: 3px 9px; font-size: 10.5px; }}"
            "QPushButton:hover { background: rgba(255,255,255,0.22); }"
        )
        return btn

    def _make_mini(self, text: str) -> QPushButton:
        btn = QPushButton(text)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.08); border: none; color: #e2e8f0; "
            "border-radius: 7px; padding: 2px 7px; font-size: 10px; }"
            "QPushButton:hover { background: rgba(255,255,255,0.18); }"
        )
        return btn

    def _format_history(self) -> str:
        return "\n".join(f"• {item}" for item in self._history[:2])

    def _tick_ws_stream_frame(self) -> None:
        """Push changed Stream RAM frames (~1 FPS) ONLY when WS: ON + Stream: ON + Always: ON."""
        from engine.safety import is_halted

        if not (self._ws_on and self._stream_on and self._always_on_voice) or is_halted():
            return
        try:
            import base64
            import hashlib
            from engine.live_stream import get_latest_frame_b64
            from engine.live_ws import get_live_ws

            ws = get_live_ws()
            if not ws.connected:
                return
            frame_b64 = get_latest_frame_b64(max_age_s=2.5)
            if not frame_b64:
                return
            digest = hashlib.md5(frame_b64.encode("ascii")).hexdigest()
            if digest == self._last_ws_frame_hash:
                return
            self._last_ws_frame_hash = digest
            ws.send_frame_bytes(base64.b64decode(frame_b64))
        except Exception:
            pass

    def _sync_ws_frame_timer(self) -> None:
        if self._ws_on and self._stream_on and self._always_on_voice:
            if not self._ws_frame_timer.isActive():
                self._last_ws_frame_hash = ""
                self._ws_frame_timer.start()
        else:
            self._ws_frame_timer.stop()
            self._last_ws_frame_hash = ""

    def _toggle_always_on(self) -> None:
        self._always_on_voice = not self._always_on_voice
        self._always_btn.setText("Always: ON" if self._always_on_voice else "Always: OFF")
        if self._ws_on:
            # In WebSocket mode, reuse the exact same Always: ON/OFF button to control the WS mic stream
            from engine.live_ws import get_live_ws
            get_live_ws().set_mic_enabled(self._always_on_voice)
            self._listen_text.setText("WS Mic: Listening..." if self._always_on_voice else "WS Mic: OFF")
            if self._always_on_voice:
                get_live_ws().send_screen_snapshot()
                self.set_state("listening", pinned=True)
            elif self._state == "listening":
                self.set_state("idle", pinned=False)
            self._sync_ws_frame_timer()
            return
        if self._always_on_voice:
            self._start_listening()
        else:
            self._stop_listening()

    def _tick_follow_cursor(self) -> None:
        if self._state != "idle" or not self._app_settings.follow_cursor or not self._app_settings.show_buddy:
            return
        try:
            from PySide6.QtGui import QCursor
            pt = QCursor.pos()
            dpr = self._cursor.devicePixelRatioF() or 1.0
            self._cursor.move_to_target(int((pt.x() + 18) * dpr), int((pt.y() + 18) * dpr))
        except Exception:
            pass

    def _toggle_mode(self) -> None:
        self._mode = "auto" if self._mode == "ask" else "ask"
        self._mode_btn.setText("Ask Risky" if self._mode == "ask" else "Auto")

    def _toggle_look(self) -> None:
        self._look_on = not self._look_on
        self._app_settings.live_vision = self._look_on
        self._store.save_settings(self._app_settings)
        self._look_btn.setText("Live: ON" if self._look_on else "Look: OFF")
        self._look_btn.setStyleSheet(
            "QPushButton { background: rgba(56,189,248,0.28); border: 1px solid rgba(56,189,248,0.65); "
            "color: #ffffff; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; font-weight: 600; }"
            if self._look_on
            else "QPushButton { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); "
            "color: #e2e8f0; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; }"
        )

    def _toggle_stream(self) -> None:
        self._stream_on = not self._stream_on
        self._app_settings.stream_vision = self._stream_on
        self._store.save_settings(self._app_settings)
        try:
            from engine.live_stream import start_stream, stop_stream
            if self._stream_on:
                start_stream()
            else:
                stop_stream()
        except Exception:
            self._stream_on = False
            self._app_settings.stream_vision = False
            self._store.save_settings(self._app_settings)
        self._stream_btn.setText("Stream: ON" if self._stream_on else "Stream: OFF")
        self._stream_btn.setStyleSheet(
            "QPushButton { background: rgba(48,209,88,0.28); border: 1px solid rgba(48,209,88,0.70); "
            "color: #ffffff; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; font-weight: 600; }"
            if self._stream_on
            else "QPushButton { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); "
            "color: #e2e8f0; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; }"
        )
        self._sync_ws_frame_timer()

    def _style_ws_btn(self, connected: bool) -> None:
        self._ws_btn.setText("WS: ON" if (connected or self._ws_on) else "WS: OFF")
        self._ws_btn.setStyleSheet(
            "QPushButton { background: rgba(168,85,247,0.34); border: 1px solid rgba(192,132,252,0.85); "
            "color: #ffffff; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; font-weight: 600; }"
            if connected
            else (
                "QPushButton { background: rgba(168,85,247,0.18); border: 1px solid rgba(192,132,252,0.45); "
                "color: #e9d5ff; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; font-weight: 600; }"
                if self._ws_on
                else "QPushButton { background: rgba(255,255,255,0.08); border: 1px solid rgba(255,255,255,0.14); "
                "color: #e2e8f0; border-radius: 8px; padding: 3px 8px; font-size: 10.5px; }"
            )
        )

    def _toggle_ws(self) -> None:
        self._ws_on = not self._ws_on
        self._app_settings.ws_live_enabled = self._ws_on
        self._store.save_settings(self._app_settings)
        self._apply_ws_state()

    def _apply_ws_state(self) -> None:
        from engine.live_ws import get_live_ws
        from engine.safety import clear_halt

        ws = get_live_ws()
        if self._ws_on:
            if ws.running:
                self._style_ws_btn(ws.connected)
                return
            clear_halt()
            # Keep legacy voice/engine strictly OFF while WebSocket mode is active
            self._voice.stop()
            ws.set_mic_enabled(self._always_on_voice)
            self._style_ws_btn(False)
            self._act_label.setText("Starting Gemini 4 Live WS...")
            ws.start(
                api_key=self._store.vault.get("GEMINI_API_KEY") or "",
                thinking_level=getattr(self._app_settings, "ws_thinking_level", "minimal"),
                mode=self._app_settings.mode,
                confirm_risky=self._app_settings.confirm_risky,
                on_status=lambda s: self.sig_ws_status.emit(s),
                on_transcript=lambda r, t: self.sig_ws_transcript.emit(r, t),
                on_error=lambda e: self.sig_ws_error.emit(e),
                on_state=lambda c: self.sig_ws_state.emit(c),
                on_tool=lambda l, m, ok, ms: self.sig_ws_tool.emit(l, m, ok, ms),
                on_turn_done=lambda: self.sig_ws_turn_done.emit(),
            )
        else:
            ws.stop()
            self._style_ws_btn(False)
        self._sync_ws_frame_timer()

    def _on_ws_status(self, msg: str) -> None:
        self._status_text = msg
        self._act_label.setText(msg)

    def _on_ws_state(self, connected: bool) -> None:
        if not connected and not self._ws_on:
            self._style_ws_btn(False)
            return
        self._style_ws_btn(connected)

    def _on_ws_error(self, err: str) -> None:
        self._ws_on = False
        self._ws_ptt_active = False
        self._last_ws_frame_hash = ""
        self._ws_frame_timer = QTimer(self)
        self._ws_frame_timer.setInterval(1000)
        self._ws_frame_timer.timeout.connect(self._tick_ws_stream_frame)
        self._app_settings.ws_live_enabled = False
        self._store.save_settings(self._app_settings)
        self._style_ws_btn(False)
        self._status_text = f"WS off: {err}"
        self._act_label.setText(self._status_text)
        self._listen_text.setText(self._status_text[:48])

    def _ensure_ws_history_record(self, title: str) -> TaskRecord:
        import time
        import uuid

        if self._task_history and self._task_history[0].mode == "ws-live" and self._task_history[0].state == "active":
            return self._task_history[0]
        rec = TaskRecord(
            id=uuid.uuid4().hex,
            title=title[:120],
            state="active",
            started=time.time(),
            mode="ws-live",
        )
        self._task_history.insert(0, rec)
        self._store.save_history(self._task_history)
        return rec

    def _on_ws_transcript(self, role: str, text: str) -> None:
        from engine.safety import is_halted

        if is_halted():
            return
        clean = (text or "").strip()
        if not clean:
            return
        if role == "user":
            self._listen_text.setText(f'WS: "{clean}"')
            self._ensure_ws_history_record(clean)
        else:
            self._act_label.setText(f"WS: {clean[:72]}")
            if self._task_history and self._task_history[0].mode == "ws-live":
                rec = self._task_history[0]
                if not rec.notes:
                    rec.notes.append(clean[:120])
                else:
                    rec.notes[0] = (rec.notes[0] + " " + clean)[:160]
                self._store.save_history(self._task_history)

    def _on_ws_tool(self, line: str, msg: str, ok: bool, act_ms: float) -> None:
        import time
        import uuid
        from engine.safety import is_halted

        if is_halted():
            return

        rec = self._ensure_ws_history_record(line)
        rec.steps.append(StepRecord(id=uuid.uuid4().hex, line=line, text=msg, ok=ok, act=act_ms))
        rec.ended = time.time()
        self._store.save_history(self._task_history)
        if self._history_dlg is not None:
            self._history_dlg.set_tasks(self._task_history)

    def _on_ws_turn_done(self) -> None:
        import time
        from engine.safety import is_halted

        if is_halted():
            return

        if self._task_history and self._task_history[0].mode == "ws-live" and self._task_history[0].state == "active":
            rec = self._task_history[0]
            rec.state = "done"
            rec.ended = time.time()
            self._store.save_history(self._task_history)
            if self._history_dlg is not None:
                self._history_dlg.set_tasks(self._task_history)
        # Push-to-Talk auto-off: only auto-close WS mic when Always: ON is OFF
        if self._ws_on and self._ws_ptt_active and not self._always_on_voice:
            self._ws_ptt_active = False
            try:
                from engine.live_ws import get_live_ws
                get_live_ws().set_mic_enabled(False)
            except Exception:
                pass
            self._listen_text.setText("WS Mic: OFF")
            if self._state == "listening":
                self.set_state("idle", pinned=False)
        elif self._ws_on and self._always_on_voice:
            # Keep the listening overlay visible as long as Always: ON is active
            self._listen_text.setText("WS Mic: Listening...")
            self.set_state("listening", pinned=True)

    def _toggle_capture_visibility(self) -> None:
        self._app_settings.let_model_see_itsyour = not self._app_settings.let_model_see_itsyour
        self._store.save_settings(self._app_settings)
        self._apply_settings(self._app_settings)
        if self._settings_dlg is not None:
            self._settings_dlg.load_from(self._app_settings)

    def _enforce_topmost(self) -> None:
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            if hwnd:
                # HWND_TOPMOST = -1; SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE = 0x0013
                user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0013)
            if hasattr(self, "_cursor") and self._cursor.isVisible():
                chwnd = int(self._cursor.winId())
                if chwnd:
                    user32.SetWindowPos(chwnd, -1, 0, 0, 0, 0, 0x0013)
        except Exception:
            pass

    def _open_history(self) -> None:
        if self._history_dlg is None:
            self._history_dlg = HistoryDialog(self._task_history, None)
            self._history_dlg.replay_requested.connect(self._run_goal_text)
            self._history_dlg.clear_requested.connect(self._clear_history)
        else:
            self._history_dlg.set_tasks(self._task_history)
        self._history_dlg.show()
        self._history_dlg.raise_()
        self._history_dlg.activateWindow()

    def _clear_history(self) -> None:
        self._task_history.clear()
        self._store.save_history(self._task_history)
        if self._history_dlg is not None:
            self._history_dlg.set_tasks(self._task_history)

    def _toggle_settings(self) -> None:
        if self._settings_dlg is None:
            self._settings_dlg = SettingsDialog(self._app_settings, self._store.vault, None)
            self._settings_dlg.settings_changed.connect(self._on_settings_updated)
            self._settings_dlg.quit_requested.connect(QApplication.quit)
        else:
            self._settings_dlg.load_from(self._app_settings)
        self._settings_dlg.show()
        self._settings_dlg.raise_()
        self._settings_dlg.activateWindow()

    def _on_settings_updated(self, new_settings: AppSettings) -> None:
        self._app_settings = new_settings
        self._store.save_settings(new_settings)
        self._apply_settings(new_settings)

    def _select_notch_mode(self, mode_id: str) -> None:
        self._app_settings.mode = mode_id
        self._store.save_settings(self._app_settings)
        self._apply_settings(self._app_settings)
        if self._settings_dlg is not None:
            self._settings_dlg.load_from(self._app_settings)

    def _apply_settings(self, s: AppSettings) -> None:
        durations = {"slow": 620, "normal": 420, "fast": 220}
        self._cursor._anim.setDuration(durations.get(s.cursor_speed, 420))
        self._cursor.apply_display_options(
            show_buddy=bool(s.show_buddy),
            drawing_on=bool(s.drawing_on),
            drawings_visible=bool(s.drawings_visible),
        )
        if not hasattr(self, "_follow_timer"):
            self._follow_timer = QTimer(self)
            self._follow_timer.setInterval(260)
            self._follow_timer.timeout.connect(self._tick_follow_cursor)
        if s.follow_cursor and s.show_buddy:
            self._follow_timer.start()
        else:
            self._follow_timer.stop()
        self._mode = "ask" if s.confirm_risky else "auto"
        self._mode_btn.setText("Ask Risky" if s.confirm_risky else "Auto")
        self._look_on = bool(getattr(s, "live_vision", False))
        self._look_btn.setText("Live: ON" if self._look_on else "Look: OFF")
        self._stream_on = bool(getattr(s, "stream_vision", False))
        self._stream_btn.setText("Stream: ON" if self._stream_on else "Stream: OFF")
        self._ws_on = bool(getattr(s, "ws_live_enabled", False))
        self._apply_ws_state()
        try:
            from engine.live_stream import start_stream, stop_stream
            if self._stream_on:
                start_stream()
            else:
                stop_stream()
        except Exception:
            pass
        if hasattr(self, "_mode_pills"):
            for m_id, btn in self._mode_pills.items():
                active = m_id == s.mode
                if active:
                    btn.setStyleSheet(
                        "QPushButton { background: rgba(56,189,248,0.28); border: 1px solid rgba(56,189,248,0.65); "
                        "color: #ffffff; border-radius: 7px; padding: 2px 8px; font-size: 10px; font-weight: 600; }"
                    )
                else:
                    btn.setStyleSheet(
                        "QPushButton { background: rgba(255,255,255,0.08); border: none; color: #e2e8f0; "
                        "border-radius: 7px; padding: 2px 8px; font-size: 10px; }"
                        "QPushButton:hover { background: rgba(255,255,255,0.18); }"
                    )
        if hasattr(self, "_vis_btn"):
            visible_in_shots = bool(s.let_model_see_itsyour)
            self._vis_btn.setText("👁" if visible_in_shots else "🚫")
            self._vis_btn.setToolTip(
                "Screenshot: Visible (click to hide)" if visible_in_shots else "Screenshot: Hidden (click to show)"
            )
            try:
                import ctypes

                hwnd = int(self.winId())
                if hwnd:
                    # WDA_NONE = 0x0, WDA_EXCLUDEFROMCAPTURE = 0x11
                    ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x0 if visible_in_shots else 0x11)
            except Exception:
                pass
        if hasattr(self, "_hotkeys"):
            self._hotkeys.set_talk_shortcut(s.talk_shortcut)

    def _submit_prompt(self) -> None:
        text = self._input.text().strip()
        if not text:
            return
        self._input.clear()
        if self._ws_on:
            # Strict isolation: while WS: ON, never fall back silently to legacy REST engine
            from engine.live_ws import get_live_ws
            from engine.safety import clear_halt

            clear_halt()
            if get_live_ws().send_text(text, include_screen=True):
                self._status_text = f"WS: {text}"
                self._act_label.setText(self._status_text)
                self._ensure_ws_history_record(text)
                return
            self._status_text = "WS connecting — please retry in a moment"
            self._act_label.setText(self._status_text)
            return
        self._run_goal_text(text)

    def _run_goal_text(self, text: str) -> None:
        import threading
        import time
        import uuid
        from engine.safety import clear_halt

        # Cancel any lingering previous worker so outputs never mix across tasks
        if self._task_running:
            trigger_halt()
        self._run_gen += 1
        self._task_queue.clear()
        clear_halt()

        self._status_text = f"Planning: {text}"
        self._act_label.setText(self._status_text)
        self._listen_text.setText("Listening...")
        self.set_state("acting", pinned=True)

        rec = TaskRecord(
            id=uuid.uuid4().hex,
            title=text,
            state="active",
            started=time.time(),
            mode=self._app_settings.mode,
        )
        self._task_history.insert(0, rec)

        def _ask_confirm_blocking(reason: str) -> bool:
            ev = threading.Event()
            self._confirm_event = ev
            self._confirm_approved = False
            self.sig_brain_confirm.emit(reason)
            ev.wait(timeout=30.0)
            self._confirm_event = None
            return self._confirm_approved

        self._task_running = True
        run_gen = self._run_gen

        def _worker() -> None:
            try:
                summary = run_goal_loop(
                    goal=text,
                    settings=self._app_settings,
                    vault=self._store.vault,
                    on_status=lambda s: self.sig_brain_status.emit(s) if self._run_gen == run_gen else None,
                    on_cursor=lambda x, y: self.sig_brain_cursor.emit(x, y) if self._run_gen == run_gen else None,
                    on_confirm=_ask_confirm_blocking,
                    task_record=rec,
                    on_guide=lambda x, y, lbl: self.sig_brain_guide.emit(x, y, lbl) if self._run_gen == run_gen else None,
                )
                if self._run_gen != run_gen:
                    rec.state = "stopped"
                    rec.ended = time.time()
                    rec.notes.append("Stopped by Esc×2")
                    self._store.save_history(self._task_history)
                    return
                rec.state = "done"
                rec.ended = time.time()
                rec.notes.append(summary)
                self._store.save_history(self._task_history)
                self.sig_brain_done.emit(f"{text} -> {summary}")
            except Exception as exc:
                if self._run_gen != run_gen:
                    return
                rec.state = "stopped"
                rec.ended = time.time()
                rec.notes.append(f"Error: {exc}")
                self._store.save_history(self._task_history)
                self.sig_brain_done.emit(f"{text} -> {str(exc)[:60]}")

        threading.Thread(target=_worker, daemon=True).start()
        if self._always_on_voice and not self._voice.is_recording():
            self._start_listening(keep_state=True)

    def _on_brain_status(self, status: str) -> None:
        self._act_label.setText(status)
        if self._state != "acting":
            self.set_state("acting", pinned=True)

    def _on_brain_confirm(self, reason: str) -> None:
        self._confirm_title.setText(f"⚠ {reason}")
        self.set_state("confirm", pinned=True)

    def _on_brain_done(self, summary: str) -> None:
        from engine.safety import is_halted

        self._task_running = False
        if is_halted():
            self._task_queue.clear()
            self._status_text = ""
            self._act_label.setText("")
            self._listen_text.setText("Listening...")
            stop_tts()
            self._thought_cloud.hide()
            self._cursor.return_to_notch()
            self.set_state("idle", pinned=False)
            return
        self._history.insert(0, summary)
        self._hist_label.setText(self._format_history())

        if self._task_queue:
            next_goal = self._task_queue.pop(0)
            self._act_label.setText(f"Next: {next_goal}")
            self._run_goal_text(next_goal)
            return

        self._act_label.setText(summary)
        will_speak = bool(self._app_settings.speak_replies)
        if will_speak:
            speak_async(summary, on_done=lambda: self.sig_tts_done.emit())
        if self._state != "confirm":
            if self._always_on_voice:
                gen = self._run_gen
                if will_speak:
                    self._cursor.return_to_notch()
                    self._thought_cloud.hide()
                elif self._app_settings.mode == "guide":
                    QTimer.singleShot(
                        3200,
                        lambda: (
                            (
                                self._cursor.return_to_notch(),
                                self._thought_cloud.hide(),
                                self._start_listening() if (self._always_on_voice and not self._voice.is_recording()) else None,
                            )
                            if self._run_gen == gen and not is_halted()
                            else None
                        ),
                    )
                else:
                    self._cursor.return_to_notch()
                    self._thought_cloud.hide()
                    if not self._voice.is_recording():
                        self._start_listening()
            else:
                delay = 3200 if self._app_settings.mode == "guide" else 850
                QTimer.singleShot(delay, self._finish_acting)

    def _reopen_mic_after_tts(self) -> None:
        if self._always_on_voice:
            self._start_listening()

    def _finish_acting(self) -> None:
        self._thought_cloud.hide()
        self._cursor.return_to_notch()
        if self._state == "acting":
            self.set_state("idle", pinned=False)

    def _start_ipc_server(self) -> None:
        import json
        from engine.ui_bridge import UI_IPC_HOST, UI_IPC_PORT

        self._ipc_server = QTcpServer(self)
        self._ipc_server.listen(QHostAddress(UI_IPC_HOST), UI_IPC_PORT)

        def _on_conn() -> None:
            while self._ipc_server.hasPendingConnections():
                sock = self._ipc_server.nextPendingConnection()

                def _read_ready(s=sock) -> None:
                    raw = bytes(s.readAll()).decode("utf-8", errors="ignore")
                    for line in raw.splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            msg = json.loads(line)
                            self._handle_ipc_event(msg)
                        except Exception:
                            pass

                sock.readyRead.connect(_read_ready)
                sock.disconnected.connect(sock.deleteLater)

        self._ipc_server.newConnection.connect(_on_conn)

    def _handle_ipc_event(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "acting":
            text = str(msg.get("text") or "Acting...")
            self._act_label.setText(text)
            self.set_state("acting", pinned=True)
        elif kind == "cursor_move":
            x = int(msg.get("x", self._cursor._sw // 2))
            y = int(msg.get("y", self._cursor._sh // 2))
            self._cursor.move_to_target(x, y)
        elif kind == "finish_acting":
            delay = int(msg.get("delay_ms", 650))
            QTimer.singleShot(delay, self._finish_acting)
        elif kind == "confirm":
            self._confirm_title.setText(f"⚠ {msg.get('text', 'Confirm risky action?')}")
            self.set_state("confirm", pinned=True)
        elif kind == "idle":
            self._cursor.return_to_notch()
            self.set_state("idle", pinned=False)

    def _on_global_kill(self) -> None:
        trigger_halt()
        self._run_gen += 1
        self._task_queue.clear()
        self._task_running = False
        self._always_on_voice = False
        self._ws_ptt_active = False
        self._sync_ws_frame_timer()
        self._always_btn.setText("Always: OFF")
        self._confirm_approved = False
        # Full text & memory reset so the next task never mixes with the stopped one
        self._input.clear()
        self._status_text = ""
        self._act_label.setText("")
        self._listen_text.setText("Listening...")
        self._confirm_title.setText("")
        try:
            from engine.brain import clear_recent_turns
            clear_recent_turns()
        except Exception:
            pass
        try:
            from engine.router import clear_router_memory
            clear_router_memory()
        except Exception:
            pass
        if self._task_history and self._task_history[0].state in ("active", "running"):
            rec = self._task_history[0]
            rec.state = "stopped"
            rec.ended = time.time()
            if not any("Stopped" in n for n in rec.notes):
                rec.notes.append("Stopped by Esc×2 / Stop")
            self._store.save_history(self._task_history)
            if self._history_dlg is not None:
                self._history_dlg.set_tasks(self._task_history)
        if self._confirm_event is not None:
            self._confirm_event.set()
        stop_tts()
        self._voice.stop()
        try:
            from engine.live_ws import get_live_ws
            get_live_ws().set_mic_enabled(False)
            get_live_ws().cancel_audio_and_turn()
        except Exception:
            pass
        self._cursor.clear_guide()
        self._thought_cloud.hide()
        self._cursor.return_to_notch()
        self.set_state("idle", pinned=False)

    def _on_voice_partial(self, text: str) -> None:
        from engine.safety import is_halted

        if is_halted() or not self._voice.is_recording():
            return
        self._listen_text.setText(text)

    def _on_voice_toggle(self) -> None:
        if self._ws_on:
            # Push-to-Talk in WS mode: NEVER flip Always: ON!
            # Auto-turns off after the AI finishes its turn when Always: OFF.
            from engine.live_ws import get_live_ws
            from engine.safety import clear_halt

            ws = get_live_ws()
            if self._always_on_voice:
                # If Always: ON is already active, Right Alt toggles it OFF cleanly
                self._toggle_always_on()
                return
            if self._ws_ptt_active:
                self._ws_ptt_active = False
                ws.set_mic_enabled(False)
                self._listen_text.setText("WS Mic: OFF")
                if self._state == "listening":
                    self.set_state("idle", pinned=False)
            else:
                clear_halt()
                self._ws_ptt_active = True
                ws.set_mic_enabled(True)
                ws.send_screen_snapshot()
                self._listen_text.setText("WS Mic: Listening...")
                self.set_state("listening", pinned=True)
            return
        if self._state == "listening" or self._voice.is_recording():
            self._stop_listening()
        else:
            self._start_listening()

    def _start_listening(self, keep_state: bool = False) -> None:
        from engine.safety import clear_halt

        clear_halt()
        self._listen_text.setText("Listening...")
        if not keep_state:
            self.set_state("listening", pinned=True)
        gem_key = self._store.vault.get("GEMINI_API_KEY") or ""
        gem_model = self._app_settings.model if self._app_settings.provider.lower() == "gemini" and self._app_settings.model else "gemini-3.5-flash-lite"
        self._voice.start_capture(
            mic_name=self._app_settings.microphone_name,
            language=self._app_settings.voice_language,
            whisper_model=self._app_settings.whisper_model,
            stt_model=self._app_settings.stt_model,
            stt_fallback=getattr(self._app_settings, "stt_fallback", "faster-whisper"),
            deepgram_api_key=self._store.vault.get("DEEPGRAM_API_KEY") or "",
            on_partial=lambda t: self.sig_voice_partial.emit(t),
            on_transcript=lambda t: self.sig_voice_done.emit(t),
            on_error=lambda err: self.sig_voice_error.emit(err),
            gemini_api_key=gem_key,
            gemini_model=gem_model,
        )

    def _stop_listening(self) -> None:
        trigger_halt()
        self._always_on_voice = False
        self._ws_ptt_active = False
        self._sync_ws_frame_timer()
        self._always_btn.setText("Always: OFF")
        self._voice.stop()
        stop_tts()
        try:
            from engine.live_ws import get_live_ws
            ws = get_live_ws()
            ws.set_mic_enabled(False)
            ws.cancel_audio_and_turn()
        except Exception:
            pass
        self._input.clear()
        self._status_text = ""
        self._act_label.setText("")
        self._listen_text.setText("Listening...")
        if self._state in ("listening", "acting"):
            self.set_state("idle", pinned=False)

    def _on_voice_transcript(self, text: str) -> None:
        from engine.safety import is_halted

        if is_halted():
            self._listen_text.setText("Listening...")
            return
        clean = (text or "").strip()
        if not clean:
            if self._always_on_voice and not self._voice.is_recording():
                gen = self._run_gen
                QTimer.singleShot(
                    200,
                    lambda: self._start_listening(keep_state=self._task_running)
                    if (self._always_on_voice and self._run_gen == gen and not is_halted())
                    else None,
                )
                return
            self._listen_text.setText("Didn't catch that")
            QTimer.singleShot(800, lambda: self.set_state("idle", pinned=False) if self._state == "listening" else None)
            return
        self._listen_text.setText(f'"{clean}"')
        if self._task_running:
            # Dynamic mid-task interruption (zero hardcoded word lists — works in ANY language!):
            # immediately halt the active task and let the brain handle the user's new intent
            # (stop/cancel, correction like "nahi ye nahi", or urgent command like "minimize").
            trigger_halt()
            self._run_gen += 1
            self._task_queue.clear()
            self._task_running = False
            stop_tts()
            self._thought_cloud.show_thought(f"Interrupting -> {clean}")
            gen = self._run_gen
            QTimer.singleShot(
                90,
                lambda: self._run_goal_text(clean) if self._run_gen == gen else None,
            )
            return
        self._thought_cloud.show_thought(clean)
        self._run_goal_text(clean)

    def _on_voice_error(self, err: str) -> None:
        self._listen_text.setText(f"Mic err: {err[:32]}")
        QTimer.singleShot(1400, lambda: self.set_state("idle", pinned=False) if self._state == "listening" else None)

    def _resolve_confirm(self, approved: bool) -> None:
        self._confirm_approved = approved
        if self._confirm_event is not None:
            self._confirm_event.set()
        self._cursor.clear_guide()
        if approved:
            self._act_label.setText("Confirmed & executing...")
            self.set_state("acting", pinned=True)
        else:
            self._cursor.return_to_notch()
            self.set_state("idle", pinned=False)

    def _run_confirmed(self) -> None:
        self._resolve_confirm(True)

    def _tick_wave(self) -> None:
        frames = ["▂ ▄ ▆ ▄ ▂", "▄ ▆ ▃ ▆ ▄", "▆ ▃ ▂ ▃ ▆", "▃ ▆ ▄ ▆ ▃"]
        self._wave_phase = (self._wave_phase + 1) % len(frames)
        self._wave_label.setText(frames[self._wave_phase])

    def _reposition_content(self) -> None:
        self._content.setGeometry(self._pill_rect())

    def _sync_ui_visibility(self) -> None:
        self._idle_widget.setVisible(self._state == "idle")
        self._listen_widget.setVisible(self._state == "listening")
        self._act_widget.setVisible(self._state == "acting")
        self._confirm_widget.setVisible(self._state == "confirm")
        self._exp_widget.setVisible(self._state == "expanded")
        if self._state == "listening":
            self._wave_timer.start()
        else:
            self._wave_timer.stop()
        if self._state == "acting":
            self._act_dot.start()
        else:
            self._act_dot.stop()

    def set_state(self, new_state: str, pinned: bool = False) -> None:
        self._pinned = pinned
        if new_state == self._state:
            return
        self._state = new_state
        self._sync_ui_visibility()

        tw, th, tr = STATE_RECTS[new_state]
        for anim, target in ((self._anim_w, tw), (self._anim_h, th), (self._anim_r, tr)):
            anim.stop()
            anim.setEndValue(float(target))
            anim.start()

        if new_state == "idle":
            self._cursor.return_to_notch()
        if new_state == "expanded":
            self.activateWindow()

    def _collapse_if_idle(self) -> None:
        if not self._pinned and self._state == "expanded" and not self._input.hasFocus():
            self.set_state("idle", pinned=False)

    def mouseMoveEvent(self, event) -> None:
        inside = self._pill_rect().contains(event.position().toPoint())
        if inside:
            self._leave_timer.stop()
            if self._state == "idle":
                self.set_state("expanded", pinned=False)
        else:
            if self._state == "expanded" and not self._pinned and not self._leave_timer.isActive():
                self._leave_timer.start()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._state == "expanded" and not self._pinned:
            self._leave_timer.start()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self._pill_rect()
        r = self._pill_r

        path = QPainterPath()
        if self._state == "listening":
            path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), r, r)
        else:
            # Top-edge-flush notch with concave outward top "ears" (idle, expanded, acting, confirm)
            x0, y0, w, h = float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height())
            ear = min(12.0, r * 0.6)
            path.moveTo(x0 - ear, y0)
            path.quadTo(x0, y0, x0, y0 + ear)
            path.lineTo(x0, y0 + h - r)
            path.quadTo(x0, y0 + h, x0 + r, y0 + h)
            path.lineTo(x0 + w - r, y0 + h)
            path.quadTo(x0 + w, y0 + h, x0 + w, y0 + h - r)
            path.lineTo(x0 + w, y0 + ear)
            path.quadTo(x0 + w, y0, x0 + w + ear, y0)
            path.closeSubpath()

        # Deep obsidian Liquid Glass gradient
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, QColor(12, 14, 18, 246))
        grad.setColorAt(0.55, QColor(15, 18, 24, 244))
        grad.setColorAt(1.0, QColor(10, 12, 16, 248))
        painter.fillPath(path, grad)

        # Crisp subtle glass rim
        border_color = QColor(255, 204, 77, 175) if self._state == "confirm" else QColor(255, 255, 255, 62)
        painter.setPen(QPen(border_color, 1.15))
        painter.drawPath(path)


def _kill_duplicate_instances() -> None:
    import os
    import psutil

    me = os.getpid()
    parent = os.getppid()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if pid in (me, parent):
                continue
            name = (proc.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "itsyour_ui.py" in cmd:
                proc.kill()
        except Exception:
            pass


def main() -> None:
    _kill_duplicate_instances()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    ui_font = QFont("Segoe UI Variable Text", 10)
    ui_font.setStyleHint(QFont.StyleHint.SansSerif)
    ui_font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(ui_font)
    pill = GlassPill()
    pill.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
