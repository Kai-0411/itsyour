from __future__ import annotations

from collections import deque
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any, Deque, Dict, Optional
from mcp.server.mcpserver import MCPServer

from engine.brain import run_goal_loop
from engine.executor import act_on_element
from engine.look import capture_on_demand
from engine.router import route_local_command
from engine.safety import check_action_safety, clear_halt, trigger_halt
from engine.screen import get_cached_element, scan_foreground_ui
from engine.settings_store import KEY_ACCOUNTS, SettingsStore
from engine.ui_bridge import UI_IPC_HOST, UI_IPC_PORT, send_ui_event


_VALID_MODES = ("dry-run", "guide", "background", "drive")
_store = SettingsStore()


def _is_ui_running(timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((UI_IPC_HOST, UI_IPC_PORT), timeout=timeout):
            return True
    except OSError:
        return False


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


@mcp.tool()
def itsyours_status() -> Dict[str, Any]:
    """Inspect whether the ItsYour notch UI is running, plus mode, provider, model, and configured key names (never secret values)."""
    s = _store.load_settings()
    key_names = [k for k in KEY_ACCOUNTS if _store.vault.has(k)]
    eff_mode = "background" if (s.mode == "drive" and not s.drive_consent) else s.mode
    return {
        "app_connected": _is_ui_running(),
        "mode": s.mode,
        "effective_mode": eff_mode,
        "drive_consent": bool(s.drive_consent),
        "provider": s.provider,
        "model": s.model,
        "voice_language": s.voice_language,
        "configured_key_names": key_names,
        "recent_actions_count": len(_history),
    }


@mcp.tool()
def itsyours_launch_app(wait_seconds: float = 6.0) -> Dict[str, Any]:
    """Launch the ItsYour desktop notch UI (itsyour_ui.py) if it is not already running."""
    if _is_ui_running():
        return {"launched": False, "already_running": True, "connected": True}

    ui_script = Path(__file__).resolve().parent / "itsyour_ui.py"
    if not ui_script.exists():
        return {"launched": False, "already_running": False, "connected": False, "error": f"Missing {ui_script}"}

    kwargs: Dict[str, Any] = {
        "cwd": str(ui_script.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    subprocess.Popen([sys.executable, str(ui_script)], **kwargs)

    deadline = time.monotonic() + max(0.5, min(15.0, float(wait_seconds)))
    connected = False
    while time.monotonic() < deadline:
        if _is_ui_running():
            connected = True
            break
        time.sleep(0.25)

    _record(f"launch_app (connected={connected})")
    return {"launched": True, "already_running": False, "connected": connected}


@mcp.tool()
def ui_set_mode(mode: str) -> Dict[str, Any]:
    """Switch ItsYour mode ('dry-run', 'guide', 'background', 'drive'). Note: 'drive' still requires drive_consent in the app UI."""
    m = (mode or "").lower().strip()
    if m not in _VALID_MODES:
        return {"ok": False, "error": f"Invalid mode '{mode}'. Choose from: {', '.join(_VALID_MODES)}"}
    s = _store.load_settings()
    s.mode = m
    _store.save_settings(s)
    eff = "background" if (m == "drive" and not s.drive_consent) else m
    _record(f"set_mode: {m} (effective={eff})")
    return {"ok": True, "mode": m, "effective_mode": eff, "drive_consent": bool(s.drive_consent)}


@mcp.tool()
def ui_run_task(goal: str, mode: Optional[str] = None, max_rounds: int = 12) -> Dict[str, Any]:
    """Run a multi-step desktop goal via ItsYour's run_goal_loop (honoring Safety Gate and effective mode)."""
    text = (goal or "").strip()
    if not text:
        return {"ok": False, "error": "Goal text cannot be empty."}
    s = _store.load_settings()
    if mode is not None:
        m = mode.lower().strip()
        if m not in _VALID_MODES:
            return {"ok": False, "error": f"Invalid mode '{mode}'. Choose from: {', '.join(_VALID_MODES)}"}
        s.mode = m
    eff = "background" if (s.mode == "drive" and not s.drive_consent) else s.mode

    send_ui_event({"type": "acting", "text": f"[{eff}] {text[:40]}"})
    summary = run_goal_loop(
        goal=text,
        settings=s,
        vault=_store.vault,
        on_status=lambda msg: send_ui_event({"type": "acting", "text": msg[:60]}),
        on_cursor=lambda x, y: send_ui_event({"type": "cursor_move", "x": int(x), "y": int(y)}),
        on_confirm=lambda detail: False,  # Safe default over MCP: never auto-approve risky actions
        max_rounds=max(1, min(12, int(max_rounds))),
        on_guide=lambda x, y, lbl: send_ui_event({"type": "cursor_move", "x": int(x), "y": int(y)}),
    )
    send_ui_event({"type": "finish_acting", "delay_ms": 650})
    _record(f"run_task[{eff}]: {summary[:60]}")
    return {"ok": True, "mode": eff, "summary": summary}


if __name__ == "__main__":
    mcp.run()
