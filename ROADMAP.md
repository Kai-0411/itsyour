# ItsYour — Windows AI Desktop Agent Roadmap

> **Goal:** Combine the best of **OsmoDive** (UI Automation-first, zero-AI fast router, low-token usage, local privacy), **OpenAI Skydive** (smooth real-time interaction, visual overlays, instant `Esc×2` interrupt), and **OpenPixel** (sleek top-center Liquid Glass Dynamic Island UI) — built cleanly from scratch for **Windows 10/11** and powered by **Antigravity MCP**.

---

## Architecture Overview

```text
[Top-Center Dynamic Island UI: Tauri (Rust + React)]
        │  (Local IPC / WebSocket)
        ▼
[Local Engine & Antigravity MCP Server: Python]
  ├── router.py      → Zero-AI fast commands (~10–30 ms)
  ├── screen.py      → Windows UI Automation tree (no screenshot needed)
  ├── executor.py    → UIA Invoke/ValuePattern + SendInput fallback
  ├── look.py        → On-demand single-window screenshot (mss, default OFF)
  ├── speech.py      → Local hotkey + Silero VAD + faster-whisper (on-device)
  ├── safety.py      → Password block, dangerous shell block, risky confirm
  └── server.py      → FastMCP tools for Antigravity (ui_observe, ui_act, etc.)
```

**Why Tauri + Python MCP?**
- **Tauri (Rust + React):** Native WebView2 + Rust backend = ~10× lighter on RAM/CPU than Electron, smooth 60fps CSS/Acrylic Liquid Glass animations, frameless always-on-top Dynamic Island pill.
- **Python Backend (`uv`):** Fast iteration for Windows UI Automation (`uiautomation`), local STT (`faster-whisper`), and `fastmcp` integration with Antigravity.

---

## 4-Phase Development Plan

### Phase 1: Lightweight Dynamic Island UI (`ItsYour` Shell)
**Target:** Days 1–3
- Initialize **Tauri (Rust + React)** app named **ItsYour** inside `c:\Users\workd\Desktop\ItsYours`.
- Configure frameless, transparent, always-on-top window pinned to the **top-center** of the primary monitor (click-through in idle margins, interactive on pill).
- Build **Liquid Glass** pill states with smooth spring/CSS transitions:
  1. **Idle:** Compact dark frosted pill (subtle status dot + quick hover/click trigger).
  2. **Listening:** Expands slightly with live audio waveform & transcript preview.
  3. **Thinking / Acting:** Shows active step (e.g., *"Opening Chrome → Clicking Search"*) + instant **Stop (`Esc×2`)** button.
  4. **Risky Action Confirm:** Expands with **Yes / Cancel** buttons before sending, deleting, or paying.
  5. **Expanded Panel:** Quick text prompt box, last 8 requests history, mode toggle (*Ask* / *Auto*), and *Look at screen* toggle.

---

### Phase 2: Windows UI Automation & Zero-AI Fast Router
**Target:** Days 4–6
- Build `screen.py`: Traverses the foreground window's **Windows UI Automation (UIA)** tree and returns a compact numbered list of interactive controls (`[1] Button "Search"`, `[2] Edit "Address"`), avoiding constant screenshots.
- Build `executor.py`: Executes actions using exact UIA patterns (`InvokePattern`, `ValuePattern`, `SelectionItemPattern`) with `SendInput` fallback for custom-drawn controls.
- Build `router.py`: **Zero-AI local router** for instant (~10–30 ms) execution of common commands (`open <app>`, `switch to <window>`, `scroll up/down`, `volume up/down/mute`, `stop`).

---

### Phase 3: Antigravity MCP Server & UI Sync
**Target:** Days 7–8
- Build `server.py` using **`fastmcp`** exposing clean tools to Antigravity:
  - `ui_observe()` — Foreground window + open windows + numbered UIA controls.
  - `ui_act(action, id, value)` — Click, type, scroll, hotkey, or focus window.
  - `ui_route(command)` — Run fast local router commands.
  - `screen_look(target)` — On-demand screenshot (only when UIA is insufficient).
  - `stop_all()` — Immediate halt.
- Connect the Tauri Dynamic Island UI to the Python backend via local WebSocket/IPC so every MCP tool call updates the notch live.
- Add in-memory **8-request follow-up buffer** (cleared on exit, never written to disk) + sequential action lock.

---

### Phase 4: Safety Gate, On-Demand Vision & Voice
**Target:** Days 9–10
- Build `safety.py`:
  - Always block typing into UIA `IsPassword` fields.
  - Block dangerous shell patterns unless explicitly confirmed.
  - Pause and show **Yes / Cancel** in the Dynamic Island before **send / delete / pay** actions.
  - Global low-level kill switch (`Esc×2` or user mouse/keyboard override).
- Build `look.py` (`mss` + Pillow): Off by default; captures a single window only when UIA names are missing (canvas, images, games).
- Build `speech.py`: Global hotkey (**Right Alt** hold = push-to-talk, double-tap = hands-free) + **Silero VAD** + **`faster-whisper`** (100% on-device).
