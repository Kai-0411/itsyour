from __future__ import annotations

import base64
import io
from typing import Dict
import mss
from PIL import Image
import uiautomation as auto


SENSITIVE_WINDOW_KEYWORDS = ("1password", "bitwarden", "keepass", "windows security", "itsyour")


def capture_on_demand(target: str = "window", max_width: int = 1280) -> Dict[str, object]:
    """
    On-demand screenshot via mss (only used when UI Automation names are not enough).
    Excludes sensitive password-manager windows and ItsYour itself.
    """
    fg = auto.GetForegroundControl()
    title = (fg.Name or "").strip() if fg else ""
    lower_title = title.lower()
    for kw in SENSITIVE_WINDOW_KEYWORDS:
        if kw in lower_title:
            return {
                "ok": False,
                "error": f"Blocked screenshot of sensitive/self window: '{title}'.",
            }

    with mss.mss() as sct:
        monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        region = dict(monitor)

        if target == "window" and fg is not None:
            rect = fg.BoundingRectangle
            if rect.width() > 40 and rect.height() > 40:
                region = {
                    "left": max(monitor["left"], rect.left),
                    "top": max(monitor["top"], rect.top),
                    "width": min(rect.width(), monitor["width"]),
                    "height": min(rect.height(), monitor["height"]),
                }

        shot = sct.grab(region)
        img = Image.frombytes("RGB", shot.size, shot.rgb)

    if img.width > max_width:
        ratio = max_width / float(img.width)
        img = img.resize((max_width, int(round(img.height * ratio))), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=78, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return {
        "ok": True,
        "target": target,
        "window_title": title,
        "width": img.width,
        "height": img.height,
        "mime_type": "image/jpeg",
        "image_base64": b64,
    }
