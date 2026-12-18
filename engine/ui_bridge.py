from __future__ import annotations

import json
import socket
from typing import Any, Dict


UI_IPC_HOST = "127.0.0.1"
UI_IPC_PORT = 47910


def send_ui_event(payload: Dict[str, Any], timeout: float = 0.25) -> bool:
    """
    Send a non-blocking JSON-line event to the running ItsYour Dynamic Island UI.
    Fails silently if the UI is not currently open so MCP tools always work standalone.
    """
    try:
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with socket.create_connection((UI_IPC_HOST, UI_IPC_PORT), timeout=timeout) as sock:
            sock.sendall(data)
        return True
    except OSError:
        return False
