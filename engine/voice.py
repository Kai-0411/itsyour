from __future__ import annotations

import base64
import io
import re
import subprocess
import threading
import time
import wave
from typing import Callable, List, Optional
import numpy as np
import requests


_STT_SESSION = requests.Session()
_TTS_SPEAKING = threading.Event()


def is_tts_speaking() -> bool:
    return _TTS_SPEAKING.is_set()


def _clean_tts_text(text: str) -> str:
    s = (text or "").strip()
    if not s:
        return ""
    # Turn raw local router logs like "Local (19.8 ms): open:app_path:chrome.exe" into natural speech
    m = re.search(r"open:(?:app_path|alias|uri|url):(.+)$", s, re.IGNORECASE)
    if m:
        name = m.group(1).strip().replace(".exe", "")
        return f"Opened {name}"
    s = re.sub(r"^Local\s*\([^)]*\):\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^\[(?:dry-run|guide|background|drive)\]\s*", "", s, flags=re.IGNORECASE)
    s = s.replace("'", " ").replace('"', " ").split("->")[-1].strip()
    return s[:140]


_TTS_LOCK = threading.Lock()
_TTS_PROC: Optional[subprocess.Popen] = None


def stop_tts() -> None:
    """Immediately kill any currently speaking Windows SAPI TTS process."""
    global _TTS_PROC
    with _TTS_LOCK:
        proc = _TTS_PROC
        _TTS_PROC = None
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass
    _TTS_SPEAKING.clear()


def speak_async(text: str, on_done: Optional[Callable[[], None]] = None) -> None:
    """Speak a short reply using built-in Windows SAPI TTS (zero extra deps)."""
    clean = _clean_tts_text(text)
    if not clean:
        if on_done is not None:
            on_done()
        return

    stop_tts()

    def _run() -> None:
        global _TTS_PROC
        _TTS_SPEAKING.set()
        proc: Optional[subprocess.Popen] = None
        try:
            ps = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{clean}')"
            )
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with _TTS_LOCK:
                _TTS_PROC = proc
            proc.wait(timeout=15)
        except Exception:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
        finally:
            with _TTS_LOCK:
                if _TTS_PROC is proc:
                    _TTS_PROC = None
            _TTS_SPEAKING.clear()
            if on_done is not None:
                on_done()

    threading.Thread(target=_run, daemon=True).start()


_model_lock = threading.Lock()
_whisper_model = None


def _get_whisper():
    global _whisper_model
    with _model_lock:
        if _whisper_model is None:
            from faster_whisper import WhisperModel

            _whisper_model = WhisperModel("base", device="cpu", compute_type="int8")
        return _whisper_model


def prewarm_whisper() -> None:
    """Load Whisper tiny in background on startup so first voice command is fast."""
    threading.Thread(target=_get_whisper, daemon=True).start()


def _audio_to_wav_b64(audio: np.ndarray, sample_rate: int) -> str:
    pcm16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _transcribe_gemini(audio: np.ndarray, sample_rate: int, api_key: str, language: str, model: str = "gemini-3.5-flash-lite") -> str:
    """Freefall-style verbatim Gemini STT (inline WAV, temperature=0.0)."""
    lang_hint = "The speaker uses Hindi/English (Hinglish). " if language in ("hinglish", "hi", "") else f"The speaker uses {language}. "
    prompt = (
        f"{lang_hint}Transcribe this audio verbatim into short English/Romanized command text. "
        "Return ONLY the spoken words, or an empty string if there is no speech. "
        "Preserve exact titles, app names, and ordinal numbers (like 'first', 'second', 'third')."
    )
    use_model = (model or "gemini-3.5-flash-lite").removeprefix("models/").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{use_model}:generateContent"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inline_data": {"mime_type": "audio/wav", "data": _audio_to_wav_b64(audio, sample_rate)}},
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 128},
    }
    resp = _STT_SESSION.post(
        url,
        headers={"x-goog-api-key": api_key, "content-type": "application/json"},
        json=payload,
        timeout=12,
    )
    resp.raise_for_status()
    parts = [
        part.get("text", "")
        for cand in resp.json().get("candidates", [])
        for part in cand.get("content", {}).get("parts", [])
        if part.get("text") and not part.get("thought")
    ]
    return "".join(parts).strip()


class VoiceRecorder:
    """
    Microphone capture (sounddevice) with Freefall-style Gemini STT when a key
    is available, falling back automatically to offline faster-whisper.
    """

    SAMPLE_RATE = 16000
    BLOCK_SIZE = 1600  # 100 ms chunks

    def __init__(self) -> None:
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def is_recording(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop_event.set()

    def start_capture(
        self,
        mic_name: str,
        language: str,
        on_partial: Callable[[str], None],
        on_transcript: Callable[[str], None],
        on_error: Callable[[str], None],
        gemini_api_key: str = "",
        gemini_model: str = "gemini-3.5-flash-lite",
    ) -> None:
        if self.is_recording():
            return
        self._stop_event.clear()

        def _worker() -> None:
            try:
                import sounddevice as sd

                device_idx = None
                if mic_name:
                    for idx, dev in enumerate(sd.query_devices()):
                        if dev.get("max_input_channels", 0) > 0 and mic_name.lower() in str(dev.get("name", "")).lower():
                            device_idx = idx
                            break

                chunks: List[np.ndarray] = []
                heard_speech = False
                silence_blocks = 0
                start_ts = time.monotonic()

                on_partial("Listening... speak now")

                with sd.InputStream(
                    samplerate=self.SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=self.BLOCK_SIZE,
                    device=device_idx,
                ) as stream:
                    while not self._stop_event.is_set():
                        if time.monotonic() - start_ts > 12.0:
                            break
                        data, _ = stream.read(self.BLOCK_SIZE)
                        mono = data[:, 0].copy()
                        chunks.append(mono)

                        rms = float(np.sqrt(np.mean(mono * mono)))
                        if rms > 0.015:
                            heard_speech = True
                            silence_blocks = 0
                        elif heard_speech:
                            silence_blocks += 1
                            if silence_blocks >= 15:  # ~1.5s pause after speaking
                                break

                if self._stop_event.is_set():
                    return
                if not chunks or not heard_speech:
                    on_transcript("")
                    return

                on_partial("Transcribing...")
                audio = np.concatenate(chunks)
                text = ""
                if gemini_api_key:
                    try:
                        text = _transcribe_gemini(audio, self.SAMPLE_RATE, gemini_api_key, language, model=gemini_model)
                    except Exception:
                        text = ""
                if self._stop_event.is_set():
                    return
                if not text:
                    lang_arg = "en" if language in ("en", "hinglish", "") else (language if language in ("hi", "ur", "es", "fr", "de", "ja") else "en")
                    model = _get_whisper()
                    segments, _ = model.transcribe(
                        audio,
                        language=lang_arg,
                        beam_size=2,
                        condition_on_previous_text=False,
                        vad_filter=True,
                        initial_prompt=(
                            "Open Chrome, Open Discord, Open WhatsApp, Open Edge, Open Claude, "
                            "Open YouTube, Search YouTube, first video, second video, third video, "
                            "Scroll down, Scroll up, Volume up, Mute, Minimize, Close window, Focus Settings."
                        ),
                    )
                    text = " ".join(seg.text.strip() for seg in segments).strip()
                if self._stop_event.is_set():
                    return
                on_transcript(text)
            except Exception as exc:
                on_error(str(exc))

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
