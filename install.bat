@echo off
setlocal
title ScreenTime - Installer
cd /d "%~dp0"

echo.
echo ==================================================
echo   ScreenTime - one-click installer
echo ==================================================
echo.

rem ---------- Step 1: find Python ----------
echo Step 1 of 4: looking for Python...
set "PY="
py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto :havepython
python -c "import sys" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto :havepython
goto :nopython

:nopython
echo.
echo Python is not installed on this computer.
echo.
choice /c YN /m "Install Python automatically now (needs internet)"
if errorlevel 2 goto :manual
where winget >nul 2>&1
if errorlevel 1 goto :manual
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto :manual
echo.
echo Python was installed.
echo Please CLOSE this window and double-click install.bat again.
echo.
pause
exit /b 0

:manual
echo.
echo Please install Python from: https://www.python.org/downloads/
echo IMPORTANT: on the first screen, tick "Add python.exe to PATH".
echo Then double-click install.bat again.
echo.
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:havepython
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"
if errorlevel 1 goto :oldpython
%PY% -c "import tkinter" >nul 2>&1
if errorlevel 1 goto :notk
echo   Python found.
echo.

rem ---------- Step 2: required libraries ----------
echo Step 2 of 4: installing the libraries ScreenTime needs...
echo   (this can take a minute)
%PY% -m pip install --disable-pip-version-check --no-warn-script-location -r requirements.txt
if errorlevel 1 goto :piperror
echo   Done.
echo.

rem ---------- Step 3: optional voice control ----------
echo Step 3 of 4: installing voice control (optional)...
%PY% -m pip install --disable-pip-version-check --no-warn-script-location -r requirements-voice.txt >nul 2>&1
if errorlevel 1 goto :novoice
echo   Voice control installed.
echo.
goto :shortcut

:novoice
echo   Voice control could not be installed. That is OK - everything else works.
echo.

rem ---------- Step 4: desktop shortcut ----------
:shortcut
echo Step 4 of 4: shortcut
choice /c YN /m "Create a ScreenTime shortcut on your Desktop"
if errorlevel 2 goto :launchask
set "PYW="
for /f "usebackq delims=" %%i in (`%PY% -c "import sys,os;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"`) do set "PYW=%%i"
if not defined PYW goto :launchask
if not exist "%PYW%" goto :launchask
set "ST_PYW=%PYW%"
set "ST_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut($d+'\ScreenTime.lnk'); $s.TargetPath=$env:ST_PYW; $s.Arguments='\"'+$env:ST_DIR+'screentime.py\"'; $s.WorkingDirectory=$env:ST_DIR; $s.IconLocation=$env:ST_DIR+'assets\icon.ico'; $s.Description='ScreenTime'; $s.Save()"
if errorlevel 1 goto :launchask
echo   Shortcut created on your Desktop.
echo.

:launchask
echo.
echo ==================================================
echo   All done! ScreenTime is installed.
echo ==================================================
echo.
choice /c YN /m "Start ScreenTime now"
if errorlevel 2 goto :finish
call "%~dp0run.bat"

:finish
echo.
echo Next time, just double-click run.bat (or the Desktop shortcut).
echo Please keep this folder where it is.
echo.
pause
exit /b 0

:oldpython
echo.
echo Your Python is too old. ScreenTime needs Python 3.8 or newer.
echo Please install the latest version from https://www.python.org/downloads/
echo (tick "Add python.exe to PATH"), then double-click install.bat again.
echo.
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:notk
echo.
echo Your Python has no Tk window support (tkinter), which ScreenTime needs.
echo Please reinstall Python from https://www.python.org/downloads/
echo and keep the "tcl/tk and IDLE" option ticked.
echo.
start "" "https://www.python.org/downloads/"
pause
exit /b 1

:piperror
echo.
echo Something went wrong while installing the libraries.
echo Check your internet connection and try again.
echo.
pause
exit /b 1
