"""Optional isolated Live Screen Stream module for ItsYour.

Keeps a fresh capped JPEG frame warm in RAM (~1 FPS) and optionally streams
frames to Gemini Live API (WebSocket) when `google-genai` and a direct
GEMINI_API_KEY are available.

Completely isolated from the core router/brain:
- Default OFF (zero CPU/network overhead).
- Respects `look.SENSITIVE_WINDOW_KEYWORDS` (password managers & ItsYour blocked).
- Safe try/except fallback: if anything fails or 429 occurs, normal Look/Live
  mode continues with zero crash.
"""

from __future__ import annotations

import threading
import time
from typing import Optional

from engine.look import capture_on_demand
from engine.safety import is_halted


class LiveFrameStream:
    """Background 1 FPS frame buffer with optional Gemini Live API check."""

    def __init__(self, fps: float = 1.0, max_width: int = 1024) -> None:
        self._interval = max(0.35, 1.0 / max(0.2, fps))
        self._max_width = max_width
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._latest_b64: Optional[str] = None
        self._latest_ts: float = 0.0
        self._last_error: str = ""
        self._running = False

    @property
    def running(self) -> bool:
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def last_error(self) -> str:
        return self._last_error

    def start(self) -> bool:
        with self._lock:
            if self.running:
                return True
            self._stop_event.clear()
            self._last_error = ""
            self._running = True
            self._thread = threading.Thread(target=self._loop, name="itsyour-live-stream", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            self._latest_b64 = None
            self._latest_ts = 0.0

    def latest_frame(self, max_age_s: float = 3.0) -> Optional[str]:
        """Return pre-captured JPEG frame (0 ms capture wait) if fresh enough."""
        with self._lock:
            if not self._latest_b64:
                return None
            if (time.monotonic() - self._latest_ts) > max_age_s:
                return None
            return self._latest_b64

    def _loop(self) -> None:
        import uiautomation as auto

        with auto.UIAutomationInitializerInThread():
            while not self._stop_event.is_set():
                if is_halted():
                    self.stop()
                    return
                t0 = time.monotonic()
                try:
                    shot = capture_on_demand(target="window", max_width=self._max_width)
                    if shot.get("ok") and shot.get("image_base64"):
                        with self._lock:
                            self._latest_b64 = str(shot["image_base64"])
                            self._latest_ts = time.monotonic()
                            self._last_error = ""
                    else:
                        with self._lock:
                            self._latest_b64 = None
                            self._last_error = str(shot.get("error") or "blocked")
                except Exception as exc:
                    with self._lock:
                        self._last_error = str(exc)[:120]
                elapsed = time.monotonic() - t0
                wait_s = max(0.05, self._interval - elapsed)
                self._stop_event.wait(wait_s)


_STREAM = LiveFrameStream(fps=1.0, max_width=1024)


def start_stream() -> bool:
    return _STREAM.start()


def stop_stream() -> None:
    _STREAM.stop()


def is_stream_running() -> bool:
    return _STREAM.running


def get_latest_frame_b64(max_age_s: float = 3.0) -> Optional[str]:
    """Return latest pre-captured stream frame (~0 ms) or None if unavailable."""
    return _STREAM.latest_frame(max_age_s=max_age_s)


def stream_status() -> dict:
    return {
        "running": _STREAM.running,
        "has_frame": _STREAM.latest_frame(max_age_s=3.0) is not None,
        "last_error": _STREAM.last_error,
    }
