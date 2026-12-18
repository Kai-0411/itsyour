from __future__ import annotations

import subprocess
import threading
import time
from typing import Callable, List, Optional
import numpy as np


def speak_async(text: str) -> None:
    """Speak a short reply using built-in Windows SAPI TTS (zero extra deps)."""
    clean = (text or "").replace("'", " ").replace('"', " ").strip()
    if not clean:
        return
    clean = clean.split("->")[-1].strip()[:180]
    if not clean:
        return

    def _run() -> None:
        try:
            ps = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{clean}')"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except Exception:
            pass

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


class VoiceRecorder:
    """
    On-device microphone capture (sounddevice) + faster-whisper STT.
    Auto-stops after ~1.0 s of silence following speech, or when stop() is called.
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
                            if silence_blocks >= 6:  # ~0.6s pause after speaking
                                break

                if not chunks or not heard_speech:
                    on_transcript("")
                    return

                on_partial("Transcribing...")
                audio = np.concatenate(chunks)
                lang_arg = "en" if language in ("en", "hinglish", "") else (language if language in ("hi", "ur", "es", "fr", "de", "ja") else "en")
                model = _get_whisper()
                segments, _ = model.transcribe(
                    audio,
                    language=lang_arg,
                    vad_filter=True,
                    initial_prompt="Open Chrome, Open Edge, Open Claude, Search YouTube, Scroll down, Scroll up, Volume up, Mute, Minimize, Focus Settings.",
                )
                text = " ".join(seg.text.strip() for seg in segments).strip()
                on_transcript(text)
            except Exception as exc:
                on_error(str(exc))

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
