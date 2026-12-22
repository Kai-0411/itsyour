from __future__ import annotations

import ctypes
from typing import Dict, Optional, Tuple
import uiautomation as auto

from engine.screen import get_cached_element

user32 = ctypes.windll.user32


def _normalize_keys(keys: str) -> str:
    """Convert SendKeys/AHK-style shorthands (^v, !{Left}, +{Tab}) to uiautomation syntax ({Ctrl}v, {Alt}{Left})."""
    s = keys.strip()
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "^" and i + 1 < len(s):
            out.append("{Ctrl}")
            i += 1
        elif ch == "!" and i + 1 < len(s):
            out.append("{Alt}")
            i += 1
        elif ch == "+" and i + 1 < len(s):
            out.append("{Shift}")
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _is_point_covered(ctrl: auto.Control, x: int, y: int) -> Optional[str]:
    """Hit-test check (~2ms): return covering window title if another top-level window covers (x, y)."""
    try:
        import ctypes.wintypes as wt

        u32 = ctypes.windll.user32
        target_hwnd = int(ctrl.NativeWindowHandle or 0)
        if not target_hwnd:
            top = ctrl.GetTopLevelControl()
            target_hwnd = int(top.NativeWindowHandle or 0) if top is not None else 0
        if not target_hwnd:
            return None
        target_root = u32.GetAncestor(target_hwnd, 2) or target_hwnd  # GA_ROOT
        pt = wt.POINT(int(x), int(y))
        hit_hwnd = u32.WindowFromPoint(pt)
        if not hit_hwnd:
            return None
        hit_root = u32.GetAncestor(hit_hwnd, 2) or hit_hwnd
        if hit_root == target_root:
            return None
        # Same process (e.g. Chrome/Edge child window or popup) is NOT another app covering the target
        t_pid = wt.DWORD()
        h_pid = wt.DWORD()
        u32.GetWindowThreadProcessId(target_root, ctypes.byref(t_pid))
        u32.GetWindowThreadProcessId(hit_root, ctypes.byref(h_pid))
        if t_pid.value and t_pid.value == h_pid.value:
            return None
        buf = ctypes.create_unicode_buffer(128)
        u32.GetWindowTextW(hit_root, buf, 128)
        title = buf.value.strip()
        if title.lower() == "itsyour":
            return None
        return title or "another window"
    except Exception:
        return None


def _move_and_click(x: int, y: int) -> None:
    auto.Click(x, y)


def _double_click(x: int, y: int) -> None:
    """Reliable Windows double-click (uiautomation has no DoubleClick function)."""
    import time

    user32.SetCursorPos(int(x), int(y))
    for _ in range(2):
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP
        time.sleep(0.05)


def _drag_mouse(x1: int, y1: int, x2: int, y2: int, steps: int = 22) -> None:
    """Smooth Win32 drag using MOUSEEVENTF_MOVE|ABSOLUTE (works in Win11 Paint, WinUI 3, Electron, sliders)."""
    import time

    sw = max(1, user32.GetSystemMetrics(0) - 1)
    sh = max(1, user32.GetSystemMetrics(1) - 1)

    def _move_abs(px: int, py: int) -> None:
        ax = int(round(max(0, min(sw, px)) * 65535.0 / sw))
        ay = int(round(max(0, min(sh, py)) * 65535.0 / sh))
        user32.mouse_event(0x0001 | 0x8000, ax, ay, 0, 0)  # MOUSEEVENTF_MOVE | ABSOLUTE

    user32.SetCursorPos(int(x1), int(y1))
    _move_abs(int(x1), int(y1))
    time.sleep(0.08)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTDOWN
    time.sleep(0.08)
    n = max(6, min(40, int(steps)))
    for i in range(1, n + 1):
        t = i / float(n)
        cx = int(round(x1 + (x2 - x1) * t))
        cy = int(round(y1 + (y2 - y1) * t))
        _move_abs(cx, cy)
        time.sleep(0.015)
    time.sleep(0.05)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # MOUSEEVENTF_LEFTUP


def act_on_element(
    action: str,
    element_id: Optional[int] = None,
    value: str = "",
    x: Optional[int] = None,
    y: Optional[int] = None,
) -> Dict[str, object]:
    """Execute a UI action via UIA patterns first, with coordinate fallback."""
    action = action.lower().strip()
    target_pos: Optional[Tuple[int, int]] = None

    if element_id is not None:
        info = get_cached_element(element_id)
        if info is None:
            return {"ok": False, "error": f"Element id {element_id} not found. Run ui_observe first."}

        if info.is_password and action in ("type", "set_value"):
            return {"ok": False, "error": "Blocked: cannot type into a password field."}

        target_pos = info.center
        ctrl = info.control

        if action == "double_click":
            covered = _is_point_covered(ctrl, *target_pos)
            if covered:
                return {"ok": False, "error": f"Covered by '{covered}'. Close/move it or focus the target window first."}
            _double_click(*target_pos)
            return {"ok": True, "method": "DoubleClick", "pos": list(target_pos)}

        if action == "right_click":
            covered = _is_point_covered(ctrl, *target_pos)
            if covered:
                return {"ok": False, "error": f"Covered by '{covered}'. Close/move it or focus the target window first."}
            auto.RightClick(*target_pos)
            return {"ok": True, "method": "RightClick", "pos": list(target_pos)}

        if action == "click":
            try:
                inv = ctrl.GetInvokePattern()
                if inv:
                    inv.Invoke()
                    return {"ok": True, "method": "UIA.Invoke", "pos": list(target_pos)}
            except Exception:
                pass
            try:
                tog = ctrl.GetTogglePattern()
                if tog:
                    tog.Toggle()
                    return {"ok": True, "method": "UIA.Toggle", "pos": list(target_pos)}
            except Exception:
                pass
            covered = _is_point_covered(ctrl, *target_pos)
            if covered:
                return {"ok": False, "error": f"Covered by '{covered}'. Cannot safely click through another window."}
            _move_and_click(*target_pos)
            return {"ok": True, "method": "Click", "pos": list(target_pos)}

        if action in ("type", "set_value"):
            press_enter = value.lower().endswith("{enter}")
            clean_val = value[:-7] if press_enter else value
            try:
                vp = ctrl.GetValuePattern()
                if vp:
                    vp.SetValue(clean_val)
                    if press_enter:
                        auto.SendKeys("{Enter}")
                    return {"ok": True, "method": "UIA.SetValue", "pos": list(target_pos)}
            except Exception:
                pass
            _move_and_click(*target_pos)
            auto.SendKeys(value, interval=0.01)
            return {"ok": True, "method": "Click+SendKeys", "pos": list(target_pos)}

    if action == "click" and x is not None and y is not None:
        _move_and_click(int(x), int(y))
        return {"ok": True, "method": "ClickCoords", "pos": [int(x), int(y)]}

    if action == "double_click" and x is not None and y is not None:
        _double_click(int(x), int(y))
        return {"ok": True, "method": "DoubleClickCoords", "pos": [int(x), int(y)]}

    if action == "drag" and x is not None and y is not None:
        # Expects end coords packed in value as "x2,y2"
        parts = [p.strip() for p in str(value or "").split(",")]
        if len(parts) == 2:
            x2, y2 = int(float(parts[0])), int(float(parts[1]))
            _drag_mouse(int(x), int(y), x2, y2)
            return {"ok": True, "method": f"Drag({int(x)},{int(y)}->{x2},{y2})", "pos": [x2, y2]}
        return {"ok": False, "error": "drag requires x, y (start) and value='x2,y2' (end)."}

    if action == "right_click" and x is not None and y is not None:
        auto.RightClick(int(x), int(y))
        return {"ok": True, "method": "RightClickCoords", "pos": [int(x), int(y)]}

    if action in ("type", "set_value") and element_id is None:
        auto.SendKeys(value, interval=0.01)
        return {"ok": True, "method": "SendKeys(focused)", "pos": None}

    if action == "scroll":
        direction = value.lower().strip() or "down"
        # Ensure mouse cursor sits inside the active foreground window's content area
        # so wheel events scroll the page/document instead of a toolbar or another window.
        try:
            import ctypes.wintypes as wt

            u32 = ctypes.windll.user32
            fg = u32.GetForegroundWindow()
            if fg:
                r = wt.RECT()
                u32.GetWindowRect(fg, ctypes.byref(r))
                ww, wh = r.right - r.left, r.bottom - r.top
                if ww > 120 and wh > 160:
                    pt = wt.POINT()
                    u32.GetCursorPos(ctypes.byref(pt))
                    in_content = (r.left + 40 <= pt.x <= r.right - 40) and (r.top + 140 <= pt.y <= r.bottom - 40)
                    if not in_content:
                        u32.SetCursorPos(r.left + ww // 2, r.top + max(180, wh // 2))
        except Exception:
            pass
        if direction in ("up", "page_up"):
            auto.WheelUp(4)
        else:
            auto.WheelDown(4)
        return {"ok": True, "method": f"Scroll({direction})", "pos": None}

    if action == "hotkey":
        norm = _normalize_keys(value)
        auto.SendKeys(norm, waitTime=0.25)
        return {"ok": True, "method": f"Hotkey({norm})", "pos": None}

    return {"ok": False, "error": f"Unsupported action '{action}' or missing target."}
