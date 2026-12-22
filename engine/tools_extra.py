"""Shared universal desktop tools for both REST (`engine/brain.py`) and WebSocket (`engine/live_ws.py`).

Provides:
- `click_at_xy(x, y, kind)`: coordinate click / double_click / right_click for canvas, PDF, games, custom apps.
- `file_op(op, path, dest, content)`: fast safe local file/folder ops (no File Explorer needed).
- `copy_image_to_clipboard(path, region)`: copy local image file OR screen region [x1,y1,x2,y2] to Windows clipboard.
"""

from __future__ import annotations

import ctypes
import io
import os
from pathlib import Path
import shutil
import time
from typing import Any, Dict, Optional, Tuple


def click_at_xy(x: int, y: int, kind: str = "click") -> Tuple[bool, str]:
    """Click directly at screen pixel coordinates (x, y) via Win32 SendInput/mouse_event."""
    try:
        px = int(x)
        py = int(y)
        user32 = ctypes.windll.user32
        sw = max(1, user32.GetSystemMetrics(0))
        sh = max(1, user32.GetSystemMetrics(1))
        ax = int(max(0, min(sw - 1, px)) * 65535 / max(1, sw - 1))
        ay = int(max(0, min(sh - 1, py)) * 65535 / max(1, sh - 1))

        MOUSEEVENTF_MOVE = 0x0001
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004
        MOUSEEVENTF_RIGHTDOWN = 0x0008
        MOUSEEVENTF_RIGHTUP = 0x0010
        MOUSEEVENTF_ABSOLUTE = 0x8000

        user32.mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, ax, ay, 0, 0)
        time.sleep(0.025)
        k = (kind or "click").lower()
        if k == "right_click":
            user32.mouse_event(MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0)
            time.sleep(0.015)
            user32.mouse_event(MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0)
            return True, f"RightClick({px},{py})"
        if k == "double_click":
            for _ in range(2):
                user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
                time.sleep(0.015)
                user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                time.sleep(0.045)
            return True, f"DoubleClick({px},{py})"
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        time.sleep(0.015)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        return True, f"Click({px},{py})"
    except Exception as exc:
        return False, str(exc)[:100]


def _expand_path(raw: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser((raw or "").strip())))


def run_file_op(op: str, path: str, dest: str = "", content: str = "") -> Dict[str, Any]:
    """Fast local file/folder operations: list, exists, mkdir, rename, move, copy, read_text, write_text."""
    kind = (op or "").strip().lower()
    p = _expand_path(path)
    if not str(path or "").strip():
        return {"ok": False, "error": "path is required"}

    try:
        if kind == "exists":
            return {"ok": True, "exists": p.exists(), "is_dir": p.is_dir(), "path": str(p)}

        if kind == "list":
            if not p.exists() or not p.is_dir():
                return {"ok": False, "error": f"Folder not found: {p}"}
            items = []
            for entry in sorted(p.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:60]:
                items.append(("DIR " if entry.is_dir() else "FILE ") + entry.name)
            return {"ok": True, "path": str(p), "count": len(items), "items": items}

        if kind == "mkdir":
            p.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "message": f"Created folder: {p}"}

        if kind in ("rename", "move"):
            if not p.exists():
                return {"ok": False, "error": f"Source not found: {p}"}
            if not str(dest or "").strip():
                return {"ok": False, "error": f"{kind} requires dest"}
            d = _expand_path(dest)
            if not d.parent.exists():
                d.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(d))
            return {"ok": True, "message": f"Moved {p.name} -> {d}"}

        if kind == "copy":
            if not p.exists():
                return {"ok": False, "error": f"Source not found: {p}"}
            if not str(dest or "").strip():
                return {"ok": False, "error": "copy requires dest"}
            d = _expand_path(dest)
            if p.is_dir():
                shutil.copytree(str(p), str(d), dirs_exist_ok=True)
            else:
                d.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(p), str(d))
            return {"ok": True, "message": f"Copied {p.name} -> {d}"}

        if kind == "read_text":
            if not p.exists() or not p.is_file():
                return {"ok": False, "error": f"File not found: {p}"}
            text = p.read_text(encoding="utf-8", errors="replace")[:4000]
            return {"ok": True, "path": str(p), "text": text}

        if kind == "write_text":
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(content or ""), encoding="utf-8")
            return {"ok": True, "message": f"Wrote {len(str(content or ''))} chars to {p}"}

        return {
            "ok": False,
            "error": f"Unknown file_op '{kind}'. Use: list, exists, mkdir, rename, move, copy, read_text, write_text",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120]}


def copy_image_to_clipboard(
    path: str = "",
    region: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[bool, str]:
    """Copy a local image file OR a screen region (x1, y1, x2, y2) onto the Windows clipboard as CF_DIB."""
    try:
        from PIL import Image

        if str(path or "").strip():
            p = _expand_path(path)
            if not p.exists() or not p.is_file():
                return False, f"Image file not found: {p}"
            img = Image.open(p).convert("RGB")
        elif region is not None and len(region) == 4:
            import mss

            x1, y1, x2, y2 = [int(v) for v in region]
            left, top = min(x1, x2), min(y1, y2)
            width, height = abs(x2 - x1), abs(y2 - y1)
            if width < 4 or height < 4:
                return False, "Region too small (need >= 4x4 px)"
            with mss.mss() as sct:
                raw = sct.grab({"left": left, "top": top, "width": width, "height": height})
                img = Image.frombytes("RGB", raw.size, raw.rgb)
        else:
            return False, "Provide either 'path' or region [x1, y1, x2, y2]"

        buf = io.BytesIO()
        img.save(buf, format="BMP")
        dib = buf.getvalue()[14:]  # Strip 14-byte BMP file header -> CF_DIB

        CF_DIB = 8
        GMEM_MOVEABLE = 0x0002
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p

        if not user32.OpenClipboard(None):
            return False, "Could not open Windows clipboard"
        try:
            user32.EmptyClipboard()
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
            if not hmem:
                return False, "GlobalAlloc failed"
            ptr = kernel32.GlobalLock(hmem)
            ctypes.memmove(ptr, dib, len(dib))
            kernel32.GlobalUnlock(hmem)
            user32.SetClipboardData(CF_DIB, hmem)
        finally:
            user32.CloseClipboard()
        return True, f"Copied image ({img.width}x{img.height}) to clipboard"
    except Exception as exc:
        return False, str(exc)[:100]
