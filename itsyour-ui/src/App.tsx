import { useEffect, useState } from "react";
import "./App.css";

type NotchState = "idle" | "listening" | "acting" | "confirm" | "expanded";

const STATE_SIZE: Record<NotchState, [number, number, number]> = {
  idle: [210, 38, 19],
  listening: [300, 44, 22],
  acting: [340, 46, 23],
  confirm: [360, 84, 22],
  expanded: [416, 186, 24],
};

declare global {
  interface Window {
    pywebview?: {
      api?: {
        resize_island: (w: number, h: number, r: number) => void;
      };
    };
  }
}

export function App() {
  const [state, setState] = useState<NotchState>("idle");
  const [prompt, setPrompt] = useState("");
  const [mode, setMode] = useState<"ask" | "auto">("ask");
  const [lookEnabled, setLookEnabled] = useState(false);
  const [statusText, setStatusText] = useState("UIA Ready • Top-Center Notch");
  const [history, setHistory] = useState<string[]>([
    "Opened Settings (12 ms local)",
    "Focused Chrome → Search",
  ]);

  useEffect(() => {
    const [w, h, r] = STATE_SIZE[state];
    window.pywebview?.api?.resize_island(w, h, r);
  }, [state]);

  const handleRunPrompt = (e: React.FormEvent) => {
    e.preventDefault();
    if (!prompt.trim()) return;
    setStatusText(`Acting: ${prompt.trim()}`);
    setHistory((prev) => [prompt.trim(), ...prev].slice(0, 4));
    setPrompt("");
    setState("acting");
  };

  return (
    <div className="stage">
      <div className={`island island--${state}`}>
        {state === "idle" && (
          <div className="pill-row" onClick={() => setState("expanded")} style={{ cursor: "pointer" }}>
            <span className="dot dot--ready" />
            <span className="brand">ItsYour</span>
            <button
              className="icon-btn"
              title="Start Voice (Preview)"
              onClick={(e) => {
                e.stopPropagation();
                setState("listening");
              }}
            >
              🎙
            </button>
          </div>
        )}

        {state === "listening" && (
          <div className="pill-row">
            <div className="wave" aria-hidden="true">
              <span />
              <span />
              <span />
              <span />
              <span />
            </div>
            <span className="label">Listening… "Open Chrome"</span>
            <button className="chip chip--danger" onClick={() => setState("idle")}>
              Stop
            </button>
          </div>
        )}

        {state === "acting" && (
          <div className="pill-row">
            <span className="spinner" />
            <span className="label">{statusText}</span>
            <button className="chip chip--danger" onClick={() => setState("idle")}>
              Esc×2
            </button>
          </div>
        )}

        {state === "confirm" && (
          <div className="confirm-wrap">
            <div className="confirm-title">
              <span className="dot dot--warn" />
              <span>Confirm risky action: Send message?</span>
            </div>
            <div className="confirm-actions">
              <button
                className="chip chip--ok"
                onClick={() => {
                  setStatusText("Confirmed & executed");
                  setState("acting");
                }}
              >
                Yes, Allow
              </button>
              <button className="chip" onClick={() => setState("idle")}>
                Cancel
              </button>
            </div>
          </div>
        )}

        {state === "expanded" && (
          <div className="expanded-wrap">
            <div className="expanded-header">
              <div className="header-left">
                <span className="dot dot--ready" />
                <span className="brand">ItsYour</span>
                <span className="badge">UIA-First</span>
              </div>
              <div className="header-toggles">
                <button
                  className={`chip ${mode === "ask" ? "chip--active" : ""}`}
                  onClick={() => setMode(mode === "ask" ? "auto" : "ask")}
                  title="Toggle Safety Mode"
                >
                  {mode === "ask" ? "Ask Risky" : "Auto"}
                </button>
                <button
                  className={`chip ${lookEnabled ? "chip--active" : ""}`}
                  onClick={() => setLookEnabled(!lookEnabled)}
                  title="On-Demand Screenshots"
                >
                  {lookEnabled ? "Look: ON" : "Look: OFF"}
                </button>
                <button
                  className="chip"
                  onClick={() => setState("idle")}
                  title="Collapse"
                >
                  ✕
                </button>
              </div>
            </div>

            <form className="cmd-form" onSubmit={handleRunPrompt}>
              <input
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder="Type a command or click a state below…"
              />
              <button type="submit" className="chip chip--ok">
                Run
              </button>
            </form>

            <div className="history-list">
              {history.map((item, i) => (
                <div key={i} className="history-item">
                  • {item}
                </div>
              ))}
            </div>

            <div className="state-switcher">
              <span>Preview:</span>
              <button className="mini" onClick={() => setState("idle")}>Idle</button>
              <button className="mini" onClick={() => setState("listening")}>Listen</button>
              <button className="mini" onClick={() => setState("acting")}>Act</button>
              <button className="mini" onClick={() => setState("confirm")}>Confirm</button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default App;
