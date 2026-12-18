# ScreenTime

A desktop screen-time and productivity manager built with Python.
ScreenTime helps you understand how you use your computer, recognize the
applications you spend time in, manage daily limits, and build more
intentional digital habits.

It combines automatic activity tracking, application statistics, focus
sessions, usage limits, reports, appearance customization, and an
optional voice assistant in a polished desktop interface.

> **Important:** ScreenTime is a local desktop application. It is not a
> website, and it does not need an online account or a hosted database
> to record your normal usage history. Follow the installation steps
> below to run it on your own computer.

------------------------------------------------------------------------

## Contents

1.  [Files in this folder](#1-files-in-this-folder)
2.  [Install and run](#2-install-and-run)
3.  [Make it a Windows app (EXE and
    icon)](#3-make-it-a-windows-app-exe-and-icon)
4.  [Where your data lives](#4-where-your-data-lives)
5.  [First launch and tracking](#5-first-launch-and-tracking)
6.  [Dashboard and Overview](#6-dashboard-and-overview)
7.  [Apps and application
    categories](#7-apps-and-application-categories)
8.  [Focus sessions](#8-focus-sessions)
9.  [Limits and blocking](#9-limits-and-blocking)
10. [Reports and CSV export](#10-reports-and-csv-export)
11. [Settings and appearance](#11-settings-and-appearance)
12. [Voice assistant](#12-voice-assistant)
13. [System tray and background
    tracking](#13-system-tray-and-background-tracking)
14. [Things you can change in the
    code](#14-things-you-can-change-in-the-code)
15. [Shortcuts and command-line
    options](#15-shortcuts-and-command-line-options)
16. [Troubleshooting](#16-troubleshooting)
17. [Limits, privacy and honest
    notes](#17-limits-privacy-and-honest-notes)

------------------------------------------------------------------------

## 1. Files in this folder

The basic project can run from its Python source file:

  -----------------------------------------------------------------------
  File or folder                      What it is
  ----------------------------------- -----------------------------------
  `screentime_updated.py`             The main application. It contains
                                      the interface, tracking logic,
                                      settings, reports, focus tools,
                                      voice assistant, and startup code.
                                      **Run this file.**

  `README.md`                         This guide. Keep it with the
                                      project so users and developers can
                                      understand how to install and use
                                      ScreenTime.
  -----------------------------------------------------------------------

The application creates its own local data and cache files in your user
folder. These files are explained in [Where your data
lives](#4-where-your-data-lives).

If your repository contains additional assets, such as an icon,
wallpaper, or build script, keep them in the locations expected by the
source code. Do not rename or remove files that the program references
unless you also update the relevant paths in the code.

------------------------------------------------------------------------

## 2. Install and run

### 2.1 Requirements

  -----------------------------------------------------------------------
  Requirement                         Details
  ----------------------------------- -----------------------------------
  Operating system                    Windows is the recommended
                                      platform. Some functions use
                                      Windows-specific APIs.

  Python                              Python **3.8 or newer** is
                                      required. A current 64-bit Python
                                      release is recommended.

  Tkinter                             Required for the desktop interface.
                                      It is normally included with the
                                      official Windows Python installer.

  Pillow                              Required for image processing and
                                      the graphical appearance.

  Microphone                          Only needed if you want to use
                                      voice commands.

  Internet connection                 Needed for the Google
                                      speech-recognition service used by
                                      the online voice-recognition path.
                                      Normal local tracking does not
                                      require it.
  -----------------------------------------------------------------------

### 2.2 Quick installation with the Windows `.bat` file (recommended)

If the project download includes a Windows batch installer (`.bat` file), use it as the easiest installation method:

1. Download the complete ScreenTime project and extract the ZIP archive.
2. Open the extracted project folder.
3. Find the `.bat` installer supplied with the project.
4. Double-click the `.bat` file. If Windows displays a security prompt, only continue if you downloaded the project from a source you trust.
5. Follow any instructions shown in the terminal window. Keep the window open until the script finishes.
6. When the installer completes, follow its final message to launch ScreenTime. If it does not launch the application automatically, use the manual launch command in Section 2.7.

**Important:** A batch file can only perform the actions written inside it. Depending on how the supplied installer is implemented, it may check for Python, install required packages, and start ScreenTime—or it may perform only some of these tasks. Read the installer's on-screen messages and do not assume that Python or every optional dependency has been installed unless the script confirms it.

If the `.bat` file is missing, or if it reports an error, use the manual installation instructions below.

### 2.3 Install Python manually


1.  Visit the official Python website: https://www.python.org/downloads/
2.  Download a current Python 3 release for Windows.
3.  Run the installer.
4.  On the first screen, enable **Add Python to PATH**.
5.  Choose **Install Now**.
6.  When installation finishes, open Command Prompt or Windows Terminal
    and check:

``` bash
python --version
```

If Windows does not recognize `python`, try:

``` bash
py --version
```

You should see Python 3.8 or newer. If neither command works, reinstall
Python and make sure the PATH option is enabled.

### 2.4 Download the project

Download the repository as a ZIP file or clone it with Git. If you
download a ZIP file, extract it first.

Your project folder should contain at least:

``` text
ScreenTime/
├── screentime_updated.py
└── README.md
```

### 2.5 Open a terminal in the project folder

Open the ScreenTime folder in File Explorer. Click the address bar, type
`cmd`, and press Enter.

You can also open Windows Terminal and move to the project folder:

``` bash
cd path\to\ScreenTime
```

Replace the example path with the actual location of your project.

### 2.6 Install the required library

ScreenTime uses **Pillow** (`PIL`) for image processing and graphical
elements. Install it with:

``` bash
python -m pip install --upgrade pip
python -m pip install pillow
```

If you use the Python launcher, run:

``` bash
py -m pip install --upgrade pip
py -m pip install pillow
```

Use `python -m pip` rather than a separate `pip` command when possible.
This helps ensure that the package is installed into the same Python
environment that will run ScreenTime.

### 2.7 Run the application

From the project folder, run:

``` bash
python screentime_updated.py
```

Or:

``` bash
py screentime_updated.py
```

The main window should open and the tracker should begin working. Keep
ScreenTime running---or minimize it to the system tray---to continue
collecting usage information.

### 2.8 Optional: install voice-control packages

Voice control is optional. You do not need these packages for normal
screen-time tracking, the dashboard, app statistics, focus tools, or
reports.

Install the microphone and speech-recognition packages with:

``` bash
python -m pip install SpeechRecognition pyaudio
```

If PyAudio does not install, check that your Python version and
architecture match the package you are installing. You can also try a
compatible prebuilt PyAudio wheel.

The application uses Google's speech-recognition service in its online
recognition path, which requires an internet connection. The code also
attempts an offline Sphinx fallback when available. To install that
optional fallback:

``` bash
python -m pip install pocketsphinx
```

Voice replies use the operating system's speech facilities; a separate
text-to-speech package is not required by this implementation.

### 2.9 Optional: audio-session support

On Windows, ScreenTime can use `pycaw` to inspect audio-session
information for media-activity detection. This is an optional
enhancement, not a requirement for launching the application.

Install it manually with:

``` bash
python -m pip install pycaw
```

The application may also attempt to install optional dependencies when
the related feature is initialized.

------------------------------------------------------------------------

## 3. Make it a Windows app (EXE and icon)

You can run ScreenTime directly with Python, or package it as a Windows
executable so that users can launch it without installing Python
separately.

### Build an EXE with PyInstaller

1.  Make sure Python and the required packages are installed.
2.  Open a terminal in the project folder.
3.  Install PyInstaller and Pillow:

``` bash
python -m pip install pyinstaller pillow
```

4.  Build the executable:

``` bash
python -m PyInstaller --noconfirm --clean --onefile --windowed --name ScreenTime screentime_updated.py
```

5.  When the build finishes, look inside the `dist` folder:

``` text
ScreenTime/
├── screentime_updated.py
├── build/
├── dist/
│   └── ScreenTime.exe
└── ScreenTime.spec
```

Double-click `dist\ScreenTime.exe` to test it.

### Add a custom Windows icon

If you have an `.ico` file, place it in the project folder and use the
`--icon` option:

``` bash
python -m PyInstaller --noconfirm --clean --onefile --windowed --name ScreenTime --icon screentime.ico screentime_updated.py
```

Replace `screentime.ico` with the exact filename of your icon.

### Important packaging notes

-   Test the EXE on a computer that does not have your development
    environment.
-   Keep the local data folder separate from the executable.
    ScreenTime's usage history and settings should remain in the user's
    home directory.
-   Some optional features depend on operating-system APIs or external
    packages. Test voice recognition, audio-session detection, startup
    behavior, and system-tray behavior in the packaged build.
-   A one-file PyInstaller build extracts files when it starts, so its
    first launch may be slower than running the source or using an
    onedir build.
-   Windows may display a security warning for an unsigned executable.
    This is common for independently built applications and does not, by
    itself, prove that the file is malicious. Only run builds from a
    source you trust.

------------------------------------------------------------------------

## 4. Where your data lives

ScreenTime stores its history, settings, and supporting files locally in
the current user's home directory. It does not require a ScreenTime
account or a remote database for its normal tracking features.

On Windows, the home directory is usually:

``` text
C:\Users\YourName\
```

The application uses files and folders such as:

  -----------------------------------------------------------------------
  File or folder                      Contents
  ----------------------------------- -----------------------------------
  `.time_tracker.json`                Recorded screen-time history and
                                      application usage data.

  `.screentime_settings.json`         Saved preferences, appearance
                                      choices, and application settings.

  `.time_tracker.heartbeat`           A heartbeat/status file used by
                                      background tracking.

  `.screentime_paths.json`            Cached application path
                                      information.

  `.screentime_icons/`                Cached application icons.

  `.screentime_error.log`             Diagnostic information when an
                                      error is recorded.
  -----------------------------------------------------------------------

The exact files present may vary depending on which features have been
used.

### Back up your data

Before reinstalling ScreenTime, moving to another computer, or making
major changes, close the application and copy the files above to a safe
location, such as an external drive.

To move your history to another computer, install ScreenTime there and
copy the relevant data files into the equivalent user-home location.

**Do not edit the JSON files while ScreenTime is running.** The
application may overwrite your manual changes when it saves its current
state.

------------------------------------------------------------------------

## 5. First launch and tracking

When you start ScreenTime, it opens the desktop interface and
initializes its tracking process.

-   The tracker checks which application is currently in the foreground.
-   It records usage over time and associates it with the detected
    application.
-   It distinguishes active use from idle time when idle detection is
    enabled.
-   It saves usage information periodically.
-   It can continue tracking while the main window is hidden in the
    system tray.

### Active time and idle time

Active time represents computer use that the tracker considers active.
Idle time represents periods when the computer has been inactive
according to the configured idle-detection behavior.

The tracker uses elapsed time and handles long gaps separately so that a
computer being asleep or unavailable is not automatically counted as
ordinary active use.

### Application recognition

ScreenTime reads foreground-window and process information to identify
the application being used. It then converts known executable names into
more readable labels.

Some protected, elevated, or unusual applications may not expose their
process information to a normal user-level process. Those cases may
appear under a generic or system-related label.

------------------------------------------------------------------------

## 6. Dashboard and Overview

### Dashboard

The **Dashboard** is the main starting page. It gives you a quick view
of your screen-time activity and important usage information.

Use it when you want to check your current activity without opening
detailed reports.

### Overview

The **Overview** page is designed for understanding usage over a longer
period. It brings together screen-time totals, active and idle
information, a daily chart, and a recent daily log.

Use the chart to notice changes in your routine---for example, days when
computer use was unusually high or when you spent more time on
productive applications.

------------------------------------------------------------------------

## 7. Apps and application categories

The **Apps** page shows which applications have been used and how much
time has been recorded for each one.

Depending on the available data, the page provides:

-   Application names and icons.
-   Usage for the current day.
-   Average usage across recorded days.
-   A visual bar to compare usage.
-   Search and filtering.
-   A shortcut for creating or changing an application's usage limit.

### Application categories

ScreenTime groups recognized applications into categories such as:

-   **Browser** --- web browsers.
-   **Social** --- messaging and social applications.
-   **Productivity** --- development, office, and work tools.
-   **Entertainment** --- media and gaming applications.
-   **System** --- operating-system tools and background components.
-   **Other** --- applications that do not match a known category.

The recognized application names and category mappings are defined in
the source code. Developers can extend them; see [Things you can change
in the code](#14-things-you-can-change-in-the-code).

------------------------------------------------------------------------

## 8. Focus sessions

The **Focus** page helps you dedicate a period of time to a task without
unnecessary distractions.

The available focus controls include:

-   Starting a timed focus session.
-   Pausing and resuming a session.
-   Stopping a session.
-   Adjusting the session duration.
-   Using the more restrictive locked-focus experience.

### Using a focus session

1.  Open **Focus** from the navigation.
2.  Choose the amount of time you want to focus.
3.  Start the session.
4.  Pause or resume if needed.
5.  Stop the session when you are finished.

### Locked focus

The locked-focus experience adds friction to leaving a session. In the
supplied implementation, it can require the user to type an exit passage
before leaving the locked session.

**Read the on-screen instructions before enabling it.** Keyboard
blocking relies on Windows-specific behavior and is not a security
boundary. It cannot guarantee that the computer is inaccessible, and it
should not replace operating-system security or parental-control
features.

------------------------------------------------------------------------

## 9. Limits and blocking

The **Limits** page helps you define boundaries for computer use.

ScreenTime supports settings such as:

-   An overall daily screen-time limit.
-   Daily limits for individual applications.
-   Blocking settings for selected applications.
-   Allowance or exception settings used by the limit and focus logic.

### Set an application limit

1.  Open **Apps** or **Limits**.
2.  Find the application you want to manage.
3.  Open its limit control.
4.  Set the allowed daily duration.
5.  Save the setting.

### Review blocked applications

Review the blocked-app list before relying on it. The default
configuration may include selected applications, but every user should
adjust it to their own needs.

Application blocking depends on the operating system and the
application's detection behavior. It is a productivity aid, not a
tamper-proof access-control system.

------------------------------------------------------------------------

## 10. Reports and CSV export

The **Reports** page helps you review recorded screen-time information
and usage statistics.

ScreenTime can export usage data to a **CSV file**, which can be opened
in Microsoft Excel, LibreOffice Calc, Google Sheets, or another
spreadsheet application.

### Export your data

1.  Open **Reports**.
2.  Choose the export action.
3.  Select a destination and filename.
4.  Save the CSV file.
5.  Open it in your preferred spreadsheet application.

CSV export is useful for keeping a separate copy of your data, creating
your own charts, or reviewing usage outside ScreenTime.

------------------------------------------------------------------------

## 11. Settings and appearance

Open **Settings** to personalize ScreenTime and adjust how it behaves.

The available settings include appearance, startup, tracking, and voice
preferences.

  -----------------------------------------------------------------------
  Setting area                        What it controls
  ----------------------------------- -----------------------------------
  **Theme and background**            Select a built-in visual theme or
                                      use a custom wallpaper.

  **Accent color**                    Change the interface's highlight
                                      color.

  **Glass and blur**                  Adjust transparency, blur, and
                                      frosted-glass effects.

  **Window appearance**               Customize visual details such as
                                      rounded controls and surfaces.

  **Startup behavior**                Configure whether ScreenTime
                                      launches when you sign in.

  **Start minimized**                 Choose whether the application
                                      opens in a minimized/background
                                      state.

  **Idle detection**                  Configure whether inactive periods
                                      are detected and treated
                                      separately.

  **Window-title collection**         Adjust the related tracking
                                      preference where available.

  **Voice preferences**               Configure voice language and spoken
                                      replies.
  -----------------------------------------------------------------------

### Custom wallpaper

If the appearance settings offer a custom wallpaper option, choose an
image from your computer and apply it. The application keeps a local
copy where supported, so the original image does not need to remain in
its original folder.

### Performance tip

If the interface feels slow on an older computer, reduce blur and
transparency effects or choose a simpler background. Image effects can
require additional CPU and memory resources.

------------------------------------------------------------------------

## 12. Voice assistant

ScreenTime includes an optional voice assistant that can recognize
spoken commands, interpret the user's intent, perform supported actions,
and provide a response.

Voice control is optional. The rest of the application can be used
without a microphone.

### Install and enable voice control

1.  Connect a working microphone.
2.  Install the optional packages:

``` bash
python -m pip install SpeechRecognition pyaudio
```

3.  Start ScreenTime.
4.  Select the Voice control in the application.
5.  Wait for the listening state before speaking.
6.  Give one clear command and wait for the response.

### Examples of commands

The voice assistant understands supported command intents such as:

-   "Open reports."
-   "Open settings."
-   "How much screen time today?"
-   "How long did I use Chrome?"
-   "Which application did I use the most?"
-   "Focus for 25 minutes."
-   "Pause tracking."
-   "Resume tracking."
-   "Set a Chrome limit to 2 hours."
-   "Change the theme."
-   "Export usage data."
-   "Stop listening."

The exact phrases accepted depend on the command parser and the aliases
defined in the source.

### Test voice commands without a microphone

You can test command interpretation by typing a phrase into the
command-line mode:

``` bash
python screentime_updated.py --voice-text "open reports"
```

This is useful for developers who want to test command parsing without
connecting a microphone.

### Speech recognition and privacy

The online recognition path uses Google's speech-recognition service
through the SpeechRecognition package. That means captured speech audio
may be sent to the recognition service when this mode is used.

If you do not want to use online speech recognition, leave voice control
disabled or investigate the optional offline Sphinx fallback.

------------------------------------------------------------------------

## 13. System tray and background tracking

ScreenTime is designed to keep tracking when its main window is hidden.

Closing the main window can minimize the application to the **system
tray** instead of fully exiting it. This allows the background tracker
to continue recording usage.

The tray menu provides actions such as:

-   Reopen the main window.
-   Pause tracking.
-   Exit ScreenTime.

### Pause versus exit

-   **Pause** stops recording new usage until tracking is resumed.
-   **Hide/minimize** closes the visible window but keeps the
    application available in the tray.
-   **Exit** closes the application and stops its background activity.

If you want to stop tracking completely, use the application's Exit
action rather than simply hiding the window.

------------------------------------------------------------------------

## 14. Things you can change in the code

The project is implemented mainly in one Python file:
`screentime_updated.py`.

Open it in Visual Studio Code or another code editor. Use **Ctrl+F** to
search for the names listed below.

> **Line-number note:** The line references below match the supplied
> version of `screentime_updated.py`. Adding or removing code changes
> later line numbers. Search for the function or variable name if your
> version has different line positions.

### 14.1 Main configuration and tracking

  -----------------------------------------------------------------------
  I want to change...     Where to look           What it controls
  ----------------------- ----------------------- -----------------------
  File paths and tracking Around lines **48--65** Data paths,
  intervals                                       operating-system
                                                  detection, sample
                                                  interval, save
                                                  interval, and long-gap
                                                  handling.

  Default application     `DEFAULTS` around lines Initial theme, accent,
  settings                **67--76**              startup behavior, idle
                                                  detection, limits,
                                                  voice preferences, and
                                                  other defaults.

  Application display     `PRETTY` around lines   Converts executable
  names                   **78--83**              names into readable
                                                  application names.

  Application categories  `CATS` and `CAT_OF`     Assigns known
                          around lines **85--88** applications to
                                                  categories.

  Audio-session detection Around lines            Optional Windows
                          **230--255**            audio-session
                                                  integration.

  Tracking loop and data  Around lines            Foreground-app
  saving                  **804--945**            sampling, usage
                                                  accumulation, idle
                                                  handling, and saving
                                                  recorded data.
  -----------------------------------------------------------------------

### 14.2 Change application names

Find `PRETTY` near lines **78--83**.

Add the executable name as the dictionary key and the display name as
its value:

``` python
PRETTY = {
    "chrome.exe": "Chrome",
    "code.exe": "Visual Studio Code",
    "myapp.exe": "My Application",
}
```

Use the real process executable name. If the executable is not
recognized, ScreenTime may display a name derived from the process
filename.

### 14.3 Change application categories

Find `CATS` near lines **85--88**.

Add application display names to the relevant category:

``` python
CATS = {
    "Browser": "Chrome Edge Firefox Brave",
    "Social": "Discord Telegram WhatsApp",
    "Productivity": "VS_Code Figma Notion Word Excel",
    "Entertainment": "Spotify Steam VLC OBS",
    "System": "File_Explorer System",
}
```

Follow the naming convention already used in the source. The category
lookup converts underscores to spaces when matching application names.

### 14.4 Change default settings

Edit the `DEFAULTS` dictionary around lines **67--76**.

You can adjust the initial values for: - Theme and accent color. -
Startup and minimized-start behavior. - Idle detection. - Overall
screen-time limit. - Voice language and voice replies. - Focus and
locked-focus behavior. - Default blocked applications.

**Important:** Defaults are normally used when a settings file is first
created or when a setting is missing. Existing users may already have
saved preferences in `.screentime_settings.json`. Changing `DEFAULTS`
does not necessarily overwrite their saved settings.

### 14.5 Change tracking behavior

Look around lines **62--64** for timing constants such as:

-   `TICK` --- how often the tracker samples activity.
-   `FLUSH_EVERY` --- how often pending usage data is saved.
-   `MAX_GAP` --- how a long gap is treated instead of counting it as
    ordinary usage.

The tracking loop and saving logic are around lines **804--945**.

Change these values carefully. Test application switching, idle periods,
computer sleep and resume, and application restarts after modifying
tracking behavior.

### 14.6 Customize the visual theme

The visual definitions begin around lines **2905--2938**.

  Code area           What you can customize
  ------------------- --------------------------------------------------
  `THEMES`            Main theme colors and background definitions.
  `WAVES`             Decorative wave colors.
  `MONO` and `SANS`   Preferred monospace and sans-serif fonts.
  `PREVIEW`           Small theme previews in the appearance selector.

The image and glass-effect helpers are around lines **2954--3175**. They
handle visual effects such as gradients, wallpaper loading, blur,
frosted-glass surfaces, shadows, and rounded shapes.

To add a new theme: 1. Add its main background definition to `THEMES`.
2. Add matching wave colors to `WAVES` if the theme uses them. 3. Add a
preview definition to `PREVIEW`. 4. Check the theme-selection interface
and validation. 5. Test the theme with both the built-in background and
a custom wallpaper.

### 14.7 Customize the pages

The main interface class is `UI`, beginning around line **3251**. The
navigation list is in `UI.NAV` around line **3252**.

The main page methods are:

  Page        Method              Approximate line
  ----------- ----------------- ------------------
  Dashboard   `p_dashboard()`                 3988
  Overview    `p_overview()`                  4066
  Apps        `p_apps()`                      4181
  Focus       `p_focus()`                     4627
  Limits      `p_limits()`                    4722
  Reports     `p_reports()`                   4755
  Settings    `p_settings()`                  4890

To change a page, find its method and edit the layout and drawing logic
inside it.

To add a new page, you generally need to: 1. Add the page to the
navigation list. 2. Create a matching `p_<page_name>()` method. 3.
Connect the page to the application's page-rendering logic. 4. Add any
required actions and event handlers. 5. Test navigation, resizing, and
theme changes.

### 14.8 Customize focus and limits

Useful locations include:

  Code area                                         Approximate line
  -------------------------------------- ---------------------------
  Focus-session state and calculations                      592--636
  Schedule processing                                       617--661
  Application-blocking decisions                            836--855
  Focus page                                                    4627
  Application-limit controls               4151--4180 and 4718--4754
  Locked-focus and keyboard handling                      5569--6142

Be especially careful when editing locked-focus behavior. A mistake
could make it difficult to leave a focus session. Test with a short
session and make sure the documented exit method works.

### 14.9 Add or change voice commands

The voice assistant's vocabulary and command logic are near the end of
the file.

  Code area                                                   Approximate line
  ------------------------------------------------------- --------------------
  Number words and aliases (`UNITS`, `TENS`, `ALIASES`)             6881--6893
  Page names, accents, and examples                                 6893--6907
  Text and duration normalization                                   6908--7100
  Command interpretation (`understand()`)                          Around 7120
  Command execution (`execute()`)                                  Around 7332
  Individual command handlers                                       7346--7600
  Speech output (`Speaker`)                                        Around 7602
  Speech-recognition and microphone handling                        7722--7776
  Continuous listening session                              Around 7800 onward

To add a command: 1. Add any required words or aliases. 2. Teach
`understand()` to recognize the new intent. 3. Return a structured
command representing that intent. 4. Add the action to `execute()` or
the appropriate handler. 5. Provide a clear response. 6. Add an example
to the examples list. 7. Test the command with `--voice-text` before
testing it with a microphone.

### 14.10 Change CSV export

CSV export is implemented in `UI.export_to()` and `UI.export()` around
lines **4802--4832**.

You can use this area to: - Add or remove exported columns. - Change
column headings. - Adjust the exported date range. - Change how values
are formatted.

Preserve correct CSV escaping and test the exported file in a
spreadsheet program.

### 14.11 Change startup and tray behavior

Useful locations include:

  Code area                                         Approximate line
  ----------------------------------------------- ------------------
  Startup registration and command construction            991--1079
  Starting and stopping the background tracker            1080--1130
  Tray controller                                         1131--1184
  Tracker process management                             1185 onward
  Main window and event loop                              6143--6880
  Program entry point and command-line modes             7900 onward

After changing this area, test normal launch, a second launch,
hide-to-tray, reopen-from-tray, pause, resume, and full exit. Avoid
accidentally starting multiple tracker processes.

### Developer recommendations

-   Make a backup or use Git before changing the source.
-   Change one feature at a time.
-   Use descriptive variable and function names.
-   Keep Tkinter interface updates on the main thread. Use queues or
    events to communicate with background workers.
-   Be careful when changing the JSON data structure; existing users may
    already have saved history.
-   Test with both a fresh settings file and an existing user's data.
-   Test optional features separately from the main tracking system.
-   Update this README whenever you add a feature or dependency.
-   Recheck line numbers after editing because they will change.

------------------------------------------------------------------------

## 15. Shortcuts and command-line options

ScreenTime supports command-line modes that are useful for development
and troubleshooting.

  ------------------------------------------------------------------------------------------------
  Action                              Command
  ----------------------------------- ------------------------------------------------------------
  Start the normal application        `python screentime_updated.py`

  Start the background tracker only   `python screentime_updated.py --daemon`

  Start with performance timing       `python screentime_updated.py --perf`
  diagnostics                         

  Listen for one voice command        `python screentime_updated.py --voice`

  Test voice-command interpretation   `python screentime_updated.py --voice-text "open reports"`
  with typed text                     
  ------------------------------------------------------------------------------------------------

### Useful keyboard and mouse actions

The main interaction methods are the controls shown in each page. The
exact keyboard shortcuts depend on the active page and focused control.

  -----------------------------------------------------------------------
  Action                              How
  ----------------------------------- -----------------------------------
  Navigate between sections           Select a page from the main
                                      navigation.

  Search applications                 Use the search field on the Apps
                                      page.

  Adjust an application's limit       Use its limit control in Apps or
                                      Limits.

  Start or stop a focus session       Use the controls on the Focus page.

  Export usage                        Use the export action in Reports.

  Hide the main window                Close or minimize the window
                                      according to the app's configured
                                      behavior.

  Reopen the application              Use its system-tray menu.

  Stop tracking and exit              Choose Exit from the system-tray
                                      menu.
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 16. Troubleshooting

  -----------------------------------------------------------------------
  Problem                             What to do
  ----------------------------------- -----------------------------------
  `python` is not recognized          Try `py --version`. If that works,
                                      use `py` instead of `python`.
                                      Otherwise reinstall Python and
                                      enable **Add Python to PATH**.

  `No module named PIL`               Run `python -m pip install pillow`
                                      using the same Python interpreter
                                      that launches ScreenTime.

  The application says Tkinter is     Install Python using the official
  missing                             Windows installer, which normally
                                      includes Tcl/Tk. Test it with
                                      `python -m tkinter`.

  The window does not open            Launch the script from Command
                                      Prompt or Windows Terminal so you
                                      can read the error message.

  PyAudio cannot be installed         Check your Python version and
                                      architecture. Install a compatible
                                      PyAudio build and make sure it is
                                      installed into the correct Python
                                      environment.

  The microphone is not detected      Check Windows microphone
                                      permissions, the selected input
                                      device, and the microphone level.
                                      Test the microphone in Windows
                                      first.

  Voice recognition does not          Speak clearly, check the microphone
  understand you                      level and internet connection, and
                                      verify the selected voice language.

  Voice recognition cannot connect    The online recognition path needs
                                      internet access. Try again later or
                                      investigate the optional offline
                                      Sphinx fallback.

  An application is not recognized    Check the executable name and add
                                      it to `PRETTY`. Some protected or
                                      elevated processes may not expose
                                      their details.

  Usage totals look incorrect         Check idle-detection settings and
                                      compare active/idle records. Also
                                      check whether the computer slept or
                                      the tracker was stopped.

  Tracking stops after closing the    Check the system tray. Closing the
  window                              window may hide ScreenTime rather
                                      than exit it.

  ScreenTime starts more than once    Check startup settings and existing
                                      tracker processes. Avoid manually
                                      launching multiple daemon
                                      instances.

  The interface is slow               Reduce blur/transparency effects or
                                      use a simpler background.

  The application closes unexpectedly Start it from a terminal and
                                      inspect `~/.screentime_error.log`
                                      for diagnostic information.

  The EXE does not start              Test the Python source first,
                                      rebuild with PyInstaller, and test
                                      the executable from a terminal or
                                      on another Windows computer.

  The EXE has no icon                 Rebuild with the correct `.ico`
                                      file and the PyInstaller `--icon`
                                      option. Windows may also cache old
                                      icons.
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 17. Limits, privacy and honest notes

-   **Not a security or parental-control product:** ScreenTime is
    designed as a personal productivity and awareness tool. App blocking
    and locked focus are not tamper-proof.
-   **Platform differences:** Windows is the recommended platform. Some
    features rely on Windows-specific APIs and may not work on other
    operating systems.
-   **Application detection:** Some protected, elevated, or unusual
    windows may not expose enough information for accurate application
    identification.
-   **Tracking accuracy:** Usage totals depend on the tracker running
    and being able to sample activity. Pausing or exiting the
    application stops new records from being collected.
-   **Local storage:** Usage history and settings are stored in files on
    the user's computer. Back up the data files if the history matters
    to you.
-   **Voice recognition:** The online speech-recognition path uses
    Google's recognition service. Captured audio may be sent to that
    service when online voice recognition is used.
-   **Optional dependencies:** Voice recognition and audio-session
    enhancements require additional packages. The core application does
    not need all optional packages.
-   **No cloud synchronization:** The local data files are not
    automatically synchronized between computers.
-   **No professional security audit:** ScreenTime is a productivity
    application, not a certified monitoring, security, or compliance
    system.

ScreenTime is intended to help you understand your digital habits, spend
time more intentionally, and make room for focused work.

------------------------------------------------------------------------

**ScreenTime --- take control of your time.**
