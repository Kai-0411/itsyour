"""Isolated Gemini 4 Live WebSocket mode for ItsYour.

Completely separate from the existing REST brain (`engine/brain.py`), router
(`engine/router.py`), and STT/TTS pipeline (`engine/voice.py`).

When toggled ON (`WS: ON`):
- Opens a persistent WebSocket session to `gemini-4-live` (`v1beta`).
- Streams its own 16 kHz mono PCM microphone audio directly to the socket.
- Sends a 1024px JPEG screen frame ONLY when a command/turn is active (idle = 0 tokens).
- Executes ItsYour Windows tools (NON_BLOCKING) and respects `Esc×2` / Stop immediately.
- Auto-installs `google-genai` in the background on click if it is missing.

When toggled OFF (`WS: OFF`):
- Disconnects socket, stops its mic/audio streams, and leaves all existing models untouched.
"""

from __future__ import annotations

import asyncio
import base64
from collections import deque
import ctypes
import importlib.util
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from engine.executor import act_on_element
from engine.look import capture_on_demand
from engine.router import (
    _launch_app,
    _open_url_in_browser,
    adjust_brightness,
    adjust_master_volume,
    get_battery_status,
    media_control,
    set_brightness,
    set_master_volume,
    toggle_master_mute,
    toggle_radio,
)
from engine.safety import check_action_safety, is_halted
from engine.screen import get_cached_element, list_open_windows, scan_foreground_ui

WS_MODEL_ID = "gemini-4-live"
MIC_SAMPLE_RATE = 16000
OUT_SAMPLE_RATE = 24000
MIC_BLOCK_SIZE = 1024  # ~64 ms chunks
VAD_RMS_THRESHOLD = 320.0  # int16 RMS loudness threshold (silence ~20-150, speech ~700-6000)
VAD_TAIL_CHUNKS = 10  # ~0.64s extra audio after speech ends so last word never clips


def _ensure_genai_installed(on_status: Callable[[str], None]) -> tuple[bool, str]:
    """One-click auto-install of `google-genai` if missing (no manual pip command needed)."""
    if importlib.util.find_spec("google.genai") is not None:
        return True, ""
    on_status("Installing Gemini Live SDK (one-time)...")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-U", "google-genai"],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "pip install failed").strip().splitlines()[-1]
            return False, f"SDK install failed: {err[:80]}"
        if importlib.util.find_spec("google.genai") is None:
            return False, "SDK installed — please restart ItsYour once."
        return True, ""
    except Exception as exc:
        return False, f"SDK install error: {str(exc)[:80]}"


def _system_instruction() -> str:
    return (
        "You are ItsYour Live, a fast real-time Windows desktop voice assistant connected over WebSocket. "
        "You hear the user directly, see screen frames when sent, and control Windows using your tools. "
        "Keep spoken replies very short and natural (1 brief sentence). "
        "If the user interrupts ('stop', 'ruko', 'no not there', etc.), immediately stop and follow the new intent. "
        "To search on a website (YouTube, Google, etc.), ALWAYS call `open_url` directly with the full search URL "
        "(e.g. https://www.youtube.com/results?search_query=python) and pass `browser` if requested — NEVER use `type_text` blindly! "
        "Before calling `type_text` or `click`, ALWAYS call `scan_ui` first to verify the right window/app is active "
        "(so you never type into a terminal/editor by mistake). If the wrong window is active, call `window(op='focus', name=...)` first. "
        "For volume, brightness, wifi, bluetooth, media, or battery, ALWAYS call `volume` or `system` directly. "
        "Never guess fake .exe names. Be fast, accurate, and concise."
    )


def _tool_declarations() -> List[Dict[str, Any]]:
    """NON_BLOCKING function declarations matching ItsYour's existing Windows tools."""
    return [
        {
            "name": "open_url",
            "behavior": "NON_BLOCKING",
            "description": "Open a web URL (https://..., http://..., or spotify:...) in the default or named browser.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "url": {"type": "STRING", "description": "Full URL starting with https:// or http://"},
                    "browser": {"type": "STRING", "description": "Optional browser name (chrome, edge, firefox, brave)"},
                },
                "required": ["url"],
            },
        },
        {
            "name": "open_app",
            "behavior": "NON_BLOCKING",
            "description": "Launch an installed Windows application by name (e.g. notepad, mspaint, explorer, excel, chrome).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING", "description": "App name"},
                },
                "required": ["name"],
            },
        },
        {
            "name": "volume",
            "behavior": "NON_BLOCKING",
            "description": "Control master Windows volume.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "percent": {"type": "INTEGER", "description": "Exact volume 0-100"},
                    "delta": {"type": "INTEGER", "description": "Relative change, e.g. +10 or -10"},
                    "mute": {"type": "BOOLEAN", "description": "Toggle mute"},
                },
            },
        },
        {
            "name": "system",
            "behavior": "NON_BLOCKING",
            "description": "Control brightness, wifi, bluetooth, media keys, or read battery status.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "op": {"type": "STRING", "description": "brightness | wifi | bluetooth | media | battery"},
                    "percent": {"type": "INTEGER", "description": "For brightness 0-100"},
                    "delta": {"type": "INTEGER", "description": "For brightness relative change"},
                    "state": {"type": "STRING", "description": "For wifi/bluetooth: on | off | open"},
                    "cmd": {"type": "STRING", "description": "For media: play_pause | next | prev"},
                },
                "required": ["op"],
            },
        },
        {
            "name": "scan_ui",
            "behavior": "NON_BLOCKING",
            "description": "Scan interactive UI Automation controls (id, type, name, center) of the active foreground window.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "look",
            "behavior": "NON_BLOCKING",
            "description": "Capture and send a fresh screenshot of the screen/active window.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "target": {"type": "STRING", "description": "window or screen"},
                },
            },
        },
        {
            "name": "click",
            "behavior": "NON_BLOCKING",
            "description": "Click a UI control by element id from scan_ui (supports click, double_click, right_click).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "INTEGER", "description": "Element id from scan_ui"},
                    "kind": {"type": "STRING", "description": "click | double_click | right_click"},
                },
                "required": ["id"],
            },
        },
        {
            "name": "type_text",
            "behavior": "NON_BLOCKING",
            "description": "Type text into a UI control (optional id) or currently focused field.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "value": {"type": "STRING", "description": "Text to type"},
                    "id": {"type": "INTEGER", "description": "Optional element id from scan_ui"},
                },
                "required": ["value"],
            },
        },
        {
            "name": "hotkey",
            "behavior": "NON_BLOCKING",
            "description": "Send keyboard shortcut like {Enter}, ^l, ^t, ^c, ^v, !{Left}, !{F4}.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "value": {"type": "STRING", "description": "Hotkey string"},
                },
                "required": ["value"],
            },
        },
        {
            "name": "scroll",
            "behavior": "NON_BLOCKING",
            "description": "Scroll up or down in the active window.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "direction": {"type": "STRING", "description": "up | down"},
                    "count": {"type": "INTEGER", "description": "Number of scroll steps (1-10)"},
                },
            },
        },
        {
            "name": "drag",
            "behavior": "NON_BLOCKING",
            "description": "Smooth mouse drag from (x1, y1) to (x2, y2) for drawing shapes or moving sliders.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "x1": {"type": "INTEGER"},
                    "y1": {"type": "INTEGER"},
                    "x2": {"type": "INTEGER"},
                    "y2": {"type": "INTEGER"},
                },
                "required": ["x1", "y1", "x2", "y2"],
            },
        },
        {
            "name": "copy_text",
            "behavior": "NON_BLOCKING",
            "description": "Put exact Unicode text directly onto the Windows clipboard (use for copying a specific description, paragraph, code, or quote instead of Ctrl+A whole page).",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "text": {"type": "STRING", "description": "Exact text to copy to clipboard"},
                },
                "required": ["text"],
            },
        },
        {
            "name": "read_clipboard",
            "behavior": "NON_BLOCKING",
            "description": "Read the current text from the Windows clipboard to verify what was copied.",
            "parameters": {"type": "OBJECT", "properties": {}},
        },
        {
            "name": "wait",
            "behavior": "NON_BLOCKING",
            "description": "Wait 0.1 to 10 seconds for a webpage or app to finish loading.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "seconds": {"type": "NUMBER", "description": "Seconds to pause (0.1-10)"},
                },
            },
        },
        {
            "name": "click_xy",
            "behavior": "NON_BLOCKING",
            "description": "Click directly at screen pixel coordinates (x, y) — use for PDFs, canvas, games, or custom apps without UIA ids.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "kind": {"type": "STRING", "description": "click | double_click | right_click"},
                },
                "required": ["x", "y"],
            },
        },
        {
            "name": "copy_image",
            "behavior": "NON_BLOCKING",
            "description": "Copy a local image file path OR a screen region (x1,y1,x2,y2) onto the Windows clipboard as an image so Ctrl+V pastes it.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "path": {"type": "STRING", "description": "Optional local image file path"},
                    "x1": {"type": "INTEGER"},
                    "y1": {"type": "INTEGER"},
                    "x2": {"type": "INTEGER"},
                    "y2": {"type": "INTEGER"},
                },
            },
        },
        {
            "name": "file_op",
            "behavior": "NON_BLOCKING",
            "description": "Fast local file/folder operations without opening Explorer: list | exists | mkdir | rename | move | copy | read_text | write_text.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "op": {"type": "STRING"},
                    "path": {"type": "STRING"},
                    "dest": {"type": "STRING", "description": "Required for rename/move/copy"},
                    "content": {"type": "STRING", "description": "Used for write_text"},
                },
                "required": ["op", "path"],
            },
        },
        {
            "name": "window",
            "behavior": "NON_BLOCKING",
            "description": "Control an open window: focus | minimize | maximize | close | snap_left | snap_right | resize | move | center | pin | unpin.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "op": {"type": "STRING"},
                    "name": {"type": "STRING", "description": "Partial window title"},
                    "w": {"type": "INTEGER"},
                    "h": {"type": "INTEGER"},
                    "dw": {"type": "INTEGER"},
                    "dh": {"type": "INTEGER"},
                    "scale": {"type": "NUMBER"},
                    "x": {"type": "INTEGER"},
                    "y": {"type": "INTEGER"},
                    "dx": {"type": "INTEGER"},
                    "dy": {"type": "INTEGER"},
                },
                "required": ["op"],
            },
        },
    ]


def _smooth_drag(x1: int, y1: int, x2: int, y2: int) -> None:
    user32 = ctypes.windll.user32
    sw = max(1, user32.GetSystemMetrics(0))
    sh = max(1, user32.GetSystemMetrics(1))

    def _abs(px: int, py: int) -> tuple[int, int]:
        return int(max(0, min(sw - 1, px)) * 65535 / max(1, sw - 1)), int(max(0, min(sh - 1, py)) * 65535 / max(1, sh - 1))

    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_ABSOLUTE = 0x8000
    ax1, ay1 = _abs(x1, y1)
    user32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax1, ay1, 0, 0)
    time.sleep(0.03)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.03)
    for i in range(1, 13):
        t = i / 12.0
        ax, ay = _abs(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
        user32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay, 0, 0)
        time.sleep(0.012)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def _execute_tool(name: str, args: Dict[str, Any], mode: str, confirm_risky: bool) -> tuple[Dict[str, Any], Optional[bytes]]:
    """Run one tool call synchronously inside a worker thread. Returns (result_dict, optional_jpeg_bytes)."""
    if is_halted():
        return {"ok": False, "error": "Stopped by user (Esc×2)"}, None

    if name == "scan_ui":
        snap = scan_foreground_ui(max_elements=90, max_depth=10)
        return {
            "ok": True,
            "window_title": snap.get("window_title"),
            "open_windows": [w["title"] for w in snap.get("open_windows", [])],
            "elements": snap.get("elements", [])[:90],
        }, None

    if name == "look":
        target = str(args.get("target") or "window")
        shot = capture_on_demand(target=target, max_width=1024)
        if not shot.get("ok"):
            return {"ok": False, "error": str(shot.get("error") or "blocked")}, None
        jpeg = base64.b64decode(str(shot["image_base64"]))
        return {"ok": True, "window_title": shot.get("window_title"), "width": shot.get("width"), "height": shot.get("height")}, jpeg

    if mode in ("dry-run", "guide"):
        return {"ok": True, "note": f"[{mode}] simulated {name}({args})"}, None

    if name == "volume":
        if args.get("mute"):
            ok, msg = toggle_master_mute()
        elif args.get("percent") is not None:
            ok, msg = set_master_volume(int(args["percent"]))
        elif args.get("delta") is not None:
            ok, msg = adjust_master_volume(int(args["delta"]))
        else:
            ok, msg = False, "Provide percent, delta, or mute"
        return {"ok": ok, "message": msg}, None

    if name == "system":
        op = str(args.get("op") or "").lower()
        if op == "brightness":
            if args.get("percent") is not None:
                ok, msg = set_brightness(int(args["percent"]))
            else:
                ok, msg = adjust_brightness(int(args.get("delta") or 10))
        elif op in ("wifi", "bluetooth"):
            ok, msg = toggle_radio(op, str(args.get("state") or "open"))
        elif op == "media":
            ok, msg = media_control(str(args.get("cmd") or "play_pause"))
        elif op == "battery":
            ok, msg = get_battery_status()
        else:
            ok, msg = False, f"Unknown system op '{op}'"
        return {"ok": ok, "message": msg}, None

    if name == "open_url":
        url = str(args.get("url") or "").strip()
        if not url.startswith(("https://", "http://", "spotify:")):
            return {"ok": False, "error": f"Invalid URL '{url}'"}, None
        browser = str(args.get("browser") or "").strip() or None
        launched = _open_url_in_browser(url, browser)
        return {"ok": bool(launched), "message": f"Opened {launched}"}, None

    if name == "open_app":
        app = str(args.get("name") or "").strip()
        launched = _launch_app(app)
        if not launched:
            return {"ok": False, "error": f"App '{app}' not found"}, None
        return {"ok": True, "message": f"Opened {launched}"}, None

    if name == "copy_text":
        from engine.brain import _set_clipboard_text

        txt = str(args.get("text") or "")
        if not txt:
            return {"ok": False, "error": "text cannot be empty"}, None
        ok, msg = _set_clipboard_text(txt)
        return {"ok": ok, "message": msg}, None

    if name == "read_clipboard":
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                text=True,
                encoding="utf-8",
                timeout=3,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return {"ok": True, "text": out[:2000]}, None
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:80]}, None

    if name == "wait":
        secs = max(0.1, min(10.0, float(args.get("seconds") or 1.5)))
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if is_halted():
                return {"ok": False, "error": "Stopped by user (Esc×2)"}, None
            time.sleep(0.05)
        return {"ok": True, "message": f"Waited {secs:.1f}s"}, None

    if name == "click_xy":
        from engine.tools_extra import click_at_xy

        ok, msg = click_at_xy(int(args["x"]), int(args["y"]), str(args.get("kind") or "click"))
        return {"ok": ok, "message": msg}, None

    if name == "copy_image":
        from engine.tools_extra import copy_image_to_clipboard

        p = str(args.get("path") or "").strip()
        reg = None
        if not p and all(args.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
            reg = (int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"]))
        ok, msg = copy_image_to_clipboard(path=p, region=reg)
        return {"ok": ok, "message": msg}, None

    if name == "file_op":
        from engine.tools_extra import run_file_op

        return run_file_op(
            op=str(args.get("op") or ""),
            path=str(args.get("path") or ""),
            dest=str(args.get("dest") or ""),
            content=str(args.get("content") or ""),
        ), None

    if name == "window":
        import ctypes.wintypes as wt
        import uiautomation as auto

        op = str(args.get("op") or "focus").lower()
        valid_ops = ("focus", "minimize", "maximize", "close", "snap_left", "snap_right", "resize", "move", "center", "pin", "unpin")
        if op not in valid_ops:
            return {"ok": False, "error": f"Unknown window op '{op}'. Use {', '.join(valid_ops)}"}, None
        needle = str(args.get("name") or "").strip().lower()
        u32 = ctypes.windll.user32

        def _work_area() -> tuple[int, int, int, int]:
            rect = wt.RECT()
            u32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
            return rect.left, rect.top, max(320, rect.right - rect.left), max(240, rect.bottom - rect.top)

        ok, msg = False, f"Window '{needle}' not found"
        with auto.UIAutomationInitializerInThread():
            for child in auto.GetRootControl().GetChildren():
                title = (child.Name or "").strip()
                low = title.lower()
                if not title or low == "itsyour":
                    continue
                if not needle or needle in low:
                    hwnd = int(child.NativeWindowHandle or 0)
                    if op == "focus":
                        if hwnd:
                            u32.ShowWindow(hwnd, 9)
                            u32.SetForegroundWindow(hwnd)
                        else:
                            child.SetActive()
                        ok, msg = True, f"Focused '{title}'"
                    elif op == "minimize" and hwnd:
                        u32.ShowWindow(hwnd, 6)
                        ok, msg = True, f"Minimized '{title}'"
                    elif op == "maximize" and hwnd:
                        u32.ShowWindow(hwnd, 3)
                        ok, msg = True, f"Maximized '{title}'"
                    elif op == "close" and hwnd:
                        u32.PostMessageW(hwnd, 0x0010, 0, 0)
                        ok, msg = True, f"Closed '{title}'"
                    elif op == "pin" and hwnd:
                        u32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
                        ok, msg = True, f"Pinned '{title}' on top"
                    elif op == "unpin" and hwnd:
                        u32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
                        ok, msg = True, f"Unpinned '{title}'"
                    elif op in ("snap_left", "snap_right", "resize", "move", "center") and hwnd:
                        wx, wy, ww, wh = _work_area()
                        cur_rect = wt.RECT()
                        u32.GetWindowRect(hwnd, ctypes.byref(cur_rect))
                        cw = max(240, cur_rect.right - cur_rect.left)
                        ch = max(180, cur_rect.bottom - cur_rect.top)
                        cx, cy = cur_rect.left, cur_rect.top
                        if op == "snap_left":
                            tx, ty, tw, th = wx, wy, ww // 2, wh
                        elif op == "snap_right":
                            tx, ty, tw, th = wx + ww // 2, wy, ww - (ww // 2), wh
                        elif op == "center":
                            tw, th = min(cw, ww), min(ch, wh)
                            tx, ty = wx + (ww - tw) // 2, wy + (wh - th) // 2
                        elif op == "move":
                            tw, th = cw, ch
                            tx = int(args["x"]) if args.get("x") is not None else cx + int(args.get("dx") or 0)
                            ty = int(args["y"]) if args.get("y") is not None else cy + int(args.get("dy") or 0)
                            tx = max(wx, min(wx + ww - 80, tx))
                            ty = max(wy, min(wy + wh - 60, ty))
                        else:
                            if args.get("scale") is not None:
                                sc_f = max(0.4, min(2.5, float(args["scale"])))
                                tw, th = int(round(cw * sc_f)), int(round(ch * sc_f))
                            elif args.get("dw") is not None or args.get("dh") is not None:
                                tw, th = cw + int(args.get("dw") or 0), ch + int(args.get("dh") or 0)
                            else:
                                tw = int(args.get("w") or cw)
                                th = int(args.get("h") or ch)
                            tw = max(240, min(ww, tw))
                            th = max(180, min(wh, th))
                            tx = int(args["x"]) if args.get("x") is not None else cx
                            ty = int(args["y"]) if args.get("y") is not None else cy
                            tx = max(wx, min(wx + ww - tw, tx))
                            ty = max(wy, min(wy + wh - th, ty))
                        u32.ShowWindow(hwnd, 9)
                        u32.SetWindowPos(hwnd, 0, tx, ty, tw, th, 0x0004 | 0x0040)
                        u32.SetForegroundWindow(hwnd)
                        ok, msg = True, f"{op} '{title}' ({tw}x{th} at {tx},{ty})"
                    break
        return {"ok": ok, "message": msg}, None

    if name == "click":
        eid = int(args.get("id") or 0)
        kind = str(args.get("kind") or "click").lower()
        if kind not in ("click", "double_click", "right_click"):
            kind = "click"
        info = get_cached_element(eid)
        if info is None:
            return {"ok": False, "error": f"Element id {eid} not found — call scan_ui first"}, None
        if confirm_risky:
            safety = check_action_safety(kind, info.name, info.control_type)
            if not safety.allowed:
                return {"ok": False, "error": safety.reason}, None
        res = act_on_element(action=kind, element_id=eid)
        return dict(res), None

    if name == "type_text":
        val = str(args.get("value") or "")
        eid = args.get("id")
        if eid is not None:
            info = get_cached_element(int(eid))
            if info is None:
                return {"ok": False, "error": f"Element id {eid} not found — call scan_ui first"}, None
            res = act_on_element(action="type", element_id=int(eid), value=val)
            return dict(res), None
        res = act_on_element(action="type", value=val)
        return dict(res), None

    if name == "hotkey":
        val = str(args.get("value") or "")
        res = act_on_element(action="hotkey", value=val)
        return dict(res), None

    if name == "scroll":
        direction = str(args.get("direction") or "down").lower()
        count = max(1, min(10, int(args.get("count") or 3)))
        res = act_on_element(action="scroll", value=f"{direction}:{count}")
        return dict(res), None

    if name == "drag":
        x1, y1, x2, y2 = int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"])
        res = act_on_element(action="drag", x=x1, y=y1, value=f"{x2},{y2}")
        return dict(res), None

    return {"ok": False, "error": f"Unknown tool '{name}'"}, None


class _AudioPlayer:
    """Thread-safe 24 kHz PCM playback queue that flushes instantly on barge-in / Stop."""

    def __init__(self, sample_rate: int = OUT_SAMPLE_RATE) -> None:
        self._sample_rate = sample_rate
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._stream: Any = None

    def start(self) -> None:
        with self._stream_lock:
            if self._stream is not None:
                return
            try:
                import numpy as np
                import sounddevice as sd

                def _cb(outdata: Any, frames: int, _time_info: Any, _status: Any) -> None:
                    need = frames * 2  # int16 mono
                    with self._lock:
                        if len(self._buf) >= need:
                            chunk = bytes(self._buf[:need])
                            del self._buf[:need]
                        elif self._buf:
                            chunk = bytes(self._buf) + b"\x00" * (need - len(self._buf))
                            self._buf.clear()
                        else:
                            chunk = b"\x00" * need
                    outdata[:, 0] = np.frombuffer(chunk, dtype=np.int16)

                stream = sd.OutputStream(
                    samplerate=self._sample_rate,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    callback=_cb,
                )
                stream.start()
                self._stream = stream
            except Exception:
                self._stream = None

    def feed(self, pcm_bytes: bytes) -> None:
        if not pcm_bytes:
            return
        with self._lock:
            self._buf.extend(pcm_bytes)

    def flush(self) -> None:
        with self._lock:
            self._buf.clear()

    def stop(self) -> None:
        self.flush()
        with self._stream_lock:
            s = self._stream
            self._stream = None
        if s is not None:
            try:
                s.stop()
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass


class GeminiLiveWS:
    """Isolated WebSocket session manager for `gemini-4-live` with its own mic & audio."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mic_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._running = False
        self._connected = False
        self._mic_enabled = True
        self._vad_tail = 0
        self._out_q: Optional[asyncio.Queue] = None
        self._player = _AudioPlayer()
        self._mic_stream: Any = None
        self._api_key = ""
        self._thinking_level = "minimal"
        self._mode = "drive"
        self._confirm_risky = True
        self._on_status: Callable[[str], None] = lambda _s: None
        self._on_transcript: Callable[[str, str], None] = lambda _role, _t: None
        self._on_error: Callable[[str], None] = lambda _e: None
        self._on_state: Callable[[bool], None] = lambda _c: None
        self._on_tool: Callable[[str, str, bool, float], None] = lambda _l, _t, _ok, _ms: None
        self._on_turn_done: Callable[[], None] = lambda: None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def mic_enabled(self) -> bool:
        return self._mic_enabled

    def set_mic_enabled(self, enabled: bool) -> None:
        """Toggle ONLY the WS mic stream while keeping the WebSocket session connected."""
        self._mic_enabled = bool(enabled)
        if not self._mic_enabled:
            self._stop_mic()
        elif self._running and self._connected and self._mic_stream is None:
            self._start_mic()

    def start(
        self,
        api_key: str,
        thinking_level: str = "minimal",
        mode: str = "drive",
        confirm_risky: bool = True,
        on_status: Optional[Callable[[str], None]] = None,
        on_transcript: Optional[Callable[[str, str], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_state: Optional[Callable[[bool], None]] = None,
        on_tool: Optional[Callable[[str, str, bool, float], None]] = None,
        on_turn_done: Optional[Callable[[], None]] = None,
    ) -> None:
        with self._lock:
            if self._running:
                return
            self._api_key = (api_key or "").strip()
            self._thinking_level = (thinking_level or "minimal").strip().lower()
            self._mode = mode
            self._confirm_risky = confirm_risky
            self._on_status = on_status or (lambda _s: None)
            self._on_transcript = on_transcript or (lambda _r, _t: None)
            self._on_error = on_error or (lambda _e: None)
            self._on_state = on_state or (lambda _c: None)
            self._on_tool = on_tool or (lambda _l, _t, _ok, _ms: None)
            self._on_turn_done = on_turn_done or (lambda: None)
            self._running = True
            self._connected = False
            self._thread = threading.Thread(target=self._run_thread, name="itsyour-gemini-ws", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._connected = False
            loop = self._loop
            q = self._out_q
            thr = self._thread
        self._stop_mic()
        self._player.stop()
        if loop and q is not None:
            try:
                loop.call_soon_threadsafe(q.put_nowait, ("stop", None))
            except Exception:
                pass
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            thr.join(timeout=0.35)
        self._on_state(False)

    def cancel_audio_and_turn(self) -> None:
        """Called on Esc×2 / Stop — instantly flushes speaker audio, drains queue, and interrupts active turn."""
        self._player.flush()
        loop = self._loop
        q = self._out_q
        if loop and q is not None and self._running:
            def _drain_and_interrupt() -> None:
                while not q.empty():
                    try:
                        q.get_nowait()
                    except Exception:
                        break
                try:
                    q.put_nowait(("interrupt", None))
                except Exception:
                    pass

            try:
                loop.call_soon_threadsafe(_drain_and_interrupt)
            except Exception:
                pass

    def send_text(self, text: str, include_screen: bool = True) -> bool:
        clean = (text or "").strip()
        if not clean or not self._running or not self._connected:
            return False
        loop = self._loop
        q = self._out_q
        if loop is None or q is None:
            return False
        try:
            loop.call_soon_threadsafe(q.put_nowait, ("text", (clean, include_screen)))
            return True
        except Exception:
            return False

    def send_screen_snapshot(self) -> bool:
        """Send 1 screen frame (prefers Stream: ON RAM buffer ~0 ms, else 1 fresh 1024px capture)."""
        if not self._running or not self._connected:
            return False
        loop = self._loop
        q = self._out_q
        if loop is None or q is None:
            return False

        def _capture_and_queue() -> None:
            if not self._running or not self._connected or is_halted():
                return
            frame_b64 = None
            try:
                from engine.live_stream import get_latest_frame_b64
                frame_b64 = get_latest_frame_b64(max_age_s=3.0)
            except Exception:
                frame_b64 = None
            if not frame_b64:
                try:
                    shot = capture_on_demand("window", 1024)
                    if shot.get("ok") and shot.get("image_base64"):
                        frame_b64 = str(shot["image_base64"])
                except Exception:
                    return
            if not frame_b64 or not self._running or is_halted():
                return
            try:
                jpeg = base64.b64decode(frame_b64)
                loop.call_soon_threadsafe(q.put_nowait, ("frame", jpeg))
            except Exception:
                pass

        threading.Thread(target=_capture_and_queue, daemon=True).start()
        return True

    def send_frame_bytes(self, jpeg_bytes: bytes) -> bool:
        """Queue a pre-captured JPEG frame directly (used by Stream: ON + Always: ON + WS: ON)."""
        if not jpeg_bytes or not self._running or not self._connected or is_halted():
            return False
        loop = self._loop
        q = self._out_q
        if loop is None or q is None or q.qsize() >= 80:
            return False
        try:
            loop.call_soon_threadsafe(q.put_nowait, ("frame", jpeg_bytes))
            return True
        except Exception:
            return False

    def _start_mic(self) -> None:
        with self._mic_lock:
            if not self._mic_enabled or self._mic_stream is not None:
                return
            try:
                import sounddevice as sd

                def _mic_cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                    if not self._running or not self._connected or not self._mic_enabled or is_halted():
                        return
                    loop = self._loop
                    q = self._out_q
                    if loop is None or q is None or q.qsize() >= 80:
                        return
                    raw = bytes(indata)
                    # Local RMS silence gate (VAD): skip silent room chunks to save audio tokens
                    try:
                        import numpy as np
                        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
                        rms = float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0
                        if rms >= VAD_RMS_THRESHOLD:
                            self._vad_tail = VAD_TAIL_CHUNKS
                        elif self._vad_tail > 0:
                            self._vad_tail -= 1
                        else:
                            return
                    except Exception:
                        pass
                    try:
                        loop.call_soon_threadsafe(q.put_nowait, ("audio", raw))
                    except Exception:
                        pass

                stream = sd.RawInputStream(
                    samplerate=MIC_SAMPLE_RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=MIC_BLOCK_SIZE,
                    callback=_mic_cb,
                )
                stream.start()
                self._mic_stream = stream
            except Exception as exc:
                self._on_status(f"WS Mic err: {str(exc)[:40]}")

    def _stop_mic(self) -> None:
        with self._mic_lock:
            s = self._mic_stream
            self._mic_stream = None
        if s is not None:
            try:
                s.stop()
            except Exception:
                pass
            try:
                s.close()
            except Exception:
                pass

    def _run_thread(self) -> None:
        if not self._api_key:
            self._running = False
            self._on_state(False)
            self._on_error("GEMINI_API_KEY missing (add it in Settings → Models).")
            return

        ok, err = _ensure_genai_installed(self._on_status)
        if not ok:
            self._running = False
            self._on_state(False)
            self._on_error(err)
            return

        if not self._running:
            return

        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            while self._running:
                try:
                    loop.run_until_complete(self._session_main())
                except Exception as exc:
                    if not self._running:
                        break
                    msg = str(exc)
                    # Fatal auth errors stop immediately; transient drops auto-reconnect so WS stays ON!
                    if any(k in msg.lower() for k in ("api key", "api_key", "unauthenticated", "permission denied", "401", "403")):
                        self._on_error(f"WS auth error: {msg[:80]}")
                        break
                    self._connected = False
                    self._stop_mic()
                    self._player.flush()
                    self._on_state(False)
                    self._on_status(f"WS reconnecting... ({msg[:40]})")
                    time.sleep(1.5)
                else:
                    if self._running:
                        self._connected = False
                        self._stop_mic()
                        self._on_state(False)
                        self._on_status("WS reconnecting...")
                        time.sleep(0.8)
        finally:
            self._running = False
            self._connected = False
            self._stop_mic()
            self._player.stop()
            self._on_state(False)
            self._loop = None
            self._out_q = None
            try:
                loop.close()
            except Exception:
                pass

    async def _session_main(self) -> None:
        from google import genai
        from google.genai import types

        self._on_status("Connecting Gemini 4 Live WS...")
        client = genai.Client(api_key=self._api_key, http_options={"api_version": "v1beta"})
        cfg_kwargs: Dict[str, Any] = {
            "response_modalities": [types.Modality.AUDIO],
            "system_instruction": types.Content(parts=[types.Part(text=_system_instruction())]),
            "tools": [{"function_declarations": _tool_declarations()}],
            "input_audio_transcription": types.AudioTranscriptionConfig(),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
        }
        if self._thinking_level in ("low", "medium", "high"):
            cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=self._thinking_level)

        config = types.LiveConnectConfig(**cfg_kwargs)
        self._out_q = asyncio.Queue(maxsize=120)

        async with client.aio.live.connect(model=WS_MODEL_ID, config=config) as session:
            self._connected = True
            self._on_state(True)
            self._on_status("WS: ON — Gemini 4 Live ready")
            self._player.start()
            if self._mic_enabled:
                self._start_mic()

            sender = asyncio.create_task(self._sender_loop(session, types))
            receiver = asyncio.create_task(self._receiver_loop(session, types))
            done, pending = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc and self._running:
                    raise exc

    async def _sender_loop(self, session: Any, types: Any) -> None:
        assert self._out_q is not None
        while self._running:
            kind, payload = await self._out_q.get()
            if kind == "stop":
                return
            if kind == "interrupt":
                try:
                    await session.send_client_content(
                        turns=[types.Content(role="user", parts=[types.Part(text="Stop.")])],
                        turn_complete=True,
                    )
                except Exception:
                    pass
                continue
            if kind == "audio":
                if not is_halted():
                    await session.send_realtime_input(
                        audio=types.Blob(data=payload, mime_type=f"audio/pcm;rate={MIC_SAMPLE_RATE}")
                    )
                continue
            if kind == "text":
                text, include_screen = payload
                if include_screen:
                    try:
                        shot = await asyncio.to_thread(capture_on_demand, "window", 1024)
                        if shot.get("ok") and shot.get("image_base64"):
                            frame = base64.b64decode(str(shot["image_base64"]))
                            await session.send_realtime_input(
                                video=types.Blob(data=frame, mime_type="image/jpeg")
                            )
                    except Exception:
                        pass
                await session.send_client_content(
                    turns=[types.Content(role="user", parts=[types.Part(text=text)])],
                    turn_complete=True,
                )
                continue
            if kind == "frame":
                await session.send_realtime_input(
                    video=types.Blob(data=payload, mime_type="image/jpeg")
                )

    async def _receiver_loop(self, session: Any, types: Any) -> None:
        while self._running:
            async for response in session.receive():
                if not self._running:
                    return
                content = getattr(response, "server_content", None)
                if content is not None:
                    if getattr(content, "interrupted", False):
                        self._player.flush()
                    model_turn = getattr(content, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        for part in model_turn.parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None) and not is_halted():
                                self._player.feed(bytes(inline.data))
                    in_tr = getattr(content, "input_transcription", None)
                    if in_tr and getattr(in_tr, "text", None):
                        self._on_transcript("user", str(in_tr.text))
                    out_tr = getattr(content, "output_transcription", None)
                    if out_tr and getattr(out_tr, "text", None):
                        self._on_transcript("model", str(out_tr.text))
                    if getattr(content, "turn_complete", False):
                        try:
                            self._on_turn_done()
                        except Exception:
                            pass

                tool_call = getattr(response, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    for fc in tool_call.function_calls:
                        fname = str(getattr(fc, "name", "") or "")
                        fargs = dict(getattr(fc, "args", None) or {})
                        fid = getattr(fc, "id", None)
                        self._on_status(f"WS → {fname}")
                        t_act0 = time.perf_counter()
                        try:
                            result, jpeg = await asyncio.to_thread(
                                _execute_tool, fname, fargs, self._mode, self._confirm_risky
                            )
                        except Exception as exc:
                            result, jpeg = {"ok": False, "error": str(exc)[:120]}, None
                        act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                        try:
                            arg_preview = ", ".join(f"{k}={str(v)[:30]}" for k, v in list(fargs.items())[:3])
                            line = f"WS {fname} {arg_preview}".strip()
                            msg = str(result.get("message") or result.get("error") or ("ok" if result.get("ok") else "failed"))[:100]
                            self._on_tool(line, msg, bool(result.get("ok")), act_ms)
                        except Exception:
                            pass
                        if jpeg is not None and self._running and self._out_q is not None:
                            try:
                                self._out_q.put_nowait(("frame", jpeg))
                            except Exception:
                                pass
                        await session.send_tool_response(
                            function_responses=[
                                types.FunctionResponse(id=fid, name=fname, response=result)
                            ]
                        )


_LIVE_WS = GeminiLiveWS()


def get_live_ws() -> GeminiLiveWS:
    return _LIVE_WS
