from __future__ import annotations

from collections import deque
import ctypes
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Callable, Dict, List, Optional

import requests

from engine.executor import act_on_element
from engine.look import capture_on_demand
from engine.router import (
    _detect_browser_hint,
    _launch_app,
    _open_url_in_browser,
    adjust_brightness,
    adjust_master_volume,
    get_battery_status,
    media_control,
    route_local_command,
    set_brightness,
    set_master_volume,
    toggle_master_mute,
    toggle_radio,
)
from engine.safety import check_action_safety, clear_halt, is_halted
from engine.screen import get_cached_element, scan_foreground_ui
from engine.settings_store import AppSettings, KeyVault, StepRecord, TaskRecord, provider_for


_HTTP_SESSION = requests.Session()
# OsmoDive-style 8-turn in-memory follow-up buffer (RAM only, never written to disk)
_RECENT_TURNS: "deque[str]" = deque(maxlen=8)


def clear_recent_turns() -> None:
    """Clear short RAM turn memory so a stopped/killed task never leaks into the next task."""
    _RECENT_TURNS.clear()

VALID_TOOLS_HINT = "Valid tools: click, click_xy, double_click, right_click, drag, type, copy_text, read_clipboard, copy_image, file_op, hotkey, scroll, volume, system, open_url, open_app, window, wait, look, done."


SYSTEM_PROMPT = """You are ItsYour, a fast Windows desktop automation brain (inspired by OsmoDive).
You receive the user's goal, recent turns (short RAM memory), current steps, and numbered Windows UI Automation controls.
Respond with ONLY ONE JSON object on a single line — no markdown, no extra text:
- {"action": "volume", "delta": 5}               (adjust volume by exact percent, e.g. +5 or -10)
- {"action": "volume", "percent": 70}            (set exact master volume 0-100)
- {"action": "volume", "mute": true}             (toggle mute)
- {"action": "system", "op": "brightness", "percent": 50} (or "delta": 10/-10)
- {"action": "system", "op": "wifi", "state": "on"}       (state: on | off | open)
- {"action": "system", "op": "bluetooth", "state": "on"}  (state: on | off | open)
- {"action": "system", "op": "media", "cmd": "play_pause"} (cmd: play_pause | next | prev)
- {"action": "system", "op": "battery"}                   (read battery % and charging status)
- {"action": "open_url", "url": "https://...", "browser": "<name>"} (open URL; pass browser name if user requested a specific browser)
- {"action": "open_app", "name": "notepad"}      (launch an installed Windows app by name)
- {"action": "window", "op": "focus", "name": "Chrome"} (op: focus | minimize | maximize | close | snap_left | snap_right | resize | move | center | pin | unpin; resize supports w/h OR relative scale e.g. 1.15/0.85 OR dw/dh; move supports dx/dy OR x/y)
- {"action": "wait", "seconds": 2}               (pause 0.1-10s for page/app/download to load)
- {"action": "click", "id": 4}                   (single-click UIA element id)
- {"action": "click_xy", "x": 500, "y": 300, "kind": "click"} (coordinate click for PDF/canvas/games without UIA id; kind: click | double_click | right_click)
- {"action": "double_click", "id": 4}            (double-click UIA element id / desktop icon / file)
- {"action": "right_click", "id": 4}             (right-click UIA element id to open context menu)
- {"action": "drag", "x1": 400, "y1": 350, "x2": 700, "y2": 650} (smooth mouse drag for drawing shapes in Paint, moving sliders, or drag-and-drop; after dragging, call look or done — do NOT click the shape tool again!)
- {"action": "type", "id": 2, "value": "text"}   (type into UIA element id; omit id to type into focused input)
- {"action": "copy_text", "text": "..."}           (put exact text onto Windows clipboard cleanly — use when copying a specific section like description/paragraph/quote/code instead of Ctrl+A whole page!)
- {"action": "read_clipboard"}                     (read current Windows clipboard text to verify what was copied)
- {"action": "copy_image", "path": "C:\\...\\img.png"} (or {"action":"copy_image","x1":0,"y1":0,"x2":400,"y2":300} — copy local image file or screen region to clipboard)
- {"action": "file_op", "op": "list", "path": "C:\\..."} (fast file/folder ops: list | exists | mkdir | rename | move | copy | read_text | write_text; pass dest/content as needed)
- {"action": "hotkey", "value": "{Enter}"}       (send key: {Enter}, ^l, ^t, !{Left}, !{F4}, etc.)
- {"action": "scroll", "value": "down", "count": 3} (scroll up/down; optional count 1-10)
- {"action": "look", "target": "window"}         (request a screenshot ONLY when UIA names are missing/unclear)
- {"action": "done", "summary": "Done"}          (when goal is complete or impossible)
- {"actions": [<2-4 sequential actions>]}        (PREFERRED whenever next 2-4 steps are obvious — saves round-trips!)
Rules:
- ALWAYS batch obvious consecutive steps into {"actions": [...]} instead of returning 1 tiny step at a time! Examples:
  * Searching a site: {"actions":[{"action":"open_url","url":"https://www.youtube.com/results?search_query=python","browser":"msedge"},{"action":"wait","seconds":2}]} — NEVER waste separate calls on open_app msedge -> open_url youtube -> hotkey / -> type!
  * Typing in a box: {"actions":[{"action":"type","id":2,"value":"text"},{"action":"hotkey","value":"{Enter}"}]}
  * Copying to another app: {"actions":[{"action":"hotkey","value":"^c"},{"action":"open_app","name":"excel"},{"action":"wait","seconds":2}]}
- Only return a single action when the next step truly depends on seeing new screen controls/IDs.
- Use Recent turns to resolve follow-ups like "10% niche karo" (volume), "thoda aur bada karo" (window resize scale 1.15), "usko band karo" (last app/tab), or "ek aur baar".
- NEVER return "done" immediately just because a similar goal appears in Recent turns — always execute the user's new request unless the current Active window/Controls already prove it is open right now.
- For volume requests ("5% badhao", "10% kam", "70% kar do"), ALWAYS use the "volume" tool — NEVER invent nircmd.exe, ms-settings, or web searches.
- To click a search result link on a webpage, pick a Hyperlink control (or use open_url) — NEVER click a browser TabItem matching the page already open.
- NEVER guess fake .exe names or unrelated websites (anti-guessing). If a tool returns an error, read the reason and adapt or stop with "done".
- NEVER use ^a (Ctrl+A) + ^c to copy a specific section (description, paragraph, email body, code, quote) — that grabs menus/comments/ads too! Expand collapsed sections (e.g. "...more" / "Show more") first, then put ONLY the requested text into the clipboard using {"action": "copy_text", "text": "..."}.
- Never repeat the same click on a control that already succeeded.
- After selecting a shape/drawing tool (e.g. Rectangle, Oval, Line, Brush), immediately call "drag" inside the visible canvas area (avoid toolbars/borders; use "look" if unsure). To draw another shape inside an existing shape, click empty canvas space first to commit the previous shape.
- For ordinal targets like "first/second/third video", count visible items carefully or use "look".
"""


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, object]],
) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = _HTTP_SESSION.post(
        url,
        json={
            "model": model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 600,
        },
        headers=headers,
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    return str(data["choices"][0]["message"]["content"]).strip()


def _call_gemini(
    api_key: str,
    model: str,
    prompt_text: str,
    image_b64: Optional[str] = None,
    timeout: int = 10,
) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts: List[Dict[str, object]] = [{"text": f"{SYSTEM_PROMPT}\n\n{prompt_text}"}]
    if image_b64:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image_b64}})
    resp = _HTTP_SESSION.post(
        url,
        json={
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.1, "maxOutputTokens": 600},
        },
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return str(data["candidates"][0]["content"]["parts"][0]["text"]).strip()


class _WarmClaudeSession:
    """Persistent warm `claude` process (OsmoDive-style) to eliminate per-step cold start."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._turns = 0
        self._model = ""

    def _start_locked(self, exe: str, model: str) -> None:
        self.stop_locked()
        args = [
            exe, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--tools", "",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--disable-slash-commands",
            "--no-session-persistence",
            "--system-prompt", SYSTEM_PROMPT,
        ]
        if model:
            args.extend(["--model", model])
        env = os.environ.copy()
        env["MAX_THINKING_TOKENS"] = "0"
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        self._turns = 0
        self._model = model

    def stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._turns = 0
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def ask(self, prompt_text: str, model: str = "", timeout: float = 35.0) -> str:
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude CLI ('claude') not found in PATH. Install & sign in to Claude Code first.")
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or self._turns >= 16 or self._model != model:
                self._start_locked(exe, model)
            proc = self._proc
            if proc is None or proc.stdin is None or proc.stdout is None:
                raise RuntimeError("Failed to start warm Claude session.")
            payload = json.dumps({"type": "user", "message": {"role": "user", "content": prompt_text}}) + "\n"
            try:
                proc.stdin.write(payload)
                proc.stdin.flush()
            except Exception as exc:
                self.stop_locked()
                raise RuntimeError(f"Warm Claude write failed: {exc}") from exc

            chunks: List[str] = []
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if is_halted():
                    self.stop_locked()
                    return '{"action": "done", "summary": "Stopped"}'
                line = proc.stdout.readline()
                if not line:
                    self.stop_locked()
                    raise RuntimeError("Warm Claude session closed unexpectedly.")
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                etype = event.get("type")
                if etype == "stream_event":
                    ev = event.get("event") or {}
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        chunks.append(str(delta["text"]))
                elif etype == "result":
                    if event.get("is_error"):
                        err = str(event.get("result") or "Claude error")[:160]
                        self.stop_locked()
                        raise RuntimeError(err)
                    self._turns += 1
                    text = "".join(chunks).strip() or str(event.get("result") or "").strip()
                    if self._turns >= 16:
                        self.stop_locked()
                    return text

            self.stop_locked()
            raise RuntimeError("Warm Claude timed out.")


_WARM_CLAUDE = _WarmClaudeSession()


def _call_claude_cli(prompt_text: str, model: str = "") -> str:
    try:
        return _WARM_CLAUDE.ask(prompt_text, model=model)
    except Exception:
        # Clean fallback to one-shot CLI if warm stream flags aren't supported
        exe = shutil.which("claude")
        if not exe:
            raise RuntimeError("Claude CLI ('claude') not found in PATH. Install & sign in to Claude Code first.")
        env = os.environ.copy()
        env["MAX_THINKING_TOKENS"] = "0"
        res = subprocess.run(
            [exe, "-p", f"{SYSTEM_PROMPT}\n\n{prompt_text}"],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
            env=env,
        )
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or "Claude CLI failed")
        return res.stdout.strip()


def _call_agy_cli(prompt_text: str) -> str:
    exe = shutil.which("agy")
    if not exe:
        raise RuntimeError("AGY CLI ('agy') not found in PATH. Install Antigravity CLI first.")
    res = subprocess.run(
        [exe, "-p", f"{SYSTEM_PROMPT}\n\n{prompt_text}"],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "AGY CLI failed")
    return res.stdout.strip()


def _parse_step_json(raw: str) -> List[Dict[str, object]]:
    cleaned = (raw or "").strip()
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, dict) and isinstance(parsed.get("actions"), list):
                batch = [a for a in parsed["actions"] if isinstance(a, dict) and "action" in a]
                if batch:
                    return batch
            if isinstance(parsed, dict) and "action" in parsed:
                return [parsed]
        except json.JSONDecodeError:
            pass

    # Rescue any complete {"action": ...} objects from truncated JSON batches
    rescued: List[Dict[str, object]] = []
    dec = json.JSONDecoder()
    idx = 0
    while idx < len(cleaned):
        pos = cleaned.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = dec.raw_decode(cleaned, pos)
            if isinstance(obj, dict) and "action" in obj:
                rescued.append(obj)
            idx = end
        except json.JSONDecodeError:
            idx = pos + 1
    if rescued:
        return rescued
    if "{" in cleaned:
        # Truncated JSON with no complete action: take a fresh look instead of falsely ending with 'done'
        return [{"action": "look", "target": "window"}]
    return [{"action": "done", "summary": cleaned[:80] or "Done"}]


def _set_clipboard_text(text: str) -> tuple[bool, str]:
    """Copy exact Unicode text directly onto the Windows clipboard (thread-safe)."""
    try:
        proc = subprocess.run(
            ["clip.exe"],
            input=text.encode("utf-16-le"),
            timeout=3,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            return True, f"Copied {len(text)} chars"
        return False, f"clip.exe exited {proc.returncode}"
    except Exception as exc:
        return False, str(exc)[:80]


def _strong_model_for(vendor: str, current_model: str) -> str:
    """Return a stronger fallback model for vision/stuck/ordinal tasks (OsmoDive Dual-Brain pattern)."""
    low = (current_model or "").lower()
    if vendor == "gemini":
        if "lite" in low:
            return current_model.replace("flash-lite", "flash").replace("FLASH-LITE", "flash")
        return current_model
    if vendor == "openrouter":
        return "google/gemini-2.5-flash" if "lite" in low else current_model
    if vendor == "openai":
        return "gpt-4o" if "mini" in low or "luna" in low else current_model
    if vendor == "anthropic":
        return "claude-sonnet-4-5" if "haiku" in low else current_model
    if vendor == "claude_cli":
        return "sonnet" if "haiku" in low else current_model
    return current_model


def _ask_model(
    settings: AppSettings,
    vault: KeyVault,
    prompt_text: str,
    image_b64: Optional[str] = None,
    use_strong: bool = False,
) -> List[Dict[str, object]]:
    spec = provider_for(settings.provider)
    active_settings = settings
    if use_strong:
        custom_strong = (getattr(settings, "strong_model", "auto") or "auto").strip()
        if custom_strong.lower() != "auto":
            strong_model = custom_strong
        else:
            strong_model = _strong_model_for(spec.vendor, (settings.model or spec.default_model).strip())
        if strong_model and strong_model != settings.model:
            from dataclasses import replace
            active_settings = replace(settings, model=strong_model)
    retry_codes = {429, 500, 502, 503, 504}
    is_escalated = use_strong and active_settings is not settings
    for attempt in range(1 if is_escalated else 3):
        try:
            return _ask_model_once(
                active_settings,
                vault,
                prompt_text,
                image_b64=image_b64,
                timeout=8 if is_escalated else 10,
            )
        except requests.Timeout:
            if is_escalated:
                return _ask_model_once(settings, vault, prompt_text, image_b64=image_b64, timeout=10)
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if is_escalated and status in (400, 404, 429, 500, 502, 503, 504):
                # Fallback to configured fast model if strong model fails, rate-limits, or errors
                return _ask_model_once(settings, vault, prompt_text, image_b64=image_b64, timeout=10)
            if status in retry_codes and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
        except urllib.error.HTTPError as exc:
            if is_escalated and exc.code in (400, 404, 429, 500, 502, 503, 504):
                return _ask_model_once(settings, vault, prompt_text, image_b64=image_b64, timeout=10)
            if exc.code in retry_codes and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return _ask_model_once(settings, vault, prompt_text, image_b64=image_b64, timeout=10)


def _ask_model_once(
    settings: AppSettings,
    vault: KeyVault,
    prompt_text: str,
    image_b64: Optional[str] = None,
    timeout: int = 10,
) -> Dict[str, object]:
    spec = provider_for(settings.provider)
    vendor = spec.vendor
    model = (settings.model or spec.default_model).strip()
    api_key = vault.get(spec.key_account) if spec.key_account else ""

    if vendor == "agy_cli":
        raw = _call_agy_cli(prompt_text)
        return _parse_step_json(raw)

    if vendor == "claude_cli":
        raw = _call_claude_cli(prompt_text, model=model)
        return _parse_step_json(raw)

    if vendor == "gemini" and api_key:
        raw = _call_gemini(api_key, model, prompt_text, image_b64=image_b64, timeout=timeout)
        return _parse_step_json(raw)

    if vendor in ("openai", "openrouter", "nvidia", "deepseek") and api_key:
        urls = {
            "openai": "https://api.openai.com/v1",
            "openrouter": "https://openrouter.ai/api/v1",
            "nvidia": "https://integrate.api.nvidia.com/v1",
            "deepseek": "https://api.deepseek.com/v1",
        }
        content: object = prompt_text
        if image_b64:
            content = [
                {"type": "text", "text": prompt_text},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
            ]
        raw = _call_openai_compat(
            urls[vendor],
            api_key,
            model,
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
        )
        return _parse_step_json(raw)

    if vendor == "ollama":
        content = (
            [{"type": "text", "text": prompt_text}, {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}]
            if image_b64
            else prompt_text
        )
        raw = _call_openai_compat(
            "http://127.0.0.1:11434/v1",
            "",
            model,
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
        )
        return _parse_step_json(raw)

    if vendor == "lmstudio":
        content = (
            [{"type": "text", "text": prompt_text}, {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}}]
            if image_b64
            else prompt_text
        )
        raw = _call_openai_compat(
            "http://127.0.0.1:1234/v1",
            "",
            model,
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": content}],
        )
        return _parse_step_json(raw)

    if vendor == "anthropic" and api_key:
        url = "https://api.anthropic.com/v1/messages"
        resp = _HTTP_SESSION.post(
            url,
            json={
                "model": model,
                "max_tokens": 280,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": prompt_text}],
            },
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        raw = str(data["content"][0]["text"]).strip()
        return _parse_step_json(raw)

    if shutil.which("claude"):
        raw = _call_claude_cli(prompt_text)
        return _parse_step_json(raw)

    raise RuntimeError(f"No API key or local model configured for '{settings.provider}'. Add one in Settings -> Models.")


def _effective_mode(settings: AppSettings) -> str:
    m = (settings.mode or "dry-run").lower().strip()
    if m == "drive" and not settings.drive_consent:
        return "background"
    return m if m in ("dry-run", "guide", "background", "drive") else "dry-run"


def _get_foreground_hwnd() -> int:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def _ui_sig(snap: Dict[str, object]) -> tuple:
    els = snap.get("elements") or []
    return (
        str(snap.get("window_title") or ""),
        tuple((str(e.get("type") or ""), str(e.get("name") or ""), str(e.get("value") or "")) for e in els[:90]),
    )


def _wait_for_foreground_change(prev_hwnd: int, max_wait: float = 2.0) -> bool:
    """OsmoDive-style smart wait: poll foreground HWND every 20ms until it changes or times out."""
    end = time.monotonic() + max_wait
    while time.monotonic() < end:
        if is_halted():
            return False
        cur = _get_foreground_hwnd()
        if cur and cur != prev_hwnd:
            return True
        time.sleep(0.02)
    return False


def _sleep_or_halt(seconds: float) -> bool:
    """Sleep in 50ms slices; returns True if halted early by Esc×2."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if is_halted():
            return True
        time.sleep(0.05)
    return is_halted()


def _find_guide_icon_pos(needle: str) -> Optional[tuple[int, int, str]]:
    try:
        import uiautomation as auto

        q = needle.lower().strip()
        if not q:
            return None

        # 1. Check Desktop icons first (e.g., Discord, Google Chrome, Microsoft Edge)
        desk = auto.PaneControl(Name="Program Manager")
        if desk.Exists(0.3, 0.1):
            lst = desk.ListControl(Name="Desktop")
            if lst.Exists(0.3, 0.1):
                for item in lst.GetChildren():
                    name = (item.Name or "").strip()
                    if q in name.lower():
                        rect = item.BoundingRectangle
                        if rect.width() > 4 and rect.height() > 4:
                            return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2, name)

        # 2. Check Windows Taskbar
        tb = auto.PaneControl(ClassName="Shell_TrayWnd")
        if tb.Exists(0.3, 0.1):
            start_pos = None
            for ctrl, _ in auto.WalkTree(tb, getChildren=lambda c: c.GetChildren(), maxDepth=6):
                name = (ctrl.Name or "").strip()
                low = name.lower()
                if q in low:
                    rect = ctrl.BoundingRectangle
                    if rect.width() > 4 and rect.height() > 4:
                        return ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2, name)
                if start_pos is None and low in ("start", "search"):
                    rect = ctrl.BoundingRectangle
                    if rect.width() > 4 and rect.height() > 4:
                        start_pos = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2, name)
            if start_pos is not None:
                return start_pos
    except Exception:
        pass
    return None


def run_goal_loop(
    goal: str,
    settings: AppSettings,
    vault: KeyVault,
    on_status: Callable[[str], None],
    on_cursor: Callable[[int, int], None],
    on_confirm: Callable[[str], bool],
    max_rounds: int = 12,
    task_record: Optional[TaskRecord] = None,
    on_guide: Optional[Callable[[int, int, str], None]] = None,
) -> str:
    """
    Step-by-step OsmoDive-style execution loop honoring mode:
    - dry-run: simulates & logs steps without clicking/typing/launching
    - guide: highlights target with Droplet Cursor without clicking/typing
    - background: runs UIA/local actions quietly
    - drive: full automation (requires settings.drive_consent, else falls back to background)
    """
    clear_halt()
    eff_mode = _effective_mode(settings)

    # Zero-AI fast router first (OsmoDive-style): handles single commands, Hinglish aliases,
    # direct Sites URL/search, and safe chained commands in ~5-30 ms before calling any LLM.
    clean_goal = goal.strip()
    is_single_local = len(clean_goal.split()) <= 3 and not re.search(r"\b(and|aur|then|phir)\b", clean_goal, re.IGNORECASE)
    if eff_mode in ("background", "drive"):
        routed = route_local_command(clean_goal)
        if routed and routed.get("handled"):
            out_msg = f"Local ({routed['ms']} ms): {routed['action']}"
            _RECENT_TURNS.append(f"{clean_goal} -> {routed['action']}")
            if task_record is not None:
                task_record.steps.append(
                    StepRecord(id=uuid.uuid4().hex, line=clean_goal, text=str(routed["action"]), ok=True, act=float(routed["ms"]))
                )
            return out_msg
    elif is_single_local and eff_mode in ("dry-run", "guide") and re.match(r"^(open|launch|start|focus)\s+", clean_goal, re.IGNORECASE):
        on_status(f"[{eff_mode}] {clean_goal}")
        if eff_mode == "guide" and on_guide is not None:
            app_word = re.sub(r"^(open|launch|start|focus)\s+", "", clean_goal, flags=re.IGNORECASE).strip(" .,?!;:")
            hit = _find_guide_icon_pos(app_word)
            if hit:
                on_guide(hit[0], hit[1], f"Step 1: {hit[2]}")
                if _sleep_or_halt(1.0):
                    return "Stopped by Esc×2"
        if task_record is not None:
            task_record.steps.append(
                StepRecord(id=uuid.uuid4().hex, line=f"[{eff_mode}] {clean_goal}", text="highlighted" if eff_mode == "guide" else "simulated (no input)", ok=True, act=1.0)
            )
        return f"[{eff_mode}] Previewed: {clean_goal}"

    steps_done: List[str] = []
    pending_img: Optional[str] = None
    last_click_sig: Optional[str] = None
    click_repeat_streak = 0
    scroll_streak = 0

    for round_idx in range(1, max_rounds + 1):
        if is_halted():
            return "Stopped by Esc×2"

        on_status(f"Step {round_idx}: Scanning UIA...")
        t_see0 = time.perf_counter()
        snap = scan_foreground_ui(max_elements=120)
        see_ms = round((time.perf_counter() - t_see0) * 1000, 1)

        fg_rect = None
        try:
            import ctypes.wintypes as wt
            r_fg = wt.RECT()
            fg_hwnd = _get_foreground_hwnd()
            if fg_hwnd and ctypes.windll.user32.GetWindowRect(fg_hwnd, ctypes.byref(r_fg)):
                fg_rect = [r_fg.left, r_fg.top, r_fg.right, r_fg.bottom]
        except Exception:
            pass
        recent_block = "\n".join(f"  {i}. {t}" for i, t in enumerate(_RECENT_TURNS, 1)) or "  (none)"
        prompt_text = (
            f"Goal (NEW request — execute this fresh, NEVER skip with 'done' based on past history): {goal}\n"
            f"Past turns (ONLY for resolving pronouns like 'it', 'usko', '10% niche'):\n{recent_block}\n"
            f"Steps so far in THIS run: {steps_done}\n"
            f"Active window: {snap.get('window_title')} (rect={fg_rect})\n"
            f"Open windows: {[w['title'] for w in snap.get('open_windows', [])]}\n"
            f"Controls: {json.dumps(snap.get('elements', [])[:90], ensure_ascii=False)}"
        )

        # Live Stream mode (isolated 1 FPS RAM frame buffer — ~0 ms capture wait) or Live Vision (fresh capture):
        if pending_img is None and getattr(settings, "stream_vision", False):
            try:
                from engine.live_stream import get_latest_frame_b64
                pending_img = get_latest_frame_b64(max_age_s=3.0)
            except Exception:
                pending_img = None
        if pending_img is None and (getattr(settings, "live_vision", False) or getattr(settings, "stream_vision", False)):
            live_shot = capture_on_demand(target="window", max_width=1024)
            if live_shot.get("ok"):
                pending_img = str(live_shot["image_base64"])

        # Dual-Brain escalation: ALWAYS use Light (fast) model by default (0 ms extra, ~0.5s);
        # escalate to Strong model ONLY when recovering from an ERROR or NO_UIA_CHANGE.
        last_step_note = steps_done[-1] if steps_done else ""
        needs_strong = bool("ERROR:" in last_step_note or "NO_UIA_CHANGE" in last_step_note)

        t_think0 = time.perf_counter()
        steps_batch = _ask_model(settings, vault, prompt_text, image_b64=pending_img, use_strong=needs_strong)
        if is_halted():
            return "Stopped by Esc×2"
        think_ms = round((time.perf_counter() - t_think0) * 1000, 1)
        pending_img = None

        for batch_idx, step in enumerate(steps_batch):
            if is_halted():
                return "Stopped by Esc×2"
            if batch_idx > 0 and eff_mode in ("background", "drive"):
                if _sleep_or_halt(0.12):
                    return "Stopped by Esc×2"

            action = str(step.get("action") or "done").lower()

            if action == "done":
                summary = str(step.get("summary") or "Done")
                _RECENT_TURNS.append(f"{clean_goal} -> {summary}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line="done", text=summary, ok=True, see=see_ms, think=think_ms)
                    )
                return summary

            if action == "volume":
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] volume {step}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                if step.get("mute"):
                    ok, msg = toggle_master_mute()
                elif step.get("percent") is not None:
                    ok, msg = set_master_volume(int(step["percent"]))
                elif step.get("delta") is not None:
                    ok, msg = adjust_master_volume(int(step["delta"]))
                else:
                    ok, msg = False, f"Invalid volume args. Use delta, percent (0-100), or mute. {VALID_TOOLS_HINT}"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"volume -> {msg}" if ok else f"volume -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line="volume", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "system":
                op = str(step.get("op") or "").lower().strip()
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] system {op}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                if op == "brightness":
                    if step.get("percent") is not None:
                        ok, msg = set_brightness(int(step["percent"]))
                    elif step.get("delta") is not None:
                        ok, msg = adjust_brightness(int(step["delta"]))
                    else:
                        ok, msg = False, "Use percent (0-100) or delta (+/-N) for brightness."
                elif op in ("wifi", "wi-fi", "bluetooth"):
                    ok, msg = toggle_radio(op, str(step.get("state") or "open"))
                elif op == "media":
                    ok, msg = media_control(str(step.get("cmd") or "play_pause"))
                elif op == "battery":
                    ok, msg = get_battery_status()
                else:
                    ok, msg = False, f"Unknown system op '{op}'. Use brightness, wifi, bluetooth, media, or battery. {VALID_TOOLS_HINT}"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"system({op}) -> {msg}" if ok else f"system({op}) -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"system {op}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "open_url":
                url = str(step.get("url") or "").strip()
                if not url.startswith(("https://", "http://", "spotify:")):
                    err = f"Invalid URL '{url}'. Must start with https://, http://, or spotify:. {VALID_TOOLS_HINT}"
                    steps_done.append(f"open_url -> ERROR: {err}")
                    continue
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] open_url {url}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                prev_hwnd = _get_foreground_hwnd()
                t_act0 = time.perf_counter()
                browser_hint = str(step.get("browser") or "").strip() or _detect_browser_hint(goal)
                try:
                    _open_url_in_browser(url, browser_hint)
                    _wait_for_foreground_change(prev_hwnd, max_wait=2.0)
                    ok, msg = True, f"Opened {url}" + (f" in {browser_hint}" if browser_hint else "")
                except Exception as exc:
                    ok, msg = False, f"Failed to open URL '{url}': {exc}. {VALID_TOOLS_HINT}"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"open_url({url}) -> {msg}" if ok else f"open_url({url}) -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"open_url {url[:50]}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "wait":
                try:
                    secs = max(0.1, min(10.0, float(step.get("seconds") or 1.0)))
                except (TypeError, ValueError):
                    secs = 1.0
                on_status(f"Step {round_idx}: waiting {secs:.1f}s...")
                t_act0 = time.perf_counter()
                if _sleep_or_halt(secs):
                    return "Stopped by Esc×2"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                steps_done.append(f"wait({secs:.1f}s) -> OK")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"wait {secs:.1f}s", text="waited", ok=True, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "window":
                op = str(step.get("op") or "focus").lower().strip()
                needle = str(step.get("name") or "").lower().strip()
                valid_ops = ("focus", "minimize", "maximize", "close", "snap_left", "snap_right", "resize", "move", "center", "pin", "unpin")
                if op not in valid_ops:
                    steps_done.append(f"window -> ERROR: unknown op '{op}'. Use {', '.join(valid_ops)}. {VALID_TOOLS_HINT}")
                    continue
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] window {op} {needle}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                ok, msg = False, f"Window '{needle}' not found. {VALID_TOOLS_HINT}"
                try:
                    import ctypes.wintypes as wt
                    import uiautomation as auto

                    def _work_area() -> tuple[int, int, int, int]:
                        rect = wt.RECT()
                        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
                        return (rect.left, rect.top, max(400, rect.right - rect.left), max(300, rect.bottom - rect.top))

                    root = auto.GetRootControl()
                    for child in root.GetChildren():
                        title = (child.Name or "").strip()
                        low = title.lower()
                        if not title or low == "itsyour":
                            continue
                        if not needle or needle in low:
                            hwnd = int(child.NativeWindowHandle or 0)
                            u32 = ctypes.windll.user32
                            if op == "focus":
                                if hwnd:
                                    u32.ShowWindow(hwnd, 9)  # SW_RESTORE
                                    u32.SetForegroundWindow(hwnd)
                                else:
                                    child.SetActive()
                                ok, msg = True, f"Focused '{title}'"
                            elif op == "minimize" and hwnd:
                                u32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                                ok, msg = True, f"Minimized '{title}'"
                            elif op == "maximize" and hwnd:
                                u32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
                                ok, msg = True, f"Maximized '{title}'"
                            elif op == "close" and hwnd:
                                u32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                                ok, msg = True, f"Closed '{title}'"
                            elif op == "pin" and hwnd:
                                u32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # TOPMOST | NOSIZE | NOMOVE | NOACTIVATE
                                ok, msg = True, f"Pinned '{title}' on top"
                            elif op == "unpin" and hwnd:
                                u32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # NOTOPMOST | NOSIZE | NOMOVE | NOACTIVATE
                                ok, msg = True, f"Unpinned '{title}'"
                            elif op in ("snap_left", "snap_right", "resize", "move", "center") and hwnd:
                                wx, wy, ww, wh = _work_area()
                                cur_rect = wt.RECT()
                                u32.GetWindowRect(hwnd, ctypes.byref(cur_rect))
                                cw = max(240, cur_rect.right - cur_rect.left)
                                ch = max(180, cur_rect.bottom - cur_rect.top)
                                cx, cy = cur_rect.left, cur_rect.top
                                if op == "snap_left":
                                    tx, ty, tw, th = wx, wy, ww // 2, wh
                                elif op == "snap_right":
                                    tx, ty, tw, th = wx + ww // 2, wy, ww - (ww // 2), wh
                                elif op == "center":
                                    tw, th = min(cw, ww), min(ch, wh)
                                    tx, ty = wx + (ww - tw) // 2, wy + (wh - th) // 2
                                elif op == "move":
                                    tw, th = cw, ch
                                    tx = int(step["x"]) if step.get("x") is not None else cx + int(step.get("dx") or 0)
                                    ty = int(step["y"]) if step.get("y") is not None else cy + int(step.get("dy") or 0)
                                    tx = max(wx, min(wx + ww - 80, tx))
                                    ty = max(wy, min(wy + wh - 60, ty))
                                else:
                                    # Supports exact w/h OR relative scale (e.g. 1.15 / 0.85) OR dw/dh
                                    if step.get("scale") is not None:
                                        sc_f = max(0.4, min(2.5, float(step["scale"])))
                                        tw, th = int(round(cw * sc_f)), int(round(ch * sc_f))
                                    elif step.get("dw") is not None or step.get("dh") is not None:
                                        tw, th = cw + int(step.get("dw") or 0), ch + int(step.get("dh") or 0)
                                    else:
                                        tw = int(step.get("w") or cw)
                                        th = int(step.get("h") or ch)
                                    tw = max(240, min(ww, tw))
                                    th = max(180, min(wh, th))
                                    tx = int(step["x"]) if step.get("x") is not None else cx
                                    ty = int(step["y"]) if step.get("y") is not None else cy
                                    tx = max(wx, min(wx + ww - tw, tx))
                                    ty = max(wy, min(wy + wh - th, ty))
                                if eff_mode == "drive":
                                    on_cursor(tx + tw - 8, ty + th - 8)
                                    _sleep_or_halt(0.15)
                                u32.ShowWindow(hwnd, 9)  # SW_RESTORE so maximized windows can resize/move
                                u32.SetWindowPos(hwnd, 0, tx, ty, tw, th, 0x0004 | 0x0040)  # NOZORDER | SHOWWINDOW
                                u32.SetForegroundWindow(hwnd)
                                ok, msg = True, f"{op} '{title}' ({tw}x{th} at {tx},{ty})"
                            break
                except Exception as exc:
                    ok, msg = False, f"Window {op} failed: {exc}. {VALID_TOOLS_HINT}"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"window({op},{needle}) -> {msg}" if ok else f"window({op},{needle}) -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"window {op} {needle}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "open_app":
                app_name = str(step.get("name") or "").strip()
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] open_app {app_name}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                prev_hwnd = _get_foreground_hwnd()
                t_act0 = time.perf_counter()
                launched = _launch_app(app_name) if app_name else None
                if launched:
                    _wait_for_foreground_change(prev_hwnd, max_wait=2.0)
                    ok, msg = True, f"Opened {launched}"
                else:
                    ok, msg = False, f"App '{app_name}' not found. Do not guess executables. {VALID_TOOLS_HINT}"
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"open_app({app_name}) -> {msg}" if ok else f"open_app({app_name}) -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"open_app {app_name}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "route":
                cmd = str(step.get("command") or "")
                if eff_mode in ("dry-run", "guide"):
                    step_num = len(steps_done) + 1
                    route_key = f"{eff_mode}:route:{cmd.lower()}"
                    if route_key in [s.lower() for s in steps_done]:
                        continue
                    on_status(f"[{eff_mode}] Step {step_num}: {cmd}")
                    if eff_mode == "guide" and on_guide is not None:
                        app_word = re.sub(r"^(open|launch|start|focus)\s+", "", cmd, flags=re.IGNORECASE).strip(" .,?!;:")
                        hit = _find_guide_icon_pos(app_word)
                        if hit:
                            on_guide(hit[0], hit[1], f"Step {step_num}: {hit[2]}")
                            if _sleep_or_halt(0.9):
                                return "Stopped by Esc×2"
                    steps_done.append(f"{eff_mode}:route:{cmd}")
                    if task_record is not None:
                        task_record.steps.append(
                            StepRecord(id=uuid.uuid4().hex, line=f"[{eff_mode}] {cmd}", text="highlighted" if eff_mode == "guide" else "simulated", ok=True, see=see_ms, think=think_ms)
                        )
                    continue

                prev_hwnd = _get_foreground_hwnd()
                t_act0 = time.perf_counter()
                r = route_local_command(cmd)
                act_name = str(r.get("action") or "") if r else ""
                if r and act_name.startswith(("open:", "site:", "yt_search:", "focus:")):
                    _wait_for_foreground_change(prev_hwnd, max_wait=2.0)
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                if r:
                    steps_done.append(f"route:{cmd} -> OK ({act_name})")
                else:
                    steps_done.append(f"route:{cmd} -> ERROR: command not recognized or app not found. {VALID_TOOLS_HINT}")
                on_status(f"Step {round_idx}: {cmd}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"route {cmd}", text=act_name or "not found", ok=bool(r), see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "click_xy":
                from engine.tools_extra import click_at_xy

                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] click_xy ({step.get('x')},{step.get('y')})"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                try:
                    cx = int(float(step.get("x")))
                    cy = int(float(step.get("y")))
                except (TypeError, ValueError):
                    steps_done.append(f"click_xy -> ERROR: requires integer x, y. {VALID_TOOLS_HINT}")
                    continue
                kind = str(step.get("kind") or "click").lower()
                if eff_mode == "drive":
                    on_cursor(cx, cy)
                    if _sleep_or_halt(0.1):
                        return "Stopped by Esc×2"
                t_act0 = time.perf_counter()
                ok, msg = click_at_xy(cx, cy, kind)
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                steps_done.append(f"click_xy({cx},{cy}) -> {msg if ok else 'ERROR: ' + msg}")
                on_status(msg)
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"click_xy {cx},{cy}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "copy_image":
                from engine.tools_extra import copy_image_to_clipboard

                p = str(step.get("path") or "").strip()
                reg = None
                if not p and all(step.get(k) is not None for k in ("x1", "y1", "x2", "y2")):
                    reg = (int(float(step["x1"])), int(float(step["y1"])), int(float(step["x2"])), int(float(step["y2"])))
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] copy_image {p or reg}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                ok, msg = copy_image_to_clipboard(path=p, region=reg)
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                steps_done.append(f"copy_image -> {msg if ok else 'ERROR: ' + msg}")
                on_status(msg)
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line="copy_image", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "file_op":
                from engine.tools_extra import run_file_op

                op = str(step.get("op") or "").strip()
                p = str(step.get("path") or "").strip()
                if eff_mode in ("dry-run", "guide") and op.lower() not in ("list", "exists", "read_text"):
                    desc = f"[{eff_mode}] file_op {op} {p}"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                res = run_file_op(op=op, path=p, dest=str(step.get("dest") or ""), content=str(step.get("content") or ""))
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                ok = bool(res.get("ok"))
                msg = str(res.get("message") or res.get("error") or (f"{res.get('count')} items" if "count" in res else res))[:100]
                steps_done.append(f"file_op({op}, {p}) -> {msg if ok else 'ERROR: ' + msg}")
                on_status(msg)
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"file_op {op} {p}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "read_clipboard":
                t_act0 = time.perf_counter()
                try:
                    clip_txt = subprocess.check_output(
                        ["powershell", "-NoProfile", "-Command", "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-Clipboard -Raw"],
                        text=True,
                        encoding="utf-8",
                        timeout=3,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )[:2000]
                    ok, msg = True, clip_txt
                except Exception as exc:
                    ok, msg = False, str(exc)[:80]
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                steps_done.append(f"read_clipboard -> {msg if ok else 'ERROR: ' + msg}")
                on_status(f"Clipboard ({len(msg)} chars)" if ok else f"Clipboard err: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line="read_clipboard", text=msg[:100], ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "copy_text":
                txt = str(step.get("text") if step.get("text") is not None else step.get("value") or "")
                if not txt:
                    steps_done.append(f"copy_text -> ERROR: 'text' cannot be empty. {VALID_TOOLS_HINT}")
                    continue
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] copy_text ({len(txt)} chars)"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                t_act0 = time.perf_counter()
                ok, msg = _set_clipboard_text(txt)
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                steps_done.append(f"copy_text ({len(txt)} chars) -> {msg if ok else 'ERROR: ' + msg}")
                on_status(msg)
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"copy_text ({len(txt)} chars)", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                continue

            if action == "look":
                t_act0 = time.perf_counter()
                shot = capture_on_demand(target=str(step.get("target") or "window"))
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                if shot.get("ok"):
                    pending_img = str(shot["image_base64"])
                    steps_done.append("look:captured")
                else:
                    steps_done.append(f"look:blocked ({shot.get('error')})")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line="look", text="captured" if shot.get("ok") else str(shot.get("error")), ok=bool(shot.get("ok")), see=see_ms, think=think_ms, act=act_ms)
                    )
                break

            if action == "drag":
                if eff_mode in ("dry-run", "guide"):
                    desc = f"[{eff_mode}] drag ({step.get('x1')},{step.get('y1')})->({step.get('x2')},{step.get('y2')})"
                    on_status(desc)
                    steps_done.append(desc)
                    continue
                try:
                    x1 = int(float(step.get("x1") if step.get("x1") is not None else step.get("x")))
                    y1 = int(float(step.get("y1") if step.get("y1") is not None else step.get("y")))
                    x2 = int(float(step.get("x2")))
                    y2 = int(float(step.get("y2")))
                except (TypeError, ValueError):
                    steps_done.append(f"drag -> ERROR: drag requires integer x1, y1, x2, y2. {VALID_TOOLS_HINT}")
                    continue
                if eff_mode == "drive":
                    on_cursor(x1, y1)
                    if _sleep_or_halt(0.15):
                        return "Stopped by Esc×2"
                t_act0 = time.perf_counter()
                res = act_on_element(action="drag", x=x1, y=y1, value=f"{x2},{y2}")
                act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
                if eff_mode == "drive":
                    on_cursor(x2, y2)
                ok = bool(res.get("ok"))
                msg = str(res.get("method") or res.get("error") or "")
                on_status(f"Step {round_idx}: {msg}")
                steps_done.append(f"drag({x1},{y1}->{x2},{y2}) -> {msg}" if ok else f"drag -> ERROR: {msg}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"drag {x1},{y1}->{x2},{y2}", text=msg, ok=ok, see=see_ms, think=think_ms, act=act_ms)
                    )
                scroll_streak = 0
                click_repeat_streak = 0
                last_click_sig = None
                continue

            el_id = step.get("id")
            el_int = int(el_id) if el_id is not None and int(el_id) > 0 else None
            val = str(step.get("value") or "")
            info = get_cached_element(el_int) if el_int is not None else None

            safety = check_action_safety(
                action=action,
                target_name=info.name if info else "",
                value=val,
                is_password=info.is_password if info else False,
                ask_risky=settings.confirm_risky,
            )
            if not safety["allowed"]:
                if safety["requires_confirm"]:
                    win_name = str(snap.get("window_title") or "Active Window")[:28]
                    btn_desc = f"{action.title()} '{info.name}' ({info.control_type})" if info else f"{action.title()} '{val}'"
                    detail = f"{btn_desc} in {win_name}"
                    if info is not None and on_guide is not None:
                        on_guide(int(info.center[0]), int(info.center[1]), f"⚠ Confirm: {btn_desc}")
                    approved = on_confirm(detail)
                    if not approved:
                        if task_record is not None:
                            task_record.steps.append(
                                StepRecord(id=uuid.uuid4().hex, line=detail, text="cancelled by user", ok=False, see=see_ms, think=think_ms)
                            )
                        return f"Cancelled: {btn_desc}"
                else:
                    return str(safety["reason"])

            if eff_mode == "dry-run":
                on_status(f"[dry-run] {action} {info.name if info else val}")
                steps_done.append(f"dry-run:{action}({el_int or val})")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(
                            id=uuid.uuid4().hex,
                            line=f"[dry-run] {action} {info.name if info else (val or el_int)}",
                            text="simulated",
                            ok=True,
                            see=see_ms,
                            think=think_ms,
                        )
                    )
                continue

            if eff_mode == "guide":
                step_num = len(steps_done) + 1
                label = f"Step {step_num}: {action} {info.name if info else val}".strip()
                on_status(f"[guide] {label}")
                if info is not None:
                    if on_guide is not None:
                        on_guide(int(info.center[0]), int(info.center[1]), label)
                    else:
                        on_cursor(int(info.center[0]), int(info.center[1]))
                    if _sleep_or_halt(0.8):
                        return "Stopped by Esc×2"
                elif action in ("scroll", "hotkey") and on_guide is not None:
                    on_guide(960, 540, label)
                    if _sleep_or_halt(0.8):
                        return "Stopped by Esc×2"
                steps_done.append(f"guide:{action}({el_int or val})")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(
                            id=uuid.uuid4().hex,
                            line=f"[guide] {action} {info.name if info else (val or el_int)}",
                            text="highlighted on screen",
                            ok=True,
                            see=see_ms,
                            think=think_ms,
                        )
                    )
                continue

            on_status(f"Step {round_idx}: {action} {info.name if info else val}")
            # Freefall-style repeated-step guard: prevent infinite click/scroll loops
            if eff_mode in ("background", "drive"):
                if action == "scroll":
                    scroll_streak += 1
                    click_repeat_streak = 0
                    last_click_sig = None
                    if scroll_streak >= 4:
                        msg = "Stopped: target not found after repeated scrolls"
                        if task_record is not None:
                            task_record.steps.append(
                                StepRecord(id=uuid.uuid4().hex, line="loop-guard", text=msg, ok=False, see=see_ms, think=think_ms)
                            )
                        return msg
                elif action == "click":
                    scroll_streak = 0
                    target_sig = f"click:{(info.name if info else str(el_int or val)).lower().strip()}"
                    if target_sig == last_click_sig:
                        click_repeat_streak += 1
                        if click_repeat_streak == 2:
                            steps_done.append(
                                f"click({info.name if info else val}) -> SKIPPED: already clicked. Do NOT repeat; proceed to next step (e.g. drag, type, look, or done)."
                            )
                            continue
                        if click_repeat_streak >= 3:
                            msg = f"Done (stopped repeat click on {info.name if info else val})"
                            if task_record is not None:
                                task_record.steps.append(
                                    StepRecord(id=uuid.uuid4().hex, line="loop-guard", text=msg, ok=True, see=see_ms, think=think_ms)
                                )
                            return msg
                    else:
                        last_click_sig = target_sig
                        click_repeat_streak = 1
                else:
                    scroll_streak = 0
                    click_repeat_streak = 0
                    last_click_sig = None

            if eff_mode == "drive" and info is not None and action in ("click", "double_click", "right_click", "type", "set_value"):
                on_cursor(int(info.center[0]), int(info.center[1]))
                if _sleep_or_halt(0.15):
                    return "Stopped by Esc×2"

            before_sig = _ui_sig(snap) if eff_mode in ("background", "drive") and action in ("click", "double_click", "right_click", "type", "set_value") else None

            t_act0 = time.perf_counter()
            if action == "scroll":
                repeat = max(1, min(10, int(step.get("count") or 1)))
                res = {"ok": True, "method": f"Scroll({val or 'down'} x{repeat})", "pos": None}
                for _ in range(repeat):
                    res_i = act_on_element(action=action, element_id=el_int, value=val)
                    if not res_i.get("ok"):
                        res = res_i
                        break
            else:
                res = act_on_element(action=action, element_id=el_int, value=val)
            act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
            check_ms: Optional[float] = None
            verify_note = ""
            if res.get("ok") and before_sig is not None:
                t_chk0 = time.perf_counter()
                if not _sleep_or_halt(0.20):
                    after_snap = scan_foreground_ui(max_elements=120)
                    if _ui_sig(after_snap) == before_sig:
                        verify_note = " | NO_UIA_CHANGE: if visual-only (video/color), call look to confirm, else try double_click or another target."
                check_ms = round((time.perf_counter() - t_chk0) * 1000, 1)
            pos = res.get("pos")
            if eff_mode == "drive" and info is None and isinstance(pos, list) and len(pos) == 2:
                on_cursor(int(pos[0]), int(pos[1]))
            step_label = info.name if (info and info.name) else (el_int or val)
            if res.get("ok"):
                steps_done.append(f"{action}({step_label}) -> OK ({res.get('method')}){verify_note}")
            else:
                steps_done.append(f"{action}({step_label}) -> ERROR: {res.get('error')}. {VALID_TOOLS_HINT}")
            if task_record is not None:
                task_record.steps.append(
                    StepRecord(
                        id=uuid.uuid4().hex,
                        line=f"{action} {info.name if info else (val or el_int)}",
                        text=str(res.get("method") or res.get("error") or "") + (" (no change)" if verify_note else ""),
                        ok=bool(res.get("ok")),
                        see=see_ms,
                        think=think_ms,
                        act=act_ms,
                        check=check_ms,
                    )
                )

    return "Max steps reached"
