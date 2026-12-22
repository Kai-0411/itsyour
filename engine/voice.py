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
            ps_safe = clean.replace("'", "''")
            ps = (
                "Add-Type -AssemblyName System.Speech; "
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                f"$s.Speak('{ps_safe}')"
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
_whisper_model_name = ""


WHISPER_MODELS: tuple[str, ...] = ("tiny", "base", "small", "medium", "large-v3-turbo")


def _hf_cache_dir():
    import os
    from pathlib import Path

    env_hub = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if env_hub:
        return Path(env_hub)
    env_hf = os.environ.get("HF_HOME")
    if env_hf:
        return Path(env_hf) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _find_whisper_cache_dir(model_name: str):
    """Locate the cached HuggingFace folder for a given faster-whisper model name."""
    hub = _hf_cache_dir()
    if not hub.exists():
        return None
    target = (model_name or "").strip().lower()
    suffix = f"faster-whisper-{target}"
    for entry in hub.iterdir():
        if entry.is_dir() and entry.name.startswith("models--") and entry.name.lower().endswith(suffix):
            snaps = entry / "snapshots"
            if snaps.exists() and any(snaps.iterdir()):
                return entry
    return None


def _dir_size_mb(path) -> float:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return round(total / (1024.0 * 1024.0), 1)


def list_whisper_models() -> list[dict]:
    """Return status and exact disk size for every supported local Whisper model."""
    out: list[dict] = []
    for name in WHISPER_MODELS:
        d = _find_whisper_cache_dir(name)
        if d is not None:
            out.append({"name": name, "downloaded": True, "size_mb": _dir_size_mb(d), "path": str(d)})
        else:
            out.append({"name": name, "downloaded": False, "size_mb": 0.0, "path": ""})
    return out


def is_whisper_downloaded(model_name: str) -> bool:
    return _find_whisper_cache_dir(model_name) is not None


def download_whisper_model(model_name: str) -> tuple[bool, str]:
    """Explicitly download a faster-whisper model (ONLY called when user clicks Download)."""
    target = (model_name or "small").strip()
    try:
        from faster_whisper import WhisperModel

        WhisperModel(target, device="cpu", compute_type="int8", local_files_only=False)
        return True, f"Downloaded '{target}' for offline use."
    except Exception as exc:
        return False, f"Download failed: {exc}"


def delete_whisper_model(model_name: str) -> tuple[bool, str]:
    """Delete a cached faster-whisper model from disk and unload if currently active."""
    global _whisper_model, _whisper_model_name
    import shutil

    target = (model_name or "").strip()
    d = _find_whisper_cache_dir(target)
    if d is None:
        return False, f"'{target}' is not downloaded."
    with _model_lock:
        if _whisper_model_name.startswith(target):
            _whisper_model = None
            _whisper_model_name = ""
    try:
        shutil.rmtree(d)
        return True, f"Deleted '{target}'."
    except Exception as exc:
        return False, f"Delete failed: {exc}"


def _cuda_cublas_available() -> bool:
    """Return True only if cuBLAS 12 runtime DLL is actually loadable (faster-whisper loads CUDA lazily)."""
    import ctypes

    for dll in ("cublas64_12.dll", "cublasLt64_12.dll"):
        try:
            ctypes.WinDLL(dll)
        except OSError:
            return False
    return True


def _get_whisper(model_name: str = "small", force_cpu: bool = False):
    global _whisper_model, _whisper_model_name
    target = (model_name or "small").strip()
    # Never auto-download on dropdown selection or capture; raise a clear error if not cached.
    if not is_whisper_downloaded(target):
        raise RuntimeError(f"Whisper '{target}' is not downloaded. Download it in Settings → Voice or Storage.")
    cache_key = f"{target}:cpu" if force_cpu else target
    with _model_lock:
        if _whisper_model is None or _whisper_model_name != cache_key:
            from faster_whisper import WhisperModel

            use_cuda = (not force_cpu) and _cuda_cublas_available()
            if use_cuda:
                try:
                    _whisper_model = WhisperModel(target, device="cuda", compute_type="float16", local_files_only=True)
                    _whisper_model_name = cache_key
                    return _whisper_model
                except Exception:
                    pass
            _whisper_model = WhisperModel(target, device="cpu", compute_type="int8", local_files_only=True)
            _whisper_model_name = f"{target}:cpu"
        return _whisper_model


def prewarm_whisper(model_name: str = "small") -> None:
    """Load selected Whisper model in background ONLY if already downloaded offline."""
    if not is_whisper_downloaded(model_name):
        return
    threading.Thread(target=_get_whisper, args=(model_name,), daemon=True).start()


def _audio_to_wav_b64(audio: np.ndarray, sample_rate: int) -> str:
    pcm16 = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16.tobytes())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _transcribe_deepgram(
    audio: np.ndarray,
    sample_rate: int,
    api_key: str,
    language: str,
    model: str = "nova-3",
) -> str:
    """Fast Deepgram REST STT (WAV bytes, timeout=5s, auto-fallback to Whisper on error)."""
    import io, wave

    pcm = np.clip(audio * 32767.0, -32768, 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    params: dict[str, str] = {"model": model or "nova-3", "smart_format": "true"}
    if language in ("en", "hi", "es", "fr", "de", "ja"):
        params["language"] = language
    else:
        params["detect_language"] = "true"
    resp = _STT_SESSION.post(
        "https://api.deepgram.com/v1/listen",
        params=params,
        headers={"Authorization": f"Token {api_key}", "Content-Type": "audio/wav"},
        data=buf.getvalue(),
        timeout=5,
    )
    resp.raise_for_status()
    alts = (
        resp.json()
        .get("results", {})
        .get("channels", [{}])[0]
        .get("alternatives", [{}])
    )
    return str(alts[0].get("transcript") or "").strip() if alts else ""


def _parakeet_dir():
    from pathlib import Path

    return Path.home() / ".cache" / "itsyour" / "parakeet-tdt-0.6b-v2"


PARAKEET_TAR_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2"
)


def is_parakeet_downloaded() -> bool:
    d = _parakeet_dir()
    return d.exists() and (d / "tokens.txt").exists() and any(d.glob("encoder*.onnx"))


def parakeet_size_mb() -> float:
    d = _parakeet_dir()
    return _dir_size_mb(d) if d.exists() else 0.0


def download_parakeet_model() -> tuple[bool, str]:
    """1-click setup for NVIDIA Parakeet TDT 0.6B v2: auto-installs sherpa-onnx if needed, then downloads model."""
    import importlib.util
    import shutil
    import sys
    import tarfile
    import urllib.request

    # 1. Auto-install sherpa-onnx runtime silently if missing (zero terminal / pip needed for user)
    if importlib.util.find_spec("sherpa_onnx") is None:
        try:
            res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--quiet", "sherpa-onnx"],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if res.returncode != 0:
                return False, f"Could not install sherpa-onnx runtime: {(res.stderr or res.stdout).strip()[:160]}"
        except Exception as exc:
            return False, f"Runtime install failed: {exc}"

    # 2. Download & unpack the offline ONNX model (~482 MB)
    d = _parakeet_dir()
    d.parent.mkdir(parents=True, exist_ok=True)
    archive = d.parent / "parakeet-tdt-0.6b-v2-int8.tar.bz2"
    try:
        urllib.request.urlretrieve(PARAKEET_TAR_URL, archive)
        with tarfile.open(archive, "r:bz2") as tf:
            tf.extractall(d.parent, filter="data")
        extracted = d.parent / "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8"
        if extracted.exists():
            if d.exists():
                shutil.rmtree(d)
            extracted.rename(d)
        if archive.exists():
            archive.unlink()
        return True, "Downloaded Parakeet TDT 0.6B v2 (ready offline!)."
    except Exception as exc:
        if archive.exists():
            try:
                archive.unlink()
            except OSError:
                pass
        return False, f"Parakeet download failed: {exc}"


def delete_parakeet_model() -> tuple[bool, str]:
    global _parakeet_recognizer
    import shutil

    d = _parakeet_dir()
    if not d.exists():
        return False, "Parakeet is not downloaded."
    with _model_lock:
        _parakeet_recognizer = None
    try:
        shutil.rmtree(d)
        return True, "Deleted Parakeet TDT 0.6B v2."
    except Exception as exc:
        return False, f"Delete failed: {exc}"


_parakeet_recognizer = None


def _transcribe_parakeet(audio: np.ndarray, sample_rate: int) -> str:
    """Fast offline NVIDIA Parakeet TDT 0.6B v2 (sherpa-onnx, ~0.1-0.3s CPU, English)."""
    global _parakeet_recognizer
    if not is_parakeet_downloaded():
        return ""
    import sherpa_onnx  # type: ignore[import-not-found]

    with _model_lock:
        if _parakeet_recognizer is None:
            d = _parakeet_dir()
            enc = next(d.glob("encoder*.onnx"))
            dec = next(d.glob("decoder*.onnx"))
            joiner = next(d.glob("joiner*.onnx"))
            _parakeet_recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(enc),
                decoder=str(dec),
                joiner=str(joiner),
                tokens=str(d / "tokens.txt"),
                num_threads=4,
                sample_rate=sample_rate,
                feature_dim=80,
                decoding_method="greedy_search",
                model_type="nemo_transducer",
            )
        stream = _parakeet_recognizer.create_stream()
        stream.accept_waveform(sample_rate, audio.astype(np.float32))
        _parakeet_recognizer.decode_stream(stream)
        return str(stream.result.text or "").strip()


def _transcribe_gemini_live(audio: np.ndarray, sample_rate: int, api_key: str, language: str, model: str = "gemini-live-1") -> str:
    """Cloud Gemini Live 1 STT with fast REST fallback to keep Push-to-Talk responsive."""
    # Freefall's `gemini-live:gemini-live-1` uses Gemini Live WebSocket; on REST PTT capture
    # we try the requested Gemini model with a tight 5s timeout and fall back to Whisper on 429/error.
    use_model = model if model and "live" not in model.lower() else "gemini-3.5-flash-lite"
    return _transcribe_gemini(audio, sample_rate, api_key, language, model=use_model)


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
        timeout=5,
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
        self._gen = 0
        self._active = False

    def is_recording(self) -> bool:
        return self._active and self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        # Increment generation immediately so any in-flight transcribe result is discarded
        # and the mic/UI can be used again at once without restarting ItsYour.
        self._gen += 1
        self._active = False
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
        deepgram_api_key: str = "",
        stt_model: str = "auto",
        stt_fallback: str = "faster-whisper",
        whisper_model: str = "small",
    ) -> None:
        if self.is_recording():
            return
        self._gen += 1
        my_gen = self._gen
        self._active = True
        self._stop_event.clear()

        def _cancelled() -> bool:
            return self._stop_event.is_set() or self._gen != my_gen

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

                if _cancelled():
                    return
                on_partial("Listening... speak now")

                with sd.InputStream(
                    samplerate=self.SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=self.BLOCK_SIZE,
                    device=device_idx,
                ) as stream:
                    while not _cancelled():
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

                if _cancelled():
                    return
                if not chunks or not heard_speech:
                    on_transcript("")
                    return

                on_partial("Transcribing...")
                audio = np.concatenate(chunks)

                def _run_stt(choice: str) -> str:
                    c = (choice or "").lower().strip()
                    if not c or c == "none":
                        return ""
                    if c.startswith("parakeet"):
                        try:
                            return _transcribe_parakeet(audio, self.SAMPLE_RATE)
                        except Exception:
                            return ""
                    if c.startswith("deepgram:") and deepgram_api_key:
                        dg_model = choice.split(":", 1)[1].strip() or "nova-3"
                        try:
                            return _transcribe_deepgram(audio, self.SAMPLE_RATE, deepgram_api_key, language, model=dg_model)
                        except Exception:
                            return ""
                    if c.startswith("gemini-live") and gemini_api_key:
                        gl_model = choice.split(":", 1)[1].strip() if ":" in choice else "gemini-live-1"
                        try:
                            return _transcribe_gemini_live(audio, self.SAMPLE_RATE, gemini_api_key, language, model=gl_model)
                        except Exception:
                            return ""
                    if c.startswith("gemini") and gemini_api_key:
                        gm = choice.split(":", 1)[1].strip() if ":" in choice else gemini_model
                        try:
                            return _transcribe_gemini(audio, self.SAMPLE_RATE, gemini_api_key, language, model=gm)
                        except Exception:
                            return ""
                    if c.startswith("faster-whisper"):
                        lang_arg = None if language in ("hinglish", "") else (language if language in ("en", "hi", "ur", "es", "fr", "de", "ja") else "en")
                        model = _get_whisper(whisper_model)
                        try:
                            segments, _ = model.transcribe(audio, language=lang_arg, beam_size=1, condition_on_previous_text=False, vad_filter=True)
                            return " ".join(seg.text.strip() for seg in segments).strip()
                        except RuntimeError:
                            if _cancelled():
                                return ""
                            model = _get_whisper(whisper_model, force_cpu=True)
                            segments, _ = model.transcribe(audio, language=lang_arg, beam_size=1, condition_on_previous_text=False, vad_filter=True)
                            return " ".join(seg.text.strip() for seg in segments).strip()
                    return ""

                # Strictly honor user's Primary -> Fallback choice (no hidden 5s waits!)
                stt_low = (stt_model or "auto").lower().strip()
                if stt_low == "auto":
                    primary_choice = "deepgram:nova-3" if deepgram_api_key else ("gemini:gemini-3.5-flash-lite" if gemini_api_key else "faster-whisper")
                else:
                    primary_choice = stt_model

                text = _run_stt(primary_choice)
                if _cancelled():
                    return
                if not text and stt_fallback and stt_fallback.lower().strip() not in ("none", primary_choice.lower().strip()):
                    text = _run_stt(stt_fallback)
                if _cancelled():
                    return
                on_transcript(text)
            except Exception as exc:
                if not _cancelled():
                    on_error(str(exc))
            finally:
                if self._gen == my_gen:
                    self._active = False

        self._thread = threading.Thread(target=_worker, daemon=True)
        self._thread.start()
