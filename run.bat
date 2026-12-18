@echo off
cd /d "%~dp0"

where pyw >nul 2>&1
if not errorlevel 1 goto :usepyw
where pythonw >nul 2>&1
if not errorlevel 1 goto :usepythonw
goto :nopython

:usepyw
start "" pyw -3 "%~dp0screentime.py"
exit /b 0

:usepythonw
start "" pythonw "%~dp0screentime.py"
exit /b 0

:nopython
echo.
echo Python was not found. Please double-click install.bat first.
echo.
pause
exit /b 1
