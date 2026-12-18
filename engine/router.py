from __future__ import annotations

import difflib
import os
import re
import subprocess
import time
import urllib.parse
import winreg
from pathlib import Path
from typing import Dict, Optional
import uiautomation as auto


APP_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "settings": "ms-settings:",
    "chrome": "chrome.exe",
    "browser": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "vscode": "code",
    "vs code": "code",
    "spotify": "spotify:",
    "claude": "claude",
}


def _find_in_app_paths(exe_name: str) -> Optional[str]:
    if not exe_name.lower().endswith(".exe"):
        exe_name = f"{exe_name}.exe"
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as k:
                val, _ = winreg.QueryValueEx(k, "")
                if val and Path(val).exists():
                    return str(val)
        except OSError:
            pass
    return None


def _find_start_menu_shortcut(query: str) -> Optional[Path]:
    q = query.lower().strip()
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path.home() / "Desktop",
    ]
    best: Optional[Path] = None
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower()
            if stem == q:
                return lnk
            if q in stem and best is None:
                best = lnk
    return best


def _launch_app(target: str) -> Optional[str]:
    clean = target.lower().strip()
    if clean not in APP_ALIASES:
        close = difflib.get_close_matches(clean, APP_ALIASES.keys(), n=1, cutoff=0.72)
        if close:
            clean = close[0]
    alias = APP_ALIASES.get(clean, target.strip())

    if alias.endswith(":"):
        os.startfile(alias)  # noqa: S606
        return f"uri:{alias}"

    reg_path = _find_in_app_paths(alias)
    if reg_path:
        os.startfile(reg_path)  # noqa: S606
        return f"app_path:{Path(reg_path).name}"

    shortcut = _find_start_menu_shortcut(clean)
    if shortcut is not None:
        os.startfile(str(shortcut))  # noqa: S606
        return f"shortcut:{shortcut.stem}"

    return None


def route_local_command(text: str) -> Optional[Dict[str, object]]:
    """
    Zero-AI fast router for common Windows commands (~10-30 ms).
    Returns None if the command needs LLM/Antigravity reasoning.
    """
    t0 = time.perf_counter()
    raw = text.strip()
    cmd = raw.lower()

    if not cmd:
        return None

    if cmd in ("stop", "cancel", "halt", "abort"):
        return {"handled": True, "action": "stop", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("scroll down", "scroll", "neeche scroll", "page down"):
        auto.WheelDown(5)
        return {"handled": True, "action": "scroll_down", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("scroll up", "upar scroll", "page up"):
        auto.WheelUp(5)
        return {"handled": True, "action": "scroll_up", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("mute", "unmute", "mute volume"):
        auto.SendKeys("{VolumeMute}")
        return {"handled": True, "action": "volume_mute", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("volume up", "louder", "awaz badhao"):
        auto.SendKeys("{VolumeUp}{VolumeUp}")
        return {"handled": True, "action": "volume_up", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("volume down", "quieter", "awaz kam"):
        auto.SendKeys("{VolumeDown}{VolumeDown}")
        return {"handled": True, "action": "volume_down", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    if cmd in ("minimize", "minimize karo", "minimize window"):
        auto.SendKeys("{Win}{Down}")
        return {"handled": True, "action": "minimize", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    m_yt = re.match(
        r"^(?:(?:youtube|yt)\s+(?:par|pe|on)\s+search(?:\s+karo)?\s+|search\s+(?:on\s+)?(?:youtube|yt)\s+for\s+|search\s+(.+?)\s+on\s+(?:youtube|yt))$",
        cmd,
    )
    if m_yt:
        q = (m_yt.group(1) or cmd.split("search", 1)[-1]).replace("karo", "").strip()
        if q:
            os.startfile(f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}")  # noqa: S606
            return {"handled": True, "action": f"yt_search:{q}", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    m_yt_end = re.match(r"^(?:youtube|yt)\s+(?:par|pe)\s+(.+?)\s+search(?:\s+karo)?$", cmd)
    if m_yt_end:
        q = m_yt_end.group(1).strip()
        os.startfile(f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(q)}")  # noqa: S606
        return {"handled": True, "action": f"yt_search:{q}", "ms": round((time.perf_counter() - t0) * 1000, 1)}

    m_open = re.match(r"^(?:open|launch|start)\s+(.+)$", cmd)
    if m_open:
        target = m_open.group(1).strip()
        launched = _launch_app(target)
        if launched:
            return {
                "handled": True,
                "action": f"open:{launched}",
                "ms": round((time.perf_counter() - t0) * 1000, 1),
            }

    m_focus = re.match(r"^(?:focus|switch to|go to)\s+(.+)$", cmd)
    if m_focus:
        needle = m_focus.group(1).strip()
        root = auto.GetRootControl()
        for child in root.GetChildren():
            title = (child.Name or "").lower()
            if needle in title and title != "itsyour":
                try:
                    child.SetActive()
                    child.SetFocus()
                    return {
                        "handled": True,
                        "action": f"focus:{child.Name}",
                        "ms": round((time.perf_counter() - t0) * 1000, 1),
                    }
                except Exception:
                    pass

    return None
