"""7-pane Settings Dialog for ItsYour (matching Kai-0411/itsyours)."""

from __future__ import annotations

import ctypes
import sys
import threading
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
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
from engine.voice import (
    WHISPER_MODELS,
    delete_parakeet_model,
    delete_whisper_model,
    download_parakeet_model,
    download_whisper_model,
    is_parakeet_downloaded,
    is_whisper_downloaded,
    list_whisper_models,
    parakeet_size_mb,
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


CUSTOM_MODEL_SENTINEL = "__custom__"
CUSTOM_MODEL_LABEL = "Custom (type any model ID…)"

MODEL_PRESETS: dict[str, list[tuple[str, str]]] = {
    "Gemini": [
        ("gemini-4-hydrogen", "gemini-4-hydrogen  [Gemini 4 · Fast Agentic · Vision]"),
        ("gemini-4-neon", "gemini-4-neon  [Gemini 4 · Flagship Reasoning · Vision]"),
        ("gemini-4-carbon", "gemini-4-carbon  [Gemini 4 · Frontier · Vision]"),
        ("gemini-3.5-flash-lite", "gemini-3.5-flash-lite  [Fastest · Low Cost · Vision]"),
        ("gemini-3.6-flash", "gemini-3.6-flash  [Fast · Best Agentic]"),
        ("gemini-3.5-flash", "gemini-3.5-flash  [Balanced · Vision]"),
        ("gemini-3.1-pro-preview", "gemini-3.1-pro-preview  [Complex Tasks]"),
        ("gemini-2.5-flash-lite", "gemini-2.5-flash-lite  [Legacy Fastest]"),
        ("gemini-2.5-flash", "gemini-2.5-flash  [Legacy Balanced]"),
        ("gemini-2.5-pro", "gemini-2.5-pro  [Legacy Complex]"),
    ],
    "OpenAI": [
        ("gpt-4o-mini", "gpt-4o-mini  [Fast · Vision · Low Cost]"),
        ("gpt-4o", "gpt-4o  [Strong · Vision]"),
        ("gpt-4.1-nano", "gpt-4.1-nano  [Fastest · Tiny]"),
        ("gpt-4.1-mini", "gpt-4.1-mini  [Fast · Smart]"),
        ("gpt-4.1", "gpt-4.1  [Strong · Flagship]"),
        ("o4-mini", "o4-mini  [Fast Reasoning]"),
        ("o3-mini", "o3-mini  [Reasoning]"),
        ("o3", "o3  [Deep Reasoning]"),
        ("gpt-5-mini", "gpt-5-mini  [Fast · Next-Gen]"),
        ("gpt-5", "gpt-5  [Strong · Next-Gen]"),
        ("gpt-6-luna", "gpt-6-luna  [Paid · OpenAI API Key]"),
    ],
    "Anthropic": [
        ("claude-haiku-5-5", "claude-haiku-5-5  [Fast · Anthropic Key]"),
        ("claude-sonnet-4-5", "claude-sonnet-4-5  [Strong · Balanced]"),
        ("claude-opus-4-5", "claude-opus-4-5  [Strongest · Complex]"),
        ("claude-3-5-haiku-latest", "claude-3-5-haiku-latest  [Legacy Fast]"),
        ("claude-3-5-sonnet-latest", "claude-3-5-sonnet-latest  [Legacy Balanced]"),
        ("claude-3-7-sonnet-latest", "claude-3-7-sonnet-latest  [Legacy Reasoning]"),
    ],
    "OpenRouter": [
        ("google/gemini-3.1-flash-lite", "google/gemini-3.1-flash-lite  [Fast · OpenRouter]"),
        ("google/gemini-2.5-flash", "google/gemini-2.5-flash  [Balanced · OpenRouter]"),
        ("google/gemini-2.5-pro", "google/gemini-2.5-pro  [Strong · OpenRouter]"),
        ("openai/gpt-4o-mini", "openai/gpt-4o-mini  [Fast Vision · OpenRouter]"),
        ("openai/gpt-4o", "openai/gpt-4o  [Strong Vision · OpenRouter]"),
        ("anthropic/claude-haiku-5.5", "anthropic/claude-haiku-5.5  [Fast · OpenRouter]"),
        ("anthropic/claude-sonnet-4.5", "anthropic/claude-sonnet-4.5  [Strong · OpenRouter]"),
        ("deepseek/deepseek-chat:free", "deepseek/deepseek-chat:free  [Free Tier · OpenRouter]"),
        ("deepseek/deepseek-r1:free", "deepseek/deepseek-r1:free  [Free Tier Reasoning]"),
        ("meta-llama/llama-3.3-70b-instruct:free", "llama-3.3-70b-instruct:free  [Free Tier · OpenRouter]"),
        ("qwen/qwen2.5-vl-72b-instruct:free", "qwen2.5-vl-72b-instruct:free  [Free Vision · OpenRouter]"),
    ],
    "NVIDIA": [
        ("meta/llama-3.2-11b-vision-instruct", "meta/llama-3.2-11b-vision-instruct  [Fast Vision · Free Key]"),
        ("meta/llama-3.2-90b-vision-instruct", "meta/llama-3.2-90b-vision-instruct  [Heavy Vision · Free Key]"),
        ("meta/llama-3.3-70b-instruct", "meta/llama-3.3-70b-instruct  [Strong Text · Free Key]"),
        ("qwen/qwen2.5-vl-72b-instruct", "qwen/qwen2.5-vl-72b-instruct  [Strong Vision · Free Key]"),
        ("nvidia/llama-3.1-nemotron-nano-8b-v1", "llama-3.1-nemotron-nano-8b-v1  [Fastest · Free Key]"),
        ("deepseek-ai/deepseek-r1", "deepseek-ai/deepseek-r1  [Reasoning · Free Key]"),
    ],
    "DeepSeek": [
        ("deepseek-flash", "deepseek-flash  [Fast · DeepSeek Key]"),
        ("deepseek-chat", "deepseek-chat  [Balanced · DeepSeek Key]"),
        ("deepseek-reasoner", "deepseek-reasoner  [Reasoning · DeepSeek Key]"),
    ],
    "Ollama": [
        ("qwen2.5vl:7b", "qwen2.5vl:7b  [Free · Local Offline Vision]"),
        ("llama3.2-vision:11b", "llama3.2-vision:11b  [Free · Local Vision]"),
        ("llama3.2:3b", "llama3.2:3b  [Free · Local Offline Fast]"),
        ("qwen2.5:7b", "qwen2.5:7b  [Free · Local Offline]"),
        ("gemma3:4b", "gemma3:4b  [Free · Local Fast]"),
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


def _populate_model_combo(
    combo: QComboBox,
    provider_name: str,
    selected_model: str = "",
    include_auto: bool = False,
) -> None:
    combo.clear()
    presets: list[tuple[str, str]] = []
    if include_auto:
        presets.append(("auto", "auto  [Automatic escalation by provider]"))
    presets.extend(MODEL_PRESETS.get(provider_name, []))
    target = (selected_model or "").strip()
    matched_idx = -1
    for idx, (mid, label) in enumerate(presets):
        combo.addItem(label, mid)
        if mid == target:
            matched_idx = idx
    combo.addItem(CUSTOM_MODEL_LABEL, CUSTOM_MODEL_SENTINEL)
    if matched_idx >= 0:
        combo.setCurrentIndex(matched_idx)
    elif target:
        combo.setCurrentText(target)
    elif presets:
        combo.setCurrentIndex(0)


def _selected_model_id(combo: QComboBox) -> str:
    txt = combo.currentText().strip()
    if txt == CUSTOM_MODEL_LABEL:
        return ""
    idx = combo.findText(txt)
    if idx >= 0:
        data = combo.itemData(idx)
        if data == CUSTOM_MODEL_SENTINEL:
            return ""
        if data:
            return str(data).strip()
    return txt.split("  [", 1)[0].strip()


class SettingsDialog(QDialog):
    """Multi-pane ItsYour settings + Windows DPAPI API key manager."""

    settings_changed = Signal(object)
    keys_changed = Signal()
    quit_requested = Signal()
    _sig_whisper_dl_done = Signal(str, bool, str)

    PANES = ("General", "Voice", "Models", "Safety", "Shortcuts", "Privacy", "Storage", "About")

    def __init__(self, settings: AppSettings, vault: KeyVault, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ItsYour Settings")
        self.resize(720, 540)
        self._settings = settings
        self._vault = vault
        self._loading = False
        self._downloading_models: set[str] = set()
        self._sig_whisper_dl_done.connect(self._on_whisper_download_done)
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
        self.stack.addWidget(self._wrap_scroll(self._build_storage()))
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
            elif self.PANES[row] == "Storage":
                self._refresh_storage_ui()

    # ------------------------------------------------------------------ Panes

    def _build_general(self) -> QWidget:
        w = QWidget()
        form = QFormLayout(w)
        form.setSpacing(10)

        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["dry-run", "background", "drive", "guide"])
        self.mode_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Default / active mode", self.mode_combo)

        self.show_buddy_cb = QCheckBox("Show the companion Notch && Droplet cursor on screen")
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

        self.whisper_combo = QComboBox()
        self.whisper_combo.addItems(list(WHISPER_MODELS))
        self.whisper_combo.currentTextChanged.connect(self._on_whisper_selection_changed)
        self.whisper_status_lbl = QLabel()
        self.whisper_dl_btn = QPushButton("Download")
        self.whisper_dl_btn.setFixedWidth(96)
        self.whisper_dl_btn.clicked.connect(lambda: self._start_whisper_download(self.whisper_combo.currentText()))
        w_row = QHBoxLayout()
        w_row.setContentsMargins(0, 0, 0, 0)
        w_row.setSpacing(8)
        w_row.addWidget(self.whisper_combo, 1)
        w_row.addWidget(self.whisper_status_lbl)
        w_row.addWidget(self.whisper_dl_btn)
        form.addRow("Local Whisper model", w_row)

        dl_note = QLabel("Selecting a model will NOT auto-download. Click Download when needed; downloaded models show Offline ✓.")
        dl_note.setWordWrap(True)
        dl_note.setObjectName("MutedNote")
        form.addRow("", dl_note)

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
        if self.model_combo.lineEdit() is not None:
            self.model_combo.lineEdit().setPlaceholderText("Type any custom model ID…")
        self.model_combo.currentIndexChanged.connect(lambda idx: self._on_model_combo_index(self.model_combo, idx))
        self.model_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Light (Fast) Model", self.model_combo)

        self.strong_model_combo = QComboBox()
        self.strong_model_combo.setEditable(True)
        self.strong_model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if self.strong_model_combo.lineEdit() is not None:
            self.strong_model_combo.lineEdit().setPlaceholderText("Type any custom model ID…")
        self.strong_model_combo.currentIndexChanged.connect(lambda idx: self._on_model_combo_index(self.strong_model_combo, idx))
        self.strong_model_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Strong Model (Dual-Brain)", self.strong_model_combo)

        self.ptt_stt_combo = QComboBox()
        self.ptt_stt_combo.setEditable(True)
        self.ptt_stt_combo.addItems([
            "auto",
            "faster-whisper",
            "parakeet:tdt-0.6b-v2",
            "gemini-live:gemini-live-1",
            "deepgram:nova-3",
            "deepgram:nova-2",
            "gemini:gemini-3.5-flash-lite",
            "openai:gpt-4o-mini-transcribe",
        ])
        self.ptt_stt_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("Push-to-Talk STT", self.ptt_stt_combo)

        self.stt_fallback_combo = QComboBox()
        self.stt_fallback_combo.setEditable(True)
        self.stt_fallback_combo.addItems([
            "none",
            "faster-whisper",
            "parakeet:tdt-0.6b-v2",
            "deepgram:nova-3",
            "gemini:gemini-3.5-flash-lite",
        ])
        self.stt_fallback_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("STT Fallback", self.stt_fallback_combo)

        self.live_provider_edit = QLineEdit()
        self.live_provider_edit.editingFinished.connect(self._emit_settings)
        form.addRow("Live Voice model", self.live_provider_edit)

        self.ws_live_cb = QCheckBox("Enable Gemini 4 Live WebSocket (isolated brain + own mic; auto-installs SDK)")
        self.ws_live_cb.toggled.connect(self._emit_settings)
        form.addRow("Gemini Live WS", self.ws_live_cb)

        self.ws_thinking_combo = QComboBox()
        self.ws_thinking_combo.addItems(["minimal", "low", "medium", "high"])
        self.ws_thinking_combo.currentTextChanged.connect(self._emit_settings)
        form.addRow("WS Thinking Level", self.ws_thinking_combo)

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

    def _build_storage(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        top = QHBoxLayout()
        self.storage_total_lbl = QLabel("Checking downloaded models...")
        self.storage_total_lbl.setStyleSheet("font-weight: 600; font-size: 13px;")
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setFixedWidth(84)
        refresh_btn.clicked.connect(self._refresh_storage_ui)
        top.addWidget(self.storage_total_lbl, 1)
        top.addWidget(refresh_btn)
        lay.addLayout(top)

        sub = QLabel("Offline Whisper speech models stored on your PC. Download only what you need, or delete unused ones to free disk space.")
        sub.setWordWrap(True)
        sub.setObjectName("MutedNote")
        lay.addWidget(sub)

        self._storage_rows_lay = QVBoxLayout()
        self._storage_rows_lay.setSpacing(8)
        lay.addLayout(self._storage_rows_lay)

        chart_title = QLabel("Speech Model Comparison (choose the best for your PC)")
        chart_title.setStyleSheet("font-weight: 600; font-size: 12.5px; margin-top: 8px;")
        lay.addWidget(chart_title)

        table = QTableWidget(6, 6)
        table.setHorizontalHeaderLabels(["Model", "Type", "Speed", "Languages", "Noise / Clarity", "Best For"])
        rows = [
            ("Parakeet TDT v2", "Offline (~482 MB)", "~0.1–0.3s CPU", "English only", "Best in quiet room", "Instant English"),
            ("Whisper small", "Offline (~925 MB)", "~1.5s CPU", "EN, HI, Hinglish, UR", "Good w/ light noise", "Best all-device"),
            ("Whisper large-v3-turbo", "Offline (~1.55 GB)", "~0.4s GPU / ~6s CPU", "EN, HI, Hinglish, UR+", "Best in heavy noise", "GPU + CUDA 12"),
            ("Deepgram nova-3", "Cloud (API key)", "~0.3–0.5s", "EN, HI, Hinglish, UR+", "Best w/ fast speech", "Instant multi-lang"),
            ("Gemini Live / Flash", "Cloud (API key)", "~0.5–1.5s", "EN, HI, Hinglish, UR+", "Good w/ accents", "Zero download"),
            ("Whisper tiny / base", "Offline (75–141 MB)", "~0.4–0.7s CPU", "EN best (HI/UR weak)", "Quiet room only", "Old / low-RAM PC"),
        ]
        for r_i, r_vals in enumerate(rows):
            for c_i, val in enumerate(r_vals):
                it = QTableWidgetItem(val)
                it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                table.setItem(r_i, c_i, it)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        table.setFixedHeight(216)
        table.setStyleSheet(
            "QTableWidget { background: rgba(255,255,255,0.04); border: 1px solid rgba(255,255,255,0.10); "
            "border-radius: 8px; gridline-color: rgba(255,255,255,0.08); color: #e2e8f0; font-size: 11px; }"
            "QHeaderView::section { background: rgba(255,255,255,0.08); color: #cbd5e1; border: none; "
            "padding: 4px 6px; font-weight: 600; font-size: 11px; }"
        )
        lay.addWidget(table)
        lay.addStretch(1)
        return w

    def _on_whisper_selection_changed(self) -> None:
        self._update_whisper_badge()
        self._emit_settings()

    def _update_whisper_badge(self) -> None:
        name = self.whisper_combo.currentText().strip()
        if not name:
            return
        if name in self._downloading_models:
            self.whisper_status_lbl.setText("Downloading…")
            self.whisper_status_lbl.setStyleSheet("color: #38bdf8; font-weight: 600;")
            self.whisper_dl_btn.setEnabled(False)
            self.whisper_dl_btn.setText("Downloading")
        elif is_whisper_downloaded(name):
            self.whisper_status_lbl.setText("Offline ✓")
            self.whisper_status_lbl.setStyleSheet("color: #30d158; font-weight: 600;")
            self.whisper_dl_btn.setEnabled(False)
            self.whisper_dl_btn.setText("Downloaded")
        else:
            self.whisper_status_lbl.setText("Cloud")
            self.whisper_status_lbl.setStyleSheet("color: #facc15; font-weight: 600;")
            self.whisper_dl_btn.setEnabled(True)
            self.whisper_dl_btn.setText("Download")

    def _start_whisper_download(self, model_name: str) -> None:
        target = (model_name or "").strip()
        if not target or target in self._downloading_models or is_whisper_downloaded(target):
            return
        self._downloading_models.add(target)
        self._update_whisper_badge()
        self._refresh_storage_ui()

        def _bg() -> None:
            ok, msg = download_whisper_model(target)
            self._sig_whisper_dl_done.emit(target, ok, msg)

        threading.Thread(target=_bg, daemon=True).start()

    def _on_whisper_download_done(self, model_name: str, ok: bool, msg: str) -> None:
        self._downloading_models.discard(model_name)
        self._update_whisper_badge()
        self._refresh_storage_ui()
        if not ok:
            QMessageBox.warning(self, "Download Failed", msg)

    def _delete_whisper_from_ui(self, model_name: str) -> None:
        reply = QMessageBox.question(
            self,
            "Delete Offline Model",
            f"Delete local Whisper model '{model_name}' from your PC?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        ok, msg = delete_whisper_model(model_name)
        if not ok:
            QMessageBox.warning(self, "Delete Failed", msg)
        self._update_whisper_badge()
        self._refresh_storage_ui()

    def _start_parakeet_download(self) -> None:
        if "parakeet" in self._downloading_models or is_parakeet_downloaded():
            return
        self._downloading_models.add("parakeet")
        self._refresh_storage_ui()

        def _bg() -> None:
            ok, msg = download_parakeet_model()
            self._sig_whisper_dl_done.emit("parakeet", ok, msg)

        threading.Thread(target=_bg, daemon=True).start()

    def _delete_parakeet_from_ui(self) -> None:
        reply = QMessageBox.question(
            self,
            "Delete Offline Model",
            "Delete offline NVIDIA Parakeet TDT 0.6B v2 from your PC?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        ok, msg = delete_parakeet_model()
        if not ok:
            QMessageBox.warning(self, "Delete Failed", msg)
        self._refresh_storage_ui()

    def _refresh_storage_ui(self) -> None:
        while self._storage_rows_lay.count():
            item = self._storage_rows_lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        models = list_whisper_models()
        pk_ok = is_parakeet_downloaded()
        pk_mb = parakeet_size_mb() if pk_ok else 0.0
        total_mb = sum(m["size_mb"] for m in models if m["downloaded"]) + pk_mb
        count = sum(1 for m in models if m["downloaded"]) + (1 if pk_ok else 0)
        total_str = f"{total_mb / 1024.0:.2f} GB" if total_mb >= 1024 else f"{total_mb:.1f} MB"
        self.storage_total_lbl.setText(f"Total Downloaded: {total_str} ({count}/{len(models) + 1} models offline)")

        # NVIDIA Parakeet TDT 0.6B v2 (OsmoDive-style offline English STT)
        pk_row = QFrame()
        pk_row.setStyleSheet("QFrame { background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.10); border-radius: 8px; }")
        pkl = QHBoxLayout(pk_row)
        pkl.setContentsMargins(12, 8, 12, 8)
        pk_name = QLabel("Parakeet TDT 0.6B v2 (English)")
        pk_name.setStyleSheet("border: none; font-weight: 600;")
        if "parakeet" in self._downloading_models:
            pk_stat = QLabel("Downloading…")
            pk_stat.setStyleSheet("border: none; color: #38bdf8; font-weight: 600;")
            pk_btn = QPushButton("Downloading")
            pk_btn.setEnabled(False)
        elif pk_ok:
            pk_stat = QLabel(f"Offline ✓ · {pk_mb:.1f} MB")
            pk_stat.setStyleSheet("border: none; color: #30d158; font-weight: 600;")
            pk_btn = QPushButton("Delete")
            pk_btn.setObjectName("DangerBtn")
            pk_btn.clicked.connect(self._delete_parakeet_from_ui)
        else:
            pk_stat = QLabel("Cloud (not downloaded · ~482 MB)")
            pk_stat.setStyleSheet("border: none; color: #facc15;")
            pk_btn = QPushButton("Download")
            pk_btn.clicked.connect(self._start_parakeet_download)
        pk_btn.setFixedWidth(96)
        pkl.addWidget(pk_name, 1)
        pkl.addWidget(pk_stat)
        pkl.addWidget(pk_btn)
        self._storage_rows_lay.addWidget(pk_row)

        for m in models:
            row_frame = QFrame()
            row_frame.setStyleSheet("QFrame { background: rgba(255,255,255,0.05); border: 1px solid rgba(255,255,255,0.10); border-radius: 8px; }")
            rl = QHBoxLayout(row_frame)
            rl.setContentsMargins(12, 8, 12, 8)
            name = m["name"]
            name_lbl = QLabel(f"Whisper  {name}")
            name_lbl.setStyleSheet("border: none; font-weight: 600;")
            if name in self._downloading_models:
                stat_lbl = QLabel("Downloading…")
                stat_lbl.setStyleSheet("border: none; color: #38bdf8; font-weight: 600;")
                act_btn = QPushButton("Downloading")
                act_btn.setEnabled(False)
            elif m["downloaded"]:
                sz = f"{m['size_mb'] / 1024.0:.2f} GB" if m["size_mb"] >= 1024 else f"{m['size_mb']:.1f} MB"
                stat_lbl = QLabel(f"Offline ✓ · {sz}")
                stat_lbl.setStyleSheet("border: none; color: #30d158; font-weight: 600;")
                act_btn = QPushButton("Delete")
                act_btn.setObjectName("DangerBtn")
                act_btn.clicked.connect(lambda _=False, n=name: self._delete_whisper_from_ui(n))
            else:
                stat_lbl = QLabel("Cloud (not downloaded)")
                stat_lbl.setStyleSheet("border: none; color: #facc15;")
                act_btn = QPushButton("Download")
                act_btn.clicked.connect(lambda _=False, n=name: self._start_whisper_download(n))
            act_btn.setFixedWidth(96)
            rl.addWidget(name_lbl, 1)
            rl.addWidget(stat_lbl)
            rl.addWidget(act_btn)
            self._storage_rows_lay.addWidget(row_frame)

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
            self.whisper_combo.setCurrentText(s.whisper_model or "small")
            idx = self.lang_combo.findData(s.voice_language)
            self.lang_combo.setCurrentIndex(max(0, idx))

            self.brain_url_edit.setText(s.brain_url)
            self.auto_brain_cb.setChecked(s.auto_start_brain)
            self.provider_combo.setCurrentText(s.provider)
            _populate_model_combo(self.model_combo, s.provider, s.model)
            _populate_model_combo(self.strong_model_combo, s.provider, s.strong_model or "auto", include_auto=True)
            self._saved_live_vision = bool(getattr(s, "live_vision", False))
            self._saved_stream_vision = bool(getattr(s, "stream_vision", False))
            self.ws_live_cb.setChecked(bool(getattr(s, "ws_live_enabled", False)))
            self.ws_thinking_combo.setCurrentText(str(getattr(s, "ws_thinking_level", "minimal") or "minimal"))
            self.ptt_stt_combo.setCurrentText(s.stt_model)
            self.stt_fallback_combo.setCurrentText(getattr(s, "stt_fallback", "faster-whisper") or "none")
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
        self._update_whisper_badge()
        self._refresh_storage_ui()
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
            strong_model=_selected_model_id(self.strong_model_combo) or "auto",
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
            ws_live_enabled=self.ws_live_cb.isChecked(),
            ws_thinking_level=self.ws_thinking_combo.currentText().strip() or "minimal",
            cursor_speed=self.cursor_speed_combo.currentText(),
            capture_mode=self.capture_mode_combo.currentData() or "screen",
            private_app=self.private_app_combo.currentText().strip(),
            pointer_tolerance=self.tol_combo.currentText(),
            talk_shortcut=self.talk_shortcut_lbl.text().strip() or "Right Alt",
            voice_local=self.voice_local_cb.isChecked(),
            stt_model=self.ptt_stt_combo.currentText().strip(),
            stt_fallback=self.stt_fallback_combo.currentText().strip() or "none",
            whisper_model=self.whisper_combo.currentText().strip() or "small",
            voice_language=self.lang_combo.currentData() or "",
            speak_replies=self.speak_replies_cb.isChecked(),
            microphone_name=self.mic_combo.currentData() or "",
            memory_enabled=self.memory_enabled_cb.isChecked(),
            memory_text=self.memory_edit.toPlainText(),
        )
        self._settings = s
        self.settings_changed.emit(s)

    def _on_model_combo_index(self, combo: QComboBox, idx: int) -> None:
        if self._loading or idx < 0:
            return
        if combo.itemData(idx) == CUSTOM_MODEL_SENTINEL:
            combo.blockSignals(True)
            combo.setCurrentText("")
            combo.blockSignals(False)
            if combo.lineEdit() is not None:
                combo.lineEdit().setFocus()

    def _on_provider_changed(self, name: str) -> None:
        if self._loading:
            return
        p = provider_for(name)
        self._loading = True
        _populate_model_combo(self.model_combo, name, p.default_model)
        _populate_model_combo(self.strong_model_combo, name, "auto", include_auto=True)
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
