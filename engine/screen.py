from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple
import uiautomation as auto


INTERACTIVE_TYPES = {
    "ButtonControl",
    "EditControl",
    "CheckBoxControl",
    "RadioButtonControl",
    "ComboBoxControl",
    "MenuItemControl",
    "TabItemControl",
    "ListItemControl",
    "HyperlinkControl",
    "TreeItemControl",
    "SliderControl",
    "DocumentControl",
}


@dataclass
class UIElementInfo:
    id: int
    control_type: str
    name: str
    value: str
    center: Tuple[int, int]
    rect: Tuple[int, int, int, int]
    is_password: bool
    control: auto.Control


_last_elements: Dict[int, UIElementInfo] = {}


def get_cached_element(element_id: int) -> Optional[UIElementInfo]:
    return _last_elements.get(element_id)


def list_open_windows(limit: int = 15) -> List[Dict[str, object]]:
    windows: List[Dict[str, object]] = []
    with auto.UIAutomationInitializerInThread():
        try:
            root = auto.GetRootControl()
            children = root.GetChildren()
        except Exception:
            return windows

        for child in children:
            try:
                name = (child.Name or "").strip()
                if not name or name == "ItsYour":
                    continue
                rect = child.BoundingRectangle
                if rect.width() <= 0 or rect.height() <= 0:
                    continue
                windows.append(
                    {
                        "title": name,
                        "process_id": child.ProcessId,
                        "rect": [rect.left, rect.top, rect.right, rect.bottom],
                    }
                )
                if len(windows) >= limit:
                    break
            except Exception:
                continue
    return windows


def scan_foreground_ui(max_elements: int = 120, max_depth: int = 10) -> Dict[str, object]:
    """Scan the foreground window via Windows UI Automation (no screenshot)."""
    global _last_elements
    _last_elements = {}

    with auto.UIAutomationInitializerInThread():
        try:
            fg = auto.GetForegroundControl()
        except Exception:
            fg = None
        if fg is None:
            return {"window_title": "", "elements": [], "open_windows": list_open_windows()}

        win = fg
        try:
            root = auto.GetRootControl()
            while win is not None and win.ControlTypeName != "WindowControl":
                parent = win.GetParentControl()
                if parent is None or parent == root:
                    break
                win = parent
            win_title = (win.Name or fg.Name or "").strip()
        except Exception:
            win_title = ""

        if win_title == "ItsYour":
            return {"window_title": "ItsYour", "elements": [], "open_windows": list_open_windows()}

        elements_out: List[Dict[str, object]] = []
        queue: List[Tuple[auto.Control, int]] = [(win, 0)]
        next_id = 1

        while queue and len(elements_out) < max_elements:
            ctrl, depth = queue.pop(0)
            if depth > max_depth:
                continue

            try:
                ctype = ctrl.ControlTypeName
            except Exception:
                continue

            if ctype in INTERACTIVE_TYPES:
                try:
                    rect = ctrl.BoundingRectangle
                    if rect.width() > 2 and rect.height() > 2:
                        name = (ctrl.Name or "").strip()
                        is_pw = False
                        try:
                            is_pw = bool(ctrl.IsPassword)
                        except Exception:
                            is_pw = False

                        val = ""
                        if not is_pw:
                            try:
                                vp = ctrl.GetValuePattern()
                                if vp:
                                    val = (vp.Value or "").strip()[:80]
                            except Exception:
                                pass

                        if name or val or ctype == "EditControl":
                            cx = (rect.left + rect.right) // 2
                            cy = (rect.top + rect.bottom) // 2
                            info = UIElementInfo(
                                id=next_id,
                                control_type=ctype.replace("Control", ""),
                                name=name[:80],
                                value=val,
                                center=(cx, cy),
                                rect=(rect.left, rect.top, rect.right, rect.bottom),
                                is_password=is_pw,
                                control=ctrl,
                            )
                            _last_elements[next_id] = info
                            elements_out.append(
                                {
                                    "id": next_id,
                                    "type": info.control_type,
                                    "name": info.name,
                                    "value": info.value,
                                    "center": [cx, cy],
                                    "is_password": is_pw,
                                }
                            )
                            next_id += 1
                except Exception:
                    pass

            try:
                for child in ctrl.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                pass

    return {
        "window_title": win_title,
        "elements": elements_out,
        "open_windows": list_open_windows(),
    }
