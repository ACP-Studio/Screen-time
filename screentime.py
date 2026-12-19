"""
ScreenTime - tracks your PC usage in the background; the window matches your Figma design.

  python screentime.py            open the window (also starts the background tracker)
  python screentime.py --perf     open the window and print drawing times (to find what is slow)
  python screentime.py --daemon   background tracker only (no window)
  python screentime.py --startup  what "Launch at startup" runs: tracker + window (minimized if you chose that)
  python screentime.py --voice    listen once and run a spoken command (it answers out loud)
  python screentime.py --voice-text "focus for 25 minutes"   same, but typed (handy for testing)
  Closing the window hides it to the system tray (the icon near the clock); the tracker keeps running.
  Right-click the tray icon: Open / Pause tracking / Exit / Exit and stop tracking.
  In the window: click "Voice" (top right) and just talk: "adjust the focus session to 5 hours", "open reports",
  "how much screen time today", "set a Chrome limit to 2 hours", "pause tracking", "stop listening"...
  Unlimited focus (Focus page): pick a duration, the PC is locked on a countdown; Exit asks you to type 150 words.

Look: the SafeVault theme - blurred forest wallpaper, clear frosted glass, flat translucent controls, ivory selection.
Python 3.8+. The window needs Pillow (installed automatically on first run). Data: ~/.time_tracker.json, settings: ~/.screentime_settings.json
"""
import base64
import copy
import csv
import ctypes
import hashlib
import hmac
import io
import json
import math
import os
import platform
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from xml.sax.saxutils import escape as xml_escape

try:
    if "--daemon" in sys.argv:  # the background tracker has no window: don't load Tk into its memory
        raise ImportError
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
except ImportError:  # headless (tests) or tracker-only
    tk = None

HOME = os.path.expanduser("~")
DATA_FILE = os.path.join(HOME, ".time_tracker.json")
SET_FILE = os.path.join(HOME, ".screentime_settings.json")
BEAT_FILE = os.path.join(HOME, ".time_tracker.heartbeat")
PATHS_FILE = os.path.join(HOME, ".screentime_paths.json")
ICON_DIR = os.path.join(HOME, ".screentime_icons")
LOCK_FILE = os.path.join(HOME, ".time_tracker.lock")
PID_FILE = os.path.join(HOME, ".time_tracker.pid")
STOP_FILE = os.path.join(HOME, ".time_tracker.stop")  # "please save and exit"
SHOW_FILE = os.path.join(HOME, ".screentime_show")  # a 2nd launch drops this file to ask the open window to come back
SCRIPT = os.path.abspath(__file__)
SYSTEM = platform.system()
OS_NAME = {"Windows": "Windows", "Darwin": "macOS"}.get(SYSTEM, "your computer")
IDLE_LIMIT, FLUSH_EVERY = 120, 10  # the tracker saves every 10s (times are shown in whole minutes, so this is enough)
TICK = 1.0  # the tracker samples once a second (time is measured, not assumed, so totals stay exact)
RENDER_SS = 2  # supersampling: 2 = smooth edges and fast (about 2x quicker than 3). 3 = even smoother but heavy; 1 = fastest but jagged
MAX_GAP = 30  # a tick longer than this means the PC was asleep, so it is not counted; shorter ones (slow PC) are
_last_path = None

DEFAULTS = {
    "v": 2, "theme": "SafeVault", "accent": "#f2a590", "glass": 0.65, "round": "Rounded",
    "transparency": 0.5, "blur": 0.5,  # Settings > Appearance sliders, 0..1 (0.5 / 0.5 = the original SafeVault glass)
    "startup": False, "minimized": False, "summary": False, "paused": False,
    "titles": False, "idle": True, "focus_mode": False, "overall": 8 * 3600,
    "voice_reply": True, "voice_lang": "en-US", "limits": {}, "blocked": {"Discord": True, "Steam": True, "Telegram": True, "Spotify": False, "Chrome": False},
    "fs": {"len": 1500, "end": None, "left": None}, "schedule": [], "wallpaper": "",
    "lock_min": 60,  # last Unlimited focus duration in minutes (0 = no limit)
    "lock_mode": "full", "lock_rounds": 1, "goal": "", "allowed": {}, "early": {},
    "name": "", "pw_salt": "", "pw_hash": "", "welcomed": False,  # profile: your name, optional password (salted hash), first-run done
}

PRETTY = {"chrome.exe": "Chrome", "code.exe": "VS Code", "discord.exe": "Discord", "spotify.exe": "Spotify",
          "figma.exe": "Figma", "notion.exe": "Notion", "steam.exe": "Steam", "telegram.exe": "Telegram",
          "explorer.exe": "File Explorer", "msedge.exe": "Edge", "firefox.exe": "Firefox", "brave.exe": "Brave",
          "winword.exe": "Word", "excel.exe": "Excel", "powerpnt.exe": "PowerPoint", "outlook.exe": "Outlook",
          "whatsapp.exe": "WhatsApp", "slack.exe": "Slack", "devenv.exe": "Visual Studio", "python.exe": "Python",
          "pythonw.exe": "Python", "windowsterminal.exe": "Terminal", "vlc.exe": "VLC", "zoom.exe": "Zoom",
          "teams.exe": "Teams", "obs64.exe": "OBS"}
CATS = {"Browser": "Chrome Edge Firefox Brave Opera Safari", "Social": "Discord Telegram WhatsApp Slack",
        "Productivity": "VS_Code Figma Notion Word Excel PowerPoint Outlook Visual_Studio Terminal Python Zoom Teams Code",
        "Entertainment": "Spotify Steam VLC OBS", "System": "File_Explorer System"}
CAT_OF = {n.replace("_", " "): c for c, names in CATS.items() for n in names.split()}


def pretty(raw):
    if raw.startswith("("):
        return "System"
    return PRETTY.get(raw.lower()) or (raw.rsplit(".", 1)[0].title() if "." in raw else raw)


def category(name):
    return CAT_OF.get(name, "Other")


def grouped(apps):
    g = {}
    for raw, s in apps.items():
        n = pretty(raw)
        g[n] = g.get(n, 0) + s
    return g


def fd(s):
    h, m = divmod(int(s + 0.5) // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def run(cmd):
    try:
        return subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=2).strip()
    except Exception:
        return ""


# ---------------- platform: active app, window title, idle time ----------------
if SYSTEM == "Windows":
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetForegroundWindow.restype = wintypes.HWND
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.GetTickCount.restype = wintypes.DWORD
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]

    def active_app():
        global _last_path
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return "(protected app)"  # a window is in front but Windows won't let us look inside: still screen time
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                _last_path = buf.value
                return os.path.basename(buf.value)
        finally:
            kernel32.CloseHandle(h)
        return "(protected app)"

    def active_title():
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value

    def minimize_foreground():
        hwnd = user32.GetForegroundWindow()
        if hwnd:
            user32.ShowWindow(hwnd, 6)

    def idle_seconds():
        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        user32.GetLastInputInfo(ctypes.byref(info))
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0

    def popup(text):
        # 0x40 = info icon, 0x40000 = always on top, so the message isn't hidden behind other windows
        t = threading.Thread(target=lambda: user32.MessageBoxW(None, text, "ScreenTime", 0x40 | 0x40000), daemon=True)
        t.start()
        return t
else:
    def active_title():
        return ""

    def minimize_foreground():
        pass

    def popup(text):  # desktop notification on macOS / Linux
        if SYSTEM == "Darwin":
            cmd = ["osascript", "-e", f"display notification {json.dumps(text)} with title \"ScreenTime\""]
        else:
            cmd = ["notify-send", "ScreenTime", text]
        t = threading.Thread(target=run, args=(cmd,), daemon=True)
        t.start()
        return t

    if SYSTEM == "Darwin":
        def active_app():
            return run(["osascript", "-e", 'tell application "System Events" to get name of first '
                        'application process whose frontmost is true']) or None

        def idle_seconds():
            out = run(["bash", "-c", "ioreg -c IOHIDSystem | awk '/HIDIdleTime/ {print $NF; exit}'"])
            return int(out) / 1e9 if out.isdigit() else 0.0
    else:  # Linux / X11: needs xdotool (+ xprintidle for idle detection)
        def active_app():
            pid = run(["xdotool", "getactivewindow", "getwindowpid"])
            if pid.isdigit():
                try:
                    with open(f"/proc/{pid}/comm") as f:
                        return f.read().strip()
                except OSError:
                    pass
            return run(["xdotool", "getactivewindow", "getwindowname"]) or None

        def idle_seconds():
            out = run(["xprintidle"])
            return int(out) / 1000.0 if out.isdigit() else 0.0


# ---------------- watching / listening is not "away" ----------------
MEDIA_MAX_IDLE = 3 * 3600  # a video left running for 3h with no input at all is treated as "away" again
_audio = {"state": "new", "mod": None}  # new -> installing -> ready / failed


def _audio_module():
    """pycaw (Windows audio sessions). Installed in the background the first time; imported on the tracker's own thread."""
    if _audio["state"] == "ready":
        return _audio["mod"]
    if _audio["state"] == "new":
        _audio["state"] = "installing"

        def work():
            try:
                try:
                    import pycaw.pycaw  # noqa: F401
                except ImportError:
                    subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "pycaw"],
                                          creationflags=0x08000000 if SYSTEM == "Windows" else 0)
                _audio["state"] = "found"
            except Exception:
                _audio["state"] = "failed"
        threading.Thread(target=work, daemon=True).start()
    if _audio["state"] == "found":
        try:
            from pycaw.pycaw import AudioUtilities
            _audio["mod"], _audio["state"] = AudioUtilities, "ready"
            return AudioUtilities
        except Exception:
            _audio["state"] = "failed"
    return None


def _fullscreen_foreground():
    """True when the window in front covers a whole monitor (a video, a game, a presentation)."""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):  # the desktop itself is not "fullscreen"
            return False
        r = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))

        class MI(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]
        user32.MonitorFromWindow.restype = ctypes.c_void_p
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(MI)]
        mon = user32.MonitorFromWindow(hwnd, 2)
        mi = MI()
        mi.cbSize = ctypes.sizeof(MI)
        if not mon or not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        m = mi.rcMonitor
        return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    except Exception:
        return False


def _foreground_pid():
    hwnd = user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    if hwnd:
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _audio_playing_in_foreground():
    """True when the app in front is making sound right now (peak level above silence)."""
    au = _audio_module()
    if au is None:
        return False
    try:
        from pycaw.pycaw import IAudioMeterInformation
        pid = _foreground_pid()
        for sess in au.GetAllSessions():
            if sess.Process and sess.Process.pid == pid:
                meter = sess._ctl.QueryInterface(IAudioMeterInformation)
                if meter.GetPeakValue() > 0.0005:
                    return True
        return False
    except Exception:
        return False


def media_active():
    """Something is being watched or listened to, so a lack of keyboard/mouse input does not mean you left."""
    try:
        if SYSTEM == "Windows":
            return _fullscreen_foreground() or _audio_playing_in_foreground()
        if SYSTEM == "Darwin":  # video players hold a "display sleep" assertion while playing
            return "PreventUserIdleDisplaySleep    1" in run(["pmset", "-g", "assertions"]).replace("\t", " ")
    except Exception:
        log_error()
    return False


def is_idle(st):
    """Idle = no input for IDLE_LIMIT seconds, unless a video / audio is playing (up to MEDIA_MAX_IDLE)."""
    if not st["idle"]:
        return False
    secs = idle_seconds()
    if secs < IDLE_LIMIT:
        return False
    return secs >= MEDIA_MAX_IDLE or not media_active()


# ---------------- screen off / lid closed / locked = away (Windows) ----------------
_screen = {"display_off": False, "lid_closed": False, "locked": False}


def screen_off():
    """True while the display is off, the lid is closed or the session is locked: nobody is looking at the PC."""
    return any(_screen.values())


def start_power_watch():
    """Windows only: a hidden window in its own thread receives Windows' display / lid / lock notifications."""
    if SYSTEM != "Windows":
        return

    def run_loop():
        import uuid
        try:
            g32 = ctypes.windll.user32
            wts = ctypes.windll.wtsapi32
            k32 = ctypes.windll.kernel32
            LRESULT = ctypes.c_ssize_t
            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

            class GUID(ctypes.Structure):
                _fields_ = [("b", ctypes.c_ubyte * 16)]

            class PBS(ctypes.Structure):  # POWERBROADCAST_SETTING
                _fields_ = [("PowerSetting", ctypes.c_ubyte * 16), ("DataLength", wintypes.DWORD),
                            ("Data", ctypes.c_ubyte * 4)]

            class WNDCLASS(ctypes.Structure):
                _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                            ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                            ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

            DISPLAY = uuid.UUID("6FE69556-704A-47A0-8F24-C28D936FDA47").bytes_le  # console display state
            LID = uuid.UUID("BA3E0F4D-B817-4094-A2D1-D56379E6A0F3").bytes_le  # lid switch state change
            g32.DefWindowProcW.restype = LRESULT
            g32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

            def proc(hwnd, msg, wp, lp):
                try:
                    if msg == 0x218 and wp == 0x8013 and lp:  # WM_POWERBROADCAST / PBT_POWERSETTINGCHANGE
                        ps = ctypes.cast(lp, ctypes.POINTER(PBS)).contents
                        which, val = bytes(ps.PowerSetting), ps.Data[0]
                        if which == DISPLAY:
                            _screen["display_off"] = val == 0  # 0 off, 1 on, 2 dimmed
                        elif which == LID:
                            _screen["lid_closed"] = val == 0  # 0 closed, 1 open
                    elif msg == 0x2B1:  # WM_WTSSESSION_CHANGE
                        if wp == 7:
                            _screen["locked"] = True
                        elif wp == 8:
                            _screen["locked"] = False
                except Exception:
                    pass
                return g32.DefWindowProcW(hwnd, msg, wp, lp)

            cb = WNDPROC(proc)  # kept alive by this frame for the life of the loop
            wc = WNDCLASS()
            wc.lpfnWndProc, wc.lpszClassName = cb, "ScreenTimePowerWatch"
            k32.GetModuleHandleW.restype = wintypes.HINSTANCE
            wc.hInstance = k32.GetModuleHandleW(None)
            g32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
            g32.RegisterClassW(ctypes.byref(wc))
            g32.CreateWindowExW.restype = wintypes.HWND
            g32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                            wintypes.HANDLE, wintypes.HINSTANCE, wintypes.LPVOID]
            hwnd = g32.CreateWindowExW(0, "ScreenTimePowerWatch", "ScreenTimePowerWatch", 0, 0, 0, 0, 0, None, None,
                                       wc.hInstance, None)  # a normal top-level window that is never shown
            if not hwnd:
                return
            g32.RegisterPowerSettingNotification.argtypes = [wintypes.HANDLE, ctypes.POINTER(GUID), wintypes.DWORD]
            g32.RegisterPowerSettingNotification.restype = wintypes.HANDLE
            for raw in (DISPLAY, LID):
                g32.RegisterPowerSettingNotification(hwnd, ctypes.byref(GUID((ctypes.c_ubyte * 16).from_buffer_copy(raw))), 0)
            wts.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
            wts.WTSRegisterSessionNotification(hwnd, 0)
            m = wintypes.MSG()
            while g32.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
                g32.TranslateMessage(ctypes.byref(m))
                g32.DispatchMessageW(ctypes.byref(m))
        except Exception:
            log_error()

    threading.Thread(target=run_loop, daemon=True).start()


# ---------------- storage ----------------
class FileLock:
    """Tiny cross-process lock (the window and the tracker both edit the same files)."""

    def __init__(self, path, timeout=3.0):
        self.path, self.timeout, self.fd = path + ".lock", timeout, None

    def __enter__(self):
        t0 = time.time()
        while True:
            try:
                self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                return self
            except FileExistsError:
                try:  # a crashed process can leave a stale lock behind
                    if time.time() - os.path.getmtime(self.path) > 10:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
                if time.time() - t0 > self.timeout:
                    return self  # give up waiting rather than freezing the tracker
                time.sleep(0.02)
            except OSError:
                return self

    def __exit__(self, *a):
        if self.fd is not None:
            try:
                os.close(self.fd)
                os.remove(self.path)
            except OSError:
                pass


BACKUPS = (DATA_FILE + ".bak", DATA_FILE + ".daily.bak")  # newest copy (every ~2 min) and the first copy of each day


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError("not a dictionary")
    return data


def recover_data():
    """The data file is damaged or empty (a power cut or crash can leave it that way). Keep it aside for inspection,
    then bring back the newest good backup instead of starting from an empty history. Returns (data, restored)."""
    try:
        if os.path.getsize(DATA_FILE) > 0:  # one copy per damaged file, so reading it again and again doesn't pile up copies
            side = f"{DATA_FILE}.corrupt-{int(os.path.getmtime(DATA_FILE))}"
            if not os.path.exists(side):
                shutil.copyfile(DATA_FILE, side)
    except OSError:
        pass
    for b in BACKUPS:
        try:
            data = _read_json(b)
            if data:
                return data, True
        except (OSError, ValueError):
            continue
    return {}, False


def read_data(strict=False):
    """-> (data, restored). restored is True when the file was unreadable and a backup was used instead; the next save
    then writes it back to the real file. With strict=True a file that exists but can't be read right now raises OSError,
    so callers don't overwrite good history with {}."""
    for attempt in range(3):
        try:
            return _read_json(DATA_FILE), False
        except FileNotFoundError:
            return {}, False
        except ValueError:
            return recover_data()
        except OSError:
            time.sleep(0.05)
    if strict:
        raise OSError("usage data is locked or unreadable")
    return {}, False


def load(strict=False):
    return read_data(strict)[0]


def backup_data(data):
    """Called right after the data file was read successfully (so the copy is known to be good): keep a copy at most
    every 2 minutes, plus the first one of each day. Never copies an empty history over a good one."""
    if not data:
        return
    try:
        bak = BACKUPS[0]
        if not os.path.exists(bak) or time.time() - os.path.getmtime(bak) >= 120:
            shutil.copyfile(DATA_FILE, bak)
        daily = BACKUPS[1]
        if not os.path.exists(daily) or time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(daily))) != date.today().isoformat():
            shutil.copyfile(DATA_FILE, daily)
    except OSError:
        pass


def remove_backups():
    """'Delete history' means it: the backup copies and any damaged-file copies go too."""
    folder, base = os.path.split(DATA_FILE)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for n in names:
        if n.startswith(base + ".") and (n.endswith(".bak") or ".corrupt" in n):
            try:
                os.remove(os.path.join(folder, n))
            except OSError:
                pass


def _write(path, obj):
    """Atomic write with a few retries (Windows refuses to replace a file another program is reading).
    Returns True when the data really reached the disk."""
    tmp = f"{path}.{os.getpid()}.tmp"
    for _ in range(5):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f)
                f.flush()
                os.fsync(f.fileno())  # on disk BEFORE it replaces the old file: a power cut can't leave an empty file
            os.replace(tmp, path)
            return True
        except OSError:
            time.sleep(0.05)
    try:
        os.remove(tmp)
    except OSError:
        pass
    return False


def save(data):
    return _write(DATA_FILE, data)


def load_settings(strict=False):
    """Settings with defaults for anything missing. A file that is only *temporarily* unreadable (Windows 'in use')
    is retried; with strict=True a still-unreadable file raises OSError so callers keep what they had instead of
    silently falling back to defaults (which would un-pause tracking and could later be saved over your real settings)."""
    r = copy.deepcopy(DEFAULTS)
    saved = None
    for attempt in range(4):
        try:
            with open(SET_FILE, encoding="utf-8") as f:
                saved = json.load(f)
            break
        except FileNotFoundError:
            break
        except ValueError:  # broken JSON: keep a copy, use defaults
            try:
                shutil.copyfile(SET_FILE, SET_FILE + ".corrupt")
            except OSError:
                pass
            break
        except OSError:
            if attempt == 3 and strict:
                raise
            time.sleep(0.05)
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k not in r:
                continue
            d = r[k]
            numeric = isinstance(d, (int, float)) and not isinstance(d, bool) and isinstance(v, (int, float)) and not isinstance(v, bool)
            if type(v) is not type(d) and not numeric:
                continue  # wrong type in the file: keep the default instead of crashing later
            if k == "fs":
                d.update(v)  # old files may miss keys
            else:
                r[k] = v
        if saved.get("v", 1) < 2:      # one-time: switch an existing install to the SafeVault look
            r.update(v=2, theme="SafeVault", glass=DEFAULTS["glass"], accent=DEFAULTS["accent"])
        if "transparency" not in saved:  # older file: carry the old "Glass intensity" over to the new slider
            s = 0.35 + r["glass"]
            r["transparency"] = max(0.0, min(1.0, (1.9 - s) / 1.8 if s >= 1 else 0.5 + (1 - s) / 1.84))
    return r


def tint_strength(st):
    """How strong the white tint of a glass pane is, from the Transparency slider: 1.9 (frosted) .. 1.0 (the original
    SafeVault glass, slider in the middle) .. 0.08 (almost clear)."""
    t = max(0.0, min(1.0, st.get("transparency", 0.5)))
    return 1.9 - 1.8 * t if t <= 0.5 else 1.0 - 1.84 * (t - 0.5)


def blur_amount(st):
    """The Blur slider as SafeVault's blur amount: 0 = none, 0.5 = the original 60, 1 = 120."""
    return 120.0 * max(0.0, min(1.0, st.get("blur", 0.5)))


def try_settings():
    """Strict settings read that returns None (instead of defaults) when the file can't be read right now."""
    try:
        return load_settings(strict=True)
    except OSError:
        return None


def save_settings(st):
    return _write(SET_FILE, st)


def hash_password(pw, salt=None):
    """A salted PBKDF2 hash: the password itself is never stored."""
    salt = salt or secrets.token_bytes(16)
    return salt.hex(), hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, 200_000).hex()


def check_password(st, pw):
    """True when no password is set, or when pw is the right one."""
    if not st.get("pw_hash"):
        return True
    try:
        _, h = hash_password(pw, bytes.fromhex(st.get("pw_salt", "")))
        return hmac.compare_digest(h, st["pw_hash"])
    except Exception:
        return False


def log_error():
    try:
        with open(ERR_FILE, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc() + "\n")
    except OSError:
        pass


def new_day():
    return {"apps": {}, "active": 0, "idle": 0, "hours": [0] * 24, "switches": 0, "titles": {}, "first": 0, "last": 0}


def get_day(data, d):
    day = data.get(d)
    if day is None:
        day = data[d] = {}
    elif day and "apps" not in day:  # first-version data
        day = data[d] = {"apps": day, "active": sum(day.values())}
    for k, v in new_day().items():
        day.setdefault(k, v)
    day.setdefault("focus", 0)
    day.setdefault("sessions", 0)
    return day


def credit_focus(sec):
    with FileLock(DATA_FILE):
        try:
            data = load(strict=True)
        except OSError:
            return False
        day = get_day(data, date.today().isoformat())
        day["focus"] += sec
        day["sessions"] += 1
        return save(data)


def check_focus(st):
    """Finish the running focus session when its time is up. Re-reads the settings first so a stale copy
    never overwrites what the user changed in the window (and so two programs can't both credit it)."""
    fs = st["fs"]
    if not (fs["end"] and time.time() >= fs["end"]):
        return
    with FileLock(SET_FILE):
        cur = try_settings()
        if cur is None:
            return
        cfs = cur["fs"]
        if cfs["end"] and time.time() >= cfs["end"]:
            credit_focus(cfs["len"])
            cfs.update(end=None, left=None)
            save_settings(cur)
            popup(f"Focus session complete: {cfs['len'] // 60} minutes. Nice work!")
        st["fs"] = cfs


def run_schedule():
    """Starts a focus session when a scheduled time arrives (called by the background tracker)."""
    with FileLock(SET_FILE):
        cur = try_settings()
        if cur is None:
            return
        fs = cur["fs"]
        if fs["end"] or fs["left"] is not None:
            return
        now = datetime.now()
        today, mins = now.date().isoformat(), now.hour * 60 + now.minute
        for it in cur["schedule"]:
            try:
                h, m = map(int, it["time"].split(":"))
                length = int(it["min"])
            except Exception:
                continue
            if it.get("on", True) and it.get("last") != today and not it.get("lock") and 0 <= mins - (h * 60 + m) <= 2:
                it["last"] = today
                fs.update(len=length * 60, end=time.time() + length * 60, left=None)
                save_settings(cur)
                popup(f"Focus session started: {length} minutes. Blocked apps will be minimized.")
                return


def beat():
    try:
        with open(BEAT_FILE, "w") as f:
            f.write(str(time.time()))
    except OSError:
        pass


_ALIVE = [0.0, False]  # (when it was checked, answer): the window asks many times per refresh, the file is read at most ~1x/s


def tracker_alive(fresh=False):
    now = time.time()
    if not fresh and 0 <= now - _ALIVE[0] < 1.0:
        return _ALIVE[1]
    try:
        with open(BEAT_FILE) as f:
            ok = now - float(f.read()) < 30
    except Exception:
        ok = False
    _ALIVE[0], _ALIVE[1] = now, ok
    return ok


def load_json(path, strict=False):
    for attempt in range(3):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return {}
        except ValueError:
            return {}
        except OSError:
            if attempt == 2 and strict:
                raise
            time.sleep(0.05)
    return {}


def extract_icon(path):
    """Windows only: returns the program's icon as a PIL RGBA image, or None."""
    if SYSTEM != "Windows":
        return None
    from ctypes import wintypes
    u32, g32, s32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.shell32

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD), ("yHotspot", wintypes.DWORD),
                    ("hbmMask", wintypes.HBITMAP), ("hbmColor", wintypes.HBITMAP)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("bmType", wintypes.LONG), ("bmWidth", wintypes.LONG), ("bmHeight", wintypes.LONG),
                    ("bmWidthBytes", wintypes.LONG), ("bmPlanes", wintypes.WORD), ("bmBitsPixel", wintypes.WORD),
                    ("bmBits", wintypes.LPVOID)]

    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    s32.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON),
                                   ctypes.POINTER(wintypes.HICON), wintypes.UINT]
    u32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.POINTER(ICONINFO)]
    u32.GetDC.argtypes, u32.GetDC.restype = [wintypes.HWND], wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.DestroyIcon.argtypes = [wintypes.HICON]
    g32.GetObjectW.argtypes = [wintypes.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
    g32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                              ctypes.c_void_p, wintypes.UINT]
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    large, info, hdc = wintypes.HICON(), ICONINFO(), None
    if s32.ExtractIconExW(path, 0, ctypes.byref(large), None, 1) < 1 or not large:
        return None
    try:
        if not u32.GetIconInfo(large, ctypes.byref(info)) or not info.hbmColor:
            return None
        bm = BITMAP()
        g32.GetObjectW(info.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm))
        w, h = bm.bmWidth, bm.bmHeight
        hdc = u32.GetDC(None)

        def bits(hbm):
            bmi = BMIH()
            bmi.biSize, bmi.biWidth, bmi.biHeight, bmi.biPlanes, bmi.biBitCount = ctypes.sizeof(BMIH), w, -h, 1, 32
            buf = (ctypes.c_ubyte * (w * h * 4))()
            g32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bmi), 0)
            return bytearray(buf)

        px = bits(info.hbmColor)
        if not any(px[3::4]):  # older icons: no alpha channel, use the mask instead
            mask = bits(info.hbmMask) if info.hbmMask else None
            for i in range(w * h):
                px[i * 4 + 3] = 0 if (mask and mask[i * 4] > 127) else 255
        return Image.frombuffer("RGBA", (w, h), bytes(px), "raw", "BGRA", 0, 1)
    finally:
        if hdc:
            u32.ReleaseDC(None, hdc)
        for hb in (info.hbmColor, info.hbmMask):
            if hb:
                g32.DeleteObject(hb)
        u32.DestroyIcon(large)


def icon_for(raw, path):
    f = os.path.join(ICON_DIR, raw + ".png")
    try:
        if os.path.exists(f):
            return Image.open(f).convert("RGBA")
        img = extract_icon(path)
        if img is not None:
            os.makedirs(ICON_DIR, exist_ok=True)
            img.save(f)
        return img
    except Exception:
        return None


# ---------------- background tracker ----------------
_locks = []  # keep the lock handles alive for the whole life of the process


def already_running(name="ScreenTimeDaemon", lockfile=LOCK_FILE):
    if SYSTEM == "Windows":
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        h = k32.CreateMutexW(None, False, "Local\\" + name)
        err = ctypes.get_last_error()
        _locks.append(h)
        return err == 183  # ERROR_ALREADY_EXISTS
    import fcntl
    f = open(lockfile, "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _locks.append(f)
        return False
    except OSError:
        f.close()
        return True


def flush(pending):
    """Merge what the tracker collected into the data file. Nothing is thrown away unless it was really saved."""
    ok = False
    with FileLock(DATA_FILE):
        try:
            data, restored = read_data(strict=True)
        except OSError:
            data = None
        if data is not None:
            for d, p in pending.items():
                day = get_day(data, d)
                for a, sec in p["apps"].items():
                    day["apps"][a] = day["apps"].get(a, 0) + sec
                for a, tt in p["titles"].items():
                    dd = day["titles"].setdefault(a, {})
                    for t, sec in tt.items():
                        dd[t] = dd.get(t, 0) + sec
                for i, sec in enumerate(p["hours"]):
                    day["hours"][i] += sec
                for k in ("active", "idle", "switches"):
                    day[k] += p[k]
                if p.get("first"):
                    day["first"] = min(day["first"], p["first"]) if day["first"] else p["first"]
                day["last"] = max(day["last"], p.get("last", 0))
            ok = save(data)
            if ok and not restored:
                backup_data(data)  # just written and synced to disk, so it is good: keep a copy
    if ok:
        pending.clear()
        flush.saved = data
    beat()
    return ok


def used_today(name, cache_day, pending_day):
    """Seconds today for one app name, adding up every process that maps to that name (python.exe + pythonw.exe...)."""
    tot = 0
    for src in (cache_day, pending_day):
        for raw, sec in src.get("apps", {}).items():
            if pretty(raw) == name:
                tot += sec
    return tot


def should_block(app, st, used):
    name = pretty(app)
    session = st["fs"]["end"] is not None
    if (session or (st["focus_mode"] and datetime.now().hour < 17)) and st["blocked"].get(name):
        return True
    lim = st["limits"].get(name)
    return bool(isinstance(lim, dict) and lim.get("on") and lim.get("sec") and used >= lim["sec"])


def _daemon_loop(pending):
    st, cache = load_settings(), load()
    st_mt = mtime(SET_FILE)
    paths, dirty = load_json(PATHS_FILE), False
    flush_every = FLUSH_EVERY
    last = last_st = last_flush = time.time()
    last_app, summary_day, was_away = None, None, False
    flush(pending)
    while True:
        time.sleep(TICK)
        if os.path.exists(STOP_FILE):  # asked to stop from the tray: save everything first, then leave
            flush(pending)
            try:
                os.remove(STOP_FILE)
            except OSError:
                pass
            os._exit(0)
        try:
            now = time.time()
            elapsed, last = now - last, now
            smt = mtime(SET_FILE)
            if smt != st_mt:  # you paused / changed a limit: take effect on the very next tick
                new = try_settings()
                if new is not None:
                    st, st_mt = new, smt
            if now - last_st >= 2:
                run_schedule()
                new = try_settings()
                if new is not None:
                    st, st_mt = new, mtime(SET_FILE)
                last_st = now
            today = date.today().isoformat()
            if 0 < elapsed <= MAX_GAP and not st["paused"]:
                p = pending.setdefault(today, new_day())
                app = active_app()
                # Windows reports no foreground app on the lock screen / secure desktop: that is not screen time
                locked = app is None and SYSTEM == "Windows"
                away = locked or screen_off() or is_idle(st)
                if not away:
                    app = app or "(system / lock screen)"
                    if _last_path and app not in paths and not app.startswith("("):
                        paths[app], dirty = _last_path, True
                    if app != last_app:
                        if last_app is not None and not app.startswith("(") and not last_app.startswith("("):
                            p["switches"] += 1
                        last_app = app
                    p["apps"][app] = p["apps"].get(app, 0) + elapsed
                    p["active"] += elapsed
                    p["hours"][datetime.now().hour] += elapsed
                    if not p["first"]:
                        p["first"] = now - elapsed
                    p["last"] = now
                    if st["titles"]:
                        t = active_title()
                        if t:
                            tt = p["titles"].setdefault(app, {})
                            tt[t] = tt.get(t, 0) + elapsed
                    name = pretty(app)
                    used = 0
                    if name in st["limits"]:
                        used = used_today(name, get_day(cache, today), pending.get(today, {}))
                    if should_block(app, st, used):
                        minimize_foreground()
                else:
                    p["idle"] += elapsed
                was_away = away
            check_focus(st)
            if st["summary"] and datetime.now().hour >= 21 and summary_day != today:
                summary_day = today
                a = get_day(cache, today)["active"] + pending.get(today, new_day())["active"]
                popup(f"Today you spent {fd(a)} on your PC.")
            if now - last_flush >= flush_every and not pending:
                beat()  # nothing new (tracking paused): just say "I'm alive", don't rewrite the whole history
                last_flush = now
            elif now - last_flush >= flush_every:
                t0 = time.time()
                ok = flush(pending)
                if ok and getattr(flush, "saved", None) is not None:
                    cache = flush.saved  # exactly what is on disk now (no second read of a big file)
                else:
                    cache = load()
                last_flush = time.time()
                # a huge history makes each save slow: save less often so the tracker never eats the CPU
                flush_every = max(FLUSH_EVERY, 8 * (last_flush - t0))
                if dirty:
                    dirty = not _write(PATHS_FILE, paths)
        except Exception:
            log_error()


def full_power():
    """Kept as a no-op on purpose: forcing a 1 ms system timer, above-normal priority and no power throttling
    made this tiny background tracker cost CPU and battery. Time is measured, not assumed, so it is not needed."""
    return


def daemon():
    """Background tracker. It never gives up: if something unexpected happens it logs it and starts again,
    and what it had not saved yet is kept in `pending` so no time is lost."""
    if already_running():
        return
    try:
        os.remove(STOP_FILE)  # a leftover request from an earlier session must not kill this tracker
    except OSError:
        pass
    full_power()
    start_power_watch()
    try:
        with open(PID_FILE, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    pending = {}
    try:
        import signal

        def bye(*a):
            flush(pending)
            os._exit(0)
        for sig in ("SIGTERM", "SIGINT", "SIGBREAK", "SIGHUP"):
            if hasattr(signal, sig):
                try:
                    signal.signal(getattr(signal, sig), bye)
                except (ValueError, OSError):
                    pass
    except Exception:
        pass
    while True:
        try:
            _daemon_loop(pending)
        except Exception:
            log_error()
        time.sleep(3)


# ---------------- start with the computer ----------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
PLIST = os.path.join(HOME, "Library", "LaunchAgents", "com.screentime.plist")
DESKTOP = os.path.join(HOME, ".config", "autostart", "screentime.desktop")


def pyexe():
    exe = sys.executable
    if SYSTEM == "Windows" and exe.lower().endswith("python.exe"):
        alt = exe[:-10] + "pythonw.exe"
        if os.path.exists(alt):
            return alt
    return exe


def _startup_text(exe):
    if SYSTEM == "Darwin":
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict><key>Label</key>'
                '<string>com.screentime</string><key>ProgramArguments</key><array>'
                f'<string>{xml_escape(exe)}</string><string>{xml_escape(SCRIPT)}</string><string>--startup</string>'
                '</array><key>RunAtLoad</key><true/></dict></plist>\n')
    return f'[Desktop Entry]\nType=Application\nName=ScreenTime\nExec="{exe}" "{SCRIPT}" --startup\n'


def _startup_cmd(exe):
    return f'"{exe}" "{SCRIPT}" --startup'


def autostart_enabled():
    if SYSTEM == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, "ScreenTime")
                return True
        except OSError:
            return False
    return os.path.exists(PLIST if SYSTEM == "Darwin" else DESKTOP)


def autostart_refresh():
    """Repairs an old or moved startup entry (older versions only started the tracker, so no window ever opened)."""
    if not autostart_enabled():
        return
    exe = pyexe()
    if SYSTEM == "Windows":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
            try:
                cur = winreg.QueryValueEx(k, "ScreenTime")[0]
            except OSError:
                cur = ""
            if cur != _startup_cmd(exe):
                winreg.SetValueEx(k, "ScreenTime", 0, winreg.REG_SZ, _startup_cmd(exe))
        return
    path = PLIST if SYSTEM == "Darwin" else DESKTOP
    with open(path) as f:
        same = f.read() == _startup_text(exe)
    if not same:
        with open(path, "w") as f:
            f.write(_startup_text(exe))  # takes effect at the next login; no relaunch now


def set_autostart(on):
    exe = pyexe()
    if SYSTEM == "Windows":
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "ScreenTime", 0, winreg.REG_SZ, _startup_cmd(exe))
            else:
                try:
                    winreg.DeleteValue(k, "ScreenTime")
                except FileNotFoundError:
                    pass
        return
    path = PLIST if SYSTEM == "Darwin" else DESKTOP
    if not on:
        if SYSTEM == "Darwin":
            run(["launchctl", "unload", path])
        if os.path.exists(path):
            os.remove(path)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(_startup_text(exe))
    if SYSTEM == "Darwin":
        run(["launchctl", "load", "-w", path])


def start_daemon():
    """Starts the tracker as its own process, detached from this window, its console and its job, so closing
    the window (or the terminal it was started from) does not stop it."""
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    cmd = [pyexe(), SCRIPT, "--daemon"]
    if SYSTEM == "Windows":
        # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP, plus CREATE_BREAKAWAY_FROM_JOB when the system allows it
        for flags in (0x08000000 | 0x200 | 0x01000000, 0x08000000 | 0x200):
            try:
                subprocess.Popen(cmd, creationflags=flags, **kw)
                return
            except OSError:
                continue
        return
    kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def stop_tracker():
    """Asks the tracker to save and exit; only if it doesn't answer within 5s is it ended by force."""
    try:
        open(STOP_FILE, "w").close()
    except OSError:
        pass
    t0 = time.time()
    while time.time() - t0 < 5 and os.path.exists(STOP_FILE):
        time.sleep(0.1)
    if os.path.exists(STOP_FILE):  # no answer: end it by force (loses at most the last couple of seconds)
        try:
            with open(PID_FILE) as f:
                pid = int(f.read().strip())
            if SYSTEM == "Windows":
                subprocess.call(["taskkill", "/PID", str(pid), "/F"], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=0x08000000)
            else:
                import signal
                os.kill(pid, signal.SIGTERM)
        except Exception:
            pass
        try:
            os.remove(STOP_FILE)
        except OSError:
            pass
    try:
        os.remove(BEAT_FILE)
    except OSError:
        pass
    _ALIVE[0] = 0.0  # forget the cached answer
    return True


class Tray:
    """System-tray icon (Windows / Linux) so the window can hide there instead of quitting.
    pystray runs in its own thread; its menu clicks are only queued and handled by the window thread."""

    def __init__(self, app):
        self.app, self.icon, self.ready, self.failed = app, None, False, False
        threading.Thread(target=self._start, daemon=True).start()

    @staticmethod
    def _image():
        return app_icon(64)

    def _start(self):
        if SYSTEM == "Darwin":  # pystray needs the main thread on macOS, so there the window goes to the Dock
            self.failed = True
            return
        try:
            try:
                import pystray
            except ImportError:
                subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "pystray"])
                import importlib
                importlib.invalidate_caches()
                import pystray
            q = self.app.tq
            paused = lambda item: bool((try_settings() or {}).get("paused"))
            menu = pystray.Menu(
                pystray.MenuItem("Open ScreenTime", lambda i, it: q.put("show"), default=True),
                pystray.MenuItem("Pause tracking", lambda i, it: q.put("pause"), checked=paused),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Exit (keep tracking)", lambda i, it: q.put("exit")),
                pystray.MenuItem("Exit and stop tracking", lambda i, it: q.put("exit_stop")))
            self.icon = pystray.Icon("ScreenTime", self._image(), "ScreenTime", menu)
            self.icon.run_detached()
            self.ready = True
        except Exception:
            self.failed = True
            log_error()

    def stop(self):
        try:
            if self.icon:
                self.icon.stop()
        except Exception:
            pass


def ensure_tracker(wait=4.0):
    """Makes sure the background tracker is running (starting it if needed). True when it answers."""
    if tracker_alive(True):
        return True
    try:
        start_daemon()
    except Exception:
        log_error()
        return False
    t0 = time.time()
    while time.time() - t0 < wait:
        if tracker_alive(True):
            return True
        time.sleep(0.2)
    return tracker_alive(True)


# SafeVault's built-in wallpaper (WebP)
BG_B64 = """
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
cwAAAAC5anVtYgAAAERqdW1kY2JvcgARABCAAACqADibcRNjMnBhLmluZ3JlZGllbnQudjMAAAAAGGMyc2iT57tyT5rXOoaH9FQVeXA/AAAAbW
Nib3KjaWRjOmZvcm1hdGppbWFnZS93ZWJwamluc3RhbmNlSUR4LHhtcDppaWQ6ZjBhZmYzYmQtNDcyZC00ZGE2LTk5Y2QtNThiNzI1MzhmMDA0
bHJlbGF0aW9uc2hpcGhwYXJlbnRPZgAAAeJqdW1iAAAAQWp1bWRjYm9yABEAEIAAAKoAOJtxE2MycGEuYWN0aW9ucy52MgAAAAAYYzJzaMkOQO
EC6K/cSW+Jt/bAUaYAAAGZY2JvcqJnYWN0aW9uc4KiZmFjdGlvbmtjMnBhLm9wZW5lZGpwYXJhbWV0ZXJzoWtpbmdyZWRpZW50c4GiY3VybHgt
c2VsZiNqdW1iZj1jMnBhLmFzc2VydGlvbnMvYzJwYS5pbmdyZWRpZW50LnYzZGhhc2hYIPxt754ygCu2GtFL9+EbMDZikU02ajceBm3PS0g5tL
rNpGZhY3Rpb254HWNvbS5hbnRocm9waWMuY2xhdWRlLnByb3ZpZGVkanBhcmFtZXRlcnOheB9jb20uYW50aHJvcGljLm9yaWdpbi1jb25maWRl
bmNlZ3Vua25vd25rZGVzY3JpcHRpb254ZkNsYXVkZSBwcm92aWRlZCB0aGlzIGZpbGUgYXQgdGhlIHJlcXVlc3Qgb2YgYSB1c2VyIGFuZCBtYX
kgaGF2ZSBjcmVhdGVkIG9yIG1vZGlmaWVkIHRoZSBmaWxlIGNvbnRlbnRzLm1zb2Z0d2FyZUFnZW50oWRuYW1lZkNsYXVkZXJhbGxBY3Rpb25z
SW5jbHVkZWT1AAAAyGp1bWIAAABAanVtZGNib3IAEQAQgAAAqgA4m3ETYzJwYS5oYXNoLmRhdGEAAAAAGGMyc2hYgQPJ5bdDB53Gqym++2WzAA
AAgGNib3KlY2FsZ2ZzaGEyNTZjcGFkSgAAAAAAAAAAAABkaGFzaFggXwLY4cOaK4qwXsZ/mbv7Eibeam3t2PMe5v8OUrzFEARkbmFtZW5qdW1i
ZiBtYW5pZmVzdGpleGNsdXNpb25zgaJlc3RhcnQaAAIL+mZsZW5ndGgZFocAAAI+anVtYgAAACdqdW1kYzJjbAARABCAAACqADibcQNjMnBhLm
NsYWltLnYyAAAAAg9jYm9ypWNhbGdmc2hhMjU2aXNpZ25hdHVyZXhNc2VsZiNqdW1iZj0vYzJwYS91cm46YzJwYTozY2Q2MzU4OS0xN2IwLTQ5
YTEtOWY0Zi04ZmU4Y2JjNzU3MDUvYzJwYS5zaWduYXR1cmVqaW5zdGFuY2VJRHgseG1wOmlpZDphZWIwOWZjNC04NzdhLTRiNmEtYTA0Zi1kNz
BjNjk0MTY1NTJyY3JlYXRlZF9hc3NlcnRpb25zg6JjdXJseC1zZWxmI2p1bWJmPWMycGEuYXNzZXJ0aW9ucy9jMnBhLmluZ3JlZGllbnQudjNk
aGFzaFgg/G3vnjKAK7Ya0Uv34RswNmKRTTZqNx4Gbc9LSDm0us2iY3VybHgqc2VsZiNqdW1iZj1jMnBhLmFzc2VydGlvbnMvYzJwYS5hY3Rpb2
5zLnYyZGhhc2hYIMLeJ3ylX0SEzScKKUgbhSg7AlskJXxkcVNJUEG3UxK4omN1cmx4KXNlbGYjanVtYmY9YzJwYS5hc3NlcnRpb25zL2MycGEu
aGFzaC5kYXRhZGhhc2hYIGmRv62IjYzsQzXUcjjqwf4YgF9TIZfn0LZ59oH8otHrdGNsYWltX2dlbmVyYXRvcl9pbmZvo2RuYW1lb0FudGhyb3
BpYyBGaWxlc2d2ZXJzaW9uZTEuMC4wa3NwZWNWZXJzaW9uZTIuNC4wAAAQOGp1bWIAAAAoanVtZGMyY3MAEQAQgAAAqgA4m3EDYzJwYS5zaWdu
YXR1cmUAAAAQCGNib3LShFkCEqIBJhghWQIKMIICBjCCAY2gAwIBAgIUQOWgCu7COdC+uIP6BkIFPWdVEwAwCgYIKoZIzj0EAwMwSTEXMBUGA1
UEChMOQW50aHJvcGljLCBQQkMxLjAsBgNVBAMTJUFudGhyb3BpYyBDb250ZW50IENyZWRlbnRpYWxzIFJvb3QgQ0EwHhcNMjYwODA3MTg0MzU2
WhcNMjgwODA2MTk0MzU2WjBEMRcwFQYDVQQKEw5BbnRocm9waWMsIFBCQzEpMCcGA1UEAxMgQW50aHJvcGljIENsYXVkZSBDb250ZW50IFNpZ2
5pbmcwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAASYegpry1AYBRTVNL1CpTlbROnY3dey+UrsF9C3phYrATN3ZHf93Mo8RQN0KOUuOn19P4oW
NFWe5n2/She9N7eTo1gwVjAOBgNVHQ8BAf8EBAMCB4AwFQYDVR0lBA4wDAYKKwYBBAGD6F4CATAMBgNVHRMBAf8EAjAAMB8GA1UdIwQYMBaAFM
5R4gSBTmRbI/jjxM+aPpzB11zCMAoGCCqGSM49BAMDA2cAMGQCMDFzHRSeAXrSy1WOzkbhPZ6Km2wGTmZ/2gK18k8BQGXyqz88Rdrz6CTX9flA
nYNVxgIwcF9c3fVhqmJKpi+UhasNUMko69cyX6STPfta3Q8EjyzDjzoyrol46FP6VFHhvUcJoWNwYWRZDZ4AAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
D2WED5+riqHMLByLAyCap8ohyZic8E4btcnWrfhRpCr4r5IcLg7iAZkPHU8QYN15V+y5SVyUFxdFenn8vKjuz6CueXAA==
"""


# ---------------- look: colours, fonts, backdrops (from the Figma file) ----------------
Image = ImageDraw = ImageFont = ImageFilter = ImageEnhance = None
RESAMPLE = None
TEXT, DARK = (242, 246, 239), (20, 32, 26)   # SafeVault INK and LIGHT
FIELD, INNER, TRACK = (255, 255, 255, 30), (255, 255, 255, 26), (255, 255, 255, 40)  # see-through text fields, inner cards, grooves
ERROR = "#f2a590"
KNOB = (242, 246, 239)  # toggle knob
PALETTE = ["#f2a590", "#9fb8a8", "#f2f6ef", "#b9c3b8", "#8fa896"]
THEMES = {  # wallpaper name: base colour + soft colour blobs (x, y, radius, colour, strength). "Custom" = your own photo
    "SafeVault": ((16, 26, 22), []),
    "Forest": ((18, 50, 44), [(0.05, 0.95, 1.0, (72, 156, 112), 1.0), (0.97, 0.05, 0.95, (240, 152, 122), 1.0),
                              (0.52, 0.50, 0.75, (36, 110, 100), 0.85), (0.35, 0.05, 0.6, (150, 190, 120), 0.7)]),
    "Dusk": ((30, 24, 60), [(0.95, 0.05, 1.0, (232, 100, 172), 1.0), (0.05, 0.95, 1.0, (100, 80, 228), 1.0),
                            (0.52, 0.48, 0.75, (150, 70, 190), 0.85), (0.30, 0.05, 0.6, (240, 150, 200), 0.6)]),
    "Ocean": ((10, 34, 78), [(0.05, 0.05, 1.0, (30, 112, 232), 1.0), (0.96, 0.95, 1.0, (40, 204, 212), 1.0),
                             (0.52, 0.50, 0.75, (28, 80, 196), 0.85), (0.70, 0.05, 0.6, (110, 190, 250), 0.6)]),
    "Ember": ((52, 18, 28), [(0.05, 0.05, 1.0, (204, 52, 62), 1.0), (0.96, 0.95, 1.0, (252, 142, 72), 1.0),
                             (0.52, 0.50, 0.75, (176, 52, 84), 0.85), (0.70, 0.05, 0.6, (255, 190, 110), 0.6)]),
    "Mist": ((38, 44, 58), [(0.96, 0.45, 1.0, (172, 188, 214), 1.0), (0.05, 0.92, 0.95, (108, 124, 152), 1.0),
                            (0.40, 0.10, 0.7, (136, 150, 182), 0.8), (0.60, 0.80, 0.6, (90, 104, 134), 0.6)]),
    "Custom": ((28, 30, 36), []),
}
WAVES = {  # three flowing wave colours per wallpaper (light, mid, deep)
    "Forest": [(206, 238, 168), (92, 192, 150), (28, 108, 110)], "Dusk": [(255, 172, 212), (152, 112, 242), (80, 60, 190)],
    "Ocean": [(150, 232, 246), (62, 162, 242), (20, 90, 192)], "Ember": [(255, 204, 122), (246, 122, 82), (190, 60, 72)],
    "Mist": [(228, 234, 246), (162, 176, 202), (100, 114, 142)],
}
# (regular file, bold file, is_variable_font)
MONO = [("CascadiaMono.ttf", None, True), ("CascadiaCode.ttf", None, True), ("consola.ttf", "consolab.ttf", False),
        ("Menlo.ttc", None, False), ("DejaVuSansMono.ttf", "DejaVuSansMono-Bold.ttf", False),
        ("LiberationMono-Regular.ttf", "LiberationMono-Bold.ttf", False)]
SANS = [("segoeui.ttf", "segoeuib.ttf", False), ("Inter-Regular.otf", "Inter-Bold.otf", False), ("/usr/share/fonts/opentype/inter/Inter-Regular.otf",
        "/usr/share/fonts/opentype/inter/Inter-Bold.otf", False),
        ("Helvetica.ttc", None, False), ("arial.ttf", "arialbd.ttf", False), ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", False),
        ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", False)]
AN = {"nw": ("l", "a"), "w": ("l", "m"), "e": ("r", "m"), "ne": ("r", "a"), "center": ("m", "m"), "n": ("m", "a"),
      "s": ("m", "s")}


def hx(c):
    return "#%02x%02x%02x" % tuple(int(max(0, min(255, v))) for v in c)


def rgb(h):
    return tuple(int(h.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


def ensure_pillow():
    global Image, ImageDraw, ImageFont, ImageChops, ImageFilter, ImageEnhance, RESAMPLE
    try:
        from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageFilter, ImageEnhance
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "pillow"])
        from PIL import Image, ImageDraw, ImageFont, ImageChops, ImageFilter, ImageEnhance
    globals().update(Image=Image, ImageDraw=ImageDraw, ImageFont=ImageFont, ImageChops=ImageChops,
                     ImageFilter=ImageFilter, ImageEnhance=ImageEnhance)
    RESAMPLE = getattr(Image, "Resampling", Image).BICUBIC


def gradient_img(theme, w, h):
    base, blobs = THEMES[theme]
    sw, sh = 96, 64
    px, asp = [], sw / sh
    for y in range(sh):
        for x in range(sw):
            c, fx, fy = base, x / sw, y / sh
            for bx, by, br, bc, bs in blobs:
                d = (((fx - bx) * asp) ** 2 + (fy - by) ** 2) ** 0.5 / br
                if d < 1:
                    c = mix(c, bc, bs * (1 - d) ** 1.6)
            px.append(tuple(int(v) for v in c))
    im = Image.new("RGB", (sw, sh))
    im.putdata(px)
    return im.resize((w, h), RESAMPLE)


def waves_layer(theme, w, h):
    """Big soft, overlapping waves (like the macOS wallpapers). They give the frosted glass something to blur."""
    cols, q = WAVES[theme], 2
    lw, lh = w // q, h // q
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    for y0, amp, fr, ph, ci, a, above in ((0.60, 0.075, 1.15, 0.5, 0, 120, False), (0.74, 0.085, 0.90, 2.1, 1, 135, False),
                                          (0.89, 0.060, 1.60, 4.0, 2, 160, False), (0.17, 0.070, 1.00, 1.0, 0, 95, True)):
        pts = []
        for i in range(0, lw + 1, 2):
            t = i / lw
            y = (y0 + amp * math.sin(2 * math.pi * fr * t + ph) + amp * 0.45 * math.sin(2 * math.pi * fr * 2.1 * t + ph * 1.7)) * lh
            pts.append((i, y))
        wv = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
        g = ImageDraw.Draw(wv)
        g.polygon(pts + [(lw, 0 if above else lh), (0, 0 if above else lh)], fill=cols[ci] + (a,))
        g.line(pts, fill=lighten(cols[ci], 0.55) + (min(255, a + 70),), width=3, joint="curve")  # bright crest line
        layer = Image.alpha_composite(layer, wv)
    return layer.filter(ImageFilter.GaussianBlur(1.3)).resize((w, h), RESAMPLE)


def blur_like_safevault(im, amount=60):
    """SafeVault's blur: shrink in halves, then enlarge in doubles."""
    sc = min(1.0, 1280 / max(1, im.width))
    w, h = max(1, int(im.width * sc)), max(1, int(im.height * sc))
    small, k = im.resize((w, h), RESAMPLE), 1 + amount / 2.0
    while k > 1.0:
        step = min(2.0, k)
        small = small.resize((max(2, int(small.width / step)), max(2, int(small.height / step))), RESAMPLE)
        k /= step
    while small.width * 2 <= w:
        small = small.resize((small.width * 2, small.height * 2), RESAMPLE)
    return small.resize((w, h), RESAMPLE)


def sv_wallpaper(path, w, h, sharp=False):
    """The built-in SafeVault picture (or your photo): blur 60, then an 18% dark green dim."""
    try:
        im = Image.open(path if path else io.BytesIO(base64.b64decode(BG_B64))).convert("RGB")
    except Exception:
        return None
    if not sharp:
        im = blur_like_safevault(im)
    sc = max(w / im.width, h / im.height)
    im = im.resize((max(w, round(im.width * sc)), max(h, round(im.height * sc))), RESAMPLE)
    l, t = (im.width - w) // 2, (im.height - h) // 2
    return Image.blend(im.crop((l, t, l + w, t + h)), Image.new("RGB", (w, h), (6, 12, 10)), int(18 * 2.55) / 255)


def backdrop_img(theme, w, h, photo="", sharp=False):
    """The wallpaper: SafeVault's picture, your own photo, or a smooth colour mesh with flowing waves."""
    if theme == "Custom":
        im = sv_wallpaper(photo, w, h, sharp) if photo else None
        if im is not None:
            return im
        theme = "SafeVault"  # no (readable) photo yet
    if theme == "SafeVault":
        return sv_wallpaper("", w, h, sharp)
    im = gradient_img(theme, w, h).convert("RGBA")
    im = Image.alpha_composite(im, waves_layer(theme, w, h)).convert("RGB")
    return Image.blend(im, Image.new("RGB", (w, h), (0, 0, 0)), 0.14)  # a little deeper, so white text stays crisp


def frosted_img(bg, amount=60):
    """What you see through the glass: the wallpaper at 640 px wide, blurred once more (amount 60 = SafeVault's glass)."""
    sm = bg.resize((640, max(1, round(bg.height * 640 / bg.width))), RESAMPLE)
    return blur_like_safevault(sm, amount).resize(bg.size, RESAMPLE)


# ---------------- soft shapes: glass panels and flat translucent controls (cached sprites, drawn with Pillow only) ----------------
_SPR = {}


_TW = {}


def text_w(f, s):
    """Text width, remembered: measuring the same label again and again was a big part of every redraw."""
    key = (id(f), s)
    v = _TW.get(key)
    if v is None:
        if len(_TW) > 6000:
            _TW.clear()
        v = _TW[key] = f.getlength(s)
    return v


def _cached(key, make):
    v = _SPR.get(key)
    if v is None:
        if len(_SPR) > 900:
            _SPR.clear()
        v = _SPR[key] = make()
    return v


def rmask(w, h, r, q=2):
    """Anti-aliased rounded rectangle mask (L), w x h pixels."""
    w, h = max(2, int(w)), max(2, int(h))
    m = Image.new("L", (w * q, h * q), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * q - 1, h * q - 1], radius=max(0, min(r * q, w * q / 2, h * q / 2)),
                                        fill=255)
    return m.reduce(q)


def vgrad(w, h):
    """Vertical gradient mask: 0 at the top, 255 at the bottom."""
    return Image.linear_gradient("L").resize((max(1, w), max(1, h)), RESAMPLE)


def lighten(c, t):
    return tuple(int(v + (255 - v) * t) for v in c[:3])


def darken(c, t):
    return tuple(int(v * (1 - t)) for v in c[:3])


def _scaled(m, f):
    return m.point(lambda v: int(v * f))


def soft_shadow(w, h, r, pads, dy, sigma, strength):
    """Blurred drop shadow mask for a w x h shape inside a canvas padded by pads = (left, top, right, bottom)."""
    pl, pt, pr, pb = pads
    W, H, f = w + pl + pr, h + pt + pb, 4
    small = Image.new("L", (W // f + 2, H // f + 2), 0)
    ImageDraw.Draw(small).rounded_rectangle([pl / f, (pt + dy) / f, (pl + w) / f, (pt + dy + h) / f], radius=r / f, fill=255)
    small = small.filter(ImageFilter.GaussianBlur(max(0.5, sigma / f)))
    return _scaled(small.resize((W + 4 * f, H + 4 * f), RESAMPLE).crop((0, 0, W, H)), strength)


def diagonal(w, h):
    """Mask going from 0 (top-left) to 255 (bottom-right)."""
    a = Image.linear_gradient("L")
    return ImageChops.add(a.resize((w, h), RESAMPLE), a.transpose(getattr(Image, "Transpose", Image).ROTATE_90)
                          .resize((w, h), RESAMPLE), 2)


def rim(w, h, r, bw):
    inner = Image.new("L", (w, h), 0)
    inner.paste(rmask(w - 2 * bw, h - 2 * bw, max(0, r - bw)), (bw, bw))
    return ImageChops.subtract(rmask(w, h, r), inner)


def glass_sprite(w, h, r, k, strength):
    """(body mask, overlay RGBA) of one SafeVault pane: diagonal tint 44 / 16 / 30 and a thin rim of 60."""
    body = rmask(w, h, r)
    d = diagonal(w, h)

    def ramp(v0, v1, v2):
        return d.point([int(v0 + (v1 - v0) * i / 127.5 if i <= 127 else v1 + (v2 - v1) * (i - 127.5) / 127.5)
                        for i in range(256)])
    ov = Image.merge("RGB", (ramp(255, 210, 255), ramp(255, 230, 255), ramp(255, 218, 255))).convert("RGBA")
    ov.putalpha(ImageChops.multiply(_scaled(ramp(44, 16, 30), strength), body))
    edge = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    edge.putalpha(_scaled(rim(w, h, r, max(1, round(k))), min(255, 60 * strength) / 255))
    ov.alpha_composite(edge)
    return body, ov


def dialog_sprite(w, h, r, k):
    """Dialog glass: a light smoky tint (text stays readable on any wallpaper), a white sheen from the top-left
    corner and a bright rim. The blurred backdrop under it is drawn by UI.dialog_glass."""
    body, d = rmask(w, h, r), diagonal(w, h)
    ov = Image.composite(Image.new("RGBA", (w, h), (8, 12, 14, 118)), Image.new("RGBA", (w, h), (26, 34, 38, 82)), d)
    sheen = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    sheen.putalpha(d.point([int(54 * (1 - i / 255) ** 1.7) for i in range(256)]))
    ov.alpha_composite(sheen)
    ov.putalpha(ImageChops.multiply(ov.getchannel("A"), body))
    edge = Image.new("RGBA", (w, h), (255, 255, 255, 0))
    edge.putalpha(_scaled(rim(w, h, r, max(1, round(k))), 120 / 255))
    ov.alpha_composite(edge)
    return ov


def clay_sprite(w, h, r, col, shadow, k, inset=False):
    """A flat translucent control, as in SafeVault: plain fill and, on see-through controls, a thin white border."""
    base, a = col[:3], col[3] if len(col) > 3 else 255
    q = 3
    big = Image.new("RGBA", (w * q, h * q), base + (0,))
    rad = max(0, min(r * q, w * q / 2, h * q / 2))
    ImageDraw.Draw(big).rounded_rectangle([0, 0, w * q - 1, h * q - 1], radius=rad, fill=base + (a,))
    out = big.reduce(q)
    if a < 255 and h >= 20 * k:
        edge = Image.new("RGBA", (w, h), (255, 255, 255, 0))
        edge.putalpha(_scaled(rim(w, h, r, max(1, round(k))), (46 if inset else 52) / 255))
        out.alpha_composite(edge)
    return out, 0, rmask(w, h, r)


def backdrop_blur_radius(k):
    return 24 * k


PREVIEW = {  # diagonal colour stops shown in the Background picker
    "Forest": [(46, 74, 52), (112, 140, 96), (242, 160, 140)], "Dusk": [(52, 40, 90), (226, 112, 176), (168, 128, 232)],
    "Ocean": [(22, 56, 140), (40, 120, 205), (80, 200, 215)], "Ember": [(140, 34, 40), (214, 84, 60), (244, 150, 76)],
    "Mist": [(96, 112, 128), (150, 166, 182), (200, 212, 222)]}


def preview_img(theme, w, h):
    stops, px = PREVIEW[theme], []
    for y in range(24):
        for x in range(48):
            t = min(1.0, max(0.0, (x / 47) * 0.7 + (y / 23) * 0.3)) * (len(stops) - 1)
            i = min(int(t), len(stops) - 2)
            px.append(tuple(int(v) for v in mix(stops[i], stops[i + 1], t - i)))
    im = Image.new("RGB", (48, 24))
    im.putdata(px)
    return im.resize((w, h), RESAMPLE)


def load_font(sans, size, bold):
    size = max(6, int(round(size)))
    for reg, bld, var in (SANS if sans else MONO):
        try:
            f = ImageFont.truetype(bld if (bold and bld) else reg, size)
            if bold and not bld:
                if not var:
                    continue
                f.set_variation_by_axes([700])
            return f
        except Exception:
            continue
    return ImageFont.load_default()


LOGO_NAMES = ("logo.png", "logo.webp", "logo.jpg", "logo.jpeg", "logo.ico", "logo.bmp")
LOGO_HOME = os.path.join(HOME, ".screentime_logo.png")  # the logo you pick in Settings > Profile


def find_logo():
    """Your own logo: the one picked in Settings, else a file called logo.png (or .webp/.jpg/.ico) next to this script."""
    if os.path.isfile(LOGO_HOME):
        return LOGO_HOME
    here = os.path.dirname(os.path.abspath(__file__))
    for folder in (here, os.getcwd()):
        for n in LOGO_NAMES:
            p = os.path.join(folder, n)
            if os.path.isfile(p):
                return p
    return None


def logo_key():
    """Which logo file, and when it last changed (so a new logo is never drawn from an old cached picture)."""
    p = find_logo()
    try:
        return (p, os.path.getmtime(p)) if p else (None, 0)
    except OSError:
        return (p, 0)


ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
ICON_PNG, ICON_ICO = os.path.join(ASSETS, "icon.png"), os.path.join(ASSETS, "icon.ico")


def app_icon(px):
    """The ScreenTime app icon (taskbar, window, tray). It is fixed: choosing your own logo never changes it."""
    try:
        return Image.open(ICON_PNG).convert("RGBA").resize((px, px), RESAMPLE)
    except Exception:
        return logo_image(px, custom=False)


def logo_image(px, custom=True):
    """The logo as a px x px RGBA picture: your file if there is one (kept in proportion), otherwise a glass emblem."""
    path = find_logo() if custom else None
    if path:
        try:
            im = Image.open(path).convert("RGBA")
            im.thumbnail((px * 4, px * 4), RESAMPLE)
            side = max(im.size)
            sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            sq.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
            return sq.resize((px, px), RESAMPLE)
        except Exception:
            pass
    q = 4
    big = Image.new("RGBA", (px * q, px * q), (0, 0, 0, 0))
    d = ImageDraw.Draw(big)
    s = px * q
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=s * 0.30, fill=(255, 255, 255, 46), outline=(255, 255, 255, 120), width=max(2, q))
    c, r = s / 2, s * 0.27
    d.ellipse([c - r, c - r, c + r, c + r], outline=(242, 246, 239, 255), width=max(3, int(s * 0.075)))
    d.line([c, c, c, c - r * 0.62], fill=(242, 246, 239, 255), width=max(3, int(s * 0.07)))
    d.line([c, c, c + r * 0.5, c + r * 0.28], fill=(242, 246, 239, 255), width=max(3, int(s * 0.07)))
    return big.resize((px, px), RESAMPLE)


# ---------------- the UI: draws every screen as a smooth image ----------------
class UI:
    NAV = ["Dashboard", "Overview", "Apps", "Focus", "Limits", "Reports", "Settings"]
    SS = RENDER_SS  # supersampling: draw bigger, shrink down = smooth edges (2x costs about half of 3x)

    def __init__(self, S, st, data, app=None):
        self.S = S
        self.k, self.px0, self.py0 = S * self.SS, 0, 0
        self.W, self.H = int(1440 * S), int(960 * S)
        self.st, self.data, self.app = st, data, app
        self.page, self.range, self.filter, self.off, self.q = "Dashboard", "Day", "All apps", 0, ""
        self.wk = 0  # Reports: 0 = this week, 1 = last week, ...
        # animation bookkeeping, filled while drawing: cards, growing bars/rings, toggles, dialog box
        self.zero, self.blocks, self.grows, self.toggles, self.modal_box = False, [], [], [], None
        self.snaps, self.zero_img = None, None  # see snap_begin: the empty-chart picture made while drawing
        self.cards, self.hovers = [], []  # hover targets: cards, chart columns, rows, tooltips
        self.hits, self.drags, self.fonts, self.thumbs = [], [], {}, {}
        self.bg_theme, self.bg, self.entry_rect, self.mx = None, None, None, 0
        self.bg, self.bgb, self.bg_keep, self.bgb_amt = None, None, {}, None  # bg_keep: recent backdrops by theme
        self.live, self.grab = None, None  # a Settings slider being dragged: its key / how to follow the mouse
        self.photo_base = None  # average colour of your own photo (drives the tints)
        self.modal, self.modal_rect, self.mid, self.paths, self.imgs = None, None, 0, {}, {}
        self.shake = False
        self.voice = False  # False, or "wait" / "install" / "speak" (listening) / "think" / "talk" while a voice session runs
        self.voice_text = None  # {"heard", "reply", "t"}: last thing said and the answer, shown in the top bar
        self.locked = False  # a password is set and not typed yet: only the lock screen is drawn

    # ----- colours -----
    def colors(self):
        st = self.st
        self.base = (self.photo_base or THEMES["Custom"][0]) if st["theme"] == "Custom" else THEMES[st["theme"]][0]
        a = 0.01 + 0.06 * max(0.0, tint_strength(st) - 0.35)
        self.cardc = (*TEXT, int(255 * a))
        self.cardc2 = (*TEXT, int(255 * (a + 0.06)))
        self.card = mix(self.base, TEXT, a + 0.02)
        self.line = (*TEXT, 64)
        self.acc = rgb(st["accent"])
        self.R = 22
        self.ghost = (255, 255, 255, 34)  # inactive buttons

    @staticmethod
    def tc(a):
        return (*TEXT, int(255 * a))

    def col(self, c):
        if not c:
            return None
        if isinstance(c, str):
            c = rgb(c)
        c = tuple(int(max(0, min(255, v))) for v in c)
        return c if len(c) == 4 else c + (255,)

    # ----- frame -----
    def render(self, zero=False, snap=False):
        """Draws the page. With snap=True the picture of the same page with every chart empty (the starting point of
        the 'grow' animation) is made at the same time and left in self.zero_img: the old way drew the whole page a
        second time (~90 ms) before an animation could start."""
        self.zero = zero
        self.snaps = [] if (snap and not zero) else None
        self.blocks, self.grows, self.toggles, self.modal_box = [], [], [], None
        self.cards, self.hovers = [], []
        key = (self.st["theme"], self.st.get("wallpaper") if self.st["theme"] == "Custom" else "")
        if self.bg_theme != key:
            if self.bg_theme is not None and self.bg is not None:  # keep the last two backdrops: switching back is instant
                self.bg_keep[self.bg_theme] = (self.bg, self.bgb, self.photo_base, self.bgb_amt)
                while len(self.bg_keep) > 2:
                    self.bg_keep.pop(next(iter(self.bg_keep)))
            kept = self.bg_keep.pop(key, None)
            if kept:
                self.bg, self.bgb, self.photo_base, self.bgb_amt = kept
            else:
                self.bg = backdrop_img(key[0], self.W * self.SS, self.H * self.SS, key[1])
                self.bgb, self.bgb_amt = None, None   # the blurred wallpaper the glass shows is made just below
                self.photo_base = tuple(int(v * 0.5) for v in self.bg.resize((1, 1), RESAMPLE).getpixel((0, 0))) if key[0] == "Custom" else None
            self.bg_theme = key
        amt = blur_amount(self.st)
        if self.bgb is None or self.bgb_amt != amt:      # Blur slider moved: only the glass backdrop is rebuilt
            self.bgb, self.bgb_amt = frosted_img(self.bg, amt), amt
        self.colors()
        self.im = self.bg.copy()
        self.d = ImageDraw.Draw(self.im, "RGBA")
        self.hits, self.drags, self.entry_rect, self.modal_rect = [], [], None, None
        self.entry_bg = self.modal_bg = None
        self.topbar()
        self.logo(16, 7, 30)
        self.tx(58, 22, "SCREENTIME", 16, b=True, anc="w", sans=True, ls=0.96)
        if not self.locked:
            self.voice_bar()
            self.sidebar()
            getattr(self, "p_" + self.page.lower())()
        if self.modal:
            self.draw_modal()
        self.entry_bg = self.sample(self.entry_rect) if self.entry_rect else None
        self.modal_bg = self.sample(self.modal_rect) if self.modal_rect else None
        self.zero = False
        img = self.im.reduce(self.SS)
        if self.snaps is not None:
            self.zero_img = self.assemble_zero(img) if self.snaps else img
            self.snaps = None
        return img

    # ----- the empty-chart picture, made in the same pass as the page -----
    def snap_begin(self, x, y, w, h):
        """Just before a bar / ring is drawn: remember the pixels under it (None when nobody asked for the picture)."""
        if self.snaps is None:
            return None
        SS = self.SS
        W, H = self.im.size
        x0 = max(0, int(math.floor(self.X(x))) - 2) // SS * SS
        y0 = max(0, int(math.floor(self.Y(y))) - 2) // SS * SS
        x1 = min(W, -(-(int(math.ceil(self.X(x + w))) + 2) // SS) * SS)
        y1 = min(H, -(-(int(math.ceil(self.Y(y + h))) + 2) // SS) * SS)
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1, y1, self.im.crop((x0, y0, x1, y1))

    def snap_end(self, tok, stub=None):
        """Right after it was drawn: keep which pixels it changed and what to show there while the chart is empty
        (the pixels from before, plus the tiny stub a column keeps)."""
        if tok is None:
            return
        x0, y0, x1, y1, pre = tok
        changed = ImageChops.difference(pre, self.im.crop((x0, y0, x1, y1)))
        if not changed.getbbox():
            return
        patch = pre
        if stub:
            patch = pre.copy()
            self.draw_on(patch, x0, y0, stub)
            changed = ImageChops.lighter(changed, ImageChops.difference(pre, patch))  # the stub's own pixels too
        self.snaps.append((x0, y0, patch, changed))

    def draw_on(self, canvas, x0, y0, fn):
        """Runs a drawing call on another picture whose top-left corner is (x0, y0) in page pixels."""
        im, d, px, py = self.im, self.d, self.px0, self.py0
        self.im, self.d, self.px0, self.py0 = canvas, ImageDraw.Draw(canvas, "RGBA"), x0, y0
        try:
            fn()
        finally:
            self.im, self.d, self.px0, self.py0 = im, d, px, py

    def assemble_zero(self, img):
        """The finished page with every chart put back to empty: only the pixels a chart changed are replaced, so
        anything drawn later on top of them stays as it is."""
        SS, z = self.SS, img.copy()
        one = lambda v: 255 if v else 0
        for x0, y0, patch, changed in reversed(self.snaps):  # earliest last: its snapshot is the cleanest
            mask = changed.point(one).convert("L").reduce(SS).point(one)
            z.paste(patch.reduce(SS), (x0 // SS, y0 // SS), mask)
        return z

    def look(self):
        """A fingerprint of every setting that changes how a page looks (to know when a prepared page is stale)."""
        return hash(json.dumps(self.st, sort_keys=True, default=str))

    def sample(self, rect):
        """The colour under a text box (the Tk entry is painted in exactly this colour so it blends in)."""
        x, y, w, h = rect
        px = min(self.im.size[0] - 1, max(0, int(self.X(x + 3))))
        py = min(self.im.size[1] - 1, max(0, int(self.Y(y + h / 2))))
        return hx(self.im.getpixel((px, py))[:3])

    # ----- helpers for the animations -----
    _AUX = ("im", "d", "hits", "drags", "entry_rect", "modal_rect", "blocks", "grows", "toggles", "modal_box",
            "cards", "hovers")

    def snapshot(self):
        m = bool(self.modal)  # with a dialog open only its buttons react to the mouse
        return {"blocks": list(self.blocks), "grows": list(self.grows), "toggles": list(self.toggles),
                "modal_box": self.modal_box, "cards": [] if m else list(self.cards),
                "hovers": [] if m else list(self.hovers), "base": self.base, "R": self.R}

    def hover(self, kind, x, y, w, h, r=10, tip=None, shape=None, group=None, tip_y=None):
        """Something that reacts when the mouse is over it. shape = the drawn rect if it differs from the hover area."""
        shape = shape or (x, y, w, h)
        self.hovers.append({"kind": kind, "rect": (x, y, w, h), "r": r, "tip": tip, "shape": shape, "group": group,
                            "tip_y": shape[1] if tip_y is None else tip_y})

    def render_zero(self):
        """Same page with every bar, column and ring empty: the starting point of the 'grow' animation."""
        saved = {a: getattr(self, a) for a in self._AUX}
        try:
            return self.render(zero=True)
        finally:
            for a, v in saved.items():
                setattr(self, a, v)

    def bg_small(self):
        key = (self.bg_theme, self.SS, id(self.bg))
        if getattr(self, "_bgs_key", None) != key:
            self._bgs, self._bgs_key = self.bg.reduce(self.SS), key
        return self._bgs

    def block(self, x, y, w, h):
        if x >= 256:  # content area only (not the sidebar)
            self.blocks.append((x, y, w, h))

    def column(self, x, y, w, h, r, fill, stub, tip=None, group=None, area=None, tip_y=None):
        """A vertical chart bar that grows up from the bottom when the page opens."""
        self.hover("col", *(area or (x, y, w, h)), r=r, tip=tip, shape=(x, y, w, h), group=group, tip_y=tip_y)
        if h > stub:
            self.grows.append(("v", x, y, w, h, r))
        tok = self.snap_begin(x, y, w, h) if (h > stub and not self.zero) else None
        if self.zero:
            h, y = stub, y + h - stub
        self.clay(x, y, w, h, r, fill, False)
        if tok:
            self.snap_end(tok, lambda: self.clay(x, y + h - stub, w, stub, r, fill, False))

    def X(self, v):
        return v * self.k - self.px0

    def Y(self, v):
        return v * self.k - self.py0

    def set_ss(self, n):
        self.SS, self.k = n, self.S * n
        self.fonts, self.thumbs, self.bg_theme, self.bg_keep = {}, {}, None, {}

    # ----- primitives (design units: the Figma frame is 1440 x 960) -----
    def font(self, sans, px, bold):
        key = (sans, round(px * self.k), bold)
        if key not in self.fonts:
            self.fonts[key] = load_font(True, px * self.k, bold)
        return self.fonts[key]

    def topbar(self):
        k, w, h = self.k, self.W * self.SS, int(44 * self.k)
        self.im.paste(self.bgb.crop((0, 0, w, h)), (0, 0))
        self.d.rectangle([0, 0, w, h], fill=(255, 255, 255, 24))
        self.d.rectangle([0, h - 1, w, h], fill=(255, 255, 255, 60))

    def logo(self, x, y, s):
        px = max(8, round(s * self.k))
        img = _cached(("logo", px, logo_key()), lambda: logo_image(px))
        self.im.paste(img, (round(self.X(x)), round(self.Y(y))), img)

    def segmented(self, right, y, items, current, setter, seg_w=76):
        """Day / Week / Month style switch: a frosted capsule with an even 4 px margin all round."""
        pad, h = 4, 40
        w = len(items) * seg_w + 2 * pad
        x = right - w
        self.glass(x, y, w, h, h / 2)
        for i, n in enumerate(items):
            sx, on = x + pad + i * seg_w, n == current
            if on:
                self.clay(sx, y + pad, seg_w, h - 2 * pad, (h - 2 * pad) / 2, hx(TEXT), False)
            self.tx(sx + seg_w / 2, y + h / 2, n, 13, hx(DARK) if on else self.tc(0.88), on, "center")
            self.hit(sx, y + pad, seg_w, h - 2 * pad, lambda n=n: setter(n))

    def text_px(self, s, px, bold=False):
        """Width of a text in design units."""
        return text_w(self.font(True, px, bold), s) / self.k

    def glass(self, x, y, w, h, r):
        """A frosted pane: blurred backdrop, light diagonal tint and thin rim (no drop shadow)."""
        k = self.k
        x0, y0, pw, ph = round(self.X(x)), round(self.Y(y)), max(4, round(w * k)), max(4, round(h * k))
        strength = tint_strength(self.st)          # Transparency slider; the middle is exactly SafeVault's tint
        key = ("glass", pw, ph, round(r * k), round(k * 100), round(strength * 1000))
        body, ov = _cached(key, lambda: glass_sprite(pw, ph, round(r * k), k, strength))
        gx, gy = round(x * k), round(y * k)
        self.im.paste(self.bgb.crop((gx, gy, gx + pw, gy + ph)), (x0, y0), body)
        self.im.paste(ov, (x0, y0), ov)

    def dialog_glass(self, x, y, w, h, r):
        k = self.k
        x0, y0, pw, ph = round(self.X(x)), round(self.Y(y)), round(w * k), round(h * k)
        pads = (int(30 * k), int(20 * k), int(30 * k), int(40 * k))
        shd = soft_shadow(pw, ph, round(r * k), pads, 10 * k, 15 * k, 55 / 255)
        self.im.paste((0, 0, 0), (x0 - pads[0], y0 - pads[1]), shd)
        under = self.im.crop((x0, y0, x0 + pw, y0 + ph)).reduce(4).filter(ImageFilter.GaussianBlur(max(1, 8 * k)))
        self.im.paste(under.resize((pw, ph), RESAMPLE), (x0, y0), rmask(pw, ph, round(r * k)))
        ov = dialog_sprite(pw, ph, round(r * k), k)
        self.im.paste(ov, (x0, y0), ov)

    def clay(self, x, y, w, h, r, col, shadow=True, inset=False):
        """A flat control (pill, tile, knob, bar), see clay_sprite."""
        k, c = self.k, self.col(col)
        x0, y0, pw, ph = round(self.X(x)), round(self.Y(y)), max(3, round(w * k)), max(3, round(h * k))
        spr, m, _ = _cached(("clay", pw, ph, round(r * k), c, shadow, inset, round(k * 100)),
                            lambda: clay_sprite(pw, ph, round(r * k), c, shadow, k, inset))
        self.im.paste(spr, (x0 - m, y0 - m), spr)

    def field(self, x, y, w, h, r=14):
        """A see-through text box (frosted, thin light border) instead of a dark slab."""
        self.clay(x, y, w, h, r, (255, 255, 255, 30), False, True)
        self.rr(x, y, w, h, r, "", (255, 255, 255, 96))

    def rr(self, x, y, w, h, r, fill="", line="", lw=1):
        k = self.k
        x0, y0 = self.X(x), self.Y(y)
        # a shape thinner than one pixel (e.g. a tiny category slice) must not end before it starts: Pillow raises
        self.d.rounded_rectangle([x0, y0, max(x0, self.X(x + w) - 1), max(y0, self.Y(y + h) - 1)],
                                 radius=max(0, min(r * k, h * k / 2, w * k / 2)), fill=self.col(fill),
                                 outline=self.col(line), width=max(1, round(lw * k)))

    def oval(self, x, y, w, h, fill="", line="", lw=1):
        k = self.k
        self.d.ellipse([self.X(x), self.Y(y), self.X(x + w), self.Y(y + h)], fill=self.col(fill), outline=self.col(line),
                       width=max(1, round(lw * k)))

    def tx(self, x, y, s, px=13, col=None, b=False, anc="nw", sans=False, w=0, ls=0, mw=0):
        f, k = self.font(sans, px, b), self.k
        if mw and text_w(f, s) > mw * k:  # too long for its column: cut it and add "..." instead of overlapping
            while len(s) > 1 and text_w(f, s.rstrip() + "…") > mw * k:
                s = s[:-1]
            s = s.rstrip() + "…"
        h, v = AN[anc]
        c, X, Y = self.col(col or TEXT), self.X(x), self.Y(y)
        if w:
            lines, cur = [], ""
            for wd in s.split():
                t = (cur + " " + wd).strip()
                if text_w(f, t) <= w * k or not cur:
                    cur = t
                else:
                    lines.append(cur)
                    cur = wd
            lines.append(cur)
            for i, ln in enumerate(lines):
                self.d.text((X, Y + i * px * 1.4 * k), ln, font=f, fill=c, anchor=h + v)
            return
        if ls:
            tw = sum(text_w(f, ch) + ls * k for ch in s) - ls * k
            X -= 0 if h == "l" else (tw if h == "r" else tw / 2)
            for ch in s:
                self.d.text((X, Y), ch, font=f, fill=c, anchor="l" + v)
                X += text_w(f, ch) + ls * k
            return
        self.d.text((X, Y), s, font=f, fill=c, anchor=h + v)

    def card_(self, x, y, w, h, r=None, fill=None):
        if x >= 256:  # the animation box includes the card's soft shadow so both move together
            self.blocks.append((x - 10, y - 4, w + 20, h + 20))
            self.cards.append((x, y, w, h, r or self.R))
        if fill is not None:  # a small card sitting on a glass panel: a clay tile
            self.clay(x, y, w, h, r or self.R, INNER, True, True)
        else:
            self.glass(x, y, w, h, r or self.R)

    def hit(self, x, y, w, h, fn):
        self.hits.append((x, y, w, h, fn))

    def pill(self, x, y, w, h, label, active=False, cb=None, px=13):
        self.clay(x, y, w, h, h / 2, hx(TEXT) if active else self.ghost)
        self.tx(x + w / 2, y + h / 2, label, px, hx(DARK) if active else self.tc(0.88), active, "center")
        if cb:
            self.hit(x, y, w, h, cb)

    def toggle(self, x, y, on, cb):
        self.toggles.append((x, y, bool(on)))
        if on:
            self.clay(x, y, 40, 22, 11, hx(self.acc), False)
        else:
            self.clay(x, y, 40, 22, 11, TRACK, False)
        self.clay(x + (21 if on else 3), y + 3, 16, 16, 8, hx(KNOB), False)
        self.hit(x, y, 40, 22, cb)

    def bar(self, x, y, w, h, frac, col):
        self.clay(x, y, w, h, h / 2, TRACK, False)
        if frac > 0:
            fw = max(h, min(1, frac) * w)
            self.grows.append(("h", x, y, fw, h, h / 2))
            if not self.zero:
                tok = self.snap_begin(x, y, fw, h)
                self.clay(x, y, fw, h, h / 2, col, False)
                self.snap_end(tok)

    def app_img(self, name):
        """The program's real icon (Windows), or None -> a coloured letter tile is drawn instead."""
        hit = self.imgs.get(name)
        if hit and (hit[0] is not None or time.time() - hit[1] < 20):
            return hit[0]
        img = None
        for raw, p in self.paths.items():
            if pretty(raw) == name:
                img = icon_for(raw, p)
                if img is not None:
                    break
        self.imgs[name] = (img, time.time())
        return img

    def icon(self, x, y, size, name, col, r=9):
        img = self.app_img(name)
        if img is not None:
            k = self.k
            self.clay(x, y, size, size, r, self.ghost)
            s = int(size * 0.7 * k)
            key = ("icon", id(img), s)
            im = self.thumbs.get(key)
            if im is None:
                im = self.thumbs[key] = img.resize((s, s), getattr(Image, "Resampling", Image).LANCZOS)
            off = (size * k - s) / 2
            self.im.paste(im, (int(self.X(x) + off), int(self.Y(y) + off)), im)
            return
        self.clay(x, y, size, size, r, col)
        self.tx(x + size / 2, y + size / 2, name[:1].upper(), 13 if size < 30 else 16, hx(DARK), True, "center")

    def glyph(self, name, x, y, size, color):
        """Filled modern icons drawn as smooth shapes (24x24 grid)."""
        k = self.k
        n = max(4, int(size * k))
        u = n / 24
        m = Image.new("L", (n, n), 0)
        g = ImageDraw.Draw(m)
        R = lambda a, b, c, d, r, f=255: g.rounded_rectangle([a * u, b * u, c * u, d * u], radius=r * u, fill=f)
        E = lambda a, b, c, d, f=255: g.ellipse([a * u, b * u, c * u, d * u], fill=f)
        if name == "Dashboard":
            for a, b in ((2.5, 2.5), (13.5, 2.5), (2.5, 13.5), (13.5, 13.5)):
                R(a, b, a + 8, b + 8, 2.4)
        elif name == "Overview":
            R(2, 3, 22, 17, 2.6)
            R(4.2, 5.2, 19.8, 14.8, 1.2, 0)
            R(7, 10, 9.4, 13, 0.6)
            R(11, 7.5, 13.4, 13, 0.6)
            R(15, 9, 17.4, 13, 0.6)
            R(10.5, 17, 13.5, 19.6, 0)
            R(7, 19.4, 17, 21.6, 1.1)
        elif name == "Apps":
            for cx in (5, 12, 19):
                for cy in (5, 12, 19):
                    E(cx - 2.5, cy - 2.5, cx + 2.5, cy + 2.5)
        elif name == "Focus":
            E(2, 2, 22, 22)
            E(5.8, 5.8, 18.2, 18.2, 0)
            E(9, 9, 15, 15)
        elif name == "Limits":
            g.polygon([(5 * u, 3.5 * u), (19 * u, 3.5 * u), (12 * u, 11.5 * u)], fill=255)
            g.polygon([(12 * u, 12.5 * u), (5 * u, 20.5 * u), (19 * u, 20.5 * u)], fill=255)
            R(3.5, 1.5, 20.5, 4.5, 1.5)
            R(3.5, 19.5, 20.5, 22.5, 1.5)
        elif name == "Reports":
            R(2.5, 12.5, 7.5, 21.5, 1.8)
            R(9.5, 6.5, 14.5, 21.5, 1.8)
            R(16.5, 2.5, 21.5, 21.5, 1.8)
        elif name == "Settings":
            E(4.5, 4.5, 19.5, 19.5)
            for a in range(0, 360, 45):
                ca, sa = math.cos(math.radians(a)), math.sin(math.radians(a))
                pts = [(12 + ca * r - sa * w, 12 + sa * r + ca * w) for r, w in ((6, -2), (10.6, -2), (10.6, 2), (6, 2))]
                g.polygon([(px * u, py * u) for px, py in pts], fill=255)
            E(8.8, 8.8, 15.2, 15.2, 0)
        elif name == "Mic":
            R(8, 2, 16, 13, 4)
            g.arc([5 * u, 3 * u, 19 * u, 17 * u], 0, 180, fill=255, width=max(1, int(1.8 * u)))
            R(11, 17, 13, 21.5, 0)
            R(8, 20.5, 16, 22.5, 1)
        c = self.col(color)
        if c[3] < 255:
            m = m.point(lambda v: int(v * c[3] / 255))
        self.im.paste(Image.new("RGB", (n, n), c[:3]), (int(self.X(x)), int(self.Y(y))), m)

    def ring(self, x, y, d, frac, col, w=14, start=90, track=True, cap=True):
        k, i = self.k, w / 2
        bb = [self.X(x), self.Y(y), self.X(x + d), self.Y(y + d)]  # outer edge; Pillow draws the stroke inward
        if track:
            self.d.ellipse(bb, outline=self.col(TRACK), width=round(w * k))
            self.d.ellipse(bb, outline=self.col((255, 255, 255, 26)), width=max(1, round(k)))
        if frac <= 0:
            return
        a0 = (-start) % 360
        self.grows.append(("ring", x, y, d, w, (a0 - 270) % 360 + min(1, frac) * 360))
        if self.zero:
            return
        tok = self.snap_begin(x, y, d, d)
        self.ring_fill(bb, i, x, y, d, frac, col, w, a0, cap)
        self.snap_end(tok)

    def ring_fill(self, bb, i, x, y, d, frac, col, w, a0, cap):
        k = self.k
        c = self.col(col)
        if frac >= 0.999:
            self.d.ellipse(bb, outline=c, width=round(w * k))
            g = w * k * 0.16
            self.d.ellipse([bb[0] + g, bb[1] + g, bb[2] - g, bb[3] - g], outline=(255, 255, 255, 70),
                           width=max(1, round(w * k * 0.2)))
            return
        a1 = a0 + frac * 360
        self.d.arc(bb, a0, a1 % 360, fill=c, width=round(w * k))
        g = w * k * 0.16
        self.d.arc([bb[0] + g, bb[1] + g, bb[2] - g, bb[3] - g], a0, a1 % 360, fill=(255, 255, 255, 70),
                   width=max(1, round(w * k * 0.2)))
        if cap:
            cx, cy, r, rw = self.X(x + d / 2), self.Y(y + d / 2), (d / 2 - i) * k, w * k / 2
            for ang in (a0, a1):
                px, py = cx + r * math.cos(math.radians(ang)), cy + r * math.sin(math.radians(ang))
                self.d.ellipse([px - rw, py - rw, px + rw, py + rw], fill=c)

    def thumb(self, name, x, y, w, h, r):
        """A small preview of a wallpaper (your own photo for 'Custom')."""
        k = self.k
        photo = self.st.get("wallpaper", "") if name == "Custom" else ""
        key = (name, photo, int(w * k), int(h * k))
        if key not in self.thumbs:
            img = backdrop_img(name, key[2], key[3], photo, sharp=True)
            mask = Image.new("L", img.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, img.size[0] - 1, img.size[1] - 1], radius=r * k, fill=255)
            self.thumbs[key] = (img, mask)
        img, mask = self.thumbs[key]
        self.im.paste(img, (int(self.X(x)), int(self.Y(y))), mask)

    def has_photo(self):
        p = self.st.get("wallpaper")
        return bool(p) and os.path.isfile(p)

    def choose_photo(self):
        if self.app:
            self.app.wallpaper_dialog(self)

    def pick_theme(self, name):
        if name != "Custom":
            self.set("theme", name)
        elif self.has_photo() and self.st["theme"] != "Custom":
            self.set("theme", "Custom")
        else:
            self.choose_photo()

    # ----- events -----
    def click(self, x, y):
        self.mx = x
        for hx0, hy0, w, h, fn in reversed(self.hits):
            if hx0 <= x <= hx0 + w and hy0 <= y <= hy0 + h:
                fn()
                return True
        return False

    def drag(self, x, y):
        self.mx = x
        if self.grab:                      # a slider keeps following the mouse even outside its bar
            self.slide(*self.grab)
            return True
        for hx0, hy0, w, h, fn in self.drags:
            if hx0 <= x <= hx0 + w and hy0 - 8 <= y <= hy0 + h + 8:
                fn()
                return True
        return False

    def wheel(self, d):
        if self.modal and self.modal["kind"] == "setup":  # scroll = one-minute steps
            self.bump(-d)
            return True
        if self.page in ("Apps", "Focus") and not self.modal:
            self.off = max(0, self.off + d)
            return True
        return False

    def go(self, page):
        self.page, self.off, self.wk = page, 0, 0

    def set(self, key, val):
        self.st[key] = val
        save_settings(self.st)

    def open_modal(self, title, prompt, init="", cb=None, kind="str", lo=None, hi=None, ok="OK", validate=None, chips=None,
                   secret=False, skip=None, nocancel=False):
        """secret: the box shows dots (with a Show button). skip: (label, callback) replaces Cancel.
        nocancel: no Cancel button and Esc does nothing (the unlock screen)."""
        self.mid += 1
        self.modal = {"id": self.mid, "title": title, "prompt": prompt, "init": init, "text": init, "cb": cb,
                      "kind": kind, "lo": lo, "hi": hi, "ok": ok, "err": "", "validate": validate, "chips": chips or [],
                      "secret": secret, "skip": skip, "nocancel": nocancel, "reveal": False}

    # ----- simple pickers: big one-click choices instead of typing into a box -----
    COMMON_APPS = ["Chrome", "Discord", "Spotify", "Steam", "Telegram", "WhatsApp", "Slack", "Edge", "Firefox", "Zoom"]

    @staticmethod
    def hours_text(h):
        return f"{round(h * 60)} min" if h < 1 else f"{h:g} hour" + ("" if h == 1 else "s")

    @staticmethod
    def mins_text(m):
        return f"{m} min" if m < 60 else f"{m / 60:g} hour" + ("" if m == 60 else "s")

    def open_choice(self, title, prompt, options):
        """options: list of (label, callback, highlighted). One click closes the dialog and runs the callback."""
        self.mid += 1
        self.modal = {"id": self.mid, "title": title, "prompt": prompt, "init": "", "text": "", "cb": None,
                      "kind": "choice", "lo": None, "hi": None, "ok": "OK", "err": "", "validate": None,
                      "options": options}

    def pick(self, fn):
        self.modal = None
        fn()

    def canon_app(self, name):
        """'chrome' -> 'Chrome' (same spelling the rest of the app uses)."""
        known = {v: 1 for v in PRETTY.values()}
        for k in list(self.data):
            for a in get_day(self.data, k)["apps"]:
                known[pretty(a)] = 1
        name = name.strip()
        return next((k for k in known if k.lower() == name.lower()), name)

    def app_choices(self, exclude=(), n=8, skip_cat=()):
        """The apps you actually use most (last 30 days), then well-known ones, so there is always something to tap."""
        today = date.today()
        use = self.agg([(today - timedelta(i)).isoformat() for i in range(30)])["apps"]
        skip = {"System", "Python", "File Explorer"}
        ok = lambda a: a not in skip and a not in exclude and category(a) not in skip_cat
        names = [a for a, _ in sorted(use.items(), key=lambda kv: -kv[1]) if ok(a)]
        for a in self.COMMON_APPS:
            if len(names) >= n:
                break
            if a not in names and ok(a):
                names.append(a)
        return names[:n]

    def modal_ok(self):
        m = self.modal
        if not m:
            return
        v = m["text"].strip()
        if m["kind"] == "float":
            try:
                v = float(v.replace(",", "."))
            except ValueError:
                m["err"], self.shake = "Please enter a number, for example 2.5", True
                return
            if v < m["lo"] or v > m["hi"]:
                m["err"], self.shake = f"Enter a number between {m['lo']:g} and {m['hi']:g}.", True
                return
        elif m["kind"] == "str":
            err = "This can't be empty." if not v else (m["validate"](v) if m["validate"] else None)
            if err:
                m["err"], self.shake = err, True
                return
        self.modal = None
        if m["cb"]:
            m["cb"](v)

    def modal_cancel(self):
        m = self.modal
        if m and m.get("nocancel") and not m.get("skip"):
            return
        self.modal = None
        if m and m.get("skip"):
            m["skip"][1]()

    def draw_modal(self):
        m = self.modal
        self.hits, self.drags, self.entry_rect = [], [], None
        if m["kind"] == "setup":
            return self.draw_setup(m)
        if m["kind"] == "report":
            return self.draw_report(m)
        if m["kind"] == "profile":
            return self.draw_profile(m)
        choice = m["kind"] == "choice"
        entry = m["kind"] in ("str", "float")
        rows = -(-len(m["options"]) // 3) if choice else 0
        chips = m.get("chips") or []
        crows = -(-len(chips) // 3)
        w, h = 520, (192 + rows * 56 if choice else (268 if not chips else 296 + crows * 46) if entry else 200)
        x, y = (1440 - w) / 2, (960 - h) / 2
        self.modal_box = (x, y, w, h)
        self.dialog_glass(x, y, w, h, 26)
        self.tx(x + 32, y + 30, m["title"], 20, b=True, sans=True, mw=456)
        self.tx(x + 32, y + 66, m["prompt"], 13, self.tc(0.7), w=456)
        if choice:
            cw = (456 - 2 * 10) / 3
            for i, (label, fn, on) in enumerate(m["options"]):
                cx, cy = x + 32 + (i % 3) * (cw + 10), y + 112 + (i // 3) * 56
                self.pill(cx, cy, cw, 46, label, on, lambda fn=fn: self.pick(fn), px=14)
            self.pill(x + w - 132, y + h - 28 - 40, 100, 40, "Cancel", False, self.modal_cancel)
            return
        if entry:
            self.field(x + 32, y + 118, 456, 46)
            secret = m.get("secret")
            self.modal_rect = (x + 48, y + 130, 348 if secret else 424, 22)
            if secret:
                self.pill(x + w - 32 - 8 - 66, y + 125, 66, 32, "Hide" if m.get("reveal") else "Show", False, self.toggle_reveal, 12)
            if m["err"]:
                self.tx(x + 32, y + 174, m["err"], 12, ERROR)
            if chips:
                self.tx(x + 32, y + 196, "QUICK PICK", 11, self.tc(0.55), True, ls=1.1)
                cw = (456 - 2 * 10) / 3
                for i, n in enumerate(chips):
                    cx, cy = x + 32 + (i % 3) * (cw + 10), y + 218 + (i // 3) * 46
                    self.pill(cx, cy, cw, 36, n, False, lambda n=n: self.pick(lambda: m["cb"](n)), 13)
        by = y + h - 32 - 40
        self.pill(x + w - 132, by, 100, 40, m["ok"], True, self.modal_ok)
        if m["kind"] != "info":
            if m.get("skip"):
                self.pill(x + w - 244, by, 100, 40, m["skip"][0], False, self.modal_cancel)
            elif not m.get("nocancel"):
                self.pill(x + w - 244, by, 100, 40, "Cancel", False, self.modal_cancel)

    # ----- profile: your name, an optional password, your logo -----
    def greeting(self):
        n = (self.st.get("name") or "").strip()
        if not n:
            return ""
        h = datetime.now().hour
        return f"{'Good morning' if h < 12 else 'Good afternoon' if h < 18 else 'Good evening'}, {n}"

    def boot(self):
        """Called once when the window opens: the password screen if there is a password, else the welcome on first run."""
        if self.st.get("pw_hash"):
            self.locked = True
            self.open_unlock()
        elif not self.st.get("welcomed"):
            self.open_welcome()

    def open_unlock(self):
        n = (self.st.get("name") or "").strip()
        self.open_modal(f"Welcome back, {n}" if n else "ScreenTime is locked", "Enter your password to open ScreenTime.",
                        "", self.unlock_ok, ok="Unlock", secret=True, nocancel=True,
                        validate=lambda v: None if check_password(self.st, v) else "Wrong password. Try again.")

    def unlock_ok(self, _v):
        self.locked = False
        if self.app:
            self.app.pcache.clear()

    def lock_now(self):
        if not self.st.get("pw_hash"):
            return
        self.locked = True
        self.open_unlock()
        if self.app:
            self.app.pcache.clear()

    def relock(self):
        """The window was closed to the tray: with a password set, it asks for it again next time."""
        if self.st.get("pw_hash") and not self.locked:
            self.lock_now()

    def open_welcome(self):
        self.open_modal("Welcome to ScreenTime", "First, what should I call you?", "", self.welcome_name, ok="Continue",
                        nocancel=True, skip=("Skip", lambda: self.welcome_name("")),
                        validate=lambda v: "Keep it under 30 characters." if len(v) > 30 else None)

    def welcome_name(self, v):
        self.st["name"], self.st["welcomed"] = v.strip()[:30], True
        save_settings(self.st)
        n = self.st["name"]
        self.set_password(title=f"Nice to meet you, {n}" if n else "Add a password?",
                          prompt="Optional: ask for a password whenever the window opens. You can change it later in Settings.",
                          skip=("No thanks", lambda: None), ok="Next")

    def set_password(self, title="Choose a password", prompt="You'll type it each time the window opens.", skip=None,
                     ok="Next", then=None):
        def first(pw):
            self.open_modal("Confirm password", "Type the same password once more.", "",
                            lambda c: self.save_password(pw, then), ok="Save", secret=True,
                            validate=lambda c: None if c == pw else "These don't match. Try again.")
        self.open_modal(title, prompt, "", first, ok=ok, secret=True, skip=skip,
                        validate=lambda v: "Use at least 4 characters." if len(v) < 4 else None)

    def save_password(self, pw, then=None):
        salt, h = hash_password(pw)
        self.st.update(pw_salt=salt, pw_hash=h)
        save_settings(self.st)
        if then:
            then()

    def ask_current(self, done, title, ok):
        self.open_modal(title, "Enter your current password first.", "", lambda v: done(), ok=ok, secret=True,
                        validate=lambda v: None if check_password(self.st, v) else "Wrong password. Try again.")

    def change_password(self):
        self.commit_name()
        self.ask_current(lambda: self.set_password(title="New password", then=self.open_profile), "Change password", "Next")

    def remove_password(self):
        self.commit_name()

        def done():
            self.st.update(pw_salt="", pw_hash="")
            save_settings(self.st)
            self.open_profile()
        self.ask_current(done, "Remove password", "Remove")

    def add_password(self):
        self.commit_name()
        self.set_password(then=self.open_profile)

    def toggle_reveal(self):
        if self.modal:
            self.modal["reveal"] = not self.modal.get("reveal")

    def open_profile(self):
        self.mid += 1
        n = self.st.get("name", "")
        self.modal = {"id": self.mid, "kind": "profile", "title": "Profile & security", "prompt": "", "init": n, "text": n,
                      "cb": self.save_profile, "lo": None, "hi": None, "ok": "Save", "err": "", "validate": None}

    def commit_name(self):
        m = self.modal
        if m and m.get("kind") == "profile":
            v = m["text"].strip()[:30]
            if v != self.st.get("name", ""):
                self.set("name", v)

    def save_profile(self, v):
        self.set("name", v.strip()[:30])

    def choose_logo(self):
        if self.app:
            self.commit_name()
            self.app.logo_dialog(self)

    def reset_logo(self):
        if self.app:
            self.commit_name()
            self.app.logo_reset()

    def profile_card(self, x, y):
        """The card in the Settings header: logo, name, lock state, and the way into the profile dialog."""
        w, h = 564, 82
        self.card_(x, y, w, h, 24)
        self.logo(x + 22, y + 17, 48)
        self.hit(x + 18, y + 13, 56, 56, self.choose_logo)
        name = (self.st.get("name") or "").strip()
        locked = bool(self.st.get("pw_hash"))
        self.tx(x + 86, y + 29, name or "Add your name", 17, self.tc(1 if name else 0.55), True, "w", mw=210)
        self.tx(x + 86, y + 54, "Password lock is on" if locked else "No password set", 12, self.tc(0.6), anc="w")
        self.pill(x + w - 22 - 112, y + 22, 112, 38, "Edit profile", False, self.open_profile, 13)
        if locked:
            self.pill(x + w - 22 - 112 - 10 - 92, y + 22, 92, 38, "Lock now", False, self.lock_now, 13)

    def draw_profile(self, m):
        w, h = 560, 520
        x, y = (1440 - w) / 2, (960 - h) / 2
        self.modal_box = (x, y, w, h)
        self.dialog_glass(x, y, w, h, 26)
        left = x + 32
        label = lambda text, top: self.tx(left, top, text, 11, self.tc(0.55), True, ls=1.1)
        self.tx(left, y + 28, "Profile & security", 24, b=True, sans=True)
        self.tx(left, y + 62, "Your name, your logo, and an optional password.", 12, self.tc(0.6))
        label("YOUR NAME", y + 104)
        self.field(left, y + 124, 496, 46)
        self.modal_rect = (left + 16, y + 136, 464, 22)
        label("LOGO", y + 194)
        self.logo(left, y + 214, 56)
        self.pill(left + 76, y + 224, 150, 36, "Choose image...", False, self.choose_logo, 13)
        if os.path.isfile(LOGO_HOME):
            self.pill(left + 236, y + 224, 90, 36, "Reset", False, self.reset_logo, 13)
        if m["err"]:
            self.tx(left, y + 284, m["err"], 12, ERROR)
        label("PASSWORD", y + 312)
        locked = bool(self.st.get("pw_hash"))
        self.tx(left, y + 336, "On: asked every time the window opens." if locked else
                "Off: anyone who opens the window can see your usage.", 12, self.tc(0.65))
        if locked:
            self.pill(left, y + 362, 150, 36, "Change password", False, self.change_password, 13)
            self.pill(left + 160, y + 362, 100, 36, "Remove", False, self.remove_password, 13)
        else:
            self.pill(left, y + 362, 140, 36, "Set password", False, self.add_password, 13)
        by = y + h - 32 - 40
        self.rr(left, by - 14, 496, 1, 0, self.tc(0.14))
        self.pill(x + w - 244, by, 100, 40, "Cancel", False, self.modal_cancel)
        self.pill(x + w - 132, by, 100, 40, "Save", True, self.modal_ok)

    # ----- data helpers -----
    def keys(self, back=0):
        n = {"Day": 1, "Week": 7, "Month": 30}[self.range] if self.page in ("Dashboard", "Overview") else 7
        if self.page == "Reports":
            back += self.wk
        return [(date.today() - timedelta(i + back * n)).isoformat() for i in range(n - 1, -1, -1)]

    WEEKS = ["This week", "Last week", "2 weeks ago", "3 weeks ago"]

    def next_week(self):
        self.wk = (self.wk + 1) % len(self.WEEKS)

    def agg(self, keys):
        r = {"active": 0, "idle": 0, "switches": 0, "focus": 0, "sessions": 0, "apps": {}, "hours": [0] * 24}
        for k in keys:
            if k not in self.data:
                continue
            d = get_day(self.data, k)
            for f in ("active", "idle", "switches", "focus", "sessions"):
                r[f] += d[f]
            for a, s in d["apps"].items():
                r["apps"][a] = r["apps"].get(a, 0) + s
            for i, s in enumerate(d["hours"]):
                r["hours"][i] += s
        r["apps"] = grouped(r["apps"])
        return r

    @staticmethod
    def delta(a, b, word):
        return "no data yet" if not b else f"{(a - b) / b * 100:+.0f}% vs {word}"

    # ----- chrome -----
    def sidebar(self, hl="page"):
        """hl: 'page' = normal, 'none' = no highlight (light labels), 'all' = every label dark (used to cut out the text
        that shows inside the sliding highlight)."""
        self.card_(24, 60, 220, 876, 26)
        self.tx(41, 77, "MENU", 11, self.tc(0.5), ls=1.3)
        for i, n in enumerate(self.NAV):
            y, on = 96 + 46 * i, (n == self.page) if hl == "page" else hl == "all"
            if hl == "page" and on:
                self.clay(41, y, 186, 40, 14, hx(TEXT))
            fg = hx(DARK) if on else self.tc(0.8)
            self.glyph(n, 54, y + 9, 22, fg)
            self.tx(83, y + 20, n, 14, fg, False, "w")
            self.hit(41, y, 186, 40, lambda n=n: self.go(n))
        alive = tracker_alive()
        if alive and self.st["paused"]:
            dot, l1, l2 = "#e8c9a0", "Tracking paused", "turn on in Settings"
        elif alive:
            dot, l1, l2 = "#9fc4a0", "Tracking", "running in background"
        else:
            dot, l1, l2 = "#e06c5c", "Tracker stopped", "click to start it"
        self.card_(41, 745, 186, 66, 18, self.cardc2)
        self.oval(56, 764, 10, 10, dot)
        self.tx(74, 769, l1, 13, b=True, anc="w")
        self.tx(56, 790, l2, 11, self.tc(0.6), anc="w")
        if not alive:
            self.hit(41, 745, 186, 66, lambda: ensure_tracker(0))
        self.card_(41, 831, 186, 88, 18, self.cardc2)
        self.tx(56, 857, "Focus mode", 13, b=True, anc="w")
        self.toggle(157, 846, self.st["focus_mode"], lambda: self.set("focus_mode", not self.st["focus_mode"]))
        self.tx(56, 878, "Blocks distracting apps until 5:00 PM", 11, self.tc(0.6), w=156)

    def head(self, title, sub, ox=268):
        self.block(ox - 6, 50, 1428 - ox, 94)
        self.tx(ox, 60, title, 44, b=True, sans=True, ls=1.76)
        self.tx(ox, 117, sub, 13, self.tc(0.65))

    # ----- Dashboard -----
    def p_dashboard(self):
        ox = 268
        A, P = self.agg(self.keys()), self.agg(self.keys(1))
        word = {"Day": "yesterday", "Week": "last week", "Month": "last month"}[self.range]
        self.head({"Day": "TODAY", "Week": "THIS WEEK", "Month": "THIS MONTH"}[self.range],
                  (f"{self.greeting()}   ·   " if self.greeting() else "") + datetime.now().strftime("%A, %d %B %Y") if self.range == "Day" else
                  {"Week": "Last 7 days", "Month": "Last 30 days"}[self.range])
        self.segmented(1416, 76, ("Day", "Week", "Month"), self.range, lambda n: setattr(self, "range", n))
        fm = round((A["focus"] - P["focus"]) / 60)
        stats = [("SCREEN TIME", fd(A["active"]), self.delta(A["active"], P["active"], word), ox, False),
                 ("APP SWITCHES", str(A["switches"]), self.delta(A["switches"], P["switches"], word), ox + 190, True),
                 ("FOCUS TIME", fd(A["focus"]), f"{fm:+d} min vs {word}", ox + 679, True)]
        for lab, val, dl, x, boxed in stats:
            if boxed:
                self.card_(x, 152, 469, 128)
            else:
                self.block(x, 152, 170, 128)
            px, py = x + (18 if boxed else 0), 152 + (18 if boxed else 0)
            self.tx(px, py, lab, 11, self.tc(0.6), ls=1.1)
            self.tx(px, py + 19, val, 44, b=True, sans=True)
            self.tx(px, py + 78, dl, 12, hx(self.acc))
        self.card_(ox, 300, 808, 290)
        self.tx(ox + 20, 320, "Hourly activity", 16, b=True)
        hrs = A["hours"][0:24]
        peak = max(range(24), key=lambda i: hrs[i])
        ph = peak
        self.tx(ox + 788, 322, f"Peak {(ph + 11) % 12 + 1} {'AM' if ph < 12 else 'PM'} · {fd(hrs[peak])}"
                if hrs[peak] else "No activity yet", 12, hx(self.acc), anc="ne")
        gap = 6
        bw, mx = (768 - 23 * gap) / 24, max(max(hrs), 1)
        for i, v in enumerate(hrs):
            h = max(6, v / mx * 165) if v else 6
            hr, cx = i, ox + 20 + i * (bw + gap)
            tip = f"{(hr + 11) % 12 + 1} {'AM' if hr < 12 else 'PM'} · {fd(v) if v else 'no activity'}"
            self.column(cx, 300 + 243 - h, bw, h, 6, hx(self.acc) if v and i == peak else self.tc(0.22), 6,
                        tip, "hourly", (cx - gap / 2, 300 + 60, bw + gap, 186))
        for hr in (0, 3, 6, 9, 12, 15, 18, 21, 23):
            cx = ox + 20 + hr * (bw + gap)
            lab = f"{(hr + 11) % 12 + 1} {'AM' if hr < 12 else 'PM'}"
            if hr == 0:
                self.tx(cx, 557, lab, 11, self.tc(0.5), anc="nw")
            elif hr == 23:
                self.tx(cx + bw, 557, lab, 11, self.tc(0.5), anc="ne")
            else:
                self.tx(cx + bw / 2, 557, lab, 11, self.tc(0.5), anc="n")
        today = self.agg([date.today().isoformat()])
        lim = self.st["overall"]
        frac = today["active"] / lim if lim else 0
        self.card_(1096, 300, 320, 290)
        self.tx(1116, 320, "Daily limit", 16, b=True)
        self.ring(1116, 353, 170, frac, hx(self.acc))
        self.hover("tip", 1116, 353, 170, 170, 85, f"{fd(today['active'])} used today")
        self.tx(1201, 424, f"{frac * 100:.0f}%", 36, b=True, sans=True, anc="center")
        self.tx(1201, 452, f"of {fd(lim).replace(' 00m', '')} limit", 12, self.tc(0.6), anc="center")
        left = lim - today["active"]
        self.tx(1116, 537, f"{fd(left)} left today" if left > 0 else f"Over by {fd(-left)}", 13, hx(self.acc), True)
        self.card_(ox, 610, 1148, 270)
        self.tx(ox + 20, 630, "Top apps", 16, b=True)
        self.tx(ox + 1128, 632, "View all", 12, hx(self.acc), anc="ne")
        self.hit(ox + 1040, 625, 90, 22, lambda: self.go("Apps"))
        top = sorted(A["apps"].items(), key=lambda kv: -kv[1])[:5]
        tot_apps = sum(A["apps"].values()) or 1
        for i, (n, s) in enumerate(top):
            y, col = 663 + i * 42, PALETTE[i] if i else hx(self.acc)
            self.hover("row", ox + 10, y - 5, 1128, 38, 10)
            self.icon(ox + 20, y, 28, n, col)
            self.tx(ox + 60, y + 14, n, 13, anc="w", mw=112)
            self.bar(ox + 182, y + 10, 800, 8, s / top[0][1], col)
            self.tx(ox + 1040, y + 14, f"{s / tot_apps * 100:.0f}%", 12, self.tc(0.6), anc="e")
            self.tx(ox + 1128, y + 14, fd(s), 13, b=True, anc="e")
        if not top:
            self.tx(ox + 20, 670, "Nothing tracked yet. Use your PC for a minute and come back.", 13, self.tc(0.6))

    # ----- Overview: overall screen time, all apps together -----
    @staticmethod
    def time_of_day(ts):
        return datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0") if ts else "—"

    def p_overview(self):
        ox = 268
        A, P = self.agg(self.keys()), self.agg(self.keys(1))
        word = {"Day": "yesterday", "Week": "last week", "Month": "last month"}[self.range]
        self.head("OVERVIEW", {"Day": "Your overall screen time today", "Week": "Overall screen time, last 7 days",
                               "Month": "Overall screen time, last 30 days"}[self.range])
        self.segmented(1416, 76, ("Day", "Week", "Month"), self.range, lambda n: setattr(self, "range", n))
        have = [k for k in self.keys() if k in self.data and get_day(self.data, k)["active"] > 0]
        avg = A["active"] / len(have) if have else 0
        best = max(have, key=lambda k: get_day(self.data, k)["active"]) if have else None
        total = A["active"] + A["idle"]
        cards = [("ACTIVE SCREEN TIME", fd(A["active"]), self.delta(A["active"], P["active"], word)),
                 ("TOTAL TIME ON PC", fd(total), f"{fd(A['idle'])} idle or away"),
                 ("DAILY AVERAGE", fd(avg), f"over {len(have)} day{'s' if len(have) != 1 else ''} tracked" if have else "no data yet"),
                 ("LONGEST DAY", date.fromisoformat(best).strftime("%a %d %b") if best else "—",
                  fd(get_day(self.data, best)["active"]) if best else "")]
        for i, (lab, val, sub) in enumerate(cards):
            x = ox + i * 293
            self.card_(x, 152, 269, 128)
            self.tx(x + 18, 170, lab, 11, self.tc(0.6), ls=1.1)
            self.tx(x + 18, 189, val, 36 if len(val) > 7 else 44, b=True, sans=True)
            self.tx(x + 18, 248, sub, 12, hx(self.acc))
        # per-day chart
        nd = 30 if self.range == "Month" else 7
        days = [(date.today() - timedelta(i)).isoformat() for i in range(nd - 1, -1, -1)]
        vals = [get_day(self.data, k)["active"] if k in self.data else 0 for k in days]
        self.card_(ox, 300, 808, 290)
        self.tx(ox + 20, 320, "Screen time per day", 16, b=True)
        self.tx(ox + 788, 322, f"Goal {fd(self.st['overall']).replace(' 00m', '')}", 12, self.tc(0.6), anc="ne")
        scale, step = max(max(vals), 3600), 768 / nd
        base, top = 300 + 243, max(vals)
        lim = self.st["overall"]
        if lim and lim <= scale:
            gy = base - lim / scale * 165
            self.rr(ox + 20, gy, 768, 1, 0, self.tc(0.25))
        for i, (k, v) in enumerate(zip(days, vals)):
            h = max(6, v / scale * 165) if v else 6
            cx, d = ox + 20 + i * step, date.fromisoformat(k)
            self.column(cx + 4, base - h, step - 8, h, 6, hx(self.acc) if v and v == top else self.tc(0.22), 6,
                        f"{d.strftime('%a %d %b')} · {fd(v) if v else 'no activity'}", "daily",
                        (cx, 300 + 60, step, 186))
            if nd == 7:
                self.tx(cx + step / 2, 553, d.strftime("%a"), 12, self.tc(0.6), anc="n")
            elif i % 5 == 0 or i == nd - 1:
                self.tx(cx + step / 2, 553, str(d.day), 11, self.tc(0.5), anc="n")
        # active vs idle
        self.card_(1096, 300, 320, 290)
        self.tx(1116, 320, "Active vs idle", 16, b=True)
        frac = A["active"] / total if total else 0
        self.ring(1116, 353, 170, frac, hx(self.acc))
        self.hover("tip", 1116, 353, 170, 170, 85, f"{fd(A['active'])} active · {fd(A['idle'])} idle")
        self.tx(1201, 424, f"{frac * 100:.0f}%", 36, b=True, sans=True, anc="center")
        self.tx(1201, 452, "active", 12, self.tc(0.6), anc="center")
        self.tx(1116, 537, f"{fd(A['active'])} active · {fd(A['idle'])} idle", 13, hx(self.acc), True)
        # daily log (last 7 days, newest first)
        self.card_(ox, 610, 1148, 270)
        self.tx(ox + 25, 630, "Daily log", 16, b=True)
        for lab, cx in (("DATE", 25), ("SCREEN TIME", 190), ("IDLE", 330), ("FIRST ACTIVE", 440), ("LAST ACTIVE", 580),
                        ("TOP APP", 720), ("VS GOAL", 900)):
            self.tx(ox + cx, 658, lab, 11, self.tc(0.5), ls=1.1)
        self.rr(ox + 25, 676, 1098, 1, 0, self.tc(0.2))
        rows = 0
        for k in reversed(days[-7:]):
            if k not in self.data:
                continue
            day = get_day(self.data, k)
            if not (day["active"] or day["idle"]):
                continue
            y = 686 + rows * 26
            g = grouped(day["apps"])
            topapp = max(g, key=g.get) if g else "—"
            self.tx(ox + 25, y + 10, date.fromisoformat(k).strftime("%a %d %b"), 13, anc="w")
            self.tx(ox + 190, y + 10, fd(day["active"]), 13, b=True, anc="w")
            self.tx(ox + 330, y + 10, fd(day["idle"]), 13, self.tc(0.7), anc="w")
            self.tx(ox + 440, y + 10, self.time_of_day(day["first"]), 13, self.tc(0.7), anc="w")
            self.tx(ox + 580, y + 10, self.time_of_day(day["last"]), 13, self.tc(0.7), anc="w")
            self.tx(ox + 720, y + 10, topapp, 13, self.tc(0.7), anc="w", mw=165)
            f2 = day["active"] / lim if lim else 0
            self.bar(ox + 900, y + 6, 150, 8, f2, hx(self.acc) if f2 < 1 else "#e06c5c")
            self.tx(ox + 1123, y + 10, f"{f2 * 100:.0f}%", 12, self.tc(0.7), anc="e")
            rows += 1
        if not rows:
            self.tx(ox + 25, 700, "Nothing tracked yet. Use your PC for a minute and come back.", 13, self.tc(0.6))

    # ----- Apps -----
    def limit_dialog(self, name=None):
        if name:
            return self._limit_hours(name)
        opts = [(n, lambda n=n: self._limit_hours(n), False) for n in self.app_choices(exclude=set(self.st["limits"]))]
        opts.append(("Other app...", lambda: self.open_modal("Which app?", "Type the name of the app, for example Chrome.",
                                                              "", self._limit_hours), False))
        self.open_choice("Add a limit", "Which app do you want to limit?", opts)

    def _limit_hours(self, name):
        name = self.canon_app(name)
        cur = self.st["limits"].get(name, {}).get("sec", 0) / 3600
        presets = (0.5, 1, 2, 3, 4, 6)

        def apply(h):
            if h == 0:
                self.st["limits"].pop(name, None)
            else:
                self.st["limits"][name] = {"sec": h * 3600, "on": True}
            save_settings(self.st)

        def other():
            self.open_modal(f"Daily limit for {name}", "Type the number of hours. For example 1.5 means 1 hour 30 minutes.",
                            f"{cur:g}" if cur else "", apply, "float", 0.1, 24)

        opts = [(self.hours_text(h), lambda h=h: apply(h), abs(cur - h) < 1e-9) for h in presets]
        opts.append(("Other...", other, bool(cur) and all(abs(cur - h) > 1e-9 for h in presets)))
        if cur:
            opts.append(("Remove limit", lambda: apply(0), False))
        self.open_choice(f"Daily limit for {name}", "How long can you use it each day?", opts)

    def p_apps(self):
        ox, oy = 268, 60
        self.head("APPS", "Everything running on this PC, today")
        self.glass(ox + 910, oy + 17.5, 238, 37, 18.5)
        self.oval(ox + 927, oy + 29, 14, 14, "", self.tc(0.6), 1.5)
        self.entry_rect = (ox + 950, oy + 25, 180, 22)
        self.card_(ox, oy + 92, 1148, 575)
        for lab, cx in (("APP", 25), ("TODAY", 330), ("DAILY AVG", 480), ("USAGE", 640), ("LIMIT", 1005)):
            self.tx(ox + cx, oy + 117, lab, 11, self.tc(0.5), ls=1.1)
        self.rr(ox + 25, oy + 134, 1098, 1, 0, self.tc(0.2))
        today = self.agg([date.today().isoformat()])["apps"]
        days = [d for d in self.data if get_day(self.data, d)["active"] > 0] or [None]
        tot = {}
        for d in days:
            if d:
                for n, s in grouped(get_day(self.data, d)["apps"]).items():
                    tot[n] = tot.get(n, 0) + s
        q = self.q.strip().lower()
        rows = [(n, s) for n, s in sorted(today.items(), key=lambda kv: -kv[1]) if q in n.lower()]
        self.off = min(self.off, max(0, len(rows) - 10))
        mx = rows[0][1] if rows else 1
        for i, (n, s) in enumerate(rows[self.off:self.off + 10]):
            y, c = oy + 92 + 47 + i * 51, PALETTE[(i + self.off) % 5] if i + self.off else hx(self.acc)
            self.hover("row", ox + 12, y + 1, 1124, 42, 10)
            self.icon(ox + 25, y + 7, 28, n, c)
            self.tx(ox + 65, y + 21, n, 14, anc="w", mw=225)
            self.tx(ox + 330, y + 21, fd(s), 13, anc="w")
            self.tx(ox + 480, y + 21, fd(tot.get(n, 0) / len(days)), 13, self.tc(0.7), anc="w")
            self.bar(ox + 640, y + 17, 330, 8, s / mx, c)
            lim = self.st["limits"].get(n)
            if lim:
                self.pill(ox + 1043, y + 7.5, 44, 27, fd(lim["sec"]).replace(" 00m", ""), False, lambda n=n: self.limit_dialog(n))
            else:
                self.pill(ox + 1015, y + 6.5, 99, 29, "Set limit", False, lambda n=n: self.limit_dialog(n))
            self.rr(ox + 25, y + 46, 1098, 1, 0, self.tc(0.1))
        if not rows:
            self.tx(ox + 25, oy + 152, "No apps match yet.", 13, self.tc(0.6))

    # ----- Focus -----
    def fs_left(self):
        fs = self.st["fs"]
        if fs["end"]:
            return max(0, fs["end"] - time.time())
        return fs["left"] if fs["left"] is not None else fs["len"]

    def fs_toggle(self):
        fs = self.st["fs"]
        if fs["end"]:
            fs["left"], fs["end"] = self.fs_left(), None
        else:
            fs["end"], fs["left"] = time.time() + self.fs_left(), None
        save_settings(self.st)

    def fs_end(self):
        fs = self.st["fs"]
        if fs["end"] or fs["left"] is not None:
            done = fs["len"] - self.fs_left()
            if done >= 30:
                credit_focus(done)
        fs.update(end=None, left=None)
        save_settings(self.st)

    def set_len(self, minutes):
        """Change the session length any time: idle, running or paused."""
        minutes = max(1, min(600, int(round(minutes))))
        fs, new = self.st["fs"], minutes * 60
        if fs["end"] or fs["left"] is not None:
            rem = new - (fs["len"] - self.fs_left())
            if rem <= 0:  # new length is shorter than what you already did: finish the session
                self.fs_end()
                fs["len"] = new
                save_settings(self.st)
                return
            fs["len"] = new
            if fs["end"]:
                fs["end"] = time.time() + rem
            else:
                fs["left"] = rem
        else:
            fs["len"] = new
        save_settings(self.st)

    def step_len(self, d):
        self.set_len(self.st["fs"]["len"] / 60 + d)

    def custom_len(self):
        cur = self.st["fs"]["len"] // 60
        presets = (15, 25, 45, 60, 90, 120, 180, 300)

        def other():
            self.open_modal("Session length", "Type the number of minutes (1 to 600). For example 90 means 1 hour 30 minutes.",
                            str(cur), self.set_len, "float", 1, 600)

        opts = [(self.mins_text(v), lambda v=v: self.set_len(v), v == cur) for v in presets]
        opts.append(("Other...", other, cur not in presets))
        self.open_choice("Session length", "How long should a focus session last?", opts)

    def add_schedule(self):
        if len(self.st["schedule"]) >= 4:
            return self.open_modal("Schedules", "You can keep up to 4 schedules. Remove one first.", kind="info")
        mins = self.st["fs"]["len"] // 60

        def done(v):
            h, m = v.split(":")
            self.st["schedule"].append({"time": f"{int(h):02d}:{m}", "min": mins, "on": True})
            self.st["schedule"].sort(key=lambda it: it["time"])
            save_settings(self.st)
            item = next(i for i in self.st["schedule"] if i["time"] == f"{int(h):02d}:{m}")

            def kind(lock):
                item["lock"] = lock
                save_settings(self.st)

            self.open_choice("What should start?", "The lock needs ScreenTime to be open (the tray is fine).",
                             [("Normal session", lambda: kind(False), True), ("Flip clock lock", lambda: kind(True), False)])

        ok = lambda v: None if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", v) else "Use 24-hour time, like 14:30"
        times = [("7:00 AM", "07:00"), ("9:00 AM", "09:00"), ("12:00 PM", "12:00"), ("2:00 PM", "14:00"),
                 ("4:00 PM", "16:00"), ("6:00 PM", "18:00"), ("8:00 PM", "20:00")]
        opts = [(label, lambda v=v: done(v), False) for label, v in times]
        opts.append(("Other time...", lambda: self.open_modal(
            "New schedule", "Type the time using the 24-hour clock, like 14:30 for 2:30 PM.", "", done, validate=ok), False))
        self.open_choice("Daily focus session", f"At what time should a {mins}-minute session start every day?", opts)

    def flip_sched(self, i):
        self.st["schedule"][i]["on"] = not self.st["schedule"][i].get("on", True)
        save_settings(self.st)

    def del_sched(self, i):
        self.st["schedule"].pop(i)
        save_settings(self.st)

    def edit_blocked(self):
        def add(n):
            self.st["blocked"].setdefault(self.canon_app(n), True)
            self.off = 10 ** 6  # scroll down so the app you just added is visible
            save_settings(self.st)

        def remove(n):
            self.st["blocked"].pop(n, None)
            save_settings(self.st)

        names = self.app_choices(exclude=set(self.st["blocked"]), skip_cat=("Productivity",))
        opts = [(n, lambda n=n: add(n), False) for n in names]
        opts.append(("Other app...", lambda: self.open_modal("Which app?", "Type the name of the app, for example Discord.",
                                                              "", add), False))
        if self.st["blocked"]:
            opts.append(("Remove an app from the list...", lambda: self.open_choice(
                "Remove a blocked app", "Pick an app to take off the list.",
                [(n, lambda n=n: remove(n), False) for n in self.st["blocked"]]), False))
        self.open_choice("Block an app while you focus", "Pick an app to block during focus sessions.", opts)

    def flip_blocked(self, n):
        self.st["blocked"][n] = not self.st["blocked"][n]
        save_settings(self.st)

    def streak(self):
        n, d = 0, date.today()
        if get_day(self.data, d.isoformat())["focus"] <= 0:
            d -= timedelta(1)
        while d.isoformat() in self.data and get_day(self.data, d.isoformat())["focus"] > 0:
            n, d = n + 1, d - timedelta(1)
        return n

    @staticmethod
    def clock(sec):
        sec = int(sec + 0.999)
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 6000 else f"{sec // 60:02d}:{sec % 60:02d}"

    def draw_timer(self):
        ox, oy = 268, 60
        fs = self.st["fs"]
        running, paused = bool(fs["end"]), fs["end"] is None and fs["left"] is not None
        left = self.fs_left()
        nb = sum(1 for v in self.st["blocked"].values() if v)
        self.card_(ox, oy + 92, 400, 380)
        self.tx(ox + 200, oy + 120, "Deep work", 16, b=True, anc="center")
        self.ring(ox + 90, oy + 158, 220, 1 - left / fs["len"] if fs["len"] else 0, hx(self.acc), 14)
        self.tx(ox + 200, oy + 262, self.clock(left), 48, b=True, sans=True, anc="center")
        if running:
            sub = "ends at " + datetime.fromtimestamp(fs["end"]).strftime("%H:%M")
        else:
            sub = "paused" if paused else f"{fs['len'] // 60} min session"
        self.tx(ox + 200, oy + 300, sub, 12, self.tc(0.75), anc="center")
        self.tx(ox + 200, oy + 320, (f"blocking {nb} app{'s' if nb != 1 else ''}" if nb else "no apps blocked") if (running or paused)
                else "ready when you are", 11, self.tc(0.5), anc="center")
        self.pill(ox + 80.5, oy + 92 + 310, 156, 39, "Pause session" if running else "Resume" if paused else "Start session",
                  True, self.fs_toggle)
        self.pill(ox + 246.5, oy + 92 + 309, 73, 41, "End", False, self.fs_end)

    def render_region(self, x, y, w, h, draw):
        """Redraws only one rectangle of the window (fast). Returns (image, left px, top px)."""
        self.colors()
        S, SS = self.S, self.SS
        fx, fy, fw, fh = int(x * S), int(y * S), int(w * S) + 2, int(h * S) + 2
        saved = {a: getattr(self, a) for a in self._AUX}
        self.px0, self.py0 = fx * SS, fy * SS
        base = self.bg.crop((self.px0, self.py0, self.px0 + fw * SS, self.py0 + fh * SS))
        self.im, self.hits, self.blocks, self.grows, self.toggles = base, [], [], [], []
        self.cards, self.hovers = [], []
        self.d = ImageDraw.Draw(base, "RGBA")
        try:
            draw()
        finally:
            for a, v in saved.items():
                setattr(self, a, v)
            self.px0 = self.py0 = 0
        return base.reduce(SS), fx, fy

    def render_timer(self):
        """Redraws only the timer card, so the clock ticks smoothly every second."""
        return self.render_region(268 - 12, 152 - 6, 424, 402, self.draw_timer)

    def draw_length(self):
        x, y = 268, 60 + 492
        mins = self.st["fs"]["len"] // 60
        self.card_(x, y, 400, 268)
        self.tx(x + 25, y + 24, "Session length", 16, b=True)
        for cx, sign in ((x + 25, -1), (x + 327, 1)):
            self.clay(cx, y + 68, 48, 48, 24, self.ghost)
            self.rr(cx + 16, y + 90.5, 16, 3, 1.5, self.tc(0.9))
            if sign > 0:
                self.rr(cx + 22.5, y + 84, 3, 16, 1.5, self.tc(0.9))
            self.hit(cx, y + 68, 48, 48, lambda sg=sign: self.step_len(5 * sg))
        self.tx(x + 200, y + 88, str(mins), 44, b=True, sans=True, anc="center")
        self.tx(x + 200, y + 120, "minutes", 12, self.tc(0.6), anc="center")
        for i, m in enumerate((15, 25, 45, 60, 90, 120)):
            self.pill(x + 25 + i * 60, y + 148, 50, 32, f"{m}m", mins == m, lambda m=m: self.set_len(m), 12)
        self.pill(x + 25, y + 196, 350, 40, "Custom length...", False, self.custom_len)

    def draw_schedule(self):
        x, y = 268 + 420, 60 + 562
        sc = self.st["schedule"]
        self.card_(x, y, 728, 198)
        self.tx(x + 25, y + 24, "Scheduled sessions", 16, b=True)
        self.tx(x + 703, y + 26, "repeats every day", 11, self.tc(0.5), anc="ne")
        if not sc:
            self.tx(x + 25, y + 72, "Nothing scheduled yet. Click + New schedule to start a focus session "
                    "automatically at a set time every day.", 13, self.tc(0.6), w=660)
            return
        for i, it in enumerate(sc[:4]):
            ry = y + 62 + i * 34
            self.tx(x + 25, ry + 16, it["time"], 15, b=True, anc="w")
            self.tx(x + 105, ry + 16, f"{it['min']} min " + ("flip clock lock" if it.get("lock") else "focus session"), 13, self.tc(0.7), anc="w")
            self.toggle(x + 728 - 25 - 24 - 14 - 40, ry + 5, it.get("on", True), lambda i=i: self.flip_sched(i))
            self.clay(x + 728 - 25 - 24, ry + 4, 24, 24, 12, self.ghost)
            self.tx(x + 728 - 25 - 12, ry + 15, "x", 13, self.tc(0.8), anc="center")
            self.hit(x + 728 - 25 - 24, ry + 4, 24, 24, lambda i=i: self.del_sched(i))
            if i < min(len(sc), 4) - 1:
                self.rr(x + 25, ry + 31, 678, 1, 0, self.tc(0.1))

    def unlimited_focus(self):
        """Opens the one-screen focus setup."""
        st = self.st
        self.draft = {"min": st["lock_min"], "mode": st["lock_mode"], "rounds": st["lock_rounds"], "goal": st["goal"]}
        self.open_setup()

    def open_setup(self, err=""):
        self.mid += 1
        self.modal = {"id": self.mid, "kind": "setup", "init": self.draft["goal"], "text": self.draft["goal"],
                      "err": err, "cb": self.setup_start}

    def bump(self, d):
        """Change the duration by d minutes. Bigger steps land on round numbers."""
        t = self.draft["min"]
        if abs(d) == 5:
            t = (t // 5 + 1) * 5 if d > 0 else (t - 1) // 5 * 5
        elif t + d >= 1 or abs(d) == 1:
            t += d
        self.draft["min"] = max(1, min(1440, t))

    def setup_start(self, goal):
        d = self.draft
        d["goal"] = goal[:80]
        if d["mode"] == "apps" and not self.st["allowed"]:
            return self.open_setup("Pick at least one app to keep open.")
        self.st.update(lock_min=d["min"], lock_mode=d["mode"], lock_rounds=d["rounds"], goal=d["goal"])
        save_settings(self.st)
        rounds = d["rounds"] if d["min"] else 1
        if self.app:
            self.app.after(350, lambda: self.app.start_lock(d["min"] * 60, d["mode"], rounds))

    def toggle_allowed(self, name):
        self.set("allowed", {k: 1 for k in set(self.st["allowed"]) ^ {name}})
        self.modal["err"] = ""

    def add_allowed(self):
        self.draft["goal"] = self.modal["text"]

        def done(v):
            name = self.canon_app(v)
            self.set("allowed", {**self.st["allowed"], name: 1})
            self.open_setup()

        self.open_modal("Add an app", "Type its name, for example Word, or tap one below.", "", done, ok="Add",
                        chips=self.app_choices(exclude=set(self.st["allowed"]), n=6))

    def draw_setup(self, m):
        d, apps = self.draft, self.draft["mode"] == "apps"
        chosen = list(self.st["allowed"])
        names = (chosen + self.app_choices(exclude=set(chosen)))[:max(7, min(len(chosen), 11))] if apps else []
        rows = -(-(len(names) + 1) // 4) if apps else 0
        w, h = 640, 600 + (34 + rows * 44 if apps else 0)
        x, y = (1440 - w) / 2, (960 - h) / 2
        self.modal_box = (x, y, w, h)
        self.dialog_glass(x, y, w, h, 26)
        left = x + 32
        label = lambda text, top: self.tx(left, top, text, 11, self.tc(0.55), True, ls=1.1)
        tile = (255, 255, 255, 26)

        def pick(key, value):
            d[key] = value
            m["err"] = ""

        self.tx(left, y + 28, "Focus setup", 24, b=True, sans=True)
        self.tx(left, y + 62, "Choose how long, how strict, and what you are working on.", 12, self.tc(0.6))
        top = y + 16                                   # the body starts 16 px lower than the old layout
        label("DURATION", top + 74)
        t = d["min"]
        for col, (value, unit, step) in enumerate(((t // 60, "hours", 60), (t % 60, "minutes", 5))):
            bx = left + col * 293
            self.clay(bx, top + 94, 283, 90, 18, tile, False, True)
            for px, sign, text in ((bx + 16, -1, "−"), (bx + 219, 1, "+")):
                self.pill(px, top + 115, 48, 48, text, False, lambda s=sign * step: self.bump(s), 22)
            self.tx(bx + 141, top + 130, f"{value:02d}" if t else "--", 40, b=True, sans=True, anc="center")
            self.tx(bx + 141, top + 166, unit, 11, self.tc(0.6), anc="center")
        for i, v in enumerate((15, 25, 45, 60, 120, 180, 240, 0)):
            text = "No limit" if not v else f"{v}m" if v < 60 else f"{v // 60}h"
            self.pill(left + i * 72.5, top + 198, 68, 34, text, t == v, lambda v=v: pick("min", v), 12)

        label("HOW", top + 256)
        for i, (mode, title, sub) in enumerate((("full", "Full lock", "Only the clock on screen"),
                                                ("apps", "Allowed apps", "Keep working in apps you pick"))):
            bx, on = left + i * 293, d["mode"] == mode
            self.clay(bx, top + 276, 283, 62, 18, hx(TEXT) if on else tile, False, not on)
            self.tx(bx + 18, top + 295, title, 15, hx(DARK) if on else self.tc(0.95), True, "w")
            self.tx(bx + 18, top + 319, sub, 11, hx(DARK) if on else self.tc(0.6), anc="w")
            self.hit(bx, top + 276, 283, 62, lambda mode=mode: pick("mode", mode))

        label("ROUNDS", top + 358)
        if t:
            for i in range(1, 5):
                self.pill(left + (i - 1) * 62, top + 378, 54, 36, str(i), d["rounds"] == i, lambda i=i: pick("rounds", i))
            total = t * d["rounds"] + BREAK_MIN * (d["rounds"] - 1)
            note = f"{BREAK_MIN} min breaks" if d["rounds"] > 1 else "No breaks"
        else:
            total, note = 0, "Rounds need a time limit"
        if t:
            nw = self.text_px(note, 12) + 28
            self.clay(x + w - 32 - nw, top + 382, nw, 28, 14, tile, False, True)
            self.tx(x + w - 32 - nw / 2, top + 396, note, 12, self.tc(0.75), anc="center")
        else:
            self.tx(left + 0, top + 396, note, 12, self.tc(0.65), anc="w")

        label("GOAL (OPTIONAL)", top + 434)
        self.field(left, top + 454, 576, 46)
        self.modal_rect = (left + 16, top + 466, 544, 22)

        if apps:
            label("ALLOWED APPS (TAP TO ADD OR REMOVE)", top + 516)
            for i, n in enumerate(names + ["+ Add app"]):
                self.pill(left + (i % 4) * 146, top + 536 + (i // 4) * 44, 138, 36, n, n in chosen,
                          self.add_allowed if i == len(names) else lambda n=n: self.toggle_allowed(n), 12)

        by = y + h - 62
        self.rr(left, by - 14, 576, 1, 0, self.tc(0.14))
        if m["err"]:
            self.tx(left, by + 22, m["err"], 12, ERROR, anc="w")
        elif t:
            kind = "Full lock" if d["mode"] == "full" else f"{len(chosen)} app{'' if len(chosen) == 1 else 's'} allowed"
            self.tx(left, by + 22, f"{fd(total * 60)} total  ·  {d['rounds']} round{'' if d['rounds'] == 1 else 's'}  ·  {kind}",
                    12, self.tc(0.65), anc="w")
        else:
            self.tx(left, by + 22, "No time limit  ·  runs until you end it", 12, self.tc(0.65), anc="w")
        self.pill(x + w - 312, by, 100, 44, "Cancel", False, self.modal_cancel)
        self.pill(x + w - 202, by, 170, 44, "Start focus", True, self.modal_ok, 15)

    def focus_report(self):
        self.mid += 1
        self.modal = {"id": self.mid, "kind": "report", "title": "Focus report", "prompt": "", "init": "", "text": "",
                      "cb": None, "lo": None, "hi": None, "ok": "Close", "err": "", "validate": None}

    def draw_report(self, m):
        today = date.today()
        days = [today - timedelta(i) for i in range(6, -1, -1)]
        dd = [get_day(self.data, d.isoformat()) for d in days]
        secs = [v["focus"] for v in dd]
        sess = sum(v["sessions"] for v in dd)
        early = sum(self.st["early"].get(d.isoformat(), 0) for d in days)
        total = sum(secs)
        active = [s for s in secs if s > 0]
        best_i = max(range(7), key=lambda i: secs[i]) if total else None
        w, h = 700, 566
        x, y = (1440 - w) / 2, (960 - h) / 2
        self.modal_box = (x, y, w, h)
        self.dialog_glass(x, y, w, h, 26)
        L = x + 32
        self.tx(L, y + 28, "Focus report", 24, b=True, sans=True)
        self.tx(L, y + 62, f"Last 7 days  ·  {days[0]:%b} {days[0].day} – {days[-1]:%b} {days[-1].day}", 12, self.tc(0.6))
        # four summary tiles
        tiles = (("TOTAL FOCUSED", fd(total) if total else "0m", None),
                 ("SESSIONS", str(sess), None),
                 ("DAILY AVERAGE", fd(total / 7) if total else "0m", None),
                 ("LEFT EARLY", str(early), hx(self.acc) if early else None))
        tw = (636 - 3 * 12) / 4
        for i, (lab, val, col) in enumerate(tiles):
            tx0 = L + i * (tw + 12)
            self.clay(tx0, y + 92, tw, 82, 18, (255, 255, 255, 26), False, True)
            self.tx(tx0 + 16, y + 110, lab, 10.5, self.tc(0.6), True, ls=1.0)
            self.tx(tx0 + 16, y + 132, val, 26, col, True, sans=True)
        # per-day chart
        cy0, ch = y + 190, 236
        self.clay(L, cy0, 636, ch, 18, (255, 255, 255, 18), False, True)
        self.tx(L + 20, cy0 + 18, "Focus per day", 14, b=True)
        if best_i is not None:
            self.tx(L + 616, cy0 + 20, f"Best day  {days[best_i]:%a}  ·  {fd(secs[best_i])}", 12, hx(self.acc), anc="ne")
        else:
            self.tx(L + 616, cy0 + 20, "No focus time yet", 12, self.tc(0.6), anc="ne")
        base, maxh = cy0 + ch - 44, 118
        scale = max(max(secs), 1800)
        if active:
            avg = total / 7
            gy = base - avg / scale * maxh
            self.rr(L + 20, gy, 596, 1, 0, self.tc(0.22))
            self.tx(L + 124, cy0 + 20, f"avg {fd(avg)} a day", 12, self.tc(0.55), anc="nw")
        step = 596 / 7
        for i, (dy, s) in enumerate(zip(days, secs)):
            cx = L + 20 + i * step
            hh = max(5, s / scale * maxh) if s else 5
            col = hx(self.acc) if best_i == i else self.tc(0.3)
            self.clay(cx + step / 2 - 21, base - hh, 42, hh, 9, col, False)
            self.tx(cx + step / 2, base - hh - 8, fd(s) if s else "0m", 11, self.tc(0.8 if s else 0.45), anc="s")
            self.tx(cx + step / 2, base + 12, "Today" if dy == today else f"{dy:%a}", 12,
                    self.tc(0.95 if dy == today else 0.65), dy == today, "n")
            self.tx(cx + step / 2, base + 29, f"{dy:%d %b}", 10, self.tc(0.4), anc="n")
        # details row
        done = max(0, sess - early)
        details = (("COMPLETION", f"{done / sess * 100:.0f}%  ({done} of {sess})" if sess else "—"),
                   ("AVERAGE SESSION", fd(total / sess) if sess and total else "—"),
                   ("STREAK", f"{self.streak()} day{'' if self.streak() == 1 else 's'}"))
        for i, (lab, val) in enumerate(details):
            dx = L + i * 216
            self.tx(dx, y + 446, lab, 10.5, self.tc(0.55), True, ls=1.0)
            self.tx(dx, y + 466, val, 15, b=True)
        self.pill(x + w - 132, y + h - 28 - 40, 100, 40, m["ok"], True, self.modal_ok)

    def p_focus(self):
        ox, oy = 268, 60
        self.head("FOCUS", "Block distractions and stay in the zone")
        self.pill(ox + 1005, oy + 18.5, 143, 35, "+ New schedule", True, self.add_schedule)
        self.pill(ox + 850, oy + 18.5, 143, 35, "Unlimited focus", False, self.unlimited_focus)
        self.pill(ox + 695, oy + 18.5, 143, 35, "Focus report", False, self.focus_report)
        self.draw_timer()
        self.draw_length()
        self.card_(ox + 420, oy + 92, 728, 334)
        self.tx(ox + 445, oy + 117, "Blocked during focus", 16, b=True)
        self.tx(ox + 1123, oy + 119, "Edit list", 12, hx(self.acc), anc="ne")
        self.hit(ox + 1050, oy + 112, 80, 22, self.edit_blocked)
        items = list(self.st["blocked"].items())
        self.off = min(self.off, max(0, len(items) - 5))  # more than 5 apps: scroll the list with the mouse wheel
        if len(items) > 5:
            th = 5 * 53 - 10
            self.rr(ox + 1134, oy + 92 + 62, 4, th, 2, self.tc(0.12))
            kh = max(24, th * 5 / len(items))
            self.rr(ox + 1134, oy + 92 + 62 + (th - kh) * self.off / (len(items) - 5), 4, kh, 2, self.tc(0.5))
        for i, (n, on) in enumerate(items[self.off:self.off + 5]):
            y = oy + 92 + 57 + i * 53
            self.rr(ox + 445, y + 46, 678, 1, 0, self.tc(0.12))
            self.icon(ox + 445, y + 6, 28, n, PALETTE[(i + self.off) % 5] if i + self.off else hx(self.acc))
            self.tx(ox + 485, y + 20, n, 14, anc="w")
            self.toggle(ox + 1083, y + 9, on, lambda n=n: self.flip_blocked(n))
        td = get_day(self.data, date.today().isoformat())
        for i, (lab, val) in enumerate((("SESSIONS TODAY", str(td["sessions"])), ("FOCUSED", fd(td["focus"])),
                                        ("STREAK", f"{self.streak()} day{'' if self.streak() == 1 else 's'}"))):
            x = ox + 420 + i * 249.33
            self.card_(x, oy + 92 + 354, 229.33, 96)
            self.tx(x + 19, oy + 92 + 373, lab, 11, self.tc(0.6), ls=1.1)
            self.tx(x + 19, oy + 92 + 392, val, 32, b=True, sans=True)
        self.draw_schedule()

    def voice_click(self):
        if self.app:
            self.app.toggle_voice()

    def toggle_voice_reply(self):
        self.set("voice_reply", not self.st["voice_reply"])
        if not self.st["voice_reply"]:
            SPEAKER.cancel()

    def mic_button_width(self, h=32):
        on = self.voice
        label = {"wait": "Starting...", "install": "Setting up...", "speak": "Listening", "think": "Thinking...",
                 "talk": "Speaking"}.get(on, "Voice")
        return label, 16 + 18 + 8 + self.text_px(label, 13, bool(on)) + 18   # 16 left, icon, gap, text, 18 right

    def mic_button(self, right, y, h=32):
        on = self.voice
        label, w = self.mic_button_width(h)
        w = max(w, 92)
        x = right - w
        self.clay(x, y, w, h, h / 2, hx(TEXT) if on else self.ghost)
        fg = hx(DARK) if on else self.tc(0.88)
        tw = self.text_px(label, 13, bool(on))
        gx = x + (w - (18 + 8 + tw)) / 2          # icon + label sit in the middle of the button
        self.glyph("Mic", gx, y + h / 2 - 9, 18, fg)
        self.tx(gx + 26, y + h / 2, label, 13, fg, bool(on), "w")
        self.hit(x, y, w, h, self.voice_click)
        return x

    def voice_bar(self):
        """Top bar: spoken-reply switch, microphone button and what was just heard / answered."""
        mx = self.mic_button(1416, 6)
        sp = "Speak: " + ("On" if self.st["voice_reply"] else "Off")
        sw = self.text_px(sp, 12) + 36                 # same 18 px left and right
        self.pill(mx - 10 - sw, 6, sw, 32, sp, False, self.toggle_voice_reply, 12)
        vt = self.voice_text
        clip = lambda s, n: s if len(s) <= n else s[:n - 1] + "..."
        if vt and time.time() - vt["t"] < 9:
            txt = (f'"{clip(vt["heard"], 34)}"  >  ' if vt["heard"] else "") + clip(vt["reply"], 82)
            self.tx(300, 22, txt, 12, self.tc(0.9), anc="w")
        elif self.voice == "speak":
            self.tx(300, 22, 'Listening... try "focus for 25 minutes" or say "help"', 12, self.tc(0.6), anc="w")

    # ----- Limits -----
    def overall_dialog(self):
        cur = self.st["overall"] / 3600
        presets = (2, 3, 4, 5, 6, 8, 10, 12)
        apply = lambda h: self.set("overall", h * 3600)

        def other():
            self.open_modal("Daily limit for all apps", "Type the number of hours. For example 7.5 means 7 hours 30 minutes.",
                            f"{cur:g}", apply, "float", 0.5, 24)

        opts = [(self.hours_text(h), lambda h=h: apply(h), abs(cur - h) < 1e-9) for h in presets]
        opts.append(("Other...", other, all(abs(cur - h) > 1e-9 for h in presets)))
        self.open_choice("Daily limit for all apps", "How many hours a day do you want to allow yourself?", opts)

    def flip_limit(self, n):
        self.st["limits"][n]["on"] = not self.st["limits"][n]["on"]
        save_settings(self.st)

    def p_limits(self):
        ox, oy = 268, 60
        self.head("LIMITS", "Set daily boundaries for yourself and your apps")
        self.pill(ox + 1028, oy + 18.5, 120, 35, "+ Add limit", True, self.limit_dialog)
        A = self.agg([date.today().isoformat()])
        lim = self.st["overall"]
        self.card_(ox, oy + 92, 1148, 155)
        self.tx(ox + 25, oy + 117, "Overall daily limit", 16, b=True)
        self.tx(ox + 25, oy + 138, "Resets at midnight", 12, self.tc(0.6))
        self.tx(ox + 1123, oy + 112, fd(lim).replace(" 00m", ""), 44, b=True, sans=True, anc="ne")
        self.hit(ox + 1000, oy + 110, 130, 60, self.overall_dialog)
        self.bar(ox + 25, oy + 182, 1098, 14, A["active"] / lim if lim else 0, hx(self.acc))
        self.hover("tip", ox + 25, oy + 176, 1098, 26, 7, f"{A['active'] / lim * 100:.0f}% of today's limit" if lim else None)
        self.tx(ox + 25, oy + 208, f"{fd(A['active'])} used", 12, self.tc(0.6))
        self.tx(ox + 1123, oy + 208, f"{fd(max(0, lim - A['active']))} left", 12, self.tc(0.6), anc="ne")
        for i, (n, l) in enumerate(list(self.st["limits"].items())[:9]):
            x, y = ox + (i % 3) * 389.33, oy + 267 + (i // 3) * 148
            used = A["apps"].get(n, 0)
            frac = used / l["sec"] if l["sec"] else 0
            self.card_(x, y, 369.33, 128)
            self.icon(x + 21, y + 21, 36, n, PALETTE[i % 5] if i else hx(self.acc), 11)
            self.tx(x + 69, y + 22, n, 14, b=True, mw=270)
            self.tx(x + 69, y + 41, f"{fd(used)} of {fd(l['sec']).replace(' 00m', '')}", 12, self.tc(0.6))
            self.toggle(x + 308.33, y + 28, l["on"], lambda n=n: self.flip_limit(n))
            self.hover("tip", x + 21, y + 64, 327.33, 22, 4, f"{frac * 100:.0f}% of {n}'s limit")
            self.bar(x + 21, y + 71, 327.33, 8, frac, hx(self.acc) if frac < 1 else "#e06c5c")
            self.tx(x + 21, y + 93, "Limit reached" if frac >= 1 else f"{frac * 100:.0f}% used", 11, self.tc(0.6))
            self.tx(x + 348.33, y + 93, "Daily" if l["on"] else "Paused", 11, self.tc(0.6), anc="ne")
            self.hit(x, y, 250, 60, lambda n=n: self.limit_dialog(n))
        if not self.st["limits"]:
            self.tx(ox + 25, oy + 290, "No app limits yet. Click + Add limit, or Set limit on the Apps page.", 13, self.tc(0.6))

    # ----- Reports -----
    def p_reports(self):
        ox, oy = 268, 60
        ks = self.keys()
        d0, d1 = date.fromisoformat(ks[0]), date.fromisoformat(ks[-1])
        self.head("REPORTS", f"{'Your week' if not self.wk else self.WEEKS[self.wk]} at a glance, "
                             f"{d0.strftime('%b')} {d0.day} – "
                             f"{(d1.strftime('%b') + ' ') if d1.month != d0.month else ''}{d1.day}")
        self.pill(ox + 906, oy + 20.5, 121, 32, self.WEEKS[self.wk] + "  ›", bool(self.wk), self.next_week)
        self.pill(ox + 1037, oy + 19.5, 111, 33, "Export CSV", False, self.export)
        A, P = self.agg(ks), self.agg(self.keys(1))
        per = [get_day(self.data, k)["active"] if k in self.data else 0 for k in ks]
        have = [(v, k) for v, k in zip(per, ks) if v > 0]
        lo = min(have) if have else None
        nd = sum(1 for v in per if v > 0) or 1
        pper = [get_day(self.data, k)["active"] if k in self.data else 0 for k in self.keys(1)]
        pnd = sum(1 for v in pper if v > 0) or 1
        avg, pavg = A["active"] / nd, P["active"] / pnd
        prev = "last week" if not self.wk else "week before"
        stats = [("WEEKLY TOTAL", fd(A["active"]), self.delta(A["active"], P["active"], prev)),
                 ("DAILY AVERAGE", fd(avg), f"{round((avg - pavg) / 60):+d} min vs {prev}" if P["active"] else "no data yet"),
                 ("LIGHTEST DAY", date.fromisoformat(lo[1]).strftime("%a") if lo else "—", fd(lo[0]) if lo else "")]
        for i, (lab, val, sub) in enumerate(stats):
            x = ox + i * 389.33
            self.card_(x, oy + 92, 369.33, 130)
            self.tx(x + 19, oy + 111, lab, 11, self.tc(0.6), ls=1.1)
            self.tx(x + 19, oy + 130, val, 44, b=True, sans=True)
            self.tx(x + 19, oy + 189, sub, 12, hx(self.acc))

        self.card_(ox, oy + 242, 1148, 570)
        self.tx(ox + 25, oy + 267, "Daily screen time", 16, b=True)
        self.tx(ox + 1123, oy + 269, f"Goal {fd(self.st['overall']).replace(' 00m', '')}", 12, self.tc(0.6), anc="ne")
        top = max(per) if any(per) else 0
        scale, lim = max(top, 3600), self.st["overall"]
        by, maxh, step = oy + 242 + 510, 380, 1098 / 7
        if lim and lim <= scale:
            self.rr(ox + 25, by - lim / scale * maxh, 1098, 1, 0, self.tc(0.25))
        for i, (k, v) in enumerate(zip(ks, per)):
            x = ox + 25 + i * step
            h = max(4, v / scale * maxh) if v else 4
            self.column(x + 20, by - h, step - 40, h, 10, hx(self.acc) if v and v == top else self.tc(0.22), 4,
                        f"{date.fromisoformat(k).strftime('%a %d %b')} · {fd(v) if v else 'no activity'}", "daily",
                        (x + 8, by - maxh - 10, step - 16, maxh + 10), by - h - 22)  # tooltip sits above the value label
            self.tx(x + step / 2, by - h - 10, fd(v) if v else "0m", 12, self.tc(0.7), anc="s")
            self.tx(x + step / 2, by + 12, date.fromisoformat(k).strftime("%a"), 13, self.tc(0.7), anc="n")
            self.tx(x + step / 2, by + 32, date.fromisoformat(k).strftime("%d %b"), 11, self.tc(0.45), anc="n")

    # ----- Settings -----
    def export_to(self, path):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["date", "application", "seconds", "time", "window title", "row type"])
            for d in sorted(self.data):
                day = get_day(self.data, d)
                for a, s in sorted(day["apps"].items(), key=lambda kv: -kv[1]):
                    w.writerow([d, a, int(s), fd(s), "", "app total"])
                for a, tt in day["titles"].items():
                    for t, s in tt.items():
                        w.writerow([d, a, int(s), fd(s), t, "window title (part of the app total)"])

    def export(self):
        if self.app:
            self.app.export_dialog(self)

    def delete_history(self):
        self.open_modal("Delete history", "Remove all recorded activity? This can't be undone.",
                        cb=lambda _: (save({}), remove_backups()), kind="confirm", ok="Delete")

    def flip(self, key):
        if key == "startup":
            try:
                set_autostart(not self.st["startup"])
            except Exception as e:
                self.open_modal("ScreenTime", str(e), kind="info")
                return
        self.set(key, not self.st[key])

    LIVE_BOX = (268 + 584 - 3, 60 + 92 - 3, 564 + 6, 263 + 6)   # the Appearance card: redrawn alone while a slider moves

    def draw_appearance(self):
        rx, oy = 268 + 584, 60
        self.card_(rx, oy + 92, 564, 263)
        self.tx(rx + 25, oy + 117, "Appearance", 16, b=True)
        self.tx(rx + 539, oy + 119, "applies as you drag", 11, self.tc(0.5), anc="ne")
        self.glass_preview(rx + 25, oy + 146, 514, 66)
        self.slider("transparency", "Transparency", rx + 25, oy + 228, 514)
        self.slider("blur", "Blur", rx + 25, oy + 290, 514)

    def slider(self, key, label, x, y, w):
        """A glass slider. Moving it only changes the number in memory: the file is saved when you let go."""
        v = max(0.0, min(1.0, self.st.get(key, 0.5)))
        self.tx(x, y, label, 13, self.tc(0.85))
        self.tx(x + w, y, f"{round(v * 100)}%", 13, hx(TEXT), True, "ne")
        cy, c = y + 36, x + 12 + v * (w - 24)
        self.clay(x, cy - 5, w, 10, 5, (255, 255, 255, 46), False, True)
        self.clay(x, cy - 5, max(10, c - x + 2), 10, 5, hx(TEXT), False)
        self.oval(c - 15, cy - 15, 30, 30, (0, 0, 0, 34))            # soft shadow ring under the knob
        self.clay(c - 12, cy - 12, 24, 24, 12, hx(TEXT), False)
        self.oval(c - 4, cy - 4, 8, 8, (30, 42, 36, 70))
        self.hit(x, cy - 18, w, 36, lambda: self.slide(key, x + 12, w - 24))

    def slide(self, key, x0, w):
        """Follow the mouse: the value is the mouse position along the track (kept even if the mouse leaves the bar)."""
        self.grab = (key, x0, w)
        v = max(0.0, min(1.0, (self.mx - x0) / w))
        self.st[key] = v
        self.live = key

    def glass_preview(self, x, y, w, h):
        """A small scene behind a glass pane that shows the current Transparency and Blur straight away."""
        k = self.k
        x0, y0, pw, ph = round(self.X(x)), round(self.Y(y)), round(w * k), round(h * k)
        gx, gy, r = round(x * k), round(y * k), round(16 * k)
        scene = self.bg.crop((gx, gy, gx + pw, gy + ph)).convert("RGB")
        sd = ImageDraw.Draw(scene)
        for fx, fr, col in ((0.10, 0.40, self.acc), (0.46, 0.30, (242, 246, 239)), (0.74, 0.38, (120, 190, 200)),
                            (0.94, 0.26, self.acc)):
            cx, cy2, rad = pw * fx, ph * 0.5, ph * fr
            sd.ellipse([cx - rad, cy2 - rad, cx + rad, cy2 + rad], fill=tuple(int(v) for v in col[:3]))
        for i in range(3):                      # thin bright bars: their edges show the blur clearly
            bx = pw * (0.40 + i * 0.22)
            sd.rectangle([bx, 0, bx + 3 * k, ph], fill=(255, 255, 255))
        pad, pane_x = round(8 * k), int(pw * 0.30)
        pww, phh = pw - pane_x - pad, ph - 2 * pad
        blurred = blur_like_safevault(scene, blur_amount(self.st)).resize((pw, ph), RESAMPLE)
        body, ov = glass_sprite(pww, phh, round(11 * k), k, tint_strength(self.st))
        out = scene.copy()
        out.paste(blurred.crop((pane_x, pad, pane_x + pww, pad + phh)), (pane_x, pad), body)
        out.paste(ov, (pane_x, pad), ov)
        ImageDraw.Draw(out).text((pane_x + pww / 2, ph / 2), "Glass preview", font=self.font(True, 13, True),
                                 fill=(*TEXT, 255), anchor="mm")
        self.im.paste(out, (x0, y0), rmask(pw, ph, r))
        edge = Image.new("RGBA", (pw, ph), (255, 255, 255, 0))
        edge.putalpha(_scaled(rim(pw, ph, r, max(1, round(k))), 70 / 255))
        self.im.paste(edge, (x0, y0), edge)

    def p_settings(self):
        ox, oy = 268, 60
        self.head("SETTINGS", "Make the app work your way")
        self.profile_card(ox + 584, 58)
        groups = [(0, 92, "General", [("Launch at startup", f"Start tracking when {OS_NAME} starts", "startup"),
                                      ("Start minimized", "Open the window minimized to the taskbar" if SYSTEM != "Darwin" else "Open the window minimized to the Dock", "minimized"),
                                      ("Daily summary", "Notify me with a recap at 9:00 PM", "summary")]),
                  (0, 364, "Tracking & privacy", [("Pause tracking", "Temporarily stop recording activity", "paused"),
                                                  ("Track window titles", "Record titles, not just app names", "titles"),
                                                  ("Idle detection", "Ignore time when you are away", "idle")])]
        for gx, gy, title, items in groups:
            self.card_(ox + gx, oy + gy, 564, 252)
            self.tx(ox + gx + 25, oy + gy + 25, title, 16, b=True)
            self.rr(ox + gx + 25, oy + gy + 48, 514, 1, 0, self.tc(0.15))
            for i, (lab, sub, key) in enumerate(items):
                y = oy + gy + 53 + i * 61
                self.tx(ox + gx + 25, y + 18, lab, 14, b=True, anc="w")
                self.tx(ox + gx + 25, y + 38, sub, 11, self.tc(0.55), anc="w")
                self.toggle(ox + gx + 499, y + 15, self.st[key], lambda k=key: self.flip(k))
                if i < 2:
                    self.rr(ox + gx + 25, y + 56, 514, 1, 0, self.tc(0.15))
        rx = ox + 584
        self.draw_appearance()
        self.card_(rx, oy + 375, 564, 209)
        self.tx(rx + 25, oy + 400, "Data", 16, b=True)
        self.rr(rx + 25, oy + 431, 514, 1, 0, self.tc(0.15))
        for i, (lab, sub, btn, cb) in enumerate((("Export usage data", "Download your history as CSV", "Export CSV", self.export),
                                                 ("Delete history", "Remove all recorded activity", "Delete", self.delete_history))):
            y = oy + 444 + i * 70
            self.tx(rx + 25, y + 15, lab, 14, b=True, anc="w")
            self.tx(rx + 25, y + 35, sub, 11, self.tc(0.55), anc="w")
            w = 111 if i == 0 else 80
            self.pill(rx + 539 - w, y + 6, w, 33, btn, False, cb)
        self.card_(ox, oy + 638, 1148, 186)
        self.tx(ox + 25, oy + 663, "Wallpaper", 16, b=True)
        self.pill(ox + 1123 - 136, oy + 650, 136, 30, "Choose photo...", False, self.choose_photo, 12)
        names = list(THEMES)
        step = 1098 / len(names)
        for i, n in enumerate(names):
            x, y, w, on = ox + 25 + i * step, oy + 696, step - 12, n == self.st["theme"]
            if n == "Custom" and not self.has_photo():  # nothing chosen yet: an "add" tile
                self.clay(x, y, w, 84, 8, FIELD, False, True)
                self.rr(x + w / 2 - 9, y + 40, 18, 3, 1.5, self.tc(0.75))
                self.rr(x + w / 2 - 1.5, y + 32.5, 3, 18, 1.5, self.tc(0.75))
            else:
                self.thumb(n, x, y, w, 84, 8)
            if on:
                self.rr(x, y, w, 84, 8, "", hx(TEXT), 2)
            self.tx(x, y + 92, "My photo" if n == "Custom" else n, 11, hx(TEXT) if on else self.tc(0.6), on)
            self.hit(x, y, w, 106, lambda n=n: self.pick_theme(n))


# ---------------- motion: smooth animations built from finished frames ----------------
# Drawing a whole screen takes ~100 ms, too slow to redraw 60 times a second. So each animation
# draws the new screen once (plus an "empty charts" copy) and then mixes those finished images
# frame by frame: crops, fades, masks. That's only a few ms per frame.
def clamp01(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def ease_out(t):  # fast start, soft landing
    return 1 - (1 - clamp01(t)) ** 3


def ease_out4(t):
    return 1 - (1 - clamp01(t)) ** 4


def ease_io(t):  # soft start and soft landing
    t = clamp01(t)
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def ease_back(t, c=1.5):  # lands with a tiny overshoot (toggle knobs, dialogs)
    t = clamp01(t)
    return 1 + (c + 1) * (t - 1) ** 3 + c * (t - 1) ** 2


SIDEBAR = (20, 56, 228, 884)  # region of the menu card, design units


class Motion:
    """Timings and curves taken from SafeVault."""
    # Short on purpose: every frame costs the CPU something, so a transition that settles in ~0.4 s is both lighter
    # and feels quicker than one that drifts for a second.
    OPEN = (380, 420, 150, 20)  # first open: fade ms, slide ms, last card's delay, rise
    PAGE = (240, 290, 80, 16)  # page change
    CLEAR = 110  # the old page fades out this fast
    GROW = 440  # bars, columns and rings filling up
    MENU = 280  # sidebar highlight sliding to the new page
    FADE = 240  # any other change on the same page
    TOGGLE = 320  # toggle knob slide
    VIEW = 260  # Day/Week/Month, report week, app filter
    THEME = 420  # background theme change
    MODAL_IN, MODAL_OUT = 300, 150
    SHAKE = (-14, 12, -9, 6, -3, 0)  # wrong input: 55 ms per step

    def __init__(self, ui):
        self.ui, self.under = ui, None
        self._menu, self._menu_key = None, None

    # ----- small geometry helpers (design units -> pixels) -----
    def box(self, x, y, w, h, pad=1):
        S = self.ui.S
        W, H = self.ui.W, self.ui.H
        return (max(0, int(x * S) - pad), max(0, int(y * S) - pad),
                min(W, int(math.ceil((x + w) * S)) + pad), min(H, int(math.ceil((y + h) * S)) + pad))

    @staticmethod
    def blank(size):
        return Image.new("L", size, 0)

    def build(self, kind, old, old_page, old_info, new, info, zero=None, prep=None):
        """Returns (duration_ms, frame_fn) or None for 'just show it'."""
        if kind == "enter":
            return self.enter(old, old_page, new, info, zero, prep)
        if old is None or old.size != new.size:
            return None
        if kind == "shake" and info["modal_box"] and self.under is not None and self.under.size == new.size:
            return self.shake(new, info["modal_box"])
        if kind == "view":
            return self.view(old, new, info)
        if kind == "theme":
            return self.theme(old, new)
        if kind == "modal_in" and info["modal_box"]:
            return self.modal(old, new, info["modal_box"], True)
        if kind == "modal_out" and old_info and old_info["modal_box"]:
            return self.modal(new, old, old_info["modal_box"], False)
        return self.fade(old, new, old_info, info)

    # ----- growing bars / columns / rings -----
    def prep_grows(self, new, specs, blocks):
        """[(box, crop of the finished chart, index of the card it sits in or -1, mask maker)]"""
        S, out, rings = self.ui.S, [], {}

        def block_of(cx, cy):
            for i, (x, y, w, h) in enumerate(blocks):
                if x <= cx <= x + w and y <= cy <= y + h:
                    return i
            return -1

        for g in specs:
            if g[0] == "ring":
                _, x, y, d, w, ext = g
                r = rings.setdefault((x, y, d), [w, 0])
                r[1] = max(r[1], ext)
                continue
            kind, x, y, w, h, rad = g
            b = self.box(x, y, w, h)
            out.append((b, new.crop(b), block_of(x + w / 2, y + h / 2),
                        self.bar_mask(kind, b, x * S, y * S, w * S, h * S, rad * S)))
        for (x, y, d), (w, ext) in rings.items():
            b = self.box(x, y, d, d, 2)
            out.append((b, new.crop(b), block_of(x + d / 2, y + d / 2),
                        self.ring_mask(b, x * S, y * S, d * S, w * S, ext)))
        return out

    @staticmethod
    def bar_mask(kind, b, x, y, w, h, r, q=4):
        bw, bh = b[2] - b[0], b[3] - b[1]
        L, T = (x - b[0]) * q, (y - b[1]) * q

        def make(e):
            m = Image.new("L", (bw * q, bh * q), 0)
            g = ImageDraw.Draw(m)
            if kind == "h":
                ww = w * e * q
                if ww >= 1:
                    g.rounded_rectangle([L, T, L + ww, T + h * q], radius=min(r * q, ww / 2, h * q / 2), fill=255)
            else:
                hh = h * e * q
                if hh >= 1:
                    g.rounded_rectangle([L, T + h * q - hh, L + w * q, T + h * q], radius=min(r * q, hh / 2, w * q / 2),
                                        fill=255)
            return m.reduce(q)
        return make

    @staticmethod
    def ring_mask(b, x, y, d, w, ext, q=2):
        bw, bh = b[2] - b[0], b[3] - b[1]
        L, T = (x - b[0]) * q, (y - b[1]) * q
        rad = d / 2 - w / 2  # stroke centre line
        cap = math.degrees((w / 2) / max(1, rad))
        cx, cy = L + d * q / 2, T + d * q / 2

        def make(e):
            m = Image.new("L", (bw * q, bh * q), 0)
            g = ImageDraw.Draw(m)
            sweep = ext * e
            if sweep + 2 * cap >= 360:
                g.ellipse([L, T, L + d * q, T + d * q], fill=255)
            else:
                g.pieslice([L, T, L + d * q, T + d * q], 270 - cap, 270 + sweep, fill=255)
                a = math.radians(270 + sweep)  # round leading edge
                px, py, rr = cx + rad * q * math.cos(a), cy + rad * q * math.sin(a), w * q / 2 + q
                g.ellipse([px - rr, py - rr, px + rr, py + rr], fill=255)
            return m.reduce(q)
        return make

    # ----- page change: menu highlight slides, cards rise in one after another, charts fill -----
    def enter_prep(self, new, info, zero):
        """Everything about the incoming page that does not depend on the page we are leaving. It is made ahead of
        time while the window is idle, so a click starts moving at once instead of after a pause."""
        ui, S = self.ui, self.ui.S
        W, H = new.size
        cx0, cy0 = int(256 * S), int(44 * S)
        base = ui.bg_small().copy()
        base.paste(new.crop((0, 0, W, cy0)), (0, 0))
        base.paste(new.crop((0, cy0, cx0, H)), (0, cy0))
        blocks = sorted(info["blocks"], key=lambda b: (round(b[1] / 30), b[0]))
        boxes = [self.box(*b, pad=0) for b in blocks]
        rest = self.blank(new.size)
        g = ImageDraw.Draw(rest)
        g.rectangle([cx0, cy0, W, H], fill=255)
        for b in boxes:
            g.rectangle([b[0], b[1], b[2] - 1, b[3] - 1], fill=0)
        loose = ImageChops.difference(base, new).convert("L").point(lambda v: 255 if v else 0)
        loose = ImageChops.multiply(loose, rest).getbbox()  # things drawn outside every card, if any
        grows = self.prep_grows(new, info["grows"], blocks) if info["grows"] else []
        return {"new": new, "zero": zero, "base": base, "blocks": blocks, "boxes": boxes, "rest": rest,
                "loose": loose, "grows": grows, "area": (cx0, cy0, W, H)}

    def menu_assets(self):
        """The sidebar with no highlight, and where its labels are. The same for every page change, so it is
        drawn once and kept until something it shows (theme, tracker state...) changes."""
        ui = self.ui
        key = (id(ui.bg), ui.bg_theme, ui.SS, ui.S, ui.look(), tracker_alive())
        if self._menu_key != key:
            off = ui.render_region(*SIDEBAR, lambda: ui.sidebar("none"))
            on = ui.render_region(*SIDEBAR, lambda: ui.sidebar("all"))
            # where the labels and icons are: the difference between light and dark text (no pill in either picture)
            txt = ImageChops.difference(off[0], on[0]).convert("L").point(lambda v: min(255, int(v * 1.45)))
            self._menu, self._menu_key = (off, txt), key
        return self._menu

    def enter(self, old, old_page, new, info, zero=None, prep=None):
        ui, S = self.ui, self.ui.S
        if prep is None or prep["new"] is not new:
            if zero is None:
                zero = ui.render_zero() if info["grows"] else new  # the empty-chart picture is only needed if charts grow
            prep = self.enter_prep(new, info, zero)
        W, H = new.size
        area, base, rest, loose = prep["area"], prep["base"], prep["rest"], prep["loose"]
        blocks, boxes, zero = prep["blocks"], prep["boxes"], prep["zero"]
        menu = None
        if old is not None and old_page in ui.NAV and old_page != ui.page:
            off, txt = self.menu_assets()
            menu = (off, txt, 96 + 46 * ui.NAV.index(old_page), 96 + 46 * ui.NAV.index(ui.page))
        fade_ms, slide_ms, spread, lift = self.PAGE if old is not None else self.OPEN
        step = min(spread / 2, spread / max(1, len(blocks) - 1))
        delays = [i * step for i in range(len(blocks))]
        base_delay = 60
        grows = [(b, crop, base_delay + (delays[i] if i >= 0 else 0), make) for b, crop, i, make in prep["grows"]]
        dur = max([d + slide_ms for d in delays] + [gr[2] + self.GROW for gr in grows] + [slide_ms]
                  + ([self.MENU] if menu else []))
        dur = min(900, dur)
        rise = lift * S

        # One canvas is kept for the whole transition and only the parts that move are redrawn on it. Rebuilding
        # the full window for every frame (and sending all of it to Tk) is what made the transition heavy.
        base_area = base.crop(area)
        old_area = old.crop(area) if old is not None else None
        canvas = (old if old is not None else base).copy()
        content = zero.copy() if grows else new  # charts grow on this picture
        state = {"first": True, "cleared": False, "loose": False, "cards": set(), "grown": set(), "menu": False,
                 "prev": {}, "mband": None}
        sb = self.box(*SIDEBAR[:2], SIDEBAR[2], SIDEBAR[3])

        def frame(t):
            dirty = []
            moved = []  # growing charts that changed in this frame
            for n, (b, crop, d, make) in enumerate(grows):
                e = ease_out4((t - d) / self.GROW)
                if n in state["grown"] or e <= 0:
                    continue
                if e > 0.995:
                    state["grown"].add(n)
                    content.paste(crop, b[:2])
                else:
                    content.paste(crop, b[:2], make(e))
                moved.append(b)
            if old is not None and t < self.CLEAR:  # old page clears out quickly
                canvas.paste(Image.blend(base_area, old_area, 1 - ease_out(t / self.CLEAR)), area[:2])
                dirty.append(area)
            elif not state["cleared"]:
                state["cleared"] = True
                canvas.paste(base_area, area[:2])
                dirty.append(area)
            if loose and not state["loose"]:
                a = ease_out(t / fade_ms)
                if a > 0:
                    mask = rest.crop(loose)
                    under = base.crop(loose)
                    top = new.crop(loose)
                    canvas.paste(Image.blend(under, top, a) if a < 1 else top, loose[:2], mask)
                    state["loose"] = a >= 1
                    dirty.append(loose)
            for n, (b, d) in enumerate(zip(boxes, delays)):
                if n in state["cards"]:
                    for m in moved:  # the card has landed: only its charts still change
                        x0, y0, x1, y1 = max(m[0], b[0]), max(m[1], b[1]), min(m[2], b[2]), min(m[3], b[3])
                        if x1 > x0 and y1 > y0:
                            canvas.paste(content.crop((x0, y0, x1, y1)), (x0, y0))
                            dirty.append((x0, y0, x1, y1))
                    continue
                e = ease_out((t - d) / slide_ms)
                if e <= 0:
                    continue
                hc = b[3] - b[1]
                landed = e >= 0.995
                ty = b[1] if landed else b[1] + int(round((1 - e) * rise))
                bottom, was = ty + hc, state["prev"].get(n)
                if was is not None and was > bottom:
                    # the card moved up: only the strip it just left needs the background put back (not the whole card)
                    strip = (b[0], max(bottom, b[1]), b[2], min(H, was))
                    if strip[3] > strip[1]:
                        canvas.paste(base.crop(strip), strip[:2])
                        if loose:  # text sitting just under a card must not be wiped by that strip
                            la = ease_out(t / fade_ms)
                            if la > 0:
                                seg = new.crop(strip) if la >= 1 else Image.blend(base.crop(strip), new.crop(strip), la)
                                canvas.paste(seg, strip[:2], rest.crop(strip))
                crop = content.crop(b)
                alpha = ease_out((t - d) / fade_ms)
                if not landed and alpha < 0.999:
                    crop = Image.blend(base.crop((b[0], ty, b[2], ty + hc)), crop, alpha)
                canvas.paste(crop, (b[0], ty))
                state["prev"][n] = bottom
                if landed:
                    state["cards"].add(n)
                dirty.append((b[0], max(0, ty), b[2], min(H, max(bottom, was or bottom))))
            if menu and not state["menu"]:
                if t >= self.MENU:  # arrived: put the real sidebar back, so nothing jumps when the animation ends
                    canvas.paste(new.crop(sb), sb[:2])
                    state["menu"] = True
                    dirty.append(sb)
                else:
                    dirty.append(self.menu_frame(canvas, menu, ease_io(t / self.MENU), state))
            frame.dirty = None if state["first"] else [d for d in dirty if d and d[2] > d[0] and d[3] > d[1]]  # None = whole window
            state["first"] = False
            return canvas
        return dur, frame

    def menu_frame(self, out, menu, e, state):
        """Sidebar highlight sliding from the old item to the new one. The clay pill (with its shadow) is built at the
        same size and in the same way as the real one, then the dark label text is cut out inside it.
        Only the few rows the pill covers are redrawn (the whole sidebar at 2x was the heaviest part of a page change).
        Returns the rectangle that changed."""
        ui = self.ui
        S, SS, k = ui.S, ui.SS, ui.k
        (off, fx, fy), txt, yo, yn = menu
        w, h, r = round(186 * k), round(40 * k), round(14 * k)
        col = ui.col(hx(TEXT))
        spr, m, body = _cached(("clay", w, h, r, col, True, False, round(k * 100)),
                               lambda: clay_sprite(w, h, r, col, True, k))
        y = yo + (yn - yo) * e
        px, py = round(41 * k) - fx * SS, round(y * k) - fy * SS  # pill position inside the sidebar picture (2x scale)
        W1, H1 = off.size
        top = py - m
        y0, y1 = max(0, top // SS), min(H1, -(-(top + spr.size[1]) // SS))  # rows (1x) the pill touches
        if y1 <= y0:
            return None
        prev = state["mband"]
        ry0, ry1 = (0, H1) if prev is None else (min(prev[0], y0), max(prev[1], y1))
        out.paste(off.crop((0, ry0, W1, ry1)), (fx, fy + ry0))  # plain sidebar back where the pill was and will be
        lay = Image.new("RGBA", (W1 * SS, (y1 - y0) * SS), (0, 0, 0, 0))
        ox, oy, s = max(0, px - m), top - y0 * SS, spr
        if oy < 0:
            s, oy = spr.crop((0, -oy, spr.size[0], spr.size[1])), 0
        lay.alpha_composite(s, (ox, oy))
        win = Image.new("L", lay.size, 0)
        win.paste(body, (px, py - y0 * SS))
        lay, win = lay.reduce(SS), win.reduce(SS)
        band = out.crop((fx, fy + y0, fx + W1, fy + y1)).convert("RGBA")
        band.alpha_composite(lay)
        band = band.convert("RGB")
        band.paste(Image.new("RGB", band.size, DARK), (0, 0), ImageChops.multiply(txt.crop((0, y0, W1, y1)), win))
        out.paste(band, (fx, fy + y0))
        state["mband"] = (y0, y1)
        return (fx, fy + ry0, fx + W1, fy + ry1)

    # ----- same page, different data (Day/Week/Month, report week, app filter) -----
    def view(self, old, new, info):
        """A plain cross-fade of the part that changed. (The bars used to grow again here, which meant drawing the
        whole page a second time before the first frame; a fade needs nothing extra and starts at once.)"""
        box = ImageChops.difference(old, new).getbbox()
        if not box:
            return None
        a, b = old.crop(box), new.crop(box)
        canvas = old.copy()

        def frame(t):
            canvas.paste(Image.blend(a, b, ease_out(t / self.VIEW)), box[:2])
            return canvas
        frame.dirty = [box]
        return self.VIEW, frame

    def theme(self, old, new):
        return self.THEME, lambda t: Image.blend(old, new, ease_io(t / self.THEME))

    # ----- small change on the same page: soft cross-fade, toggles slide -----
    def fade(self, old, new, old_info, info):
        diff = ImageChops.difference(old, new).getbbox()
        if not diff:
            return None
        a, b = old.crop(diff), new.crop(diff)
        was = {(x, y): on for x, y, on in (old_info or {}).get("toggles", [])}
        knobs = [self.prep_toggle(old, new, x, y, on) for x, y, on in info["toggles"]
                 if (x, y) in was and was[(x, y)] != on]
        dur = self.TOGGLE if knobs else self.FADE

        def frame(t):
            out = new.copy()
            e = ease_out(t / self.FADE)
            if e < 1:
                out.paste(Image.blend(a, b, e), diff[:2])
            for kn in knobs:
                self.toggle_frame(out, kn, t)
            return out
        return dur, frame

    def prep_toggle(self, old, new, x, y, turning_on):
        on_img, off_img = (new, old) if turning_on else (old, new)
        b = self.box(x - 1, y - 1, 42, 24)
        off_c = self.erase_knob(off_img.crop(b), b, x + 11, y + 11, (x + 31, y + 11))
        on_c = self.erase_knob(on_img.crop(b), b, x + 29, y + 11, (x + 9, y + 11))
        return b, off_c, on_c, x, y, turning_on

    def erase_knob(self, crop, b, cx, cy, sample, q=4):
        """Paint over the knob with the track itself (a 1px-wide slice of the empty end, stretched), so the track's
        gradient survives and the knob can be redrawn anywhere."""
        S = self.ui.S
        sx = min(crop.size[0] - 1, max(0, int(sample[0] * S) - b[0]))
        strip = crop.crop((sx, 0, sx + 1, crop.size[1])).resize(crop.size, getattr(Image, "Resampling", Image).NEAREST)
        X, Y, r = (cx * S - b[0]) * q, (cy * S - b[1]) * q, 9.6 * S * q
        m = Image.new("L", (crop.size[0] * q, crop.size[1] * q), 0)
        ImageDraw.Draw(m).ellipse([X - r, Y - r, X + r, Y + r], fill=255)
        out = crop.copy()
        out.paste(strip, (0, 0), m.reduce(q))
        return out.convert("RGB")

    def knob_sprite(self, q):
        S = self.ui.S
        n = max(4, round(16 * S * q))
        return _cached(("knob", n), lambda: clay_sprite(n, n, n // 2, KNOB + (255,), False, S * q)[0])

    def toggle_frame(self, out, kn, t, q=4):
        S = self.ui.S
        b, off_c, on_c, x, y, turning_on = kn
        p = ease_back(t / self.TOGGLE)
        f = p if turning_on else 1 - p  # 0 = off position, 1 = on position (may overshoot slightly)
        fc = clamp01(f)
        track = Image.blend(off_c, on_c, fc).convert("RGBA")
        spr = self.knob_sprite(q)
        layer = Image.new("RGBA", (track.size[0] * q, track.size[1] * q), (0, 0, 0, 0))
        X, Y = ((x + 11 + 18 * f) * S - b[0]) * q - spr.size[0] / 2, ((y + 11) * S - b[1]) * q - spr.size[1] / 2
        layer.alpha_composite(spr, (max(0, int(round(X))), max(0, int(round(Y)))))
        track.alpha_composite(layer.reduce(q))
        out.paste(track.convert("RGB"), b[:2])

    # ----- dialogs: rise with a soft overshoot while fading in, sink while fading out (no dimming) -----
    def modal(self, page, dlg_img, mb, opening):
        S = self.ui.S
        b = self.box(*mb, pad=0)
        dlg = dlg_img.crop(b)
        around = dlg_img.copy()  # the finished picture without the box itself: just the dialog's shadow
        around.paste(page.crop(b), b[:2])
        w, h = dlg.size
        corner = rmask(w, h, 26 * S)
        dur = self.MODAL_IN if opening else self.MODAL_OUT
        if opening:
            self.under = page
        # Only one rectangle ever changes (the dialog, its shadow and the room it moves through), so only that is
        # blended and sent to the screen. Blending the whole window every frame was wasted work.
        W, H = page.size
        sh = ImageChops.difference(page, around).getbbox() or b
        pad = int(40 * S)
        zone = (max(0, min(sh[0], b[0])), max(0, min(sh[1], b[1] - pad)),
                min(W, max(sh[2], b[2])), min(H, max(sh[3], b[3] + pad)))
        pz, az = page.crop(zone), around.crop(zone)
        canvas = page.copy()

        def frame(t):
            p = clamp01(t / dur)
            if opening:
                alpha = clamp01(t / (dur * 0.75))
                dy = 28 * S * (1 - ease_back(p, 1.70158))
            else:
                alpha, dy = 1 - p, 18 * S * p ** 3
            out = Image.blend(pz, az, alpha)
            at = (b[0] - zone[0], b[1] - zone[1] + int(round(dy)))
            reg = out.crop((at[0], at[1], at[0] + w, at[1] + h))
            out.paste(Image.blend(reg, dlg, alpha), at, corner)
            canvas.paste(out, zone[:2])
            return canvas
        frame.dirty = [zone]
        return dur, frame

    def shake(self, new, mb):
        S = self.ui.S
        b = self.box(*mb, pad=0)
        dlg, corner = new.crop(b), rmask(b[2] - b[0], b[3] - b[1], 26 * S)
        clean = new.copy()
        clean.paste(self.under.crop(b), b[:2])

        def frame(t):
            i = min(len(self.SHAKE) - 1, int(t // 55))
            a, z = (0 if i == 0 else self.SHAKE[i - 1]), self.SHAKE[i]
            dx = a + (z - a) * (1 - math.cos(math.pi * clamp01(t / 55 - i))) / 2
            out = clean.copy()
            out.paste(dlg, (b[0] + int(round(dx * S)), b[1]), corner)
            return out
        return 55 * len(self.SHAKE), frame


class Hover:
    """Mouse-over effects, faded in and out over 200 ms (longer felt like the window was lagging behind the mouse).
    Like Motion, it never redraws the page: it lays small pre-drawn layers (glow, dimming, tooltip) on top of the
    finished frame."""
    FADE = 200
    GLOW, ROW, CARD_LINE, CARD_FILL, DIM, LIFT = 30, 26, 80, 12, 150, 46  # alpha values (0-255)

    def __init__(self, ui):
        self.ui, self.state, self.cache, self.last = ui, {}, {}, time.perf_counter()

    # ----- what is under the mouse -----
    def find(self, info, hits, pos):
        out = {}
        if not pos or not info:
            return out
        x, y = pos
        inside = lambda r: r[0] <= x <= r[0] + r[2] and r[1] <= y <= r[1] + r[3]
        cards = [c for c in info["cards"] if inside(c)]
        if cards:
            c = min(cards, key=lambda c: c[2] * c[3])
            out[("card", c[:4])] = {"kind": "card", "rect": c[:4], "r": c[4]}
        seen = set()
        for h in info["hovers"]:
            if h["kind"] not in seen and inside(h["rect"]):
                seen.add(h["kind"])
                out[(h["kind"], h["rect"])] = h
        for hx0, hy0, w, h, fn in reversed(hits):
            if inside((hx0, hy0, w, h)):
                out[("hit", (hx0, hy0, w, h))] = {"kind": "hit", "rect": (hx0, hy0, w, h), "r": h / 2 if h <= 48 else 12}
                break
        return out

    def clickable(self, targets):
        return any(k[0] in ("hit",) for k in targets)

    # ----- fading in/out -----
    def update(self, targets):
        for k, spec in targets.items():
            st = self.state.setdefault(k, {"p": 0.0, "dir": 1, "spec": spec})
            st["dir"], st["spec"] = 1, spec
        for k, st in self.state.items():
            if k not in targets:
                st["dir"] = -1

    def reset(self, targets):
        """New frame: geometry may have changed. Keep the glow on things still under the mouse, drop the rest."""
        self.cache = {}
        self.state = {k: v for k, v in self.state.items() if k in targets and v["dir"] > 0}
        self.update(targets)

    def touch(self):
        self.last = time.perf_counter()

    def step(self):
        now = time.perf_counter()
        dt, self.last = (now - self.last) * 1000, now
        busy = False
        for k in list(self.state):
            st = self.state[k]
            st["p"] = clamp01(st["p"] + st["dir"] * dt / self.FADE)
            if st["p"] <= 0 and st["dir"] < 0:
                del self.state[k]
            elif 0 < st["p"] < 1 or (st["dir"] > 0 and st["p"] < 1):
                busy = True
        return busy

    def busy(self):
        return any((st["dir"] > 0 and st["p"] < 1) or (st["dir"] < 0 and st["p"] > 0) for st in self.state.values())

    # ----- drawing -----
    def box(self, x, y, w, h, pad=2):
        S, W, H = self.ui.S, self.ui.W, self.ui.H
        return (max(0, int(x * S) - pad), max(0, int(y * S) - pad),
                min(W, int(math.ceil((x + w) * S)) + pad), min(H, int(math.ceil((y + h) * S)) + pad))

    def layer(self, box, shapes, q=3):
        """shapes: [(x, y, w, h, r, fill, outline)] in design units -> an RGBA layer covering box."""
        S = self.ui.S
        L = Image.new("RGBA", ((box[2] - box[0]) * q, (box[3] - box[1]) * q), (0, 0, 0, 0))
        g = ImageDraw.Draw(L)
        for x, y, w, h, r, fill, line in shapes:
            X0, Y0 = (x * S - box[0]) * q, (y * S - box[1]) * q
            X1, Y1 = X0 + w * S * q - 1, Y0 + h * S * q - 1
            if X1 > X0 and Y1 > Y0:
                g.rounded_rectangle([X0, Y0, X1, Y1], radius=max(0, min(r * S * q, (X1 - X0) / 2, (Y1 - Y0) / 2)),
                                    fill=fill, outline=line, width=max(1, round(S * q)))
        return L.reduce(q)

    def tooltip(self, text, cx, top, q=3):
        """A small light label with an arrow, centred above (cx, top). Returns (left, top, layer) in pixels."""
        S, W = self.ui.S, self.ui.W
        f = load_font(True, 12 * S * q, True)
        tw = f.getlength(text) / q
        w, h, arrow = tw + 22 * S, 28 * S, 6 * S
        left = min(max(8 * S, cx * S - w / 2), W - 8 * S - w)
        y = top * S - 8 * S - h - arrow
        below = y < 48 * S
        if below:
            y = top * S + 8 * S + arrow
        L = Image.new("RGBA", (int((w + 2) * q), int((h + arrow + 2) * q)), (0, 0, 0, 0))
        g = ImageDraw.Draw(L)
        by = arrow * q if below else 0
        g.rounded_rectangle([0, by, w * q, by + h * q], radius=8 * S * q, fill=TEXT + (255,))
        ax = (cx * S - left) * q
        ax = min(max(ax, 12 * S * q), w * q - 12 * S * q)
        if below:
            g.polygon([(ax - arrow * q, arrow * q + 1), (ax + arrow * q, arrow * q + 1), (ax, 0)], fill=TEXT + (255,))
        else:
            g.polygon([(ax - arrow * q, h * q - 1), (ax + arrow * q, h * q - 1), (ax, (h + arrow) * q)], fill=TEXT + (255,))
        g.text((w * q / 2, by + h * q / 2), text, font=f, fill=DARK + (255,), anchor="mm")
        L = L.reduce(q)
        return int(left), int(y - (arrow if below else 0)), L

    def pieces(self, key, spec, info):
        """[(left_px, top_px, rgba_layer, rise_px)] for one hover target, cached."""
        if key in self.cache:
            return self.cache[key]
        S, kind, out = self.ui.S, spec["kind"], []
        x, y, w, h = spec["rect"]
        if kind == "card":
            b = self.box(x, y, w, h)
            out.append((b[0], b[1], self.layer(b, [(x, y, w, h, spec["r"], TEXT + (self.CARD_FILL,),
                                                    TEXT + (self.CARD_LINE,))], q=2), 0))
        elif kind in ("hit", "row"):
            b = self.box(x, y, w, h)
            out.append((b[0], b[1], self.layer(b, [(x, y, w, h, spec["r"], TEXT + (self.GLOW if kind == "hit" else
                                                                                   self.ROW,), None)]), 0))
        elif kind == "col":
            group = [hv for hv in info["hovers"] if hv["kind"] == "col" and hv["group"] == spec["group"]]
            xs = [hv["shape"] for hv in group]
            gx0, gy0 = min(s[0] for s in xs), min(s[1] for s in xs)
            gx1, gy1 = max(s[0] + s[2] for s in xs), max(s[1] + s[3] for s in xs)
            b = self.box(gx0, gy0, gx1 - gx0, gy1 - gy0)
            dim = tuple(info["base"]) + (self.DIM,)
            shapes = [s + (spec["r"], (TEXT + (self.LIFT,)) if s == spec["shape"] else dim, None) for s in xs]
            out.append((b[0], b[1], self.layer(b, shapes), 0))
        if spec.get("tip"):
            sx, sy, sw, sh = spec["shape"]
            out.append(self.tooltip(spec["tip"], sx + sw / 2, spec.get("tip_y", sy)) + (5 * S,))
        self.cache[key] = out
        return out

    def compose(self, img, info, origin=(0, 0)):
        """The frame with every active hover effect laid on top. origin = where img sits in the window."""
        live = [(k, st) for k, st in self.state.items() if st["p"] > 0]
        if not live or not info:
            return img
        out, ox, oy = img.copy(), origin[0], origin[1]
        order = {"card": 0, "row": 1, "col": 1, "hit": 2, "tip": 3}
        for k, st in sorted(live, key=lambda kv: order.get(kv[0][0], 1)):
            e = ease_io(st["p"])
            for left, top, L, rise in self.pieces(k, st["spec"], info):
                bx, by = left - ox, top - oy + int(round((1 - e) * rise))
                if bx >= out.size[0] or by >= out.size[1] or bx + L.size[0] <= 0 or by + L.size[1] <= 0:
                    continue
                if e < 1:
                    L = L.copy()
                    L.putalpha(L.getchannel("A").point(lambda v: int(v * e)))
                reg = out.crop((bx, by, bx + L.size[0], by + L.size[1])).convert("RGBA")
                reg.alpha_composite(L)
                out.paste(reg.convert("RGB"), (bx, by))
        return out


# ---------------- unlimited focus: a full-screen flip clock you can only leave by typing a long text ----------------
EXIT_WORDS = 150          # how many words you must type to get out (set it to 5 while you test)
EXIT_HIDE_MS = 3000       # the Exit button disappears after this long without moving the mouse
WORDS = """about above after again air along also always animal answer around ask away back base became because
been before began begin behind below best better between big bird black blue boat body book both bring build
busy calm came care carry cause center change check children city class clear close cold color come common
complete could country course cover cross dark day deep did differ direct does done door down draw drive
during each early earth easy eat end enough even every example eye face fact family far farm fast father
feel feet few field figure fill final find fine fire first fish five follow food foot force form found four
free friend from front full game gave give gold good got great green ground group grow half hand happen hard
have head hear heart heat help here high hold home horse hour house hundred idea inch island just keep kind
king knew know land language large last late laugh lay lead learn leave left less letter life light like line
list listen little live long look love low machine made main make man many map mark may mean measure might
mile mind minute miss money moon more morning most mother mountain move much music must name near need never
new next night north note nothing notice now number object ocean off often old once one only open order other
our out over own page paper part pass past pattern people perhaps person picture piece place plain plan plant
play point port pose power press problem produce product pull put question quick quiet rain reach read ready
real record red rest right river road rock room round rule run said same saw say school science sea second
see seem self serve set several shape ship short should show side simple since sing sit six size slow small
snow some song soon sound south special spell stand star start stay step still stood stop story street strong
study such sun sure surface table tail take talk teach tell ten test than that their them then there these
thing think this those thought three through time together told too took top toward town travel tree true try
turn two under unit until upon use usual very voice vowel wait walk want war warm watch water way week weight
well went west wheel where which while white whole why will wind with without wonder wood word work world
would write year yes yet young your""".split()


class KeyBlocker(threading.Thread):
    """Windows only: swallows the shortcuts that would leave the lock (Windows key, Alt+Tab, Alt+F4, Ctrl+Esc,
    Ctrl+Shift+Esc...). Nothing is recorded. Ctrl+Alt+Del cannot be blocked by any program: it stays your
    emergency exit."""

    def __init__(self):
        super().__init__(daemon=True)
        self.tid, self.ready = None, threading.Event()

    def run(self):
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

            class KEY(ctypes.Structure):
                _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                            ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

            k32.GetModuleHandleW.argtypes, k32.GetModuleHandleW.restype = [wintypes.LPCWSTR], wintypes.HMODULE
            u32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD]
            u32.SetWindowsHookExW.restype = ctypes.c_void_p
            u32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
            u32.CallNextHookEx.restype = ctypes.c_ssize_t
            u32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            u32.GetAsyncKeyState.argtypes, u32.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
            u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]

            def hook(code, wparam, lparam):
                if code == 0:
                    key = ctypes.cast(lparam, ctypes.POINTER(KEY)).contents
                    vk, alt = key.vk, bool(key.flags & 0x20)
                    ctrl = bool(u32.GetAsyncKeyState(0x11) & 0x8000)
                    if (vk in (0x5B, 0x5C, 0x5D)                        # Windows keys and the menu key
                            or (alt and vk in (0x09, 0x1B, 0x73, 0x20))  # Alt + Tab / Esc / F4 / Space
                            or (ctrl and vk == 0x1B)                     # Ctrl+Esc, Ctrl+Shift+Esc
                            or 0xA6 <= vk <= 0xAC or 0xB4 <= vk <= 0xB7):  # browser / mail / app launch keys
                        return 1
                return u32.CallNextHookEx(None, code, wparam, lparam)

            self.proc = proc_type(hook)  # must stay referenced while the hook is installed
            self.tid = k32.GetCurrentThreadId()
            handle = u32.SetWindowsHookExW(13, self.proc, k32.GetModuleHandleW(None), 0)  # 13 = low-level keyboard
            msg = wintypes.MSG()
            u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)  # creates the message queue, so stop() can reach it
            self.ready.set()
            if not handle:
                raise OSError("Windows refused the keyboard hook: shortcuts are not blocked")
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
            u32.UnhookWindowsHookEx(handle)
        except Exception:
            log_error()
        finally:
            self.ready.set()

    def stop(self):
        self.ready.wait(2)
        if self.tid:
            ctypes.windll.user32.PostThreadMessageW(self.tid, 0x0012, 0, 0)  # WM_QUIT


def parse_lock_time(text):
    """'90' = 90 minutes, '1:30' = 1 hour 30 minutes. Returns minutes (1 to 1440) or None."""
    m = re.fullmatch(r"\s*(?:(\d{1,2}):([0-5]\d)|(\d{1,4}))\s*", text)
    if not m:
        return None
    minutes = int(m[3]) if m[3] else int(m[1]) * 60 + int(m[2])
    return minutes if 1 <= minutes <= 1440 else None


BREAK_MIN = 5  # free minutes between rounds


def chime():
    """Two soft notes."""
    import struct
    import wave
    path = os.path.join(HOME, ".screentime_chime.wav")
    try:
        with wave.open(path, "wb") as f:
            f.setparams((1, 2, 22050, 0, "NONE", ""))
            f.writeframes(b"".join(struct.pack("<h", int(5000 * math.sin(6.2832 * hz * i / 22050) * math.exp(-i / 5000)))
                                   for hz in (659, 880) for i in range(13000)))
        if SYSTEM == "Windows":
            import winsound
            winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            subprocess.Popen(["afplay" if SYSTEM == "Darwin" else "aplay", path], stderr=subprocess.DEVNULL)
    except Exception:
        log_error()


class FocusLock:
    """The lock screen. Two views: the glass flip clock (nothing else on it) and the typing test that unlocks it.
    The background is the app's wallpaper (change it in Settings); there is no way to change it from here."""
    INK = (242, 246, 239)
    DIM, DONE, NOW, BAD = "#aab3ac", "#9be0b4", "#ffffff", "#ff8f80"
    FLIP = 0.35  # seconds one flip takes

    def __init__(self, app, on_unlock, seconds, mode="full", rounds=1):
        self.app, self.on_unlock = app, on_unlock
        self.apps_mode, self.rounds, self.round = mode == "apps", rounds, 1
        self.done, self.rest, self.badge = 0.0, 0.0, None  # done = focus time in this round
        self.allowed = set(app.ui.st["allowed"])
        self.total = seconds  # 0 = no limit (the clock then counts up)
        self.words, self.index, self.typed = None, 0, ""  # words is None while the clock is shown
        self.focused, self.last, self.raised = 0.0, time.monotonic(), 0.0
        self.after_id = self.hide_id = self.blocker = None
        self.closed, self.mouse, self.images = False, None, {}
        self.pw, self.ph = app.winfo_screenwidth(), app.winfo_screenheight()  # the main monitor
        self.win = tk.Toplevel(app)
        try:
            self.build()
        except Exception:
            self.close()  # never leave a half-built lock on the screen
            raise

    def build(self):
        w = self.win
        w.title("Unlimited focus")
        w.configure(bg="#000000", cursor="none")
        w.protocol("WM_DELETE_WINDOW", lambda: None)
        vx, vy, vw, vh = 0, 0, self.pw, self.ph
        if SYSTEM == "Windows":  # cover every monitor, taskbar included
            metric = ctypes.windll.user32.GetSystemMetrics
            vx, vy, vw, vh = metric(76), metric(77), metric(78), metric(79)
            w.overrideredirect(True)
            w.geometry(f"{vw}x{vh}+{vx}+{vy}")
        else:
            w.geometry(f"{vw}x{vh}+0+0")
            w.attributes("-fullscreen", True)
        w.attributes("-topmost", True)
        self.ox, self.oy = -vx, -vy  # where the main monitor starts inside this window
        self.cx, self.cy = self.ox + self.pw // 2, self.oy + self.ph // 2
        self.cv = tk.Canvas(w, bg="#000000", highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        w.bind("<Key>", self.key)
        w.bind("<Motion>", self.moved)
        w.bind("<Button-1>", lambda e: w.focus_force())

        st = self.app.ui.st
        self.k = max(1.0, self.ph / 960)
        self.glass = tint_strength(st)  # follows "Transparency" in Settings
        self.bg = backdrop_img(st["theme"], self.pw, self.ph, st.get("wallpaper", "") if st["theme"] == "Custom" else "")
        self.frost = frosted_img(self.bg, blur_amount(st))  # what is seen through the glass (Blur in Settings)

        # three cards: hours, minutes, seconds
        self.ch = int(min(self.ph * 0.40, self.pw * 0.86 / (3 * 0.88 + 2 * 0.09))) // 2 * 2
        self.cw = int(self.ch * 0.88)
        self.radius = int(self.ch * 0.13)
        size = self.ch * 0.6
        self.font = load_font(True, size, True)
        wide = self.font.getbbox("00")[2]
        if wide > self.cw * 0.8:
            self.font = load_font(True, size * self.cw * 0.8 / wide, True)
        gap = int(self.cw * 0.09)
        left, top = (self.pw - 3 * self.cw - 2 * gap) // 2, (self.ph - self.ch) // 2
        spots = [(left + i * (self.cw + gap), top) for i in range(3)]

        pad, drop = int(self.ch * 0.18), int(self.ch * 0.05)  # soft shadow under each card
        shadow = soft_shadow(self.cw, self.ch, self.radius, (pad, pad, pad, pad), drop, self.ch * 0.045, 0.45)
        clean = [self.bg.crop((x, y, x + self.cw, y + self.ch)) for x, y in spots]
        for x, y in spots:
            self.bg.paste((0, 0, 0), (x - pad, y - pad), shadow)

        full = self.bg
        if (vw, vh) != (self.pw, self.ph):  # more monitors: the same wallpaper behind the other screens
            sc = max(vw / self.pw, vh / self.ph)
            full = self.frost.resize((max(vw, int(self.pw * sc)), max(vh, int(self.ph * sc))), RESAMPLE).crop((0, 0, vw, vh))
            full.paste(self.bg, (self.ox, self.oy))
        self.images["bg"] = self.app.ImageTk.PhotoImage(full)
        self.cv.create_image(0, 0, image=self.images["bg"], anchor="nw")

        self.panes = [self.pane(x, y, self.cw, self.ch, self.radius) for x, y in spots]
        for i in (1, 2):  # minutes and seconds: more see-through
            self.panes[i] = (Image.blend(self.panes[i][0], clean[i], 0.45), self.panes[i][1])
        self.under = [self.bg.crop((x, y, x + self.cw, y + self.ch)) for x, y in spots]
        self.digits = self.now_digits()
        self.flips, self.cards, self.photos = [None] * 3, [], []
        self.ready = [(None, None)] * 3  # next flip of each card, drawn ahead of time
        for i, (x, y) in enumerate(spots):
            self.photos.append(self.app.ImageTk.PhotoImage(self.still(i, self.plate(i, self.digits[i]))))
            self.cards.append(self.cv.create_image(self.ox + x, self.oy + y, image=self.photos[i], anchor="nw",
                                                   tags="clock"))

        if st["goal"]:
            self.cv.create_text(self.cx, self.oy + top + self.ch + int(self.ph * 0.07), text=st["goal"], fill="#ffffff",
                                font=("Segoe UI", -int(self.ph * 0.028)), width=int(self.pw * 0.7), justify="center",
                                tags="clock")
        self.badge = b = tk.Toplevel(self.app)  # small timer for breaks and Allowed apps mode
        b.overrideredirect(True)
        b.attributes("-topmost", True)
        b.geometry(f"+{self.pw - 270}+20")
        self.label = tk.Label(b, bg="#14201a", fg="#f2f6ef", font=("Segoe UI", -18), padx=12, pady=8)
        self.label.pack(side="left")
        tk.Button(b, text="Exit", relief="flat", command=self.ask_exit).pack(side="left", fill="y")
        if SYSTEM == "Windows":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)  # keep the screen on
        self.show_view()
        self.last = time.monotonic()
        self.tick()

    def small(self):
        return self.words is None and (self.rest > 0 or self.apps_mode)

    def show_view(self):
        """Full screen, or only the small timer (breaks and Allowed apps mode)."""
        if self.small():
            self.win.withdraw()
            self.badge.deiconify()
            if self.blocker:
                self.blocker.stop()
                self.blocker = None
        else:
            self.badge.withdraw()
            self.win.deiconify()
            self.win.attributes("-topmost", True)
            self.win.focus_force()
            if SYSTEM == "Windows" and not self.apps_mode and not self.blocker:
                self.blocker = KeyBlocker()
                self.blocker.start()

    def guard(self):
        """Allowed apps mode: minimise whatever is not on your list."""
        app = active_app() if SYSTEM == "Windows" else None
        if app and not app.startswith("(") and pretty(app) not in self.allowed | {"Python", "File Explorer"}:
            minimize_foreground()

    # ----- glass -----
    def pane(self, x, y, w, h, r, dim=0.0):
        """A glassmorphism pane for that spot of the screen: blurred wallpaper, light tint, thin rim.
        Returns (picture, rounded mask)."""
        body, overlay = glass_sprite(w, h, r, self.k, self.glass * 1.5)
        im = self.frost.crop((x, y, x + w, y + h))
        im = Image.blend(im, Image.new("RGB", (w, h), (0, 0, 0) if dim else (255, 255, 255)), dim or 0.07)
        im.paste(overlay, (0, 0), overlay)
        return im, body

    # ----- flip clock -----
    def seconds_shown(self):
        return max(0, math.ceil(self.total - self.done - 0.001)) if self.total else int(self.focused)

    def now_digits(self, s=None):
        s = self.seconds_shown() if s is None else s
        return [f"{s // 3600:02d}", f"{s % 3600 // 60:02d}", f"{s % 60:02d}"]

    def plate(self, i, text):
        """The glass of card i with its number and the hinge line across the middle."""
        w, h = self.cw, self.ch
        im = self.panes[i][0].copy()
        d = ImageDraw.Draw(im, "RGBA")
        off = max(2, h // 90)
        d.text((w / 2, h / 2 + off), text, font=self.font, fill=(0, 0, 0, 70), anchor="mm")
        d.text((w / 2, h / 2), text, font=self.font, fill=self.INK + (255,), anchor="mm")
        line = max(2, h // 160)
        d.rectangle((0, h // 2 - line, w, h // 2 - 1), fill=(0, 0, 0, 100))
        d.rectangle((0, h // 2, w, h // 2), fill=(255, 255, 255, 70))
        return im

    def still(self, i, plate):
        out = self.under[i].copy()
        out.paste(plate, (0, 0), self.panes[i][1])
        return out

    def flip_frame(self, i, old, new, t):
        """t from 0 to 1: the old top half folds down, then the new bottom half unfolds."""
        w, h, half = self.cw, self.ch, self.ch // 2
        mask = self.panes[i][1]
        back = new.copy()
        back.paste(old.crop((0, half, w, h)), (0, half))  # bottom still shows the old number
        out = self.still(i, back)
        if t < 0.5:
            a = t * 2
            box, size, source = (0, 0, w, half), int(half * math.cos(a * math.pi / 2)), old
            shade, top = 1 - 0.4 * a, half - size
        else:
            a = (t - 0.5) * 2
            box, size, source = (0, half, w, h), int(half * math.sin(a * math.pi / 2)), new
            shade, top = 0.6 + 0.4 * a, half
        if size > 0:
            leaf = source.crop(box).resize((w, size), RESAMPLE).point(lambda v: int(v * shade))
            out.paste(leaf, (0, top), mask.crop(box).resize((w, size), RESAMPLE))
        return out

    def frames(self, i, old, new):
        """Every picture of one flip, made before it starts so that playing it costs almost nothing."""
        before, after, n = self.plate(i, old), self.plate(i, new), int(self.FLIP * 60)
        pictures = [self.flip_frame(i, before, after, k / n) for k in range(1, n)] + [self.still(i, after)]
        return (old, new), [self.app.ImageTk.PhotoImage(p) for p in pictures]

    def prepare(self):
        """Draws one card's next flip in the quiet time between seconds. True if it had something to do."""
        upcoming = max(0, self.seconds_shown() + (-1 if self.total else 1))
        for i, text in enumerate(self.now_digits(upcoming)):
            key = (self.digits[i], text)
            if text != self.digits[i] and self.ready[i][0] != key:
                self.ready[i] = self.frames(i, *key)
                return True
        return False

    def animate_clock(self):
        for i, text in enumerate(self.now_digits()):
            if text != self.digits[i]:
                key = (self.digits[i], text)
                if self.ready[i][0] != key:
                    self.ready[i] = self.frames(i, *key)
                self.flips[i] = [self.ready[i][1], None]  # [pictures, start time]
                self.digits[i] = text
        now = time.monotonic()
        for i, flip in enumerate(self.flips):
            if flip:
                pictures = flip[0]
                flip[1] = flip[1] or now
                n = min(len(pictures) - 1, int((now - flip[1]) / self.FLIP * len(pictures)))
                self.photos[i] = pictures[n]
                self.cv.itemconfigure(self.cards[i], image=pictures[n])
                if n == len(pictures) - 1:
                    self.flips[i] = None

    # ----- timer -----
    def tick(self):
        if self.closed:
            return
        try:
            now = time.monotonic()
            gap, self.last = now - self.last, now
            if 0 < gap <= MAX_GAP:  # a long gap means the PC was asleep: not counted
                if self.rest > 0:
                    self.rest = max(0, self.rest - gap)
                    if not self.rest:  # break over: next round
                        self.round, self.done = self.round + 1, 0.0
                        chime()
                        self.show_view()
                else:
                    self.focused += gap
                    self.done += gap
            if self.total and not self.rest and self.done >= self.total:
                if self.round >= self.rounds:
                    chime()
                    return self.unlock(done=True)
                chime()
                self.rest = BREAK_MIN * 60
                self.show_view()
            if self.small():
                sec = math.ceil(self.rest) if self.rest else self.seconds_shown()
                self.label.config(text=f"{'Break' if self.rest else 'Focus'} {sec // 60:02d}:{sec % 60:02d}")
                if not self.rest:
                    self.guard()
            else:
                self.app.precise_timer(True)  # Windows timers are too coarse for smooth motion otherwise
                if not any(self.flips) and now - self.raised >= 0.2:  # never in the middle of a flip
                    self.raised = now
                    self.stay_on_top()
                if self.words is None:
                    self.animate_clock()
        except Exception:
            log_error()
        clock = self.words is None and not self.small()
        if clock and any(self.flips):
            delay = max(1, 16 - int((time.monotonic() - now) * 1000))
        else:  # draw the next flip, then wake up right when the next second starts
            busy = clock and self.prepare()
            part = (self.total - self.done) % 1 if self.total else 1 - self.focused % 1
            delay = max(1, min(200, int((part - (time.monotonic() - now)) * 1000) + 2))
            if busy:
                delay = min(delay, 5)
        self.after_id = self.win.after(delay, self.tick)

    def stay_on_top(self):
        w = self.win
        if SYSTEM == "Windows":
            hwnd = wintypes.HWND(int(w.wm_frame(), 16))
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            if user32.GetForegroundWindow() != hwnd.value:
                user32.SetForegroundWindow(hwnd)
                w.focus_force()
        else:
            w.focus_force()
        w.attributes("-topmost", True)
        w.lift()

    # ----- the hidden Exit button -----
    def moved(self, e):
        spot = (e.x_root, e.y_root)
        if self.mouse is None:
            self.mouse = spot
        if abs(spot[0] - self.mouse[0]) + abs(spot[1] - self.mouse[1]) < 12:
            return  # a tiny bump of the desk should not make anything appear
        self.mouse = spot
        if self.words is not None:
            return
        self.win.configure(cursor="")
        if not self.cv.find_withtag("exit"):
            self.button("Exit", self.cx, self.cy + int(self.ph * 0.36), "exit", self.ask_exit)
        if self.hide_id:
            self.win.after_cancel(self.hide_id)
        self.hide_id = self.win.after(EXIT_HIDE_MS, self.hide_exit)

    def hide_exit(self):
        self.hide_id = None
        self.cv.delete("exit")
        if self.words is None:
            self.win.configure(cursor="none")

    def button(self, label, x, y, tag, command):
        s = max(1.0, self.ph / 1080)
        w, h = int(210 * s), int(46 * s)
        left, top = x - w // 2, y - h // 2
        mx, my = left - self.ox, top - self.oy
        pill, mask = self.pane(mx, my, w, h, h // 2)
        face = self.bg.crop((mx, my, mx + w, my + h))
        face.paste(pill, (0, 0), mask)
        self.images[tag + label] = self.app.ImageTk.PhotoImage(face)
        for item in (self.cv.create_image(left, top, image=self.images[tag + label], anchor="nw", tags=tag),
                     self.cv.create_text(x, y, text=label, fill=self.NOW, font=("Segoe UI", -int(16 * s)), tags=tag)):
            self.cv.tag_bind(item, "<Button-1>", lambda e: command())

    # ----- typing test -----
    def ask_exit(self):
        self.hide_exit()
        self.words = [secrets.choice(WORDS) for _ in range(EXIT_WORDS)]  # new text every time
        self.index, self.typed = 0, ""
        self.cv.itemconfigure("clock", state="hidden")
        self.win.configure(cursor="")
        self.show_view()
        self.draw_test()

    def back_to_clock(self):
        self.words = None
        self.cv.delete("test")
        self.digits, self.flips = self.now_digits(), [None] * 3
        for i in range(3):
            self.photos[i] = self.app.ImageTk.PhotoImage(self.still(i, self.plate(i, self.digits[i])))
            self.cv.itemconfigure(self.cards[i], image=self.photos[i])
        self.cv.itemconfigure("clock", state="normal")
        self.win.configure(cursor="none")
        self.show_view()

    def draw_test(self):
        from tkinter import font as tkfont
        cv = self.cv
        cv.delete("test")
        px = max(15, int(self.ph * 0.021))
        width = int(min(self.pw * 0.72, px * 52))
        font = tkfont.Font(family="Segoe UI", size=-px)
        space, line_h = font.measure("  "), int(px * 1.7)
        lines, line, used = [], [], 0
        for i, word in enumerate(self.words):
            ww = font.measure(word)
            if line and used + ww > width:
                lines.append(line)
                line, used = [], 0
            line.append((i, word, used))
            used += ww + space
        lines.append(line)
        top = self.cy - (len(lines) * line_h) // 2 - px
        left = self.cx - width // 2
        bottom = top + len(lines) * line_h

        # one big glass panel behind the text
        x0, y0 = left - px * 3, max(self.oy, top - px * 5)
        x1, y1 = left + width + px * 3, min(self.oy + self.ph, bottom + px * 9)
        mx, my = x0 - self.ox, y0 - self.oy
        panel, mask = self.pane(mx, my, x1 - x0, y1 - y0, px * 2, dim=0.35)
        face = self.bg.crop((mx, my, mx + x1 - x0, my + y1 - y0))
        face.paste(panel, (0, 0), mask)
        self.images["panel"] = self.app.ImageTk.PhotoImage(face)
        cv.create_image(x0, y0, image=self.images["panel"], anchor="nw", tags="test")

        cv.create_text(self.cx, top - px * 3, text=f"Type all {len(self.words)} words to unlock. "
                       "Press Space after each word.", fill=self.NOW, font=("Segoe UI", -int(px * 1.1)), tags="test")
        self.items = {}
        for row, content in enumerate(lines):
            for i, word, x in content:
                self.items[i] = cv.create_text(left + x, top + row * line_h, text=word, anchor="nw",
                                               fill=self.DIM, font=font, tags="test")
        self.marker = cv.create_line(0, 0, 0, 0, fill=self.NOW, width=2, tags="test")
        self.entry_text = cv.create_text(self.cx, bottom + px * 2, font=("Segoe UI", -int(px * 1.6)), tags="test")
        self.count_text = cv.create_text(self.cx, bottom + px * 4, fill=self.DIM, font=("Segoe UI", -px), tags="test")
        self.button("Back to focus (Esc)", self.cx, bottom + px * 6 + px // 2, "test", self.back_to_clock)
        self.update_test()

    def update_test(self):
        cv, target = self.cv, self.words[self.index]
        wrong = not target.startswith(self.typed)
        for i, item in self.items.items():
            cv.itemconfigure(item, fill=self.DONE if i < self.index else
                             (self.BAD if wrong else self.NOW) if i == self.index else self.DIM)
        x0, _, x1, y1 = cv.bbox(self.items[self.index])
        cv.coords(self.marker, x0, y1, x1, y1)
        cv.itemconfigure(self.marker, fill=self.BAD if wrong else self.NOW)
        cv.itemconfigure(self.entry_text, text=self.typed + "_", fill=self.BAD if wrong else self.NOW)
        cv.itemconfigure(self.count_text, text=f"{self.index} / {len(self.words)}")

    def key(self, e):
        """The text is built from single key presses, so there is nothing to paste into."""
        if self.words is None:
            if e.keysym == "Escape":
                self.ask_exit()
            return "break"
        if e.keysym == "Escape":
            self.back_to_clock()
            return "break"
        if e.keysym == "BackSpace":
            self.typed = self.typed[:-1]
        elif e.keysym in ("space", "Return"):
            if self.typed == self.words[self.index]:
                self.index, self.typed = self.index + 1, ""
        else:
            letter = ""
            if SYSTEM == "Windows" and 65 <= e.keycode <= 90:
                letter = chr(e.keycode).lower()  # works even if the keyboard is set to Arabic
            elif len(e.char) == 1 and "a" <= e.char.lower() <= "z":
                letter = e.char.lower()
            if letter and len(self.typed) < 20:
                self.typed += letter
        last = len(self.words) - 1
        if self.index > last or (self.index == last and self.typed == self.words[last]):
            self.unlock()
        else:
            self.update_test()
        return "break"

    # ----- leaving -----
    def unlock(self, done=False):
        self.close()
        self.on_unlock(self.focused, done)

    def close(self):
        """Gives the keyboard and the screen back."""
        self.closed = True
        self.app.precise_timer(False)
        if self.blocker:
            self.blocker.stop()
            self.blocker = None
        if SYSTEM == "Windows":
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        for after_id in (self.after_id, self.hide_id):
            if after_id:
                self.win.after_cancel(after_id)
        if self.badge:
            self.badge.destroy()
        self.win.destroy()


# ---------------- the window: just shows the image and forwards clicks ----------------
ERR_FILE = os.path.join(HOME, ".screentime_error.log")


def mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


PERF = "--perf" in sys.argv  # python screentime.py --perf  prints how long drawing takes on this PC


def visible_data(data):
    """What the window can actually show of today's numbers. The tracker saves every 2 seconds, but times are
    displayed in whole minutes, so redrawing on every save only wasted time and caused hiccups."""
    day = data.get(date.today().isoformat()) or {}
    mins = lambda v: int((v or 0) // 60)
    return (len(data), mins(day.get("active")), mins(day.get("idle")), mins(day.get("focus")), day.get("sessions"),
            day.get("switches"), mins(day.get("last")),
            tuple(sorted((a, mins(v)) for a, v in (day.get("apps") or {}).items())))


class App(tk.Tk if tk else object):
    def __init__(self):
        if SYSTEM == "Windows":  # its own identity, so the taskbar shows the ScreenTime icon instead of grouping under Python
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ACP.ScreenTime")
            except Exception:
                pass
        super().__init__()
        from PIL import ImageTk
        self.ImageTk = ImageTk
        self.title("ScreenTime")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        S = min(1.0, (sw - 40) / 1440, (sh - 110) / 960)
        data_mt = mtime(DATA_FILE)  # taken BEFORE reading, so a save that lands meanwhile is still picked up
        self.ui = UI(S, load_settings(), load(), self)
        W, H = self.ui.W, self.ui.H
        self.geometry(f"{W}x{H}+{(sw - W) // 2}+{max(0, (sh - H) // 2 - 20)}")
        self.resizable(False, False)
        self.cv = tk.Canvas(self, width=W, height=H, highlightthickness=0, bd=0, bg="#101814")
        self.cv.pack()
        self.item = self.cv.create_image(0, 0, anchor="nw")
        self.ov = self.cv.create_image(0, 0, anchor="nw", state="hidden")  # live timer card on top
        self.q, self.mq, self.cur_modal = tk.StringVar(), tk.StringVar(), None
        self.mt, self.last_sig, self.last_sec, self.slow = {}, None, -1, 0
        self.last_input, self.data_read, self.defer_since, self.query_id = time.perf_counter(), 0.0, None, None
        self.data_key = visible_data(self.ui.data)
        if data_mt is not None:
            self.mt[DATA_FILE] = data_mt  # already read: don't parse the (possibly huge) file a second time at startup
        self.motion, self.anim, self.shown, self.shown_page, self.info = Motion(self.ui), None, None, None, None
        self.tkimg = None
        self.vq = queue.Queue()
        self.hover, self.mouse, self.final, self.hover_id, self.ov_raw = Hover(self.ui), None, None, None, None
        self.q.trace_add("write", lambda *a: self.on_query())
        self.mq.trace_add("write", lambda *a: self.ui.modal and self.ui.modal.update(text=self.mq.get()))
        flat = dict(relief="flat", bd=0, highlightthickness=0)
        self.entry = tk.Entry(self, textvariable=self.q, **flat)
        self.ewin = self.cv.create_window(0, 0, window=self.entry, anchor="nw", state="hidden")
        self.mentry = tk.Entry(self, textvariable=self.mq, **flat)
        self.mwin = self.cv.create_window(0, 0, window=self.mentry, anchor="nw", state="hidden")
        self.mentry.bind("<Return>", lambda e: self.act(lambda: self.ui.modal_ok()))
        self.bind("<Escape>", lambda e: self.act(lambda: self.ui.modal_cancel()))
        self.cv.bind("<Button-1>", lambda e: self.act(lambda: self.ui.click(e.x / S, e.y / S)))
        self.cv.bind("<B1-Motion>", lambda e: self.later(lambda x=e.x / S, y=e.y / S: self.ui.drag(x, y), "drag"))
        self.cv.bind("<ButtonRelease-1>", lambda e: self.release())
        self.bind("<MouseWheel>", lambda e: self.later(lambda d=-1 if e.delta > 0 else 1: self.ui.wheel(d), "wheel"))
        self.bind("<Button-4>", lambda e: self.later(lambda: self.ui.wheel(-1), "wheel"))
        self.bind("<Button-5>", lambda e: self.later(lambda: self.ui.wheel(1), "wheel"))
        self.cv.bind("<Motion>", lambda e: self.on_move((e.x / S, e.y / S)))
        self.cv.bind("<Leave>", lambda e: self.on_move(None))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.vsession, self.lock = None, None
        self.sched_at, self.warned = 0, set()
        self.tq, self.hidden, self.last_spawn = queue.Queue(), False, 0
        self.hires, self.pending, self.pending_id = False, [], None
        self.live_id = None  # timer that redraws the whole page after a Settings slider pauses
        self.tray = Tray(self)
        ensure_tracker(0)
        try:
            autostart_refresh()
        except Exception:
            self.log()
        self.ui.boot()  # first run: welcome and name; with a password: the lock screen
        self.set_window_icon()
        minimized = self.ui.st["minimized"]
        if minimized:
            self.iconify()
        self.after(60, lambda: (self.frame(None if minimized else "enter"), self.loop()))
        self.pcache = {}  # pages drawn ahead of time (see warm)
        self.after(1200, self.warm)

    def on_query(self):
        """The search box changed. Drawing the whole page for every key press made typing lag, so keys that arrive
        close together are collected and the page is drawn once, a moment after the last one."""
        self.ui.q = self.q.get()
        self.last_input = time.perf_counter()
        if self.query_id is None:
            self.query_id = self.after(110, self.run_query)

    def run_query(self):
        self.query_id = None
        if self.sig() != self.last_sig:
            self.act(lambda: True, False)

    def cache_key(self, page=None):
        """Everything a finished page depends on. If it is the same as when the page was drawn, the drawing is reused."""
        ui = self.ui
        return ((page or ui.page,) + self.sig()[1:] + (ui.look(), ui.S, ui.SS, id(ui.bg), ui.locked))

    def cacheable(self, page):
        # the Focus page shows a live countdown: a picture drawn earlier would show an old time
        return not (page == "Focus" and self.ui.st["fs"].get("end"))

    def keep_page(self, page, img, info):
        """Remember a drawn page (picture, empty-chart picture, animation set-up) for the next visit."""
        ui = self.ui
        if ui.modal or not self.cacheable(page) or (info["grows"] and ui.zero_img is None):
            return None
        aux = {a: getattr(ui, a) for a in ui._AUX if a not in ("im", "d")}
        aux.update(entry_bg=ui.entry_bg, modal_bg=ui.modal_bg)
        ent = {"key": self.cache_key(page), "img": img, "zero": ui.zero_img if info["grows"] else img, "aux": aux,
               "prep": None}
        self.pcache[page] = ent
        return ent

    def warm(self):
        """While nothing is happening, draw every other page ahead of time (picture, empty-chart picture and the
        animation set-up), one page per step. A click on the menu then starts moving at once instead of after a
        ~0.2 s pause. Pages are redrawn only when something they show has changed."""
        delay = 800
        try:
            ui = self.ui
            busy = (self.hidden or self.anim or ui.modal or ui.locked or ui.live or self.hover_id is not None or self.final is None
                    or self.pending_id is not None or self.query_id is not None
                    or time.perf_counter() - self.last_input < 0.5)
            if busy:
                delay = 300
            else:
                todo = [p for p in UI.NAV if p != ui.page and self.cacheable(p)
                        and not (p in self.pcache and self.pcache[p]["key"] == self.cache_key(p))]
                if todo:
                    page, delay = todo[0], 250
                    saved = {a: getattr(ui, a) for a in ui._AUX + ("entry_bg", "modal_bg", "zero_img")}
                    keep = ui.page
                    try:
                        ui.page, ui.zero_img = page, None
                        img = ui.render(snap=True)
                        info = ui.snapshot()
                        ent = self.keep_page(page, img, info)
                        if ent:
                            ent["info"] = info
                            ent["prep"] = self.motion.enter_prep(img, info, ent["zero"])
                    finally:
                        ui.page = keep
                        for a, v in saved.items():
                            setattr(ui, a, v)
        except Exception:
            self.log()
        self.after(delay, self.warm)

    def on_close(self):
        """The X button hides the window to the system tray (or the taskbar if there is no tray) instead of quitting.
        Tracking never depends on the window: the tracker is a separate background process."""
        if self.vsession:
            self.vsession.stop()
        SPEAKER.cancel()
        ensure_tracker(0)  # restart the tracker if it died, without waiting
        self.ui.relock()  # with a password set, opening the window again asks for it
        if self.tray.ready:
            self.hidden = True
            self.pcache.clear()  # ~50 MB of prepared pages: not needed while nobody can see the window
            self.withdraw()
        else:
            self.iconify()

    def start_lock(self, seconds, mode="full", rounds=1):
        """Unlimited focus: hide the app and cover the screen until the time is up or the words are typed."""
        if self.lock:
            return
        if self.vsession:
            self.vsession.stop()
        SPEAKER.cancel()
        try:
            self.lock = FocusLock(self, self.end_lock, seconds, mode, rounds)
        except Exception as e:
            self.log()
            messagebox.showerror("ScreenTime", f"Unlimited focus could not start:\n{e}")
            return
        self.hidden = True
        self.withdraw()

    def end_lock(self, focused, done=False):
        left_early = not done and self.lock.total
        self.lock = None
        if left_early:
            day = date.today().isoformat()
            self.ui.set("early", {**self.ui.st["early"], day: self.ui.st["early"].get(day, 0) + 1})
        if focused >= 30:
            credit_focus(int(focused))  # shows up in "Focused" and the streak
        self.ui.go("Focus")
        self.show_window()
        self.ui.open_modal("Time is up" if done else "Welcome back", f"You stayed focused for {fd(focused)}.", kind="info")
        goal = self.ui.st["goal"]
        if goal:
            self.ui.open_choice("Time is up" if done else "Welcome back", f"Focused {fd(focused)}. Did you finish: {goal}?",
                                [("Yes", lambda: self.ui.set("goal", ""), True), ("Not yet", lambda: None, False)])
        self.frame()

    def show_window(self):
        if self.lock:
            return  # opening the app again must not get around the lock
        self.hidden = False
        self.mt.clear()  # forget file timestamps so everything is re-read from disk right now
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(200, lambda: self.attributes("-topmost", False))
        self.focus_force()
        self.frame()

    def quit_app(self, stop_tracking=False):
        if self.vsession:
            self.vsession.stop()
        SPEAKER.close()
        self.precise_timer(False)
        self.tray.stop()
        if stop_tracking:
            stop_tracker()
        else:
            ensure_tracker(3)
        self.destroy()

    def tray_cmd(self, cmd):
        if self.lock:
            return
        if cmd == "show":
            self.show_window()
        elif cmd == "pause":
            with FileLock(SET_FILE):
                st = try_settings()
                if st is not None:
                    st["paused"] = not st.get("paused")
                    save_settings(st)
            self.sync()
        elif cmd == "exit":
            self.quit_app(False)
        elif cmd == "exit_stop":
            self.quit_app(True)

    def log(self):
        try:
            with open(ERR_FILE, "a") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc() + "\n")
        except OSError:
            pass

    def state_key(self):
        ui = self.ui
        return ui.page, (ui.range, ui.wk, ui.filter), ui.modal and ui.modal["id"], (ui.st["theme"], ui.st.get("wallpaper"))

    @staticmethod
    def classify(b, a):
        """Which animation fits the change a click made."""
        if b[2] != a[2]:
            return "modal_in" if not b[2] else "modal_out" if not a[2] else "fade"
        if b[0] != a[0]:
            return "enter"
        if b[3] != a[3]:
            return "theme"
        return "view" if b[1] != a[1] else "fade"

    def act(self, fn, animate=True):
        """Run a click/key action, then redraw (animated). Errors are logged instead of silently killing the window."""
        try:
            self.last_input = time.perf_counter()
            before = self.state_key()
            self.ui.shake = False
            changed = fn()
            if self.ui.live:               # a slider is moving: only its card is redrawn now, the whole page follows
                return self.live_frame()
            if self.ui.shake and animate:
                self.frame("shake")
            elif changed or self.sig() != self.last_sig:
                after = self.state_key()
                if self.ui.modal and self.ui.modal["kind"] == "setup" and before[2] == after[2]:
                    animate = False  # taps inside the setup screen respond at once
                self.frame(self.classify(before, after) if animate else None)
        except Exception:
            self.log()

    def live_frame(self):
        """Redraws just the Appearance card (a few ms) so the knob sticks to the mouse; the whole page is redrawn
        once the mouse pauses or is released."""
        ui = self.ui
        img, fx, fy = ui.render_region(*ui.LIVE_BOX, ui.draw_appearance)
        final = self.final.copy()
        final.paste(img, (fx, fy))
        self.final = final
        self.show(self.hover.compose(final, self.info))
        if self.live_id is not None:
            self.after_cancel(self.live_id)
        self.live_id = self.after(180, self.live_commit)

    def live_commit(self):
        if self.live_id is not None:
            self.after_cancel(self.live_id)
            self.live_id = None
        ui = self.ui
        if not ui.live:
            return
        ui.live = None
        save_settings(ui.st)
        self.act(lambda: True, False)      # one full redraw with the new glass and blur

    def release(self):
        ui = self.ui
        if self.pending_id is not None:    # apply the very last mouse position first
            self.after_cancel(self.pending_id)
            self.run_pending()
        ui.grab = None
        if ui.live:
            self.live_commit()

    def later(self, fn, kind):
        """Drag and wheel events arrive far faster than the screen can be redrawn. Collect them and redraw once,
        otherwise they queue up and the window lags behind the mouse."""
        if kind == "drag":
            self.pending = [p for p in self.pending if p[0] != "drag"]
        self.pending.append((kind, fn))
        if self.pending_id is None:
            self.pending_id = self.after(15, self.run_pending)

    def run_pending(self):
        todo, self.pending, self.pending_id = self.pending, [], None
        self.act(lambda: any([fn() for _, fn in todo]), False)

    def precise_timer(self, on):
        """Windows wakes timers only every 15.6 ms by default, which makes animations stutter.
        Ask for 1 ms precision while something is moving."""
        if SYSTEM != "Windows" or on == self.hires:
            return
        try:
            winmm = ctypes.windll.winmm
            (winmm.timeBeginPeriod if on else winmm.timeEndPeriod)(1)
            self.hires = on
        except Exception:
            pass

    def next_delay(self, started):
        """Milliseconds to wait so frames start every 1/60 s, however long this one took."""
        return max(1, int(1000 / 60 - (time.perf_counter() - started) * 1000))

    def sync(self):
        ui = self.ui
        now = time.perf_counter()
        for p in (SET_FILE, DATA_FILE, PATHS_FILE):
            m = mtime(p)
            if m != self.mt.get(p):
                # The tracker saves every ~10 s but numbers are shown in whole minutes. Re-reading a large history is
                # a visible hitch, so it waits until the mouse/keyboard are quiet (a forced refresh clears self.mt).
                if p == DATA_FILE and p in self.mt and (now - self.last_input < 1.0 or now - self.data_read < 15):
                    continue
                try:  # read first, remember the timestamp only if it worked: a failed read is simply retried next refresh
                    if p == SET_FILE:
                        st = load_settings(strict=True)
                        st["startup"] = autostart_enabled()
                        if ui.live:        # a slider is mid-drag: keep what is on screen
                            st.update({k: ui.st[k] for k in ("transparency", "blur")})
                        ui.st = st
                    elif p == DATA_FILE:
                        ui.data = load(strict=True)
                    else:
                        ui.paths = load_json(PATHS_FILE, strict=True)
                    if p == DATA_FILE:
                        self.data_key = visible_data(ui.data)
                        self.data_read = now
                    self.mt[p] = m
                except OSError:
                    pass

    def sig(self):
        ui, m = self.ui, self.ui.modal
        return (ui.page, ui.range, ui.filter, ui.off, ui.wk, ui.q, self.mt.get(SET_FILE), self.mt.get(PATHS_FILE),
                self.data_key, date.today().toordinal(),
                m and (m["id"], m["err"], m.get("reveal")), ui.voice, tracker_alive(),
                ui.voice_text and (ui.voice_text["t"], time.time() - ui.voice_text["t"] < 9))

    def place_entry(self, win, entry, rect, bg, S):
        bg = bg if isinstance(bg, str) else hx(bg)
        entry.config(bg=bg, fg=hx(TEXT), insertbackground=hx(TEXT), font=("Segoe UI", -max(1, round(13 * S))))
        self.cv.coords(win, rect[0] * S, rect[1] * S)
        self.cv.itemconfigure(win, state="normal", width=int(rect[2] * S), height=int(rect[3] * S))

    def frame(self, kind=None):
        ui = self.ui
        self.sync()
        self.stop_anim()
        old, old_page, old_info = self.shown, self.shown_page, self.info
        t0 = time.perf_counter()
        ent = None
        if kind == "enter" and not ui.modal:  # a page prepared while idle: nothing to draw, the animation can start now
            ent = self.pcache.get(ui.page)
            if ent is not None and ent["key"] != self.cache_key():
                ent = None
        prep = None
        if ent is not None:
            for a, v in ent["aux"].items():
                setattr(ui, a, v)
            img, zero, prep = ent["img"], ent["zero"], ent["prep"]
        else:
            ui.zero_img = None
            img = ui.render(snap=(kind == "enter" and not ui.modal))
            zero = ui.zero_img
        dt = time.perf_counter() - t0
        if PERF:
            print(f"[perf] {ui.page}: screen {'prepared earlier' if ent else 'drawn'} in {dt * 1000:.0f} ms", flush=True)
        if dt > 0.6 and ui.SS > 2:  # slow PC: draw a bit smaller so the window stays responsive
            self.slow += 1
            if self.slow >= 2:
                ui.set_ss(2)
                self.slow = 0
        else:
            self.slow = 0
        self.info, self.shown_page = ui.snapshot(), ui.page
        if ent is None and kind == "enter":
            ent = self.keep_page(ui.page, img, self.info)
            prep = None
        self.cv.itemconfigure(self.ov, state="hidden")
        self.ov_raw = None
        self.last_sig, self.last_sec = self.sig(), -1
        self.final = img
        targets = self.hover.find(self.info, ui.hits, self.mouse)
        self.hover.reset(targets)
        self.set_cursor(targets)
        img = self.hover.compose(img, self.info)
        anim = None
        if kind:
            try:
                anim = self.motion.build(kind, old, old_page, old_info, img, self.info, zero, prep)
            except Exception:
                self.log()
        if anim:
            self.precise_timer(True)
            if kind != "fade" and kind != "view":  # text boxes would float over a moving picture
                self.cv.itemconfigure(self.ewin, state="hidden")
                self.cv.itemconfigure(self.mwin, state="hidden")
            self.anim = {"t0": None, "dur": anim[0], "fn": anim[1], "final": img, "id": None}
            self.anim_step()
        else:
            self.show(img)
            self.place_widgets()
            self.hover_kick()

    # ----- hover -----
    def set_cursor(self, targets):
        try:
            self.cv.configure(cursor="hand2" if self.hover.clickable(targets) else "")
        except Exception:
            pass

    def on_move(self, pos):
        self.mouse = pos
        self.last_input = time.perf_counter()
        if self.final is None:
            return
        targets = self.hover.find(self.info, self.ui.hits, pos)
        self.set_cursor(targets)
        self.hover.update(targets)
        if not self.anim:
            self.hover_kick()

    def hover_kick(self):
        if self.hover_id is None and self.hover.busy():
            self.precise_timer(True)
            self.hover.touch()
            self.hover_id = self.after(1, self.hover_tick)

    def hover_tick(self):
        self.hover_id = None
        if self.anim or self.final is None:
            return  # the running animation calls hover_kick when it lands
        started = time.perf_counter()
        try:
            busy = self.hover.step()
            self.show(self.hover.compose(self.final, self.info))
            if self.ov_raw:
                self.show_timer()
        except Exception:
            self.log()
            return
        if busy:
            self.hover_id = self.after(self.next_delay(started), self.hover_tick)
        else:
            self.precise_timer(False)

    def show(self, img):
        if self.tkimg is not None and (self.tkimg.width(), self.tkimg.height()) == img.size:
            self.blit(img)
        else:
            self.tkimg = self.ImageTk.PhotoImage(img)
            self.cv.itemconfigure(self.item, image=self.tkimg)
        self.shown = img

    def blit_boxes(self, img, boxes):
        """Sends the listed rectangles to the screen, merging ones that touch so there are only a few copies."""
        merged = []
        for b in boxes:
            while True:
                for m in merged:
                    if b[0] <= m[2] and m[0] <= b[2] and b[1] <= m[3] and m[1] <= b[3]:
                        u = (min(b[0], m[0]), min(b[1], m[1]), max(b[2], m[2]), max(b[3], m[3]))
                        area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
                        if area(u) <= 1.2 * (area(b) + area(m)):  # don't merge if it would add much empty space
                            merged.remove(m)
                            b = u
                            break
                else:
                    break
            merged.append(b)
        try:
            if sum((b[2] - b[0]) * (b[3] - b[1]) for b in merged) > 0.7 * img.size[0] * img.size[1]:
                self.tkimg.paste(img)
            else:
                for b in merged:
                    self.copy_patch(img, b)
        except Exception:
            self.log()
            self.tkimg.paste(img)
        self.shown = img

    def copy_patch(self, img, box):
        patch = self.ImageTk.PhotoImage(img.crop(box))
        self.tk.call(str(self.tkimg), "copy", str(patch), "-to", box[0], box[1], "-compositingrule", "set")

    def blit(self, img):
        """Sends only the rectangle that changed to the screen. Copying the whole window every frame is the
        single most expensive step in Tk."""
        box = ImageChops.difference(self.shown, img).getbbox() if self.shown is not None else None
        if self.shown is not None and box is None:
            return
        if box and (box[2] - box[0]) * (box[3] - box[1]) < 0.55 * img.size[0] * img.size[1]:
            try:
                self.copy_patch(img, box)
                return
            except Exception:
                self.log()
        self.tkimg.paste(img)

    def anim_step(self):
        a = self.anim
        if not a:
            return
        started = time.perf_counter()
        if a["t0"] is None:
            a["t0"] = started
        t = (started - a["t0"]) * 1000
        img = None
        if t < a["dur"]:
            try:
                img = a["fn"](t)
            except Exception:
                self.log()
        if img is None:  # finished (or failed): land exactly on the real frame
            self.anim = None
            self.precise_timer(False)
            if PERF and a.get("times"):
                n = len(a["times"])
                print(f"[perf] animation: {n} frames, {n / (started - a['t0']):.0f} fps, draw "
                      f"{sum(x for x, _ in a['times']) / n * 1000:.1f} ms, screen "
                      f"{sum(y for _, y in a['times']) / n * 1000:.1f} ms per frame", flush=True)
            self.show(a["final"])
            self.place_widgets()
            self.hover.reset(self.hover.find(self.info, self.ui.hits, self.mouse))
            self.hover_kick()
            return
        drawn = time.perf_counter()
        dirty = getattr(a["fn"], "dirty", None)
        if dirty is None or self.tkimg is None:
            self.show(img)
        else:
            self.blit_boxes(img, dirty)
        if PERF:
            a.setdefault("times", []).append((drawn - started, time.perf_counter() - drawn))
        a["id"] = self.after(self.next_delay(started), self.anim_step)

    def stop_anim(self):
        if self.anim:
            if self.anim["id"]:
                self.after_cancel(self.anim["id"])
            self.anim = None
            self.precise_timer(False)

    def place_widgets(self):
        ui, S = self.ui, self.ui.S
        if ui.entry_rect:
            self.place_entry(self.ewin, self.entry, ui.entry_rect, ui.entry_bg or hx(ui.card), S)
        else:
            self.cv.itemconfigure(self.ewin, state="hidden")
        m = ui.modal
        if m and ui.modal_rect:
            self.place_entry(self.mwin, self.mentry, ui.modal_rect, ui.modal_bg or hx(mix(ui.base, TEXT, 0.16)), S)
            self.mentry.config(show="\u2022" if (m.get("secret") and not m.get("reveal")) else "")  # dots for passwords
            if self.cur_modal != m["id"]:
                self.cur_modal = m["id"]
                self.mq.set(m["init"])
                self.mentry.focus_force()
                self.mentry.select_range(0, "end")
        else:
            self.cv.itemconfigure(self.mwin, state="hidden")
            self.cur_modal = None

    def tick_timer(self):
        self.ov_raw = self.ui.render_timer()
        self.show_timer()

    def show_timer(self):
        img, x, y = self.ov_raw
        img = self.hover.compose(img, self.info, (x, y))  # keep button glow visible on the ticking card
        self.ovimg = self.ImageTk.PhotoImage(img)
        self.cv.itemconfigure(self.ov, image=self.ovimg, state="normal")
        self.cv.coords(self.ov, x, y)

    def scheduled_lock(self):
        if self.lock or time.time() - self.sched_at < 5:
            return
        self.sched_at, st, now = time.time(), try_settings(), datetime.now()
        for it in (st or {}).get("schedule", []):
            if not (it.get("lock") and it.get("on", True)):
                continue
            try:
                h, m = map(int, it["time"].split(":"))
                length = int(it["min"])
            except (KeyError, TypeError, ValueError):
                continue  # a damaged entry is skipped instead of raising on every refresh
            wait, today = h * 60 + m - (now.hour * 60 + now.minute), now.date().isoformat()
            if wait == 1 and (it["time"], today) not in self.warned:
                self.warned.add((it["time"], today))
                popup("The flip clock lock starts in 1 minute. Save your work.")
            elif -2 <= wait <= 0 and it.get("last") != today:
                it["last"] = today
                save_settings(st)
                self.mt.clear()
                self.sync()
                self.ui.modal = None
                return self.start_lock(length * 60)

    def loop(self):
        try:
            self.scheduled_lock()
            ui = self.ui
            if not self.hidden:  # hidden in the tray: don't re-read and parse the history file
                self.sync()
            try:
                while True:
                    self.voice_item(self.vq.get_nowait())
            except queue.Empty:
                pass
            try:
                while True:
                    self.tray_cmd(self.tq.get_nowait())
            except queue.Empty:
                pass
            if os.path.exists(SHOW_FILE):  # the app was launched again: bring this window back
                try:
                    os.remove(SHOW_FILE)
                except OSError:
                    pass
                self.show_window()
            if not tracker_alive():
                check_focus(ui.st)
                if time.time() - self.last_spawn > 20:  # try to (re)start it, but never more than every 20s
                    self.last_spawn = time.time()
                    ensure_tracker(0)
            if self.hidden:
                self.defer_since = None  # nothing to redraw while hidden in the tray
            elif not ui.modal and not self.anim and self.hover_id is None:  # never interrupt something moving
                if self.sig() != self.last_sig:
                    # a redraw caused by new data (not by you) waits until the mouse is still, but never longer than 4 s
                    now = time.perf_counter()
                    self.defer_since = self.defer_since or now
                    if now - self.last_input > 0.4 or now - self.defer_since > 4:
                        self.defer_since = None
                        self.frame()
                elif ui.page == "Focus" and ui.st["fs"]["end"]:
                    sec = int(ui.fs_left())
                    if sec != self.last_sec:
                        self.last_sec = sec
                        self.tick_timer()
        except Exception:
            self.log()
        self.after(250, self.loop)

    def toggle_voice(self):
        """Click once to start talking to the app, click again to stop."""
        if self.ui.locked:
            return
        if self.vsession and self.vsession.is_alive():
            self.vsession.stop()
            return
        self.ui.voice = "wait"
        self.vsession = VoiceSession(self)
        self.vsession.start()

    def voice_item(self, item):
        """Runs on the window thread: what the listener heard is carried out here, with the same code the buttons use."""
        ui = self.ui
        if item["kind"] == "error":
            ui.voice = False
            self.act(lambda: ui.open_modal("Voice control", item["msg"], kind="info"))
            return
        try:
            def work():
                cmd = understand_best(item["alts"], voice_ctx(ui))
                reply, end = execute(cmd, ui)
                ui.voice_text = {"heard": cmd["heard"], "reply": reply, "t": time.time()}
                item["out"] = (reply, end)
                return True
            self.act(work)
        finally:
            if item["out"] is None:
                item["out"] = ("Sorry, something went wrong.", False)
            item["done"].set()

    def wallpaper_dialog(self, ui):
        """Lets you pick any picture on your computer as the window background."""
        path = filedialog.askopenfilename(title="Choose a background photo",
                                          filetypes=[("Pictures", "*.jpg *.jpeg *.png *.webp *.bmp *.gif"), ("All files", "*.*")])
        if not path:
            return
        try:
            with Image.open(path) as im:
                im.verify()
        except Exception:
            ui.open_modal("Wallpaper", "That file could not be opened as a picture.", kind="info")
            return
        ui.st["wallpaper"] = path
        ui.set("theme", "Custom")

    def set_window_icon(self):
        """Title bar and taskbar icon: always the ScreenTime icon from assets/ (it does not follow your own logo)."""
        try:
            if SYSTEM == "Windows" and os.path.isfile(ICON_ICO):
                self.iconbitmap(default=ICON_ICO)
            else:
                self._icon_img = self.ImageTk.PhotoImage(app_icon(64))
                self.iconphoto(True, self._icon_img)
        except Exception:
            try:
                self._icon_img = self.ImageTk.PhotoImage(app_icon(64))
                self.iconphoto(True, self._icon_img)
            except Exception:
                pass

    def logo_changed(self):
        self.pcache.clear()  # prepared pages still show the old logo (the taskbar/tray icon is fixed and stays)

    def logo_dialog(self, ui):
        """Lets you pick your logo: it is shrunk to a PNG kept in your user folder and shown top-left."""
        path = filedialog.askopenfilename(title="Choose your logo",
                                          filetypes=[("Pictures", "*.png *.jpg *.jpeg *.webp *.bmp *.gif *.ico"), ("All files", "*.*")])
        if not path:
            return
        try:
            with Image.open(path) as im:
                im = im.convert("RGBA")
                im.thumbnail((512, 512), RESAMPLE)
                tmp = LOGO_HOME + ".tmp"
                im.save(tmp, "PNG")
            os.replace(tmp, LOGO_HOME)
        except Exception:
            if ui.modal:
                ui.modal["err"] = "That file could not be opened as a picture."
            return
        if ui.modal:
            ui.modal["err"] = ""
        self.logo_changed()

    def logo_reset(self):
        try:
            os.remove(LOGO_HOME)
        except OSError:
            pass
        self.logo_changed()

    def export_dialog(self, ui):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="screentime.csv")
        if path:
            ui.export_to(path)
            ui.open_modal("Exported", f"Your usage data was saved to {path}", kind="info")


# ---------------- voice assistant: understands you, controls the whole program, answers out loud ----------------
UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
ALIASES = {"vs code": "VS Code", "vscode": "VS Code", "visual studio code": "VS Code", "code": "VS Code",
           "google chrome": "Chrome", "chrome": "Chrome", "microsoft edge": "Edge", "edge": "Edge",
           "firefox": "Firefox", "brave": "Brave", "spotify": "Spotify", "discord": "Discord", "steam": "Steam",
           "telegram": "Telegram", "whatsapp": "WhatsApp", "whats app": "WhatsApp", "slack": "Slack",
           "word": "Word", "microsoft word": "Word", "excel": "Excel", "microsoft excel": "Excel",
           "powerpoint": "PowerPoint", "power point": "PowerPoint", "outlook": "Outlook", "notion": "Notion",
           "figma": "Figma", "zoom": "Zoom", "teams": "Teams", "microsoft teams": "Teams", "vlc": "VLC",
           "obs": "OBS", "terminal": "Terminal", "file explorer": "File Explorer", "explorer": "File Explorer",
           "visual studio": "Visual Studio", "python": "Python"}
PAGES = {"Dashboard": r"dashboard|home|main page|start page", "Overview": r"overview|screen time|summary|total time",
         "Apps": r"apps|applications|app usage", "Focus": r"focus|focus page", "Limits": r"limits|limit page",
         "Reports": r"reports?|weekly report|statistics|stats", "Settings": r"settings?|preferences|options"}
ACCENTS = {"coral": "#f2a590", "salmon": "#f2a590", "pink": "#f2a590", "orange": "#f2a590", "green": "#9fc4a0",
           "lime": "#c9d6a3", "sand": "#e8c9a0", "yellow": "#e8c9a0", "gold": "#e8c9a0", "teal": "#a5c9c9",
           "blue": "#a5c9c9", "aqua": "#a5c9c9"}
EXAMPLES = ["focus for 25 minutes", "adjust the focus session to 5 hours", "pause the session", "resume", "stop the session",
            "add 10 minutes to the session", "how much screen time today", "how long did I use Chrome this week",
            "what is my most used app", "how much time do I have left", "open reports", "show the overview",
            "go to settings", "show this month", "set a Chrome limit to 2 hours", "remove the Discord limit",
            "set my daily limit to 6 hours", "block Discord", "unblock Steam", "pause tracking", "resume tracking",
            "turn on focus mode", "turn off idle detection", "change the theme to ocean", "schedule a focus session at 9 am",
            "export my data", "mute", "stop listening"]


def words_to_digits(text):
    """'twenty five' -> '25', 'one hundred and five' -> '105', 'a hundred' -> '100'."""
    toks, out, cur, i = text.split(), [], None, 0

    def flush():
        nonlocal cur
        if cur is not None:
            out.append(str(cur))
            cur = None

    while i < len(toks):
        tok = toks[i]
        v = UNITS.get(tok, TENS.get(tok))
        nxt = toks[i + 1] if i + 1 < len(toks) else ""
        if v is not None:
            if cur is None:
                cur = v
            elif (v < 10 and cur % 10 == 0 and cur % 100 >= 20) or (cur >= 100 and cur % 100 == 0 and v < 100):
                cur += v
            else:
                flush()
                cur = v
        elif tok == "hundred":
            if cur is None:
                cur = 100
            elif 0 < cur < 10:
                cur *= 100
            else:
                flush()
                cur = 100
        elif tok == "a" and nxt == "hundred":
            pass
        elif tok == "and" and cur is not None and cur >= 100 and (nxt in UNITS or nxt in TENS):
            pass
        else:
            flush()
            out.append(tok)
        i += 1
    flush()
    return " ".join(out)


def base_norm(text):
    t = text.lower().replace("&", " and ").replace("-", " ")
    t = re.sub(r"\b([ap])\.\s?m\.?", r"\1m", t)
    t = t.replace("'", "").replace("\u2019", "")
    t = re.sub(r"[^a-z0-9:. ]", " ", t)
    t = re.sub(r"(?<!\d)[.:]|[.:](?!\d)", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def normalize(text):
    t = base_norm(text)
    for _ in range(5):
        n = re.sub(r"^(hey|ok|okay|hi|hello|yo)\s+(screen ?time|assistant|computer)\b\s*", "", t)
        n = re.sub(r"^(hey|ok|okay|yo|please|kindly|so|um|uh|well|now|just|and|then)\b\s*", "", n)
        n = re.sub(r"^(can|could|would|will) you( please)?\s*", "", n)
        n = re.sub(r"^(i want you to|i want to|i would like to|id like to|i need to|i wanna|i need you to|"
                   r"lets|let us|go ahead and)\s*", "", n)
        if n == t:
            break
        t = n
    t = re.sub(r"\s*(please|for me|thanks|thank you)$", "", t)
    return words_to_digits(t)


def parse_duration(t, default=None):
    """Minutes (float) found in the text, or None. default = 'min' or 'hour' for a bare number."""
    t = re.sub(r"\b(three quarters|3 quarters) (of )?(an? )?hour\b", "45 minutes", t)
    t = re.sub(r"\b(a )?quarter (of )?(an? )?hour\b", "15 minutes", t)
    t = re.sub(r"\bhalf (of )?(an? )?hour\b|\ban? half hour\b", "30 minutes", t)
    t = re.sub(r"\b(?:an?)\s+(hour|minute)s?\b", r"1 \1", t)
    total, found = 0.0, False
    m = re.search(r"(\d+(?:\.\d+)?) and (?:a )?half (hours?|hrs?|minutes?|mins?)\b", t)
    if m:
        total += (float(m.group(1)) + 0.5) * (60 if m.group(2).startswith("h") else 1)
        found, t = True, t.replace(m.group(0), " ")
    m = re.search(r"(\d+(?:\.\d+)?) (hours?|hrs?|minutes?|mins?) and (?:a )?half\b", t)
    if m:
        total += float(m.group(1)) * (60 if m.group(2).startswith("h") else 1) + (30 if m.group(2).startswith("h") else 0.5)
        found, t = True, t.replace(m.group(0), " ")
    hrs = re.findall(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|hr|h)\b", t)
    mns = re.findall(r"(\d+(?:\.\d+)?)\s*(?:minutes?|mins?|min|m)\b", t)
    if hrs or mns:
        total += sum(float(x) * 60 for x in hrs) + sum(float(x) for x in mns)
        found = True
        if hrs and not mns:  # "1 hour 30" -> 90 minutes
            m = re.search(r"\d+(?:\.\d+)?\s*(?:hours?|hrs?|hr|h)\s*(?:and\s*)?(\d{1,2})\b(?!\s*(?:h|m|%))", t)
            if m:
                total += float(m.group(1))
    if found:
        return total
    if default:
        m = re.search(r"\b(\d+(?:\.\d+)?)\b", t)
        if m:
            return float(m.group(1)) * (60 if default == "hour" else 1)
    return None


def parse_clock(t):
    """A time of day in the text -> ('HH:MM', text without it), or (None, t)."""
    m = re.search(r"\b(?:at\s+)?(\d{1,2})(?:[: ](\d{2}))?\s*(am|pm)\b", t)
    if m:
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
        if 1 <= h <= 12 and mi < 60:
            h = (0 if h == 12 else h) + (12 if ap == "pm" else 0)
            return f"{h:02d}:{mi:02d}", t.replace(m.group(0), " ")
    m = re.search(r"\bat\s+(\d{1,2}):(\d{2})\b", t)
    if m and int(m.group(1)) < 24 and int(m.group(2)) < 60:
        return f"{int(m.group(1)):02d}:{m.group(2)}", t.replace(m.group(0), " ")
    for word, hh in (("noon", "12:00"), ("midday", "12:00"), ("midnight", "00:00")):
        if re.search(rf"\b{word}\b", t):
            return hh, re.sub(rf"\b{word}\b", " ", t)
    m = re.search(r"\bat\s+(\d{1,2})\b(?!\s*(?:hours?|minutes?|mins?|%))", t)
    if m and 0 <= int(m.group(1)) < 24:
        h = int(m.group(1))
        if h < 12 and re.search(r"\b(evening|afternoon|night)\b", t):
            h += 12
        return f"{h:02d}:00", t.replace(m.group(0), " ")
    return None, t


def say_dur(sec):
    m = int(round(sec / 60))
    if m < 1:
        return "less than a minute"
    h, m = divmod(m, 60)
    parts = ([f"{h} hour{'s' if h != 1 else ''}"] if h else []) + ([f"{m} minute{'s' if m != 1 else ''}"] if m else [])
    return " and ".join(parts)


def session_phrase(minutes):
    minutes = int(round(minutes))
    if minutes < 60:
        return f"a {minutes} minute focus session"
    if minutes % 60 == 0:
        return f"a {minutes // 60} hour focus session"
    return f"a focus session of {say_dur(minutes * 60)}"


def say_clock(hhmm):
    h, m = map(int, hhmm.split(":"))
    return f"{(h + 11) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"


def app_map(ui=None):
    """lower-case spoken name -> the name used in the app."""
    names = set(PRETTY.values())
    if ui is not None:
        names |= set(ui.st.get("limits", {})) | set(ui.st.get("blocked", {}))
        for k in list(ui.data):
            try:
                names |= {pretty(a) for a in get_day(ui.data, k)["apps"]}
            except Exception:
                pass
    m = {n.lower(): n for n in names if n != "System"}
    m.update(ALIASES)
    return m


def find_app(t, amap):
    """The app mentioned in the text -> (name, phrase) or (None, None). Tolerates small mis-hearings."""
    padded = f" {t} "
    for key in sorted(amap, key=len, reverse=True):
        if f" {key} " in padded:
            return amap[key], key
    import difflib
    toks = t.split()
    best = (0.0, None, None)
    for n in (3, 2, 1):
        for i in range(len(toks) - n + 1):
            gram = " ".join(toks[i:i + n])
            if len(gram) < 4:
                continue
            for key in difflib.get_close_matches(gram, list(amap), 1, 0.8):
                r = difflib.SequenceMatcher(None, gram, key).ratio()
                if r > best[0]:
                    best = (r, amap[key], gram)
    return best[1], best[2]


NAV_VERB = r"\b(open|go to|goto|show|take me to|take me|switch to|navigate to|navigate|bring up|display|view|see|visit|jump to|head to)\b"
ON_RE = r"\b(on|enable|enabled|activate|start|resume|continue|unpause|begin|enter)\b"
OFF_RE = r"\b(off|disable|disabled|deactivate|stop|dont|do not|pause|exit|leave|halt)\b"
FLAGS = [("focus_mode", r"focus mode|distraction (free )?mode", "Focus mode"),
         ("paused", r"tracking|tracker|recording", "Tracking"),
         ("idle", r"idle( detection)?|away detection", "Idle detection"),
         ("titles", r"window titles?|track(ing)? titles|titles", "Window title tracking"),
         ("summary", r"daily (summary|recap)|summary notification|recap", "The daily summary"),
         ("startup", r"launch at startup|(launch|start|run|open)( at| on| with)? (startup|boot|login|log in)|at startup", "Launch at startup"),
         ("minimized", r"start minimi[sz]ed|minimi[sz]ed", "Start minimized")]


def find_page(t):
    for page, pat in PAGES.items():
        if re.search(rf"\b({pat})\b", t):
            return page
    return None


def period_of(t):
    if re.search(r"\byesterday\b", t):
        return "yesterday"
    if re.search(r"\blast (weeks?|7 days)\b|\bprevious week\b", t):
        return "lastweek"
    if re.search(r"\bweek\b|\b7 days\b|\bweekly\b", t):
        return "week"
    if re.search(r"\bmonth\b|\b30 days\b|\bmonthly\b", t):
        return "month"
    return "today"


def understand(text, ctx=None):
    """Turns a sentence into a command dict {'intent': ..., ...}. Never raises."""
    ctx = ctx or {}
    base = base_norm(text)

    def cmd(intent, **kw):
        d = {"intent": intent, "heard": text}
        d.update(kw)
        return d

    if not base:
        return cmd("unknown")
    if re.search(r"\b(stop|quit|exit|end|cancel|close|dont)\s+(listening|voice|the voice)\b", base) or \
            re.fullmatch(r"(goodbye|good bye|bye|bye bye|thats all|that is all|never ?mind|go to sleep|im done|i am done)", base):
        return cmd("sleep")
    if re.fullmatch(r"(thanks|thank you|thank you so much|thanks a lot|cheers|great|perfect|nice)", base):
        return cmd("thanks")
    if re.fullmatch(r"(hello|hi|hey|hey there|good morning|good evening)( screen ?time)?", base):
        return cmd("hello")
    t = normalize(text)
    if not t:
        return cmd("unknown")
    has = lambda pat: re.search(pat, t) is not None
    amap = ctx.get("apps") or app_map()

    if (has(r"^(help|what can you do|what can i say|what do you understand)") or has(r"\bwhat can (you|i) (do|say)\b")
            or (len(t.split()) <= 5 and has(r"\b(help|commands)\b"))):
        return cmd("help")
    if has(r"\b(delete|erase|wipe|clear|reset)\b.*\b(history|data|everything|usage)\b"):
        return cmd("refuse")
    if has(r"\b(mute|be quiet|stop talking|stop speaking|dont (talk|speak)|silence)\b"):
        return cmd("flag", key="voice_reply", value=False, label="Voice replies")
    if has(r"\b(unmute|speak to me|talk to me|start talking|speak up)\b|\bvoice (replies|responses|reply) on\b"):
        return cmd("flag", key="voice_reply", value=True, label="Voice replies")

    # ----- questions -----
    question = has(r"\b(how (much|long|many|often)|what( is|s| was| are)?|whats|which|tell me|do i have|did i|have i|am i|"
                   r"are there|is there)\b") or has(r"^(is|are) (the )?(tracking|tracker|it)\b")
    if question or has(r"\b(time left|time remaining|remaining time)\b"):
        q = _query(t, amap, cmd)
        if q:
            return q

    # ----- go to a page / change the view -----
    page = find_page(t)
    nav = has(NAV_VERB)
    if nav and page and not has(r"\b(set|adjust|change|add|remove|delete|clear|block|unblock|schedule|export)\b"):
        wk = None
        if page == "Reports":
            wk = 1 if has(r"\blast weeks?\b") else 2 if has(r"\b(2|two) weeks ago\b") else 3 if has(r"\b(3|three) weeks ago\b") else 0
        rng = "Day" if has(r"\btoday\b|\bday\b") else "Week" if has(r"\bweek(ly)?\b") else "Month" if has(r"\bmonth(ly)?\b") else None
        return cmd("nav", page=page, wk=wk, range=rng)

    # ----- on/off settings -----
    for key, pat, label in FLAGS:
        if has(rf"\b({pat})\b"):
            off, on = has(OFF_RE), has(ON_RE)
            if key == "startup" and has(r"\b(launch|start|run|open)\b") and not (off or has(r"\b(on|enable|activate)\b")):
                on = True
            if key == "paused":
                if off and not has(r"\b(resume|continue|unpause|start|begin|enable)\b"):
                    return cmd("flag", key="paused", value=True, label=label, word="paused")
                if on:
                    return cmd("flag", key="paused", value=False, label=label, word="running")
            elif off:
                return cmd("flag", key=key, value=False, label=label)
            elif on:
                return cmd("flag", key=key, value=True, label=label)
            elif has(r"\b(toggle|flip|switch)\b"):
                return cmd("flag", key=key, value=None, label=label)
            return cmd("ask", say=f"Do you want {label.lower()} on or off?")

    # ----- limits -----
    if has(r"\blimit\b") or has(r"\b(daily|overall) (limit|goal)\b"):
        app, phrase = find_app(t, amap)
        mins = parse_duration(t, "hour")
        remove = has(r"\b(remove|delete|clear|cancel|drop|get rid of|reset)\b")
        off = has(r"\b(pause|disable|turn off|deactivate)\b")
        on = has(r"\b(enable|turn on|resume|activate)\b")
        if app:
            if remove:
                return cmd("limit", op="remove", app=app)
            if off:
                return cmd("limit", op="off", app=app)
            if on and mins is None:
                return cmd("limit", op="on", app=app)
            if mins is not None:
                return cmd("limit", op="set", app=app, minutes=mins)
            return cmd("ask", say=f"How long should the daily limit for {app} be?")
        if mins is not None:
            return cmd("limit", op="overall", minutes=mins)
        if has(r"\b(daily|overall|my|total)\b"):
            return cmd("ask", say="How many hours should your daily limit be?")

    # ----- block / unblock apps during focus -----
    if has(r"\b(block|unblock|allow)\b") and not has(r"\blimit\b"):
        app, _ = find_app(t, amap)
        if app:
            return cmd("block", app=app, value=not has(r"\b(unblock|allow)\b"))
        return cmd("ask", say="Which app do you want to block?")

    # ----- theme / accent -----
    for th in THEMES:
        if th != "Custom" and re.search(rf"\b{th.lower()}\b", t) and has(r"\b(theme|background|backdrop|look|change|switch|use|make|set)\b"):
            return cmd("theme", name=th)
    if has(r"\b(accent|colou?r)\b"):
        for word, hexv in ACCENTS.items():
            if re.search(rf"\b{word}\b", t):
                return cmd("accent", hex=hexv, word=word)

    # ----- schedule / export -----
    if has(r"\bschedules?\b") or (has(r"\b(every day|daily|each day)\b") and has(r"\bfocus\b")):
        if has(r"\b(clear|remove|delete|cancel|reset)\b"):
            when, _ = parse_clock(t)
            return cmd("schedule", op="clear", when=when)
        when, rest = parse_clock(t)
        if when:
            return cmd("schedule", op="add", when=when, minutes=parse_duration(rest, "min"))
        return cmd("ask", say="What time should the daily focus session start?")
    if has(r"\bexport\b") or has(r"\bdownload\b.*\b(data|csv|history)\b") or has(r"\bsave\b.*\b(csv|data)\b"):
        return cmd("export")

    # ----- focus session -----
    delta_up = has(r"\b(extend|add|increase|lengthen|plus|more)\b") and not has(r"\b(set|adjust)\b")
    delta_dn = has(r"\b(shorten|reduce|decrease|cut|less|minus|take off|remove)\b")
    focus_word = has(r"\b(focus|session|timer|pomodoro|study|deep work)\b")
    mins = parse_duration(t, "min")
    pronoun = has(r"\b(make|set|change|adjust|extend|shorten) (it|that|this)\b")
    if focus_word or pronoun or has(r"^(pause|resume|continue|stop|start|begin|end|cancel|unpause|hold)( it)?$"):
        if (delta_up or delta_dn) and mins is not None and not has(r"\b(set|adjust)\b"):
            return cmd("focus", action="delta", minutes=mins if delta_up else -mins)
        if has(r"\b(set|change|adjust|make|modify|update|edit|switch|put)\b") and mins is not None \
                and not has(r"\b(start|begin|stop|pause|end)\b"):
            return cmd("focus", action="set", minutes=mins)
        if has(r"\b(stop|end|cancel|finish|quit|abort|terminate|reset)\b"):
            return cmd("focus", action="end")
        if has(r"\b(pause|hold|freeze)\b"):
            return cmd("focus", action="pause")
        if has(r"\b(resume|continue|unpause|keep going)\b"):
            return cmd("focus", action="start", minutes=mins)
        if has(r"\b(start|begin|launch|run|go|kick off|activate|initiate)\b") or mins is not None:
            return cmd("focus", action="start", minutes=mins)
        if has(r"\b(set|adjust|change|make)\b"):
            return cmd("ask", say="How long should the focus session be?")

    # ----- a bare page name, a range, or a plain question without a question word -----
    if page and re.fullmatch(rf"(the )?(my )?({PAGES[page]})( page| tab| screen)?", t):
        return cmd("nav", page=page, wk=None, range=None)
    if page and nav:
        return cmd("nav", page=page, wk=None, range=None)
    if has(r"\b(show|view|see|display|switch to)\b") and has(r"\b(today|week|weekly|month|monthly)\b"):
        return cmd("nav", page=None, wk=None, range="Day" if has(r"\btoday\b") else "Week" if has(r"\bweek") else "Month")
    q = _query(t, amap, cmd, loose=True)
    return q or cmd("unknown")


def _query(t, amap, cmd, loose=False):
    has = lambda pat: re.search(pat, t) is not None
    p = period_of(t)
    if has(r"\b(left|remaining)\b") and has(r"\b(focus|session|timer)\b") and not has(r"\blimit|daily\b"):
        return cmd("query", metric="focus_left", period=p)
    if has(r"\b(is|are)\b.*\b(tracking|tracker)\b|\btracking (on|running|working)\b|\bis it tracking\b"):
        return cmd("query", metric="tracker", period=p)
    if has(r"\b(left|remaining|remain)\b") or has(r"\b(can i|am i)\b.*\b(use|over|within)\b") or \
            (has(r"\blimit\b") and has(r"\b(what|how|whats|am i)\b")):
        app, _ = find_app(t, amap)
        return cmd("query", metric="left", period="today", app=app)
    if has(r"\bstreak\b"):
        return cmd("query", metric="streak", period=p)
    if has(r"\b(most|top|biggest|longest|favou?rite)\b.*\b(app|apps|used)\b|\bwhich app\b|\bwhat app\b"):
        return cmd("query", metric="top", period=p)
    if has(r"\bidle|away\b"):
        return cmd("query", metric="idle", period=p)
    if has(r"\bswitch(es|ed)?\b"):
        return cmd("query", metric="switches", period=p)
    if has(r"\bfocus(ed)?\b|\bsessions?\b") and (has(r"\bhow\b|\bdid\b|\bhave\b") or loose):
        return cmd("query", metric="focus", period=p)
    app, _ = find_app(t, amap)
    if app and (has(r"\b(how|use|used|spend|spent|time|long)\b") or loose):
        return cmd("query", metric="app", period=p, app=app)
    if has(r"\b(screen ?time|usage|used|spent|spend|pc|computer|time|total)\b") and (
            has(r"\bhow\b|\bwhat|\bwhats\b|\btell me\b") or loose):
        return cmd("query", metric="total", period=p)
    return None


def understand_best(alts, ctx=None):
    """Several alternative transcripts from the recogniser: use the first one that makes sense."""
    first = None
    for a in alts:
        c = understand(a, ctx)
        first = first or c
        if c["intent"] != "unknown":
            return c
    return first or {"intent": "unknown", "heard": ""}


def voice_ctx(ui):
    return {"apps": app_map(ui), "page": ui.page}


# ---------------- carrying a command out ----------------
def _period_keys(p):
    today = date.today()
    spans = {"today": (0, 1), "yesterday": (1, 1), "week": (0, 7), "lastweek": (7, 7), "month": (0, 30)}
    a, n = spans[p]
    return [(today - timedelta(a + i)).isoformat() for i in range(n)]


PERIOD_WORD = {"today": "today", "yesterday": "yesterday", "week": "this week", "lastweek": "last week", "month": "this month"}


def execute(cmd, ui):
    """Runs the command on the UI object (the same one the buttons use). Returns (sentence to say, stop_listening)."""
    it = cmd["intent"]
    try:
        fn = globals().get("_do_" + it)
        if fn is None:
            return ("Sorry, I didn't understand that. " + _suggest(cmd.get("heard", ""))), False
        out = fn(cmd, ui)
        return (out if isinstance(out, tuple) else (out, False))
    except Exception:
        log_error()
        return "Sorry, something went wrong with that command.", False


def _suggest(heard):
    import difflib
    m = difflib.get_close_matches(base_norm(heard), [base_norm(e) for e in EXAMPLES], 1, 0.45)
    if m:
        return f"Did you mean: {EXAMPLES[[base_norm(e) for e in EXAMPLES].index(m[0])]}?"
    return "Try: focus for 25 minutes, or say help."


def _do_unknown(cmd, ui):
    return "Sorry, I didn't understand that. " + _suggest(cmd.get("heard", ""))


def _do_ask(cmd, ui):
    return cmd["say"]


def _do_hello(cmd, ui):
    return "Hi! What would you like to do?"


def _do_thanks(cmd, ui):
    return "You're welcome."


def _do_sleep(cmd, ui):
    return "Okay, I'll stop listening.", True


def _do_help(cmd, ui):
    return ("I can control everything. Try: focus for 25 minutes. Adjust the session to 5 hours. How much screen time today. "
            "Open reports. Set a Chrome limit to 2 hours. Block Discord. Pause tracking. Change the theme to ocean. "
            "Or say stop listening.")


def _do_refuse(cmd, ui):
    return "For safety, deleting your history has to be done by hand in Settings."


def _do_nav(cmd, ui):
    page, rng, wk = cmd.get("page"), cmd.get("range"), cmd.get("wk")
    named = page
    if rng:
        ui.range = rng
    if page:
        ui.go(page)
        if wk:
            ui.wk = wk
    elif ui.page not in ("Dashboard", "Overview"):
        ui.go("Dashboard")
    page = page or ui.page
    if rng and not named:
        return f"Showing {PERIOD_WORD[{'Day': 'today', 'Week': 'week', 'Month': 'month'}[rng]]}."
    if page == "Overview":
        a = ui.agg([date.today().isoformat()])["active"]
        return f"Here's your overview. Today you've used your computer for {say_dur(a)}."
    if rng and not wk:
        return f"Showing {PERIOD_WORD[{'Day': 'today', 'Week': 'week', 'Month': 'month'}[rng]]} on the {page} page."
    if page == "Reports" and wk:
        return f"Opening the Reports page for {ui.WEEKS[wk].lower()}."
    return f"Opening {page}." if page != "Settings" else "Opening the settings."


def _do_flag(cmd, ui):
    key, val, label = cmd["key"], cmd["value"], cmd["label"]
    if val is None:
        val = not ui.st[key]
    if key == "startup":
        try:
            set_autostart(val)
        except Exception as e:
            return f"I couldn't change that: {e}"
    if key == "voice_reply":
        ui.set(key, val)
        return "Voice replies are on." if val else "Voice replies are off."
    ui.set(key, val)
    if key == "paused":
        return "Tracking is paused." if val else "Tracking is running again."
    if key == "focus_mode":
        return "Focus mode is on. Distracting apps will be blocked until 5 PM." if val else "Focus mode is off."
    return f"{label} is {'on' if val else 'off'}."


def _do_focus(cmd, ui):
    a, minutes = cmd["action"], cmd.get("minutes")
    fs = ui.st["fs"]
    running = bool(fs["end"])
    paused = not running and fs["left"] is not None
    active = running or paused
    if minutes is not None and a in ("set", "start") and minutes > 600:
        return "The longest focus session is 10 hours."
    if a == "delta":
        new = fs["len"] / 60 + minutes
        if new < 1:
            return "That would make the session shorter than a minute."
        if new > 600:
            return "The longest focus session is 10 hours."
        ui.set_len(new)
        verb = "Extended" if minutes > 0 else "Shortened"
        return f"{verb} the focus session by {say_dur(abs(minutes) * 60)}. It is now {say_dur(ui.st['fs']['len'])} long."
    if a == "set":
        if minutes is None or minutes < 1:
            return "How long should the focus session be?"
        ui.set_len(minutes)
        if active and not (ui.st["fs"]["end"] or ui.st["fs"]["left"] is not None):
            return "That's less than you've already done, so I finished the session."
        return f"Adjusted to {session_phrase(minutes)}."
    if a == "start":
        if minutes is not None:
            if minutes < 1:
                return "How long should the focus session be?"
            ui.set_len(minutes)
        if running and minutes is None:
            return f"A focus session is already running, with {say_dur(ui.fs_left())} left."
        if running and ui.st["fs"]["end"]:
            return f"Adjusted to {session_phrase(minutes)}."
        if not ui.st["fs"]["end"]:
            ui.fs_toggle()
        if paused:
            return f"Resumed the focus session, with {say_dur(ui.fs_left())} left."
        return f"Started {session_phrase(ui.st['fs']['len'] / 60)}."
    if a == "pause":
        if not running:
            return "There's no running focus session to pause."
        ui.fs_toggle()
        return f"Paused the focus session, with {say_dur(ui.fs_left())} left."
    if a == "end":
        if not active:
            return "There's no focus session to end."
        done = fs["len"] - ui.fs_left()
        ui.fs_end()
        return "Ended the focus session." + (f" You focused for {say_dur(done)}." if done >= 60 else "")
    return "Okay."


def _do_limit(cmd, ui):
    op, app = cmd["op"], cmd.get("app")
    lims = ui.st["limits"]
    if op == "overall":
        h = cmd["minutes"] / 60
        if not 0.5 <= h <= 24:
            return "Your daily limit can be between half an hour and 24 hours."
        ui.set("overall", h * 3600)
        return f"Set your daily limit to {say_dur(h * 3600)}."
    if op == "set":
        h = cmd["minutes"] / 60
        if not 0 < h <= 24:
            return "A limit can be between a minute and 24 hours."
        lims[app] = {"sec": h * 3600, "on": True}
        save_settings(ui.st)
        return f"Set a daily limit of {say_dur(h * 3600)} for {app}."
    if app not in lims:
        return f"There's no limit set for {app}."
    if op == "remove":
        lims.pop(app)
        save_settings(ui.st)
        return f"Removed the limit for {app}."
    lims[app]["on"] = op == "on"
    save_settings(ui.st)
    return f"The {app} limit is {'on' if op == 'on' else 'paused'}."


def _do_block(cmd, ui):
    app, val = cmd["app"], cmd["value"]
    ui.st["blocked"][app] = val
    save_settings(ui.st)
    return f"{app} will be blocked during focus." if val else f"{app} is no longer blocked."


def _do_theme(cmd, ui):
    ui.set("theme", cmd["name"])
    return f"Switched to the {cmd['name']} theme."


def _do_accent(cmd, ui):
    ui.set("accent", cmd["hex"])
    return f"Changed the accent color to {cmd['word']}."


def _do_schedule(cmd, ui):
    sc = ui.st["schedule"]
    if cmd["op"] == "clear":
        if cmd.get("when"):
            n = len(sc)
            sc[:] = [s for s in sc if s.get("time") != cmd["when"]]
            save_settings(ui.st)
            return f"Removed the {say_clock(cmd['when'])} schedule." if len(sc) < n else "I couldn't find that schedule."
        sc.clear()
        save_settings(ui.st)
        return "Cleared all focus schedules."
    if len(sc) >= 4:
        return "You can keep up to 4 schedules. Remove one first."
    m = int(round(cmd.get("minutes") or ui.st["fs"]["len"] / 60))
    sc.append({"time": cmd["when"], "min": max(1, min(600, m)), "on": True})
    sc.sort(key=lambda it: it["time"])
    save_settings(ui.st)
    return f"Scheduled {session_phrase(m)} every day at {say_clock(cmd['when'])}."


def _do_export(cmd, ui):
    path = os.path.join(HOME, "screentime_export.csv")
    ui.export_to(path)
    return "Exported your usage data to screentime_export dot csv in your home folder."


def _do_query(cmd, ui):
    m, p, app = cmd["metric"], cmd.get("period", "today"), cmd.get("app")
    when = PERIOD_WORD[p]
    fs = ui.st["fs"]
    if m == "tracker":
        if ui.st["paused"]:
            return "Tracking is paused."
        return "Yes, tracking is running in the background." if tracker_alive() else "The background tracker isn't running right now."
    if m == "focus_left":
        if fs["end"]:
            return f"{say_dur(ui.fs_left())} left in your focus session."
        if fs["left"] is not None:
            return f"Your focus session is paused, with {say_dur(ui.fs_left())} left."
        return f"No focus session is running. The length is set to {say_dur(fs['len'])}."
    if m == "streak":
        n = ui.streak()
        return f"Your focus streak is {n} day{'s' if n != 1 else ''}."
    A = ui.agg(_period_keys(p))
    if m == "left":
        today = ui.agg([date.today().isoformat()])
        if app and app in ui.st["limits"]:
            sec = ui.st["limits"][app]["sec"]
            used = today["apps"].get(app, 0)
            return (f"You have {say_dur(sec - used)} left for {app}." if used < sec
                    else f"You've used up your {app} limit of {say_dur(sec)}.")
        lim = ui.st["overall"]
        left = lim - today["active"]
        return (f"You have {say_dur(left)} left of your {say_dur(lim)} daily limit." if left > 0
                else f"You're over your daily limit by {say_dur(-left)}.")
    if m == "top":
        top = sorted(A["apps"].items(), key=lambda kv: -kv[1])
        return (f"Your most used app {when} is {top[0][0]}, at {say_dur(top[0][1])}." if top
                else f"I haven't tracked any apps {when} yet.")
    if m == "idle":
        return f"You were idle or away for {say_dur(A['idle'])} {when}."
    if m == "switches":
        return f"You switched apps {A['switches']} times {when}."
    if m == "focus":
        n = A["sessions"]
        return f"You focused for {say_dur(A['focus'])} {when}, across {n} session{'s' if n != 1 else ''}." if A["focus"] else \
            f"You haven't completed a focus session {when}."
    if m == "app":
        s = A["apps"].get(app, 0)
        return f"You've spent {say_dur(s)} on {app} {when}." if s else f"I haven't tracked any time on {app} {when}."
    days = sum(1 for k in _period_keys(p) if k in ui.data and get_day(ui.data, k)["active"] > 0)
    out = f"Your screen time {when} is {say_dur(A['active'])}."
    if p in ("week", "lastweek", "month") and days > 1:
        out += f" That's about {say_dur(A['active'] / days)} a day."
    return out


# ---------------- speaking ----------------
class Speaker:
    """Reads replies out loud with the voice already installed on the computer (no extra packages needed)."""
    PS = ("[Console]::InputEncoding=[Text.Encoding]::UTF8;[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
          "Add-Type -AssemblyName System.Speech;$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
          "[Console]::Out.WriteLine('ready');[Console]::Out.Flush();"
          "while($true){$l=[Console]::In.ReadLine();if($l -eq $null){break};"
          "if($l.Length -gt 0){$s.Speak($l)};[Console]::Out.WriteLine('done');[Console]::Out.Flush()}")

    def __init__(self):
        self.q, self.lock, self.pending, self.gen = queue.Queue(), threading.Lock(), 0, 0
        self.proc, self.worker, self.tool = None, None, None

    def available(self):
        if SYSTEM == "Windows":
            return True
        if SYSTEM == "Darwin":
            return bool(shutil.which("say"))
        for tool in ("spd-say", "espeak-ng", "espeak"):
            if shutil.which(tool):
                self.tool = tool
                return True
        return False

    def say(self, text):
        text = re.sub(r"\s+", " ", str(text)).strip()[:500]
        if not text or not self.available():
            return False
        with self.lock:
            self.pending += 1
            self.q.put((self.gen, text))
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=self._work, daemon=True)
                self.worker.start()
        return True

    def warm(self):
        if SYSTEM == "Windows" and self.proc is None:
            threading.Thread(target=self._ps_start, daemon=True).start()

    def busy(self):
        return self.pending > 0

    def wait(self, timeout=30):
        t0 = time.time()
        while self.pending > 0 and time.time() - t0 < timeout:
            time.sleep(0.05)

    def cancel(self):
        with self.lock:
            self.gen += 1
        self._kill()

    def close(self):
        self.cancel()

    def _kill(self):
        p, self.proc = self.proc, None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def _ps_start(self):
        if self.proc is not None and self.proc.poll() is None:
            return True
        try:
            self.proc = subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", self.PS],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True, encoding="utf-8", bufsize=1, creationflags=0x08000000)
            return self.proc.stdout.readline().strip() == "ready"
        except Exception:
            self.proc = None
            return False

    def _work(self):
        while True:
            try:
                gen, text = self.q.get(timeout=60)
            except queue.Empty:
                return
            try:
                if gen == self.gen:
                    self._speak(text, gen)
            except Exception:
                log_error()
            finally:
                with self.lock:
                    self.pending = max(0, self.pending - 1)

    def _speak(self, text, gen):
        if SYSTEM == "Windows":
            if not self._ps_start():
                return
            p = self.proc
            p.stdin.write(text + "\n")
            p.stdin.flush()
            watchdog = threading.Timer(40, self._kill)
            watchdog.start()
            try:
                while True:
                    line = p.stdout.readline()
                    if not line or line.strip() == "done":
                        break
            finally:
                watchdog.cancel()
            return
        cmd = ["say", text] if SYSTEM == "Darwin" else ([self.tool, "-w", text] if self.tool == "spd-say" else [self.tool, text])
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.proc.wait()


SPEAKER = Speaker()


# ---------------- listening ----------------
class VoiceError(Exception):
    pass


def ensure_speech(state=None):
    """Imports SpeechRecognition, installing it (and PyAudio) the first time if needed."""
    try:
        import speech_recognition as sr
        return sr
    except ImportError:
        pass
    if state:
        state("install")
    for pkgs in (["SpeechRecognition", "pyaudio"], ["SpeechRecognition"]):
        try:
            subprocess.run([sys.executable, "-m", "pip", "install", "--quiet"] + pkgs, capture_output=True, timeout=300)
        except Exception:
            pass
        try:
            import importlib
            importlib.invalidate_caches()
            import speech_recognition as sr
            return sr
        except ImportError:
            continue
    raise VoiceError("Voice control needs two packages. Run:  pip install SpeechRecognition pyaudio")


def make_recognizer(sr):
    rec = sr.Recognizer()
    rec.dynamic_energy_threshold = True
    rec.dynamic_energy_adjustment_damping = 0.15
    rec.dynamic_energy_ratio = 1.6
    rec.pause_threshold = 0.9  # people pause while thinking: wait a little before cutting the sentence off
    rec.non_speaking_duration = 0.5
    rec.phrase_threshold = 0.2
    return rec


def calibrate(rec, mic, seconds=0.7):
    rec.adjust_for_ambient_noise(mic, duration=seconds)
    rec.energy_threshold = max(rec.energy_threshold, 120)


def transcribe(sr, rec, audio, lang="en-US"):
    """All the sentences the recogniser thinks it heard, best first ([] when it understood nothing)."""
    try:
        r = rec.recognize_google(audio, language=lang, show_all=True)
    except sr.RequestError:
        try:
            return [rec.recognize_sphinx(audio)]
        except Exception:
            raise VoiceError("Speech recognition needs an internet connection (or: pip install pocketsphinx).")
    if isinstance(r, dict):
        return [a["transcript"] for a in r.get("alternative", []) if a.get("transcript")]
    return []


def open_mic(sr):
    try:
        return sr.Microphone()
    except (OSError, AttributeError):
        raise VoiceError("No microphone found (or PyAudio is not installed).")


def listen_once(timeout=8, phrase_limit=15, on_ready=None):
    """Records one spoken sentence and returns the alternatives (used by the --voice command line mode)."""
    sr = ensure_speech()
    rec, mic = make_recognizer(sr), open_mic(sr)
    try:
        with mic as source:
            calibrate(rec, source)
            if on_ready:
                on_ready()
            audio = rec.listen(source, timeout=timeout, phrase_time_limit=phrase_limit)
    except sr.WaitTimeoutError:
        raise VoiceError("I didn't hear anything.")
    except (OSError, AttributeError):
        raise VoiceError("No microphone found (or PyAudio is not installed).")
    alts = transcribe(sr, rec, audio)
    if not alts:
        raise VoiceError("I couldn't understand that. Please say it again, a little slower.")
    return alts


class VoiceSession(threading.Thread):
    """Keeps listening until you say 'stop listening', click the button, or stay silent for a while.
    Every sentence is sent to the window, run there, and the answer is spoken before listening again
    (so the microphone never hears the assistant's own voice)."""

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app, self.ui, self.stop_ev = app, app.ui, threading.Event()

    def stop(self):
        self.stop_ev.set()
        SPEAKER.cancel()

    def state(self, s):
        self.ui.voice = s

    def caption(self, heard, reply):
        self.ui.voice_text = {"heard": heard, "reply": reply, "t": time.time()}

    def speak(self, text):
        if self.ui.st.get("voice_reply", True) and SPEAKER.say(text):
            self.state("talk")
            SPEAKER.wait(40)

    def run(self):
        ui = self.ui
        try:
            self.state("wait")
            SPEAKER.warm()
            sr = ensure_speech(self.state)
            self.state("wait")
            rec, mic = make_recognizer(sr), open_mic(sr)
            silent = fails = 0
            with mic as source:
                calibrate(rec, source, 0.8)
                self.state("speak")
                while not self.stop_ev.is_set():
                    try:
                        audio = rec.listen(source, timeout=8, phrase_time_limit=15)
                    except sr.WaitTimeoutError:
                        silent += 1
                        if silent >= 2:
                            self.caption("", "Stopped listening: I didn't hear anything.")
                            break
                        continue
                    if self.stop_ev.is_set():
                        break
                    silent = 0
                    self.state("think")
                    alts = transcribe(sr, rec, audio, ui.st.get("voice_lang", "en-US"))
                    if not alts:
                        fails += 1
                        msg = "Sorry, I didn't catch that. Please say it again."
                        self.caption("", msg)
                        if fails >= 3:
                            self.caption("", "I keep missing you. Check the microphone, then click Voice again.")
                            break
                        self.speak(msg)
                        calibrate(rec, source, 0.3)
                        self.state("speak")
                        continue
                    fails = 0
                    req = {"kind": "exec", "alts": alts, "done": threading.Event(), "out": None}
                    self.app.vq.put(req)
                    if not req["done"].wait(15) or not req["out"]:
                        break
                    reply, end = req["out"]
                    self.speak(reply)
                    if end or self.stop_ev.is_set():
                        break
                    calibrate(rec, source, 0.3)  # also throws away any tail of our own voice
                    self.state("speak")
        except VoiceError as e:
            self.app.vq.put({"kind": "error", "msg": str(e)})
        except Exception as e:
            log_error()
            self.app.vq.put({"kind": "error", "msg": f"Voice control stopped: {e}"})
        finally:
            ui.voice = False
            SPEAKER.cancel()


# ---------------- command line: --voice / --voice-text ----------------
def voice_message(text=None, on_ready=None):
    """Listens (or uses the given text), runs the command and returns the sentence describing what happened."""
    ui = UI(1.0, load_settings(), load(), None)
    try:
        alts = [text] if text is not None else listen_once(on_ready=on_ready)
        cmd = understand_best(alts, voice_ctx(ui))
        reply, _ = execute(cmd, ui)
        return f'Heard: "{cmd["heard"]}". {reply}'
    except Exception as e:
        return str(e)


def voice_main(text=None):
    msg = voice_message(text)
    print(msg)
    if load_settings().get("voice_reply", True) and SPEAKER.say(msg.split('". ', 1)[-1]):
        SPEAKER.wait(40)
    else:
        t = popup(msg)
        if t:
            t.join()  # keep the process alive until the popup is dismissed
    return msg


if __name__ == "__main__":
    if "--daemon" in sys.argv:
        daemon()
    elif "--voice-text" in sys.argv:
        i = sys.argv.index("--voice-text")
        voice_main(" ".join(sys.argv[i + 1:]))
    elif "--voice" in sys.argv:
        voice_main()
    else:
        if already_running("ScreenTimeWindow", LOCK_FILE + ".win"):
            try:
                open(SHOW_FILE, "w").close()  # the window is open (maybe in the tray): ask it to show itself
            except OSError:
                pass
            sys.exit(0)
        if SYSTEM == "Windows":  # crisp on high-DPI screens instead of Windows stretching the window
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                try:
                    ctypes.windll.user32.SetProcessDPIAware()
                except Exception:
                    pass
        try:
            ensure_pillow()
        except Exception as e:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("ScreenTime", "The window needs Pillow. Run:  pip install pillow\n\n" + str(e))
            sys.exit(1)
        App().mainloop()