from __future__ import annotations

import re
import threading
from typing import Dict, Optional


_halt_event = threading.Event()

DANGEROUS_TEXT_PATTERNS = [
    re.compile(r"\brm\s+-rf\b", re.IGNORECASE),
    re.compile(r"\bremove-item\b.*-recurse", re.IGNORECASE),
    re.compile(r"\bdel\s+/[fqsa]+\b", re.IGNORECASE),
    re.compile(r"\bformat\s+[a-z]:", re.IGNORECASE),
    re.compile(r"\breg\s+delete\b", re.IGNORECASE),
    re.compile(r"\bshutdown\s+/[rs]\b", re.IGNORECASE),
]

RISKY_ACTION_KEYWORDS = (
    "send",
    "delete",
    "remove",
    "trash",
    "pay",
    "purchase",
    "checkout",
    "buy now",
    "transfer",
    "wire",
    "submit order",
    "place order",
)


def trigger_halt() -> None:
    _halt_event.set()


def clear_halt() -> None:
    _halt_event.clear()


def is_halted() -> bool:
    return _halt_event.is_set()


def check_action_safety(
    action: str,
    target_name: str = "",
    value: str = "",
    is_password: bool = False,
    ask_risky: bool = True,
) -> Dict[str, object]:
    """
    Validate an action before execution.
    Returns {"allowed": bool, "requires_confirm": bool, "reason": str}.
    """
    if is_halted():
        return {"allowed": False, "requires_confirm": False, "reason": "Halted by Esc×2 kill switch."}

    if is_password and action.lower() in ("type", "set_value"):
        return {"allowed": False, "requires_confirm": False, "reason": "Blocked: password field."}

    if value:
        for pat in DANGEROUS_TEXT_PATTERNS:
            if pat.search(value):
                return {
                    "allowed": False,
                    "requires_confirm": False,
                    "reason": "Blocked: dangerous shell command pattern.",
                }

    if ask_risky and action.lower() == "click" and target_name:
        lower_name = target_name.lower()
        for kw in RISKY_ACTION_KEYWORDS:
            if kw in lower_name:
                return {
                    "allowed": False,
                    "requires_confirm": True,
                    "reason": f"Risky action detected on '{target_name}'. Confirm in ItsYour notch.",
                }

    return {"allowed": True, "requires_confirm": False, "reason": ""}
