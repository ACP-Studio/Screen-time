# ScreenTime

A screen-time tracker for your PC. It runs quietly in the background, counts how long you use each app, and shows everything in a clean frosted-glass window.

## Install (Windows)

1. Click the green **Code** button on GitHub, then **Download ZIP**, and unzip it somewhere permanent (for example `Documents`).
2. Double-click **`install.bat`**. It checks for Python, installs everything ScreenTime needs, and can add a Desktop shortcut.
3. Done. Next time, just double-click **`run.bat`** (or the Desktop shortcut).

> Please keep the folder where you unzipped it. The Desktop shortcut and "Launch at startup" point to it.

## What it does

- Tracks your app usage in the background, even when the window is closed.
- Closing the window hides it in the system tray (the icon near the clock). Right-click the tray icon to open it, pause tracking, or exit.
- Set time limits for apps and block distracting ones.
- Focus mode: pick a duration and the PC stays locked on a countdown.
- Voice control: click **Voice** and say things like "how much screen time today" or "set a Chrome limit to 2 hours".
- Reports, themes, and your own wallpaper and logo (put a `logo.png` next to `screentime.py`).

## Your name, password and logo

- **First time you open it**, ScreenTime asks for your name and offers an optional password. You can skip both.
- **Change any of it later** in **Settings**: the card at the top right has **Edit profile** (name, logo, password) and **Lock now**.
- **Password:** if you set one, ScreenTime asks for it every time the window opens, including after you close it to the tray. Tracking keeps running in the background while it is locked.
- **Logo:** pick any picture in **Edit profile > Choose image**. It shows top-left, in the title bar and in the tray. To ship a logo with the repo instead, put a file called `logo.png` next to `screentime.py`.

> The password is a simple lock for the window, enough to keep people from casually looking at your usage. It does not encrypt your data files.

**Forgot your password?** Close ScreenTime (tray icon > Exit), open `.screentime_settings.json` in your user folder with Notepad, set `"pw_hash"` and `"pw_salt"` to `""`, save, and start ScreenTime again.

## Requirements

- Windows with Python 3.8 or newer (the installer can get Python for you)
- Libraries: see `requirements.txt` (installed automatically)
- Voice control is optional and needs a microphone and internet (`requirements-voice.txt`)

## Run it by hand

```
pip install -r requirements.txt
python screentime.py
```

| Command | What it does |
| --- | --- |
| `python screentime.py` | Opens the window and starts the background tracker |
| `python screentime.py --daemon` | Background tracker only, no window |
| `python screentime.py --startup` | What "Launch at startup" runs |
| `python screentime.py --voice` | Listen once and run a spoken command |
| `python screentime.py --voice-text "focus for 25 minutes"` | Same, but typed |
| `python screentime.py --perf` | Opens the window and prints drawing times |

## Your data

Everything stays on your computer, in your user folder:

- `~/.time_tracker.json` - your usage data
- `~/.screentime_settings.json` - your settings (including your name and the password lock)
- `~/.screentime_logo.png` - your logo, if you picked one

## Backups and recovery

Your history is saved safely: each save is fully written to disk before it replaces the old file, and the app keeps backup copies next to your data (`.time_tracker.json.bak`, updated every couple of minutes, and `.time_tracker.json.daily.bak`, the first copy of each day). If the data file is ever damaged, for example by a power cut, ScreenTime brings the newest good copy back by itself. The damaged file is kept as `.time_tracker.json.corrupt-...` in case you want to look at it.

**No data for a morning?** ScreenTime can only count time while its tracker is running. Turn on **Settings > Launch at startup** so tracking starts with your PC, even if you don't open the window.

**Delete history** in Settings also deletes these backup copies.

## Uninstall

1. Turn off "Launch at startup" in the app's settings.
2. Right-click the tray icon and choose **Exit and stop tracking**.
3. Delete this folder and the Desktop shortcut.
4. Optional: delete the two data files above.

## License

MIT - see [LICENSE](LICENSE).
