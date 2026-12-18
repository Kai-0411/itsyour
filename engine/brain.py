from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from typing import Callable, Dict, List, Optional

from engine.executor import act_on_element
from engine.look import capture_on_demand
from engine.router import route_local_command
from engine.safety import check_action_safety, clear_halt, is_halted
from engine.screen import get_cached_element, scan_foreground_ui
from engine.settings_store import AppSettings, KeyVault, StepRecord, TaskRecord, provider_for


SYSTEM_PROMPT = """You are ItsYour, a fast Windows desktop automation brain (inspired by OsmoDive).
You receive the user's goal, recent history, and a numbered list of Windows UI Automation controls in the active window.
Respond with ONLY ONE JSON object on a single line — no markdown, no extra text:
- {"action": "route", "command": "open chrome"}   (to open/focus an app or scroll/volume — never repeat the same route)
- {"action": "click", "id": 4}                    (click UIA element id)
- {"action": "type", "id": 2, "value": "weather"} (type into UIA element id; omit id or use null to type into focused input)
- {"action": "hotkey", "value": "{Enter}"}        (send key: {Enter}, ^l, ^t, /, !{F4}, etc.)
- {"action": "scroll", "value": "down"}           (scroll up or down)
- {"action": "look", "target": "window"}          (request a screenshot ONLY if UIA controls are not enough)
- {"action": "done", "summary": "Opened Chrome"}  (when the goal is complete)
"""


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    messages: List[Dict[str, object]],
) -> str:
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "temperature": 0.1,
            "max_tokens": 200,
        }
    ).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["choices"][0]["message"]["content"]).strip()


def _call_gemini(api_key: str, model: str, prompt_text: str, image_b64: Optional[str] = None) -> str:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    parts: List[Dict[str, object]] = [{"text": f"{SYSTEM_PROMPT}\n\n{prompt_text}"}]
    if image_b64:
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image_b64}})
    body = json.dumps({"contents": [{"parts": parts}]}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data["candidates"][0]["content"]["parts"][0]["text"]).strip()


def _call_claude_cli(prompt_text: str) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("Claude CLI not found in PATH")
    res = subprocess.run(
        [exe, "-p", f"{SYSTEM_PROMPT}\n\n{prompt_text}"],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "Claude CLI failed")
    return res.stdout.strip()


def _parse_step_json(raw: str) -> Dict[str, object]:
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return {"action": "done", "summary": raw[:60]}
    return json.loads(m.group(0))


def _ask_model(
    settings: AppSettings,
    vault: KeyVault,
    prompt_text: str,
    image_b64: Optional[str] = None,
) -> Dict[str, object]:
    for attempt in range(3):
        try:
            return _ask_model_once(settings, vault, prompt_text, image_b64=image_b64)
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 2:
                time.sleep(2.5 * (attempt + 1))
                continue
            raise


def _ask_model_once(
    settings: AppSettings,
    vault: KeyVault,
    prompt_text: str,
    image_b64: Optional[str] = None,
) -> Dict[str, object]:
    spec = provider_for(settings.provider)
    vendor = spec.vendor
    model = (settings.model or spec.default_model).strip()
    api_key = vault.get(spec.key_account) if spec.key_account else ""

    if vendor == "gemini" and api_key:
        raw = _call_gemini(api_key, model, prompt_text, image_b64=image_b64)
        return _parse_step_json(raw)

    if vendor in ("openai", "openrouter", "deepseek") and api_key:
        urls = {
            "openai": "https://api.openai.com/v1",
            "openrouter": "https://openrouter.ai/api/v1",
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
        raw = _call_openai_compat(
            "http://127.0.0.1:11434/v1",
            "",
            model,
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt_text}],
        )
        return _parse_step_json(raw)

    if vendor == "lmstudio":
        raw = _call_openai_compat(
            "http://127.0.0.1:1234/v1",
            "",
            model,
            [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt_text}],
        )
        return _parse_step_json(raw)

    if vendor == "anthropic" and api_key:
        url = "https://api.anthropic.com/v1/messages"
        body = json.dumps(
            {
                "model": model,
                "max_tokens": 200,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": prompt_text}],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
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

    # Fast zero-AI path only for exact single-action shortcuts (single app open, scroll, volume, stop)
    clean_goal = goal.strip()
    is_single_local = len(clean_goal.split()) <= 3 and not re.search(r"\b(and|aur|then)\b", clean_goal, re.IGNORECASE)
    if is_single_local:
        if eff_mode in ("dry-run", "guide") and re.match(r"^(open|launch|start|focus)\s+", clean_goal, re.IGNORECASE):
            on_status(f"[{eff_mode}] {clean_goal}")
            if eff_mode == "guide" and on_guide is not None:
                app_word = re.sub(r"^(open|launch|start|focus)\s+", "", clean_goal, flags=re.IGNORECASE).strip(" .,?!;:")
                hit = _find_guide_icon_pos(app_word)
                if hit:
                    on_guide(hit[0], hit[1], f"Step 1: {hit[2]}")
                    if _sleep_or_halt(2.2):
                        return "Stopped by Esc×2"
            if task_record is not None:
                task_record.steps.append(
                    StepRecord(id=uuid.uuid4().hex, line=f"[{eff_mode}] {clean_goal}", text="highlighted" if eff_mode == "guide" else "simulated (no input)", ok=True, act=1.0)
                )
            return f"[{eff_mode}] Previewed: {clean_goal}"

        if eff_mode in ("background", "drive"):
            routed = route_local_command(clean_goal)
            if routed and routed.get("handled"):
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=clean_goal, text=str(routed["action"]), ok=True, act=float(routed["ms"]))
                    )
                return f"Local ({routed['ms']} ms): {routed['action']}"

    steps_done: List[str] = []
    pending_img: Optional[str] = None

    for round_idx in range(1, max_rounds + 1):
        if is_halted():
            return "Stopped by Esc×2"

        on_status(f"Step {round_idx}: Scanning UIA...")
        t_see0 = time.perf_counter()
        snap = scan_foreground_ui(max_elements=60)
        see_ms = round((time.perf_counter() - t_see0) * 1000, 1)

        prompt_text = (
            f"Goal: {goal}\n"
            f"Steps so far: {steps_done}\n"
            f"Active window: {snap.get('window_title')}\n"
            f"Open windows: {[w['title'] for w in snap.get('open_windows', [])]}\n"
            f"Controls: {json.dumps(snap.get('elements', [])[:50], ensure_ascii=False)}"
        )

        t_think0 = time.perf_counter()
        step = _ask_model(settings, vault, prompt_text, image_b64=pending_img)
        if is_halted():
            return "Stopped by Esc×2"
        think_ms = round((time.perf_counter() - t_think0) * 1000, 1)
        pending_img = None
        action = str(step.get("action") or "done").lower()

        if action == "done":
            summary = str(step.get("summary") or "Done")
            if task_record is not None:
                task_record.steps.append(
                    StepRecord(id=uuid.uuid4().hex, line="done", text=summary, ok=True, see=see_ms, think=think_ms)
                )
            return summary

        if action == "route":
            cmd = str(step.get("command") or "")
            if eff_mode in ("dry-run", "guide"):
                on_status(f"[{eff_mode}] Step {round_idx}: {cmd}")
                if eff_mode == "guide" and on_guide is not None:
                    app_word = re.sub(r"^(open|launch|start|focus)\s+", "", cmd, flags=re.IGNORECASE).strip(" .,?!;:")
                    hit = _find_guide_icon_pos(app_word)
                    if hit:
                        on_guide(hit[0], hit[1], f"Step {round_idx}: {hit[2]}")
                        if _sleep_or_halt(1.8):
                            return "Stopped by Esc×2"
                steps_done.append(f"{eff_mode}:route:{cmd}")
                if task_record is not None:
                    task_record.steps.append(
                        StepRecord(id=uuid.uuid4().hex, line=f"[{eff_mode}] {cmd}", text="highlighted" if eff_mode == "guide" else "simulated", ok=True, see=see_ms, think=think_ms)
                    )
                continue

            t_act0 = time.perf_counter()
            r = route_local_command(cmd)
            act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
            steps_done.append(f"route:{cmd} -> {bool(r)}")
            on_status(f"Step {round_idx}: {cmd}")
            if task_record is not None:
                task_record.steps.append(
                    StepRecord(id=uuid.uuid4().hex, line=f"route {cmd}", text=str(bool(r)), ok=bool(r), see=see_ms, think=think_ms, act=act_ms)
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
            label = f"Step {round_idx}: {action} {info.name if info else val}".strip()
            on_status(f"[guide] {label}")
            if info is not None:
                if on_guide is not None:
                    on_guide(int(info.center[0]), int(info.center[1]), label)
                else:
                    on_cursor(int(info.center[0]), int(info.center[1]))
                if _sleep_or_halt(1.6):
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
        t_act0 = time.perf_counter()
        res = act_on_element(action=action, element_id=el_int, value=val)
        act_ms = round((time.perf_counter() - t_act0) * 1000, 1)
        pos = res.get("pos")
        if eff_mode == "drive" and isinstance(pos, list) and len(pos) == 2:
            on_cursor(int(pos[0]), int(pos[1]))
        steps_done.append(f"{action}({el_int or val}) -> {res.get('ok')}")
        if task_record is not None:
            task_record.steps.append(
                StepRecord(
                    id=uuid.uuid4().hex,
                    line=f"{action} {info.name if info else (val or el_int)}",
                    text=str(res.get("method") or res.get("error") or ""),
                    ok=bool(res.get("ok")),
                    see=see_ms,
                    think=think_ms,
                    act=act_ms,
                )
            )

    return "Max steps reached"
