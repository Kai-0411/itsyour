"""7-pane Settings Dialog for ItsYour (matching Kai-0411/itsyours)."""

from __future__ import annotations

import ctypes
import sys
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from engine.screen import list_open_windows
from engine.settings_store import (
    KEY_ACCOUNTS,
    LANGUAGES,
    PROVIDERS,
    AppSettings,
    KeyVault,
    provider_for,
)


def _list_audio_inputs() -> list[str]:
    try:
        import sounddevice as sd

        seen: list[str] = []
        for dev in sd.query_devices():
            if dev.get("max_input_channels", 0) > 0:
                name = str(dev.get("name") or "").strip()
                if name and name not in seen:
                    seen.append(name)
        return seen
    except Exception:
        return []


def _list_running_apps() -> list[str]:
    try:
        wins = list_open_windows(limit=25)
        return sorted({str(w.get("title") or "").strip() for w in wins if w.get("title")}, key=str.lower)
    except Exception:
        return []


MODEL_PRESETS: dict[str, list[tuple[str, str]]] = {
    "Gemini": [
        ("gemini-3.6-flash", "gemini-3.6-flash  [Free/Paid Key · Best Agentic]"),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite  [Free/Paid Key · Fastest]"),
        ("gemini-3.1-pro-preview", "gemini-3.1-pro-preview  [Paid Key · Complex Tasks]"),
        ("gemini-3.5-flash", "gemini-3.5-flash  [Free/Paid Key · Balanced]"),
    ],
    "OpenRouter": [
        ("google/gemini-3.1-flash-lite", "google/gemini-3.1-flash-lite  [OpenRouter Key]"),
        ("anthropic/claude-haiku-5.5", "anthropic/claude-haiku-5.5  [Paid · OpenRouter Key]"),
        ("deepseek/deepseek-chat:free", "deepseek/deepseek-chat:free  [Free Tier · OpenRouter]"),
        ("meta-llama/llama-3.3-70b-instruct:free", "llama-3.3-70b-instruct:free  [Free Tier · OpenRouter]"),
    ],
    "OpenAI": [
        ("gpt-4o-mini", "gpt-4o-mini  [Paid · OpenAI API Key]"),
        ("gpt-4o", "gpt-4o  [Paid · OpenAI API Key]"),
        ("gpt-6-luna", "gpt-6-luna  [Paid · OpenAI API Key]"),
    ],
    "Anthropic": [
        ("claude-haiku-5-5", "claude-haiku-5-5  [Paid · Anthropic Key]"),
        ("claude-sonnet-4-5", "claude-sonnet-4-5  [Paid · Anthropic Key]"),
    ],
    "DeepSeek": [
        ("deepseek-flash", "deepseek-flash  [Paid · DeepSeek Key]"),
        ("deepseek-chat", "deepseek-chat  [Paid · DeepSeek Key]"),
    ],
    "Ollama": [
        ("qwen2.5vl:7b", "qwen2.5vl:7b  [Free · Local Offline Vision]"),
        ("llama3.2:3b", "llama3.2:3b  [Free · Local Offline Fast]"),
        ("qwen2.5:7b", "qwen2.5:7b  [Free · Local Offline]"),
    ],
    "LM Studio": [
        ("default", "default  [Free · Local LM Studio Server]"),
    ],
    "Antigravity MCP": [
        ("mcp-local", "mcp-local  [Uses Active Antigravity Session]"),
    ],
    "AGY CLI": [
        ("agy", "agy  [Subscription CLI · Needs 'agy' Installed]"),
    ],
    "Claude CLI": [
        ("claude", "claude  [Subscription CLI · Needs 'claude' Installed]"),
    ],
}


def _populate_model_combo(combo: QComboBox, provider_name: str, selected_model: str = "") -> None:
    combo.clear()
    presets = MODEL_PRESETS.get(provider_name, [])
    target = (selected_model or "").strip()
    matched_idx = -1
    for idx, (mid, label) in enumerate(presets):
        combo.addItem(label, mid)
        if mid == target:
            matched_idx = idx
    if matched_idx >= 0:
        combo.setCurrentIndex(matched_idx)
    elif target:
        combo.setCurrentText(target)
    elif presets:
        combo.setCurrentIndex(0)


def _selected_model_id(combo: QComboBox) -> str:
    txt = combo.currentText().strip()
    idx = combo.findText(txt)
    if idx >= 0:
        data = combo.itemData(idx)
        if data:
            return str(data).strip()
    return txt.split("  [", 1)[0].strip()


class SettingsDialog(QDialog):
    """Multi-pane ItsYour settings + Windows DPAPI API key manager."""

    settings_changed = Signal(object)
    keys_changed = Signal()
    quit_requested = Signal()

    PANES = ("General", "Voice", "Models", "Safety", "Shortcuts", "Privacy", "About")

    def __init__(self, settings: AppSettings, vault: KeyVault, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ItsYour Settings")
        self.resize(700, 520)
        self._settings = settings
        self._vault = vault
        self._loading = False
        self._build_ui()
        self._apply_theme()
        self.load_from(settings)

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar = QListWidget()
        self.sidebar.setFixedWidth(168)
        self.sidebar.setObjectName("Sidebar")
        for pane in self.PANES:
            self.sidebar.addItem(QListWidgetItem(pane))
        root.addWidget(self.sidebar)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(20, 16, 20, 16)
        right_lay.setSpacing(12)

        self.pane_title = QLabel("General")
        self.pane_title.setObjectName("PaneTitle")
        right_lay.addWidget(self.pane_title)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._wrap_scroll(self._build_general()))
        self.stack.addWidget(self._wrap_scroll(self._build_voice()))
        self.stack.addWidget(self._wrap_scroll(self._build_models()))
        self.stack.addWidget(self._wrap_scroll(self._build_safety()))
        self.stack.addWidget(self._wrap_scroll(self._build_shortcuts()))
        self.stack.addWidget(self._wrap_scroll(self._build_privacy()))
        self.stack.addWidget(self._wrap_scroll(self._build_about()))
        right_lay.addWidget(self.stack, 1)

        btn_row = QHBoxLayout()
        quit_btn = QPushButton("Quit ItsYour")
        quit_btn.setObjectName("DangerBtn")
        quit_btn.clicked.connect(self._on_quit)
        btn_row.addWidget(quit_btn)
        btn_row.addStretch(1)
        close_btn = QPushButton("Done")
        close_btn.setObjectName("PrimaryBtn")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        right_lay.addLayout(btn_row)
        root.addWidget(right, 1)

        self.sidebar.currentRowChanged.connect(self._on_pane_changed)
        self.sidebar.setCurrentRow(0)

    def _on_quit(self) -> None:
        self.accept()
        self.quit_requested.emit()

    @staticmethod
    def _wrap_scroll(widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(widget)
        return scroll

    def _on_pane_changed(self, row: int) -> None:
        if 0 <= row < len(self.PANES):
            self.pane_title.setText(self.PANES[row])
            self.stack.setCurrentIndex(row)
            if self.PANES[row] == "Privacy":
                self._refresh_apps_and_perms()
            elif self.PANES[row] == "Voice":
                self._refresh_mics()
            elif self.PANES[row] == "Models":
                self._refresh_key_status()

    # ------------------------------------------------------------------ Panes

    def _build_general(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["dry-run", "background", "drive", "guide"])
        self.mode_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Default / active mode", self.mode_combo)

        self.show_buddy_cb = QCheckBox("Show the companion Notch & Droplet cursor on screen")
        self.show_buddy_cb.toggled.connect(self._emit_settings)
        form.addRow("Companion", self.show_buddy_cb)

        self.follow_cursor_cb = QCheckBox("Follow my cursor when idle")
        self.follow_cursor_cb.toggled.connect(self._emit_settings)
        form.addRow("", self.follow_cursor_cb)

        self.drawing_on_cb = QCheckBox("Let ItsYour draw droplet trails, highlights and arrows")
        self.drawing_on_cb.toggled.connect(self._emit_settings)
        form.addRow("Drawings", self.drawing_on_cb)

        self.drawings_visible_cb = QCheckBox("Let the model see its own drawings in frames")
        self.drawings_visible_cb.toggled.connect(self._emit_settings)
        form.addRow("", self.drawings_visible_cb)

        self.cursor_speed_combo = QComboBox()
        self.cursor_speed_combo.addItems(["slow", "normal", "fast"])
        self.cursor_speed_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Pointer flight speed", self.cursor_speed_combo)
        return w

    def _build_voice(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.mic_combo = QComboBox()
        self.mic_combo.currentIndexChanged.connect(self._emit_settings)
        form.addRow("Microphone", self.mic_combo)

        self.voice_local_cb = QCheckBox("Voice stays local (on-device STT)")
        self.voice_local_cb.toggled.connect(self._emit_settings)
        form.addRow("Speech-to-text", self.voice_local_cb)

        self.lang_combo = QComboBox()
        for code, label in LANGUAGES:
            self.lang_combo.addItem(label, code)
        self.lang_combo.currentIndexChanged.connect(self._emit_settings)
        form.addRow("Spoken language", self.lang_combo)

        self.speak_replies_cb = QCheckBox("Read replies aloud")
        self.speak_replies_cb.toggled.connect(self._emit_settings)
        form.addRow("Spoken replies", self.speak_replies_cb)

        note = QLabel("Press Right Alt (or click Mic in the Notch) to toggle listening.")
        note.setWordWrap(True)
        note.setObjectName("MutedNote")
        form.addRow(note)
        return w

    def _build_models(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.brain_url_edit = QLineEdit()
        self.brain_url_edit.editingFinished.connect(self._emit_settings)
        form.addRow("Brain WebSocket URL", self.brain_url_edit)

        self.auto_brain_cb = QCheckBox("Auto-connect to local Antigravity MCP server")
        self.auto_brain_cb.toggled.connect(self._emit_settings)
        form.addRow("Auto-start brain", self.auto_brain_cb)

        self.provider_combo = QComboBox()
        for p in PROVIDERS:
            self.provider_combo.addItem(p.name)
        self.provider_combo.currentTextChanged.connect(self._on_provider_changed)
        form.addRow("Provider", self.provider_combo)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Light (Fast) Model", self.model_combo)

        self.strong_model_combo = QComboBox()
        self.strong_model_combo.setEditable(True)
        self.strong_model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.strong_model_combo.addItems([
            "auto",
            "gemini-3.5-flash",
            "gemini-3.5-pro",
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "google/gemini-2.5-flash",
            "gpt-4o",
            "claude-sonnet-4-5",
            "sonnet",
        ])
        self.strong_model_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Strong Model (Dual-Brain)", self.strong_model_combo)

        self.ptt_stt_combo = QComboBox()
        self.ptt_stt_combo.setEditable(True)
        self.ptt_stt_combo.addItems(["auto", "faster-whisper", "gemini:gemini-3.5-flash-lite", "openai:gpt-4o-mini-transcribe"])
        self.ptt_stt_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Push-to-Talk STT", self.ptt_stt_combo)

        self.live_provider_edit = QLineEdit()
        self.live_provider_edit.editingFinished.connect(self._emit_settings)
        form.addRow("Live Voice model", self.live_provider_edit)

        self.decider_combo = QComboBox()
        self.decider_combo.setEditable(True)
        self.decider_combo.addItems(["local", "gemini:gemini-decision-2", "openai:gpt-6-luna"])
        self.decider_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Decider (safety/checks)", self.decider_combo)

        self.provider_hint_lbl = QLabel()
        self.provider_hint_lbl.setWordWrap(True)
        self.provider_hint_lbl.setObjectName("MutedNote")
        form.addRow("", self.provider_hint_lbl)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        form.addRow(sep)

        self.key_account_combo = QComboBox()
        self.key_account_combo.addItems(list(KEY_ACCOUNTS))
        self.key_account_combo.currentTextChanged.connect(self._refresh_key_status)
        form.addRow("API Key Account", self.key_account_combo)

        self.key_status_lbl = QLabel()
        form.addRow("Status", self.key_status_lbl)

        key_entry_row = QHBoxLayout()
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText("Paste API key (encrypted with Windows DPAPI)")
        key_entry_row.addWidget(self.key_input, 1)
        save_key_btn = QPushButton("Save Key")
        save_key_btn.setObjectName("PrimaryBtn")
        save_key_btn.clicked.connect(self._save_key)
        key_entry_row.addWidget(save_key_btn)
        clear_key_btn = QPushButton("Clear")
        clear_key_btn.clicked.connect(self._clear_key)
        key_entry_row.addWidget(clear_key_btn)
        form.addRow("Key value", key_entry_row)

        sec_note = QLabel(
            "API keys are encrypted via Windows DPAPI for your Windows account — never written to config files or logs."
        )
        sec_note.setWordWrap(True)
        sec_note.setObjectName("MutedNote")
        form.addRow(sec_note)
        return w

    def _build_safety(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.confirm_combo = QComboBox()
        self.confirm_combo.addItems(["strict", "balanced", "light"])
        self.confirm_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Confirmations", self.confirm_combo)

        self.confirm_risky_cb = QCheckBox("Ask before sending, deleting, paying or entering credentials")
        self.confirm_risky_cb.toggled.connect(self._emit_settings)
        form.addRow("", self.confirm_risky_cb)

        self.countdown_spin = QSpinBox()
        self.countdown_spin.setRange(1, 10)
        self.countdown_spin.setSuffix(" s")
        self.countdown_spin.valueChanged.connect(self._emit_settings)
        form.addRow("Pill countdown", self.countdown_spin)

        self.drive_consent_cb = QCheckBox("Allow Drive mode (real mouse & keyboard automation)")
        self.drive_consent_cb.toggled.connect(self._emit_settings)
        form.addRow("Drive consent", self.drive_consent_cb)

        self.tol_combo = QComboBox()
        self.tol_combo.addItems(["strict", "standard", "relaxed"])
        self.tol_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Pointer tolerance", self.tol_combo)

        stop_lbl = QLabel("Esc twice within 450 ms (global listener, always on). Password fields & UAC screens remain protected.")
        stop_lbl.setWordWrap(True)
        stop_lbl.setObjectName("MutedNote")
        form.addRow("Kill switch", stop_lbl)
        return w

    def _build_shortcuts(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.talk_shortcut_edit = QKeySequenceEdit()
        self.talk_shortcut_edit.setMaximumSequenceLength(1)
        self.talk_shortcut_edit.keySequenceChanged.connect(self._on_key_seq_changed)
        form.addRow("Press any shortcut", self.talk_shortcut_edit)

        self.talk_shortcut_lbl = QLineEdit()
        self.talk_shortcut_lbl.setReadOnly(True)
        form.addRow("Active shortcut", self.talk_shortcut_lbl)

        preset_row = QHBoxLayout()
        for label in ("Right Alt", "Ctrl+Shift+Space", "Alt+Space", "F9"):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, s=label: self._set_shortcut_text(s))
            preset_row.addWidget(b)
        form.addRow("Quick presets", preset_row)

        form.addRow("Stop everything", QLabel("Esc Esc (always active)"))
        form.addRow("Expand Notch", QLabel("Hover top-center Notch"))
        return w

    def _build_privacy(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.capture_mode_combo = QComboBox()
        self.capture_mode_combo.addItem("UI Automation First (No screenshots)", "screen")
        self.capture_mode_combo.addItem("Private mode: one app", "app")
        self.capture_mode_combo.currentIndexChanged.connect(self._emit_settings)
        form.addRow("Share", self.capture_mode_combo)

        self.private_app_combo = QComboBox()
        self.private_app_combo.setEditable(True)
        self.private_app_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Target app (Private)", self.private_app_combo)

        self.see_itsyour_cb = QCheckBox("Show ItsYour in on-demand screenshots")
        self.see_itsyour_cb.toggled.connect(self._emit_settings)
        form.addRow("Capture filter", self.see_itsyour_cb)

        self.memory_enabled_cb = QCheckBox("Keep local in-memory context (last 8 actions)")
        self.memory_enabled_cb.toggled.connect(self._emit_settings)
        form.addRow("Memory", self.memory_enabled_cb)

        self.memory_edit = QPlainTextEdit()
        self.memory_edit.setMaximumHeight(85)
        self.memory_edit.setPlaceholderText("Optional notes/preferences for the agent...")
        self.memory_edit.textChanged.connect(self._emit_settings)
        form.addRow("Notes", self.memory_edit)

        self.perm_lbl = QLabel()
        self.perm_lbl.setWordWrap(True)
        self.perm_lbl.setObjectName("MutedNote")
        form.addRow("Permissions", self.perm_lbl)
        return w

    def _build_about(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(8)
        title = QLabel("ItsYour — Windows AI Notch & Antigravity MCP")
        title.setStyleSheet("font-size: 14px; font-weight: 600;")
        desc = QLabel(
            "Combines UI-Automation-first speed, Zero-AI local routing, NotchNook-style Liquid Glass UI, "
            "Droplet Trail cursor, DPAPI key storage, and Antigravity MCP tools."
        )
        desc.setWordWrap(True)
        desc.setObjectName("MutedNote")
        lay.addWidget(title)
        lay.addWidget(desc)
        lay.addStretch(1)
        return w

    # ------------------------------------------------------------------ Sync

    def load_from(self, s: AppSettings) -> None:
        self._loading = True
        try:
            self.mode_combo.setCurrentText(s.mode)
            self.show_buddy_cb.setChecked(s.show_buddy)
            self.follow_cursor_cb.setChecked(s.follow_cursor)
            self.drawing_on_cb.setChecked(s.drawing_on)
            self.drawings_visible_cb.setChecked(s.drawings_visible)
            self.cursor_speed_combo.setCurrentText(s.cursor_speed)

            self.voice_local_cb.setChecked(s.voice_local)
            self.speak_replies_cb.setChecked(s.speak_replies)
            idx = self.lang_combo.findData(s.voice_language)
            self.lang_combo.setCurrentIndex(max(0, idx))

            self.brain_url_edit.setText(s.brain_url)
            self.auto_brain_cb.setChecked(s.auto_start_brain)
            self.provider_combo.setCurrentText(s.provider)
            _populate_model_combo(self.model_combo, s.provider, s.model)
            self.strong_model_combo.setCurrentText(s.strong_model or "auto")
            self._saved_live_vision = bool(getattr(s, "live_vision", False))
            self._saved_stream_vision = bool(getattr(s, "stream_vision", False))
            self.ptt_stt_combo.setCurrentText(s.stt_model)
            self.live_provider_edit.setText(s.live_provider)
            self.decider_combo.setCurrentText(s.decider)
            self.provider_hint_lbl.setText(provider_for(s.provider).key_hint)

            self.confirm_combo.setCurrentText(s.confirm_level)
            self.confirm_risky_cb.setChecked(s.confirm_risky)
            self.countdown_spin.setValue(s.countdown)
            self.drive_consent_cb.setChecked(s.drive_consent)
            self.tol_combo.setCurrentText(s.pointer_tolerance)

            self.talk_shortcut_lbl.setText(s.talk_shortcut)
            self.talk_shortcut_edit.blockSignals(True)
            self.talk_shortcut_edit.setKeySequence(s.talk_shortcut if s.talk_shortcut != "Right Alt" else "")
            self.talk_shortcut_edit.blockSignals(False)

            c_idx = self.capture_mode_combo.findData(s.capture_mode)
            self.capture_mode_combo.setCurrentIndex(max(0, c_idx))
            self.private_app_combo.setCurrentText(s.private_app)
            self.see_itsyour_cb.setChecked(s.let_model_see_itsyour)
            self.memory_enabled_cb.setChecked(s.memory_enabled)
            self.memory_edit.setPlainText(s.memory_text)
        finally:
            self._loading = False
        self._refresh_key_status()

    def _emit_settings(self) -> None:
        if self._loading:
            return
        s = AppSettings(
            mode=self.mode_combo.currentText(),
            brain_url=self.brain_url_edit.text().strip(),
            auto_start_brain=self.auto_brain_cb.isChecked(),
            provider=self.provider_combo.currentText(),
            model=_selected_model_id(self.model_combo),
            strong_model=self.strong_model_combo.currentText().strip() or "auto",
            live_provider=self.live_provider_edit.text().strip(),
            decider=self.decider_combo.currentText().strip(),
            drive_consent=self.drive_consent_cb.isChecked(),
            confirm_risky=self.confirm_risky_cb.isChecked(),
            confirm_level=self.confirm_combo.currentText(),
            countdown=self.countdown_spin.value(),
            show_buddy=self.show_buddy_cb.isChecked(),
            follow_cursor=self.follow_cursor_cb.isChecked(),
            drawing_on=self.drawing_on_cb.isChecked(),
            drawings_visible=self.drawings_visible_cb.isChecked(),
            let_model_see_itsyour=self.see_itsyour_cb.isChecked(),
            live_vision=bool(getattr(self, "_saved_live_vision", False)),
            stream_vision=bool(getattr(self, "_saved_stream_vision", False)),
            cursor_speed=self.cursor_speed_combo.currentText(),
            capture_mode=self.capture_mode_combo.currentData() or "screen",
            private_app=self.private_app_combo.currentText().strip(),
            pointer_tolerance=self.tol_combo.currentText(),
            talk_shortcut=self.talk_shortcut_lbl.text().strip() or "Right Alt",
            voice_local=self.voice_local_cb.isChecked(),
            stt_model=self.ptt_stt_combo.currentText().strip(),
            voice_language=self.lang_combo.currentData() or "",
            speak_replies=self.speak_replies_cb.isChecked(),
            microphone_name=self.mic_combo.currentData() or "",
            memory_enabled=self.memory_enabled_cb.isChecked(),
            memory_text=self.memory_edit.toPlainText(),
        )
        self._settings = s
        self.settings_changed.emit(s)

    def _on_provider_changed(self, name: str) -> None:
        if self._loading:
            return
        p = provider_for(name)
        self._loading = True
        _populate_model_combo(self.model_combo, name, p.default_model)
        self.provider_hint_lbl.setText(p.key_hint)
        if p.key_account:
            self.key_account_combo.setCurrentText(p.key_account)
        self._loading = False
        self._refresh_key_status()
        self._emit_settings()

    def _refresh_key_status(self) -> None:
        acc = self.key_account_combo.currentText()
        self.key_status_lbl.setText("Saved (DPAPI / env)" if self._vault.has(acc) else "Not set")

    def _save_key(self) -> None:
        acc = self.key_account_combo.currentText()
        val = self.key_input.text().strip()
        if not val:
            return
        self._vault.set(acc, val)
        self.key_input.clear()
        self._refresh_key_status()
        self.keys_changed.emit()

    def _clear_key(self) -> None:
        acc = self.key_account_combo.currentText()
        self._vault.delete(acc)
        self._refresh_key_status()
        self.keys_changed.emit()

    def _on_key_seq_changed(self, seq) -> None:
        text = seq.toString().strip()
        if text:
            self.talk_shortcut_lbl.setText(text)
            self._emit_settings()

    def _set_shortcut_text(self, shortcut: str) -> None:
        self.talk_shortcut_lbl.setText(shortcut)
        self.talk_shortcut_edit.blockSignals(True)
        self.talk_shortcut_edit.setKeySequence("" if shortcut == "Right Alt" else shortcut)
        self.talk_shortcut_edit.blockSignals(False)
        self._emit_settings()

    def _refresh_mics(self) -> None:
        prev = self.mic_combo.currentData() or self._settings.microphone_name
        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        self.mic_combo.addItem("System default", "")
        for name in _list_audio_inputs():
            self.mic_combo.addItem(name, name)
        idx = self.mic_combo.findData(prev)
        self.mic_combo.setCurrentIndex(max(0, idx))
        self.mic_combo.blockSignals(False)

    def _refresh_apps_and_perms(self) -> None:
        prev = self.private_app_combo.currentText() or self._settings.private_app
        self.private_app_combo.blockSignals(True)
        self.private_app_combo.clear()
        for app in _list_running_apps():
            self.private_app_combo.addItem(app)
        if prev:
            self.private_app_combo.setCurrentText(prev)
        self.private_app_combo.blockSignals(False)

        admin = False
        if sys.platform == "win32":
            try:
                admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
            except Exception:
                admin = False
        mics = _list_audio_inputs()
        self.perm_lbl.setText(
            f"Screen capture (mss): ok  |  UI Automation: ok  |  "
            f"Microphone: {'ok' if mics else 'system default'}  |  "
            f"Privilege: {'Administrator' if admin else 'Standard user (UAC protected)'}"
        )

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QDialog { background: #11141c; color: #f1f5f9; }
            QListWidget#Sidebar {
                background: #0b0d13;
                border: none;
                border-right: 1px solid rgba(255,255,255,0.10);
                padding: 10px 8px;
                color: #cbd5e1;
                outline: 0;
            }
            QListWidget#Sidebar::item { padding: 8px 10px; border-radius: 7px; }
            QListWidget#Sidebar::item:selected {
                background: #0ea5e9;
                color: #ffffff;
                font-weight: 600;
            }
            QLabel { color: #e2e8f0; font-size: 12.5px; }
            QLabel#PaneTitle { font-size: 16px; font-weight: 600; color: #f8fafc; }
            QLabel#MutedNote { color: #94a3b8; font-size: 11.5px; }
            QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
                background: #1a1f2b;
                color: #f8fafc;
                border: 1px solid rgba(255,255,255,0.14);
                border-radius: 6px;
                padding: 5px 8px;
            }
            QCheckBox { color: #e2e8f0; spacing: 8px; }
            QPushButton {
                background: rgba(255,255,255,0.09);
                color: #f1f5f9;
                border: 1px solid rgba(255,255,255,0.14);
                border-radius: 7px;
                padding: 6px 12px;
            }
            QPushButton:hover { background: rgba(255,255,255,0.16); }
            QPushButton#PrimaryBtn {
                background: #0ea5e9;
                color: #ffffff;
                border: none;
                font-weight: 600;
            }
            QPushButton#DangerBtn {
                background: rgba(255, 69, 58, 0.20);
                border-color: rgba(255, 69, 58, 0.50);
                color: #fecaca;
            }
            """
        )
