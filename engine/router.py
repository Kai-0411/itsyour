from __future__ import annotations

import ctypes
import difflib
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import winreg
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import uiautomation as auto


APP_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calculator:",
    "calc": "calculator:",
    "paint": "mspaint.exe",
    "explorer": "explorer.exe",
    "file explorer": "explorer.exe",
    "cmd": "cmd.exe",
    "terminal": "wt.exe",
    "powershell": "powershell.exe",
    "settings": "ms-settings:",
    "chrome": "chrome.exe",
    "browser": "chrome.exe",
    "google chrome": "chrome.exe",
    "edge": "msedge.exe",
    "vscode": "code",
    "vs code": "code",
    "spotify": "spotify:",
    "claude": "claude",
}

SITES: Dict[str, Tuple[str, str]] = {
    "google": ("https://www.google.com/", "https://www.google.com/search?q="),
    "youtube": ("https://www.youtube.com/", "https://www.youtube.com/results?search_query="),
    "instagram": ("https://www.instagram.com/", "https://www.instagram.com/explore/search/keyword/?q="),
    "wikipedia": ("https://en.wikipedia.org/", "https://en.wikipedia.org/w/index.php?search="),
    "reddit": ("https://www.reddit.com/", "https://www.reddit.com/search/?q="),
    "github": ("https://github.com/", "https://github.com/search?q="),
    "amazon": ("https://www.amazon.com/", "https://www.amazon.com/s?k="),
    "linkedin": ("https://www.linkedin.com/", "https://www.linkedin.com/search/results/all/?keywords="),
    "x": ("https://x.com/", "https://x.com/search?q="),
    "tiktok": ("https://www.tiktok.com/", "https://www.tiktok.com/search?q="),
    "facebook": ("https://www.facebook.com/", "https://www.facebook.com/search/top?q="),
    "gmail": ("https://mail.google.com/", "https://mail.google.com/mail/u/0/#search/"),
    "spotify": ("spotify:home", "spotify:search:"),
    "maps": ("https://www.google.com/maps", "https://www.google.com/maps/search/"),
}

SITE_ALIASES = {
    "yt": "youtube",
    "you tube": "youtube",
    "insta": "instagram",
    "twitter": "x",
    "git hub": "github",
    "linked in": "linkedin",
    "google maps": "maps",
    "web": "google",
    "the web": "google",
    "internet": "google",
}


def _find_in_app_paths(exe_name: str) -> Optional[str]:
    if not exe_name.lower().endswith(".exe"):
        exe_name = f"{exe_name}.exe"
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as k:
                val, _ = winreg.QueryValueEx(k, "")
                if val and Path(val).exists():
                    return str(val)
        except OSError:
            pass
    return None


_SHORTCUT_CACHE: Optional[Dict[str, Path]] = None


def _build_shortcut_cache() -> Dict[str, Path]:
    cache: Dict[str, Path] = {}
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path.home() / "Desktop",
    ]
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = lnk.stem.lower().strip()
            if stem and stem not in cache:
                cache[stem] = lnk
    return cache


def _find_start_menu_shortcut(query: str) -> Optional[Path]:
    global _SHORTCUT_CACHE
    if _SHORTCUT_CACHE is None:
        _SHORTCUT_CACHE = _build_shortcut_cache()
    q = query.lower().strip()
    if not q:
        return None
    if q in _SHORTCUT_CACHE:
        return _SHORTCUT_CACHE[q]
    for stem, path in _SHORTCUT_CACHE.items():
        if q in stem:
            return path
    return None


def _get_audio_endpoint():
    """Return Windows IAudioEndpointVolume via comtypes (in-process, ~2ms)."""
    import comtypes
    from ctypes import POINTER, c_float, c_int, c_uint, cast
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown
    from ctypes.wintypes import BOOL, DWORD

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], comtypes.HRESULT, "RegisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], comtypes.HRESULT, "UnregisterControlChangeNotify", (["in"], ctypes.c_void_p, "pNotify")),
            COMMETHOD([], comtypes.HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
            COMMETHOD([], comtypes.HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], comtypes.HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], comtypes.HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], comtypes.HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], comtypes.HRESULT, "SetChannelVolumeLevel", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], comtypes.HRESULT, "SetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"), (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], comtypes.HRESULT, "GetChannelVolumeLevel", (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], comtypes.HRESULT, "GetChannelVolumeLevelScalar", (["in"], c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevel")),
            COMMETHOD([], comtypes.HRESULT, "SetMute", (["in"], BOOL, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], comtypes.HRESULT, "GetMute", (["out"], POINTER(BOOL), "pbMute")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], comtypes.HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], DWORD, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], comtypes.HRESULT, "EnumAudioEndpoints", (["in"], c_int, "dataFlow"), (["in"], DWORD, "dwStateMask"), (["out"], POINTER(ctypes.c_void_p), "ppDevices")),
            COMMETHOD([], comtypes.HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "dataFlow"), (["in"], c_int, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        ]

    clsid_enum = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
    enum = comtypes.CoCreateInstance(clsid_enum, IMMDeviceEnumerator, CLSCTX_ALL)
    dev = enum.GetDefaultAudioEndpoint(0, 1)
    unk = dev.Activate(ctypes.byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
    return cast(unk, POINTER(IAudioEndpointVolume))


def _run_in_audio_thread(fn):
    """Run COM Core Audio in an isolated STA thread so it never collides with UIAutomation's MTA apartment."""
    import threading
    import comtypes

    box: Dict[str, object] = {}

    def _worker() -> None:
        comtypes.CoInitialize()
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=2.0)
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box.get("value")


def get_master_volume() -> Optional[int]:
    try:
        return int(_run_in_audio_thread(lambda: round(_get_audio_endpoint().GetMasterVolumeLevelScalar() * 100)))
    except Exception:
        return None


def set_master_volume(percent: int) -> Tuple[bool, str]:
    target = max(0, min(100, int(percent)))
    try:
        def _do():
            epv = _get_audio_endpoint()
            epv.SetMasterVolumeLevelScalar(target / 100.0, None)
            return int(round(epv.GetMasterVolumeLevelScalar() * 100))

        actual = int(_run_in_audio_thread(_do))
        return True, f"Volume set to {actual}%"
    except Exception as exc:
        return False, f"Failed to set volume: {exc}"


def adjust_master_volume(delta: int) -> Tuple[bool, str]:
    d = int(delta)
    cur = get_master_volume()
    if cur is not None:
        return set_master_volume(cur + d)
    # Fallback to hardware keys if COM audio fails
    taps = max(1, round(abs(d) / 2))
    _tap_vk(0xAF if d >= 0 else 0xAE, taps)
    return True, f"Volume adjusted by {'+' if d >= 0 else ''}{d}%"


def toggle_master_mute() -> Tuple[bool, str]:
    try:
        def _do():
            epv = _get_audio_endpoint()
            cur = bool(epv.GetMute())
            epv.SetMute(not cur, None)
            return not cur

        muted = bool(_run_in_audio_thread(_do))
        return True, f"Volume {'muted' if muted else 'unmuted'}"
    except Exception:
        _tap_vk(0xAD, 1)
        return True, "Volume mute toggled"


# --- Universal System Controls (zero hardware Fn-key or path hardcoding) ---

def get_battery_status() -> Tuple[bool, str]:
    """Read Windows battery percentage and AC charging status via Win32 GetSystemPowerStatus (~0.1ms)."""
    class SYSTEM_POWER_STATUS(ctypes.Structure):
        _fields_ = [
            ("ACLineStatus", ctypes.c_ubyte),
            ("BatteryFlag", ctypes.c_ubyte),
            ("BatteryLifePercent", ctypes.c_ubyte),
            ("SystemStatusFlag", ctypes.c_ubyte),
            ("BatteryLifeTime", ctypes.c_ulong),
            ("BatteryFullLifeTime", ctypes.c_ulong),
        ]

    sps = SYSTEM_POWER_STATUS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
        return False, "Could not read battery status."
    pct = int(sps.BatteryLifePercent)
    if pct == 255:
        return True, "No battery detected (desktop/AC power)."
    charging = "charging / plugged in" if sps.ACLineStatus == 1 else "on battery"
    return True, f"Battery: {pct}% ({charging})"


def media_control(cmd: str) -> Tuple[bool, str]:
    """Universal Win32 media keys (works with YouTube, Spotify, VLC, Edge, Chrome on any Windows PC)."""
    vk_map = {
        "play_pause": (0xB3, "Media play/pause toggled"),
        "play": (0xB3, "Media play/pause toggled"),
        "pause": (0xB3, "Media play/pause toggled"),
        "next": (0xB0, "Skipped to next track"),
        "prev": (0xB1, "Went to previous track"),
        "previous": (0xB1, "Went to previous track"),
    }
    key = (cmd or "").lower().strip()
    if key not in vk_map:
        return False, f"Unknown media command '{cmd}'. Use play_pause, next, or prev."
    vk, msg = vk_map[key]
    _tap_vk(vk, 1)
    return True, msg


def get_brightness() -> Optional[int]:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness).CurrentBrightness"],
            capture_output=True, text=True, timeout=4, check=False,
        )
        out = res.stdout.strip()
        if res.returncode == 0 and out.isdigit():
            return int(out)
    except Exception:
        pass
    return None


def set_brightness(percent: int) -> Tuple[bool, str]:
    target = max(0, min(100, int(percent)))
    try:
        ps = f"(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods) | Invoke-CimMethod -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={target}}} | Out-Null"
        res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=5, check=False)
        if res.returncode == 0:
            return True, f"Brightness set to {target}%"
        return False, f"Brightness control unavailable on this display: {res.stderr.strip()[:120]}"
    except Exception as exc:
        return False, f"Brightness failed: {exc}"


def adjust_brightness(delta: int) -> Tuple[bool, str]:
    cur = get_brightness()
    if cur is None:
        return False, "Could not read current brightness (external monitors may not support WMI brightness)."
    return set_brightness(cur + int(delta))


def toggle_radio(kind: str, state: str = "open") -> Tuple[bool, str]:
    """Open or toggle Wi-Fi / Bluetooth via Windows WinRT Radio API, with clean Settings URI fallback."""
    k = (kind or "").lower().strip()
    s = (state or "open").lower().strip()
    uri_map = {"wifi": "ms-settings:network-wifi", "wi-fi": "ms-settings:network-wifi", "bluetooth": "ms-settings:bluetooth"}
    if k not in uri_map:
        return False, f"Unknown radio '{kind}'. Use wifi or bluetooth."
    radio_name = "WiFi" if "wi" in k else "Bluetooth"
    if s in ("on", "off"):
        target_state = "On" if s == "on" else "Off"
        ps = (
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "$null = [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime]; "
            "$null = [Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime]; "
            "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
            "function Await($op, $t) { $net = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $net.Wait() | Out-Null; $net.Result }; "
            "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]); "
            f"$r = $radios | Where-Object {{ $_.Kind -eq '{radio_name}' }} | Select-Object -First 1; "
            f"if (-not $r) {{ Write-Output 'MISSING'; exit 2 }}; "
            f"$null = Await ($r.SetStateAsync([Windows.Devices.Radios.RadioState]::{target_state})) ([Windows.Devices.Radios.RadioAccessStatus]); "
            f"Write-Output 'OK:{target_state}'"
        )
        try:
            res = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=6, check=False)
            if res.returncode == 0 and "OK:" in res.stdout:
                return True, f"{radio_name} turned {target_state}"
        except Exception:
            pass
    # Clean universal fallback: open exact Windows Settings page
    os.startfile(uri_map[k])  # noqa: S606
    return True, f"Opened {radio_name} settings ({uri_map[k]})"


def _launch_app(target: str) -> Optional[str]:
    clean = target.lower().strip()
    if clean not in APP_ALIASES:
        close = difflib.get_close_matches(clean, APP_ALIASES.keys(), n=1, cutoff=0.72)
        if close:
            clean = close[0]
    alias = APP_ALIASES.get(clean, target.strip())

    if alias.endswith(":"):
        os.startfile(alias)  # noqa: S606
        return f"uri:{alias}"

    reg_path = _find_in_app_paths(alias)
    if reg_path:
        os.startfile(reg_path)  # noqa: S606
        return f"app_path:{Path(reg_path).name}"

    which_path = shutil.which(alias)
    if which_path:
        os.startfile(which_path)  # noqa: S606
        return f"path:{Path(which_path).name}"

    shortcut = _find_start_menu_shortcut(clean)
    if shortcut is not None:
        os.startfile(str(shortcut))  # noqa: S606
        return f"shortcut:{shortcut.stem}"

    return None


def _clean_command(text: str) -> str:
    s = text.strip().rstrip(".!?,;:")
    s = re.sub(r"^(?:(?:please|hey|okay|ok|can you|could you|now|bhai|bro)[, ]+)+", "", s, flags=re.IGNORECASE)
    s = re.sub(r",?\s+(?:please|pls)$", "", s, flags=re.IGNORECASE)
    return s.strip()


def _strip_karo(cmd: str) -> str:
    return re.sub(r"\s+(?:karo|kardo|kar\s+do|jao|please|pls)$", "", cmd.strip(), flags=re.IGNORECASE).strip()


def _resolve_site_name(raw: str) -> Optional[str]:
    s = raw.lower().strip().replace(" dot ", ".")
    s = re.sub(r"^(?:the|my|on|in|click\s+on|click|go\s+to|visit|open)\s+", "", s).strip()
    known = SITE_ALIASES.get(s, s)
    if known in SITES:
        return known
    bare = known[4:] if known.startswith("www.") else known
    if bare.endswith(".com") and bare[:-4] in SITES:
        return bare[:-4]
    if re.match(r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$", known):
        return known
    return None


def _build_site_url(site: str, query: str = "") -> Optional[str]:
    resolved = _resolve_site_name(site)
    if not resolved:
        return None
    entry = SITES.get(resolved)
    if entry is None:
        return f"https://{resolved}/" if not query else None
    home, search = entry
    if not query:
        return home
    return search + urllib.parse.quote_plus(query.strip())


_BROWSER_CACHE: Optional[Dict[str, str]] = None


def _discover_installed_browsers() -> Dict[str, str]:
    """Dynamically read all installed browsers from Windows Registry StartMenuInternet (zero hardcoding)."""
    global _BROWSER_CACHE
    if _BROWSER_CACHE is not None:
        return _BROWSER_CACHE
    found: Dict[str, str] = {}
    subkey = r"SOFTWARE\Clients\StartMenuInternet"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as root:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root, rf"{name}\shell\open\command") as cmd_key:
                            raw_cmd, _ = winreg.QueryValueEx(cmd_key, "")
                            exe = raw_cmd.strip().strip('"').split('"')[0].strip()
                            if exe and Path(exe).exists():
                                low_name = name.lower()
                                found[low_name] = exe
                                found[Path(exe).stem.lower()] = exe
                                short = re.sub(r"^(?:microsoft|google|mozilla|apple)\s+", "", low_name).strip()
                                if short:
                                    found[short] = exe
                    except OSError:
                        pass
        except OSError:
            pass
    _BROWSER_CACHE = found
    return found


def _find_browser_exe(browser_name: str) -> Optional[str]:
    q = (browser_name or "").lower().strip()
    if not q or q in ("browser", "default"):
        return None
    browsers = _discover_installed_browsers()
    for key, exe in browsers.items():
        if q in key:
            return exe
    return _find_in_app_paths(q) or shutil.which(q)


def _open_url_in_browser(url: str, browser: Optional[str] = None) -> str:
    """Open URL in any dynamically discovered installed browser, else Windows default."""
    exe_path = _find_browser_exe(browser or "") if browser else None
    if exe_path:
        subprocess.Popen([exe_path, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"{Path(exe_path).stem}:{url}"
    os.startfile(url)  # noqa: S606
    return url


def _detect_browser_hint(text: str) -> Optional[str]:
    low = text.lower()
    for key in _discover_installed_browsers():
        if key and re.search(rf"\b{re.escape(key)}\b", low):
            return key
    return None


def _match_site_command(text: str) -> Optional[Tuple[str, str]]:
    """Return (action_label, url) if text maps directly to a known site open/search."""
    clean = _clean_command(text)
    low = clean.lower()
    # Skip complex tasks that contain follow-up UI actions after searching
    has_followup = bool(
        re.search(
            r"\b(?:(?:and|then)\s+(?:play|send|type|scroll|select|press|like|follow|message|comment|download|copy|paste|click))\b|\b(?:copy|paste)\b",
            low,
        )
    )
    if has_followup:
        return None

    # Pattern: "open browser [and] [then] search [on/in] <site> for <query>"
    m_browser_search_for = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?(?:browser|chrome|google\s+chrome|edge)"
        r"(?:\s*,?\s*(?:and\s+then|and|then|aur|phir)\s+)"
        r"(?:search|find|look\s+up)\s+(?:on\s+|in\s+)?(.+?)\s+for\s+(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_browser_search_for:
        site = _resolve_site_name(m_browser_search_for.group(1))
        q = _strip_karo(m_browser_search_for.group(2))
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "open browser [and] [then] [click on] <site> [and] [then] search [for] <query>"
    m_browser_chain = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?(?:browser|chrome|google\s+chrome|edge)"
        r"(?:\s*,?\s*(?:and\s+then|and|then|aur|phir)\s+|\s+)"
        r"(?:(?:click(?:\s+on)?|open|go\s+to|visit)\s+)?(.+?)"
        r"(?:\s*,?\s*(?:and\s+then|and|then|aur|phir)\s+)"
        r"(?:search|find|look\s+up)(?:\s+for)?\s+(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_browser_chain:
        site_raw, q = m_browser_chain.group(1), _strip_karo(m_browser_chain.group(2))
        site = _resolve_site_name(site_raw)
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "open browser [and] [then] [click on] <site>"
    m_browser_site = re.match(
        r"^(?:open|launch|start)\s+(?:the\s+)?(?:browser|chrome|google\s+chrome|edge)"
        r"(?:\s*,?\s*(?:and\s+then|and|then|aur|phir)\s+)"
        r"(?:(?:click(?:\s+on)?|open|go\s+to|visit)\s+)?(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_browser_site:
        site = _resolve_site_name(_strip_karo(m_browser_site.group(1)))
        url = _build_site_url(site) if site else None
        if site and url:
            return (f"site:{site}", url)

    # Pattern: "open <site> and [then] search [for] <query>"
    m_open_search = re.match(
        r"^(?:open|open\s+up|launch|go\s+to|visit)\s+(.+?)"
        r"(?:\s*,?\s*(?:and\s+then|and|then|aur|phir|,)\s+)"
        r"(?:search|find|look\s+up)(?:\s+for)?\s+(.+)$",
        clean,
        re.IGNORECASE,
    )
    if m_open_search:
        site = _resolve_site_name(m_open_search.group(1))
        q = _strip_karo(m_open_search.group(2))
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "search [on/in] <site> for <query>"
    m_s1 = re.match(r"^(?:search|find|look\s+up)\s+(?:on\s+|in\s+)?(.+?)\s+for\s+(.+)$", clean, re.IGNORECASE)
    if m_s1:
        site = _resolve_site_name(m_s1.group(1))
        q = _strip_karo(m_s1.group(2))
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "search [for] <query> on/in <site>"
    m_s2 = re.match(r"^(?:search|find|look\s+up)\s+(?:for\s+)?(.+?)\s+(?:on|in)\s+(.+)$", clean, re.IGNORECASE)
    if m_s2:
        q = _strip_karo(m_s2.group(1))
        site = _resolve_site_name(m_s2.group(2))
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "<site> par/pe search [karo] <query>" or "<site> par/pe <query> search [karo]"
    m_hi1 = re.match(r"^([a-z0-9.\s]+?)\s+(?:par|pe)\s+search(?:\s+karo)?\s+(.+)$", clean, re.IGNORECASE)
    if m_hi1:
        site = _resolve_site_name(m_hi1.group(1))
        q = _strip_karo(m_hi1.group(2))
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    m_hi2 = re.match(r"^([a-z0-9.\s]+?)\s+(?:par|pe)\s+(.+?)\s+search(?:\s+karo|\s+kardo)?$", clean, re.IGNORECASE)
    if m_hi2:
        site = _resolve_site_name(m_hi2.group(1))
        q = m_hi2.group(2).strip()
        url = _build_site_url(site, q) if site else None
        if site and url:
            return (f"site:{site}:{q}", url)

    # Pattern: "google <query>"
    m_g = re.match(r"^google\s+(.+)$", clean, re.IGNORECASE)
    if m_g and _resolve_site_name(clean) is None:
        q = _strip_karo(m_g.group(1))
        url = _build_site_url("google", q)
        if q and url:
            return (f"site:google:{q}", url)

    # Pattern: "open/visit/go to <site>"
    m_open_site = re.match(r"^(?:open|open\s+up|launch|go\s+to|visit)\s+(.+)$", clean, re.IGNORECASE)
    if m_open_site:
        site = _resolve_site_name(_strip_karo(m_open_site.group(1)))
        url = _build_site_url(site) if site else None
        if site and url and site != "spotify":
            return (f"site:{site}", url)

    return None


def _tap_vk(vk: int, times: int = 1) -> None:
    """Send a hardware virtual key via Win32 keybd_event (works reliably for Volume/Media keys)."""
    user32 = ctypes.windll.user32
    keyeventf_keyup = 0x0002
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, keyeventf_keyup, 0)


_LAST_SCROLL: Optional[Tuple[float, str, int]] = None  # (monotonic_ts, direction, ticks)


def clear_router_memory() -> None:
    """Clear follow-up scroll memory when a task is stopped/reset."""
    global _LAST_SCROLL
    _LAST_SCROLL = None


def _route_single_command(raw: str) -> Optional[str]:
    """Execute one local command immediately. Returns action label or None if AI is needed."""
    global _LAST_SCROLL
    cleaned = _clean_command(raw)
    if not cleaned:
        return None
    cmd = _strip_karo(cleaned.lower())
    now = time.monotonic()

    if cmd in ("stop", "cancel", "halt", "abort", "ruk", "ruko", "band"):
        return "stop"

    # OsmoDive-style 15s scroll follow-up memory ("thoda aur", "a little more", "again")
    if _LAST_SCROLL is not None and (now - _LAST_SCROLL[0]) < 15.0:
        _, last_dir, last_ticks = _LAST_SCROLL
        if cmd in ("a little more", "a bit more", "thoda aur", "thoda or", "little more"):
            ticks = max(2, last_ticks // 2)
            (auto.WheelDown if last_dir == "down" else auto.WheelUp)(ticks)
            _LAST_SCROLL = (now, last_dir, last_ticks)
            return f"scroll_{last_dir}:{ticks}"
        if cmd in ("more", "again", "scroll more", "aur scroll", "aur"):
            (auto.WheelDown if last_dir == "down" else auto.WheelUp)(last_ticks)
            _LAST_SCROLL = (now, last_dir, last_ticks)
            return f"scroll_{last_dir}:{last_ticks}"

    if cmd in ("scroll all the way down", "scroll to bottom", "scroll to the bottom", "go to bottom", "bottom tak", "neeche tak"):
        auto.SendKeys("{End}", waitTime=0.15)
        _LAST_SCROLL = (now, "down", 5)
        return "scroll_bottom"

    if cmd in ("scroll all the way up", "scroll to top", "scroll to the top", "go to top", "top tak", "upar tak"):
        auto.SendKeys("{Home}", waitTime=0.15)
        _LAST_SCROLL = (now, "up", 5)
        return "scroll_top"

    if cmd in ("scroll slowly", "scroll down slowly", "dheere scroll", "slow scroll"):
        for _ in range(3):
            auto.WheelDown(2)
            time.sleep(0.18)
        _LAST_SCROLL = (now, "down", 3)
        return "scroll_glide_down"

    if cmd in ("scroll up slowly", "dheere upar scroll"):
        for _ in range(3):
            auto.WheelUp(2)
            time.sleep(0.18)
        _LAST_SCROLL = (now, "up", 3)
        return "scroll_glide_up"

    if cmd in ("back", "go back", "previous page", "peeche", "piche", "wapas"):
        auto.SendKeys("{Alt}{Left}", waitTime=0.25)
        return "back"

    if cmd in ("forward", "go forward", "next page", "aage"):
        auto.SendKeys("{Alt}{Right}", waitTime=0.25)
        return "forward"

    if cmd in ("refresh", "reload", "reload page", "refresh page"):
        auto.SendKeys("{F5}", waitTime=0.25)
        return "refresh"

    if cmd in ("scroll down", "scroll", "neeche scroll", "niche scroll", "page down"):
        auto.WheelDown(5)
        _LAST_SCROLL = (now, "down", 5)
        return "scroll_down"

    if cmd in ("scroll up", "upar scroll", "page up"):
        auto.WheelUp(5)
        _LAST_SCROLL = (now, "up", 5)
        return "scroll_up"

    if cmd in ("mute", "unmute", "mute volume", "awaz band"):
        _tap_vk(0xAD, 1)  # VK_VOLUME_MUTE
        return "volume_mute"

    if cmd in ("volume up", "louder", "awaz badhao", "awaz badha", "sound up"):
        _tap_vk(0xAF, 2)  # VK_VOLUME_UP
        return "volume_up"

    if cmd in ("volume down", "quieter", "awaz kam", "sound down"):
        _tap_vk(0xAE, 2)  # VK_VOLUME_DOWN
        return "volume_down"

    if cmd in ("minimize", "minimize window"):
        auto.SendKeys("{LWin}{Down}", waitTime=0.25)
        return "minimize"

    if cmd in ("next song", "next track", "agla gaana", "next music"):
        media_control("next")
        return "media_next"

    if cmd in ("previous song", "previous track", "prev track", "pichla gaana"):
        media_control("prev")
        return "media_prev"

    if cmd in ("play pause", "pause music", "resume music", "gaana roko", "gaana chalao"):
        media_control("play_pause")
        return "media_play_pause"

    if cmd in ("battery", "battery status", "battery percentage", "battery kitni hai"):
        _, bmsg = get_battery_status()
        return bmsg

    m_radio = re.match(r"^(wi-?fi|bluetooth)\s+(on|off|open|settings)$", cmd)
    if m_radio:
        _, rmsg = toggle_radio(m_radio.group(1), m_radio.group(2))
        return rmsg

    m_br = re.match(r"^brightness\s+(\d{1,3})\s*%?$", cmd)
    if m_br:
        _, br_msg = set_brightness(int(m_br.group(1)))
        return br_msg

    if cmd in ("new tab", "open new tab"):
        auto.SendKeys("{Ctrl}t", waitTime=0.25)
        return "new_tab"

    if cmd in ("close tab",):
        auto.SendKeys("{Ctrl}w", waitTime=0.25)
        return "close_tab"

    site_hit = _match_site_command(cleaned)
    if site_hit:
        label, url = site_hit
        _open_url_in_browser(url, _detect_browser_hint(cleaned))
        return label

    m_open = re.match(r"^(?:open|launch|start)\s+(.+)$", cmd)
    if m_open:
        target = m_open.group(1).strip()
        if not re.search(r"\b(and|then|aur|phir|search|click)\b", target):
            launched = _launch_app(target)
            if launched:
                return f"open:{launched}"

    m_focus = re.match(r"^(?:focus|switch to|go to)\s+(.+)$", cmd)
    if m_focus:
        needle = m_focus.group(1).strip()
        root = auto.GetRootControl()
        for child in root.GetChildren():
            title = (child.Name or "").lower()
            if needle in title and title != "itsyour":
                try:
                    child.SetActive()
                    child.SetFocus()
                    return f"focus:{child.Name}"
                except Exception:
                    pass

    return None


def route_local_command(text: str) -> Optional[Dict[str, object]]:
    """
    Zero-AI fast router for single and chained Windows commands (~5-30 ms).
    Inspired by OsmoDive's Router.swift + Sites.swift.
    Returns None if the command needs LLM/Antigravity reasoning.
    """
    t0 = time.perf_counter()
    raw = text.strip()
    if not raw:
        return None

    # 1. Try full command first (handles chained "open browser and then click on youtube and search X")
    single = _route_single_command(raw)
    if single is not None:
        return {"handled": True, "action": single, "ms": round((time.perf_counter() - t0) * 1000, 1)}

    # 2. Try splitting simple chained local commands (e.g. "back karo aur volume up karo")
    parts = [p.strip() for p in re.split(r"\s*(?:,?\s*\band\s+then\b|,?\s*\bthen\b|,?\s*\baur\b|,?\s*\bphir\b|;)\s*", raw, flags=re.IGNORECASE) if p.strip()]
    if 2 <= len(parts) <= 4:
        # Only run locally if ALL parts look like instant commands (never partial-execute before an AI task)
        def _looks_local(part: str) -> bool:
            c = _strip_karo(_clean_command(part).lower())
            if c in (
                "stop", "cancel", "halt", "abort", "ruk", "ruko", "band",
                "back", "go back", "previous page", "peeche", "piche", "wapas",
                "forward", "go forward", "next page", "aage",
                "refresh", "reload", "reload page", "refresh page",
                "scroll down", "scroll", "neeche scroll", "niche scroll", "page down",
                "scroll up", "upar scroll", "page up",
                "mute", "unmute", "mute volume", "awaz band",
                "volume up", "louder", "awaz badhao", "awaz badha", "sound up",
                "volume down", "quieter", "awaz kam", "sound down",
                "minimize", "minimize window", "new tab", "open new tab", "close tab",
            ):
                return True
            if _match_site_command(part) is not None:
                return True
            return False

        if all(_looks_local(p) for p in parts):
            actions: List[str] = []
            for p in parts:
                act = _route_single_command(p)
                if act:
                    actions.append(act)
            if actions:
                return {"handled": True, "action": " -> ".join(actions), "ms": round((time.perf_counter() - t0) * 1000, 1)}

    return None
