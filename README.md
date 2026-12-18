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
- `~/.screentime_settings.json` - your settings

## Uninstall

1. Turn off "Launch at startup" in the app's settings.
2. Right-click the tray icon and choose **Exit and stop tracking**.
3. Delete this folder and the Desktop shortcut.
4. Optional: delete the two data files above.

## License

MIT - see [LICENSE](LICENSE).
