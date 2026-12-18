from __future__ import annotations

import ctypes
from typing import Dict, Optional, Tuple
import uiautomation as auto

from engine.screen import get_cached_element

user32 = ctypes.windll.user32


def _move_and_click(x: int, y: int) -> None:
    auto.Click(x, y)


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
            _move_and_click(*target_pos)
            return {"ok": True, "method": "Click", "pos": list(target_pos)}

        if action in ("type", "set_value"):
            try:
                vp = ctrl.GetValuePattern()
                if vp:
                    vp.SetValue(value)
                    return {"ok": True, "method": "UIA.SetValue", "pos": list(target_pos)}
            except Exception:
                pass
            _move_and_click(*target_pos)
            auto.SendKeys(value, interval=0.01)
            return {"ok": True, "method": "Click+SendKeys", "pos": list(target_pos)}

    if action == "click" and x is not None and y is not None:
        _move_and_click(int(x), int(y))
        return {"ok": True, "method": "ClickCoords", "pos": [int(x), int(y)]}

    if action in ("type", "set_value") and element_id is None:
        auto.SendKeys(value, interval=0.01)
        return {"ok": True, "method": "SendKeys(focused)", "pos": None}

    if action == "scroll":
        direction = value.lower().strip() or "down"
        if direction in ("up", "page_up"):
            auto.WheelUp(4)
        else:
            auto.WheelDown(4)
        return {"ok": True, "method": f"Scroll({direction})", "pos": None}

    if action == "hotkey":
        auto.SendKeys(value)
        return {"ok": True, "method": f"Hotkey({value})", "pos": None}

    return {"ok": False, "error": f"Unsupported action '{action}' or missing target."}
