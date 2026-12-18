from __future__ import annotations

from collections import deque
from typing import Any, Deque, Dict, Optional
from mcp.server.mcpserver import MCPServer

from engine.executor import act_on_element
from engine.look import capture_on_demand
from engine.router import route_local_command
from engine.safety import check_action_safety, clear_halt, trigger_halt
from engine.screen import get_cached_element, scan_foreground_ui
from engine.ui_bridge import send_ui_event


mcp = MCPServer("ItsYour")
_history: Deque[str] = deque(maxlen=8)


def _record(entry: str) -> None:
    _history.appendleft(entry)


@mcp.tool()
def ui_observe(max_elements: int = 80) -> Dict[str, Any]:
    """
    Scan the active Windows foreground window via UI Automation (no screenshot).
    Returns window_title, numbered interactive elements with center coordinates,
    and open_windows list.
    """
    send_ui_event({"type": "acting", "text": "UIA: Scanning screen..."})
    snap = scan_foreground_ui(max_elements=max_elements)
    title = str(snap.get("window_title") or "Desktop")
    count = len(snap.get("elements", []))
    _record(f"observe: {title} ({count} ctrls)")
    send_ui_event({"type": "idle"})
    return snap


@mcp.tool()
def ui_act(
    action: str,
    element_id: Optional[int] = None,
    value: str = "",
    x: Optional[int] = None,
    y: Optional[int] = None,
    ask_risky: bool = True,
) -> Dict[str, Any]:
    """
    Execute an action ('click', 'type', 'set_value', 'scroll', 'hotkey') on a
    cached element_id from ui_observe or at (x, y). Runs Safety Gate checks first
    and animates the ItsYour droplet cursor to the target.
    """
    clear_halt()
    info = get_cached_element(element_id) if element_id is not None else None
    safety = check_action_safety(
        action=action,
        target_name=info.name if info else "",
        value=value,
        is_password=info.is_password if info else False,
        ask_risky=ask_risky,
    )
    if not safety["allowed"]:
        if safety["requires_confirm"]:
            send_ui_event({"type": "confirm", "text": str(safety["reason"])})
        _record(f"blocked: {safety['reason']}")
        return {"ok": False, "blocked": True, "requires_confirm": safety["requires_confirm"], "error": safety["reason"]}

    send_ui_event({"type": "acting", "text": f"{action} #{element_id or ''}".strip()})
    result = act_on_element(action=action, element_id=element_id, value=value, x=x, y=y)
    pos = result.get("pos")
    if isinstance(pos, list) and len(pos) == 2:
        send_ui_event({"type": "cursor_move", "x": int(pos[0]), "y": int(pos[1])})
    _record(f"act: {action} -> {result.get('method', result.get('error'))}")
    send_ui_event({"type": "finish_acting", "delay_ms": 650})
    return result


@mcp.tool()
def screen_look(target: str = "window") -> Dict[str, Any]:
    """
    On-demand screenshot via mss ('window' or 'full'). Only use when ui_observe
    does not provide enough information (e.g. images, charts, canvas).
    """
    send_ui_event({"type": "acting", "text": f"Look: {target}..."})
    shot = capture_on_demand(target=target)
    _record(f"look: {target} ({'ok' if shot.get('ok') else shot.get('error')})")
    send_ui_event({"type": "idle"})
    return shot


@mcp.tool()
def ui_route(command: str) -> Dict[str, Any]:
    """
    Run a fast zero-AI local command (e.g. 'open notepad', 'scroll down',
    'volume up', 'mute', 'focus chrome', 'stop'). Returns handled=False if
    the command needs full ui_observe + ui_act planning.
    """
    res = route_local_command(command)
    if res and res.get("handled"):
        action = str(res["action"])
        ms = res["ms"]
        send_ui_event({"type": "acting", "text": f"Local ({ms} ms): {action}"})
        _record(f"route: {command} ({ms} ms)")
        send_ui_event({"type": "finish_acting", "delay_ms": 650})
        return res
    return {"handled": False, "command": command}


@mcp.tool()
def ui_status() -> Dict[str, Any]:
    """Return the last 8 in-memory actions (never written to disk)."""
    return {"recent_actions": list(_history)}


@mcp.tool()
def stop_all() -> Dict[str, Any]:
    """Immediately halt active UI visual state and return the cursor under the notch."""
    trigger_halt()
    send_ui_event({"type": "idle"})
    _record("stop_all")
    return {"ok": True, "state": "idle"}


if __name__ == "__main__":
    mcp.run()
