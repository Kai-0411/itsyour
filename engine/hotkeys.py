from __future__ import annotations

import time
from typing import Callable, Optional, Set
from pynput import keyboard


class GlobalHotkeyListener:
    """
    Global Esc×2 kill switch + configurable voice toggle shortcut listener.
    Supports 'Right Alt' or combos like 'Ctrl+Shift+Space', 'Alt+Space', 'F9'.
    """

    def __init__(
        self,
        on_kill: Callable[[], None],
        on_voice_toggle: Optional[Callable[[], None]] = None,
        talk_shortcut: str = "Right Alt",
    ) -> None:
        self._on_kill = on_kill
        self._on_voice_toggle = on_voice_toggle
        self._last_esc_ts = 0.0
        self._pressed: Set[str] = set()
        self._listener: Optional[keyboard.Listener] = None
        self._mods: Set[str] = set()
        self._trigger: str = "alt_r"
        self.set_talk_shortcut(talk_shortcut)

    def set_talk_shortcut(self, shortcut: str) -> None:
        raw = (shortcut or "Right Alt").strip().lower()
        parts = [p.strip() for p in raw.split("+") if p.strip()]
        if raw in ("right alt", "alt_r", "ralt"):
            self._mods = set()
            self._trigger = "alt_r"
            return

        mods: Set[str] = set()
        trigger = "space"
        for p in parts:
            if p in ("ctrl", "control"):
                mods.add("ctrl")
            elif p in ("shift",):
                mods.add("shift")
            elif p in ("alt", "menu"):
                mods.add("alt")
            else:
                trigger = p
        self._mods = mods
        self._trigger = trigger

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = keyboard.Listener(on_press=self._handle_press, on_release=self._handle_release)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    @staticmethod
    def _norm_key(key: keyboard.Key | keyboard.KeyCode) -> str:
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            return "ctrl"
        if key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r):
            return "shift"
        if key in (keyboard.Key.alt, keyboard.Key.alt_l):
            return "alt"
        if key in (keyboard.Key.alt_r, keyboard.Key.alt_gr):
            return "alt_r"
        if key == keyboard.Key.space:
            return "space"
        if key == keyboard.Key.esc:
            return "esc"
        name = getattr(key, "name", None)
        if name:
            return str(name).lower()
        vk = getattr(key, "vk", None)
        if isinstance(vk, int):
            if 65 <= vk <= 90:
                return chr(vk).lower()
            if 48 <= vk <= 57:
                return chr(vk)
        ch = getattr(key, "char", None)
        if ch and ord(ch) >= 32:
            return str(ch).lower()
        return ""

    def _handle_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        now = time.monotonic()
        k = self._norm_key(key)
        if not k:
            return

        if k in ("ctrl", "shift", "alt"):
            self._pressed.add(k)
            return

        if k == "esc":
            if now - self._last_esc_ts <= 0.45:
                self._last_esc_ts = 0.0
                self._on_kill()
            else:
                self._last_esc_ts = now
            return

        if self._on_voice_toggle is not None:
            if k == self._trigger and self._mods.issubset(self._pressed):
                self._on_voice_toggle()

    def _handle_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        k = self._norm_key(key)
        self._pressed.discard(k)
