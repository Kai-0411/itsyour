"""Windows persistent settings and DPAPI API-key vault for ItsYour."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
import uuid


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    vendor: str
    key_account: str | None
    default_model: str
    key_hint: str


PROVIDERS: tuple[ProviderSpec, ...] = (
    ProviderSpec("Antigravity MCP", "antigravity", None, "mcp-local", "Uses your active Antigravity session (no extra key needed)"),
    ProviderSpec("AGY CLI", "agy_cli", None, "agy", "Runs via Antigravity CLI ('agy') if installed & signed in"),
    ProviderSpec("Claude CLI", "claude_cli", None, "claude", "Runs via Claude Code CLI ('claude -p') if installed & signed in"),
    ProviderSpec("Gemini", "gemini", "GEMINI_API_KEY", "gemini-3.5-flash-lite", "aistudio.google.com/apikey"),
    ProviderSpec("OpenRouter", "openrouter", "OPENROUTER_API_KEY", "google/gemini-3.1-flash-lite", "openrouter.ai/keys"),
    ProviderSpec("NVIDIA", "nvidia", "NVIDIA_API_KEY", "meta/llama-3.2-11b-vision-instruct", "build.nvidia.com (free API key)"),
    ProviderSpec("OpenAI", "openai", "OPENAI_API_KEY", "gpt-6-luna", "platform.openai.com/api-keys"),
    ProviderSpec("Anthropic", "anthropic", "ANTHROPIC_API_KEY", "claude-haiku-5-5", "console.anthropic.com/settings/keys"),
    ProviderSpec("DeepSeek", "deepseek", "DEEPSEEK_API_KEY", "deepseek-flash", "platform.deepseek.com/api_keys"),
    ProviderSpec("Ollama", "ollama", None, "qwen2.5vl:7b", "Runs locally with Ollama, no key needed"),
    ProviderSpec("LM Studio", "lmstudio", None, "default", "Runs locally with LM Studio, no key needed"),
)

KEY_ACCOUNTS: tuple[str, ...] = tuple(
    dict.fromkeys([p.key_account for p in PROVIDERS if p.key_account] + ["AI_GATEWAY_API_KEY", "DEEPGRAM_API_KEY"])
)

LANGUAGES: tuple[tuple[str, str], ...] = (
    ("", "Auto-detect"),
    ("en", "English"),
    ("hinglish", "Hinglish"),
    ("hi", "Hindi"),
    ("ur", "Urdu"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("ja", "Japanese"),
)


def provider_for(name: str) -> ProviderSpec:
    low = (name or "").strip().lower()
    for p in PROVIDERS:
        if p.name.lower() == low or p.vendor.lower() == low:
            return p
    return PROVIDERS[0]


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ItsYours"


CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def dpapi_encrypt(plaintext: bytes) -> bytes:
    if sys.platform != "win32":
        return base64.b64encode(plaintext)
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_byte * len(plaintext)).from_buffer_copy(plaintext) if plaintext else (ctypes.c_byte * 1)()
    in_blob = _DATA_BLOB(len(plaintext), buf)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "ItsYours API Keys",
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_decrypt(ciphertext: bytes) -> bytes:
    if sys.platform != "win32":
        return base64.b64decode(ciphertext)
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = (ctypes.c_byte * len(ciphertext)).from_buffer_copy(ciphertext) if ciphertext else (ctypes.c_byte * 1)()
    in_blob = _DATA_BLOB(len(ciphertext), buf)
    out_blob = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(out_blob),
    )
    if not ok:
        raise OSError(ctypes.get_last_error(), "CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class KeyVault:
    """Encrypted API key store backed by Windows DPAPI."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _read_all(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            raw = self.path.read_bytes()
            decoded = json.loads(dpapi_decrypt(raw).decode("utf-8"))
            if isinstance(decoded, dict):
                return {str(k): str(v) for k, v in decoded.items() if isinstance(v, str) and v}
        except Exception:
            return {}
        return {}

    def _write_all(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, sort_keys=True).encode("utf-8")
        encrypted = dpapi_encrypt(payload)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(encrypted)
        tmp.replace(self.path)

    def get(self, account: str) -> str | None:
        val = self._read_all().get(account)
        if val:
            return val
        env_val = os.environ.get(account)
        return env_val.strip() if env_val and env_val.strip() else None

    def has(self, account: str) -> bool:
        return bool(self.get(account))

    def set(self, account: str, secret: str) -> None:
        cleaned = secret.strip()
        if not cleaned:
            raise ValueError("API key cannot be empty")
        data = self._read_all()
        data[account] = cleaned
        self._write_all(data)

    def delete(self, account: str) -> None:
        data = self._read_all()
        if account in data:
            del data[account]
            self._write_all(data)


@dataclass
class AppSettings:
    mode: str = "dry-run"  # dry-run | background | drive | guide
    brain_url: str = "ws://127.0.0.1:8765/v1/session"
    auto_start_brain: bool = True
    provider: str = "Antigravity MCP"
    model: str = "mcp-local"
    strong_model: str = "auto"  # auto | custom model id for Dual-Brain escalation
    live_provider: str = "gemini-live:gemini-live-1"
    decider: str = "local"
    drive_consent: bool = False
    confirm_risky: bool = True
    confirm_level: str = "balanced"  # strict | balanced | light
    countdown: int = 10
    show_buddy: bool = True
    follow_cursor: bool = False
    drawing_on: bool = True
    drawings_visible: bool = False
    let_model_see_itsyour: bool = False
    live_vision: bool = False
    stream_vision: bool = False  # isolated 1 FPS pre-captured live stream buffer (toggleable)
    ws_live_enabled: bool = False  # isolated Gemini 4 Live WebSocket mode (toggleable)
    ws_thinking_level: str = "minimal"  # minimal | low | medium | high
    cursor_speed: str = "normal"  # slow | normal | fast
    capture_mode: str = "screen"  # screen | app
    private_app: str = ""
    pointer_tolerance: str = "standard"  # strict | standard | relaxed
    talk_shortcut: str = "Right Alt"
    stop_shortcut: str = "Esc Esc"
    voice_local: bool = True
    stt_model: str = "auto"
    stt_fallback: str = "faster-whisper"  # none | faster-whisper | parakeet:tdt-0.6b-v2 | deepgram:nova-3 | gemini:gemini-3.5-flash-lite
    whisper_model: str = "small"  # tiny | base | small | medium | large-v3-turbo
    voice_language: str = "hinglish"
    speak_replies: bool = False
    microphone_name: str = ""
    memory_enabled: bool = False
    memory_text: str = ""


@dataclass
class StepRecord:
    id: str
    line: str
    text: str
    status: str = "done"  # done | active | failed
    ok: bool = True
    see: float | None = None
    send: float | None = None
    think: float | None = None
    act: float | None = None
    app: float | None = None
    check: float | None = None

    @property
    def total_ms(self) -> float:
        return sum(v for v in (self.see, self.send, self.think, self.act, self.app, self.check) if v is not None)


@dataclass
class TaskRecord:
    id: str
    title: str
    state: str  # active | done | stopped
    started: float
    ended: float | None = None
    mode: str = "dry-run"
    notes: list[str] = field(default_factory=list)
    steps: list[StepRecord] = field(default_factory=list)

    @property
    def duration(self) -> float:
        end = self.ended if self.ended is not None else datetime.now().timestamp()
        return max(0.0, end - self.started)

    @property
    def landed(self) -> bool:
        return self.state == "done"


class SettingsStore:
    """Loads/saves AppSettings, DPAPI KeyVault, and TaskRecord history."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.dir = data_dir or default_data_dir()
        self.settings_path = self.dir / "settings.json"
        self.history_path = self.dir / "history.json"
        self.vault = KeyVault(self.dir / "keys.dpapi")

    def load_settings(self) -> AppSettings:
        defaults = AppSettings()
        if not self.settings_path.exists():
            return defaults
        try:
            raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return defaults
            valid_keys = {f for f in asdict(defaults)}
            filtered = {k: v for k, v in raw.items() if k in valid_keys}
            s = AppSettings(**{**asdict(defaults), **filtered})
            s.countdown = min(10, max(1, int(s.countdown)))
            return s
        except Exception:
            return defaults

    def save_settings(self, settings: AppSettings) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.settings_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
        tmp.replace(self.settings_path)

    def load_history(self, limit: int = 200) -> list[TaskRecord]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if not isinstance(raw, list):
                return []
            out: list[TaskRecord] = []
            for item in raw[:limit]:
                if not isinstance(item, dict):
                    continue
                steps = [StepRecord(**s) for s in item.get("steps", []) if isinstance(s, dict)]
                out.append(
                    TaskRecord(
                        id=str(item.get("id") or uuid.uuid4().hex),
                        title=str(item.get("title") or ""),
                        state=str(item.get("state") or "done"),
                        started=float(item.get("started") or 0.0),
                        ended=float(item["ended"]) if item.get("ended") is not None else None,
                        mode=str(item.get("mode") or "dry-run"),
                        notes=[str(n) for n in item.get("notes", [])],
                        steps=steps,
                    )
                )
            return out
        except Exception:
            return []

    def save_history(self, tasks: list[TaskRecord], limit: int = 200) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = [asdict(t) for t in tasks[:limit]]
        tmp = self.history_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.history_path)
