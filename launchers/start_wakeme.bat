@echo off
rem ---------------------------------------------------------------------------
rem  WakeMe - double-click launcher for Windows
rem
rem  1. finds Python 3.10+
rem  2. installs WakeMe on the first run only (into a private .venv folder,
rem     or your user site-packages if venv is unavailable; no admin rights)
rem  3. opens http://127.0.0.1:8765 in your browser and starts "wakeme ui"
rem
rem  Optional: set WAKEME_PORT=9000 before starting to use another port.
rem  This file is plain ASCII with CRLF line endings on purpose: cmd.exe
rem  misreads batch files that contain UTF-8 text or LF line endings.
rem ---------------------------------------------------------------------------
setlocal EnableExtensions DisableDelayedExpansion
title WakeMe
set "PYTHONUTF8=1"
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "VENV=%ROOT%\.venv"
if not defined WAKEME_PORT set "WAKEME_PORT=8765"
set "CHECK_VERSION=import sys; sys.exit(sys.version_info < (3, 10))"
set "CHECK_WAKEME=import wakeme.web.app, uvicorn"

rem Already installed by an earlier run?
if not exist "%VENV%\Scripts\python.exe" goto find_python
set PY="%VENV%\Scripts\python.exe"
%PY% -c "%CHECK_WAKEME%" >nul 2>nul
if not errorlevel 1 goto start

:find_python
rem The "py" launcher comes first: a bare "python" may be the Microsoft Store stub.
set PY=py -3
%PY% -c "%CHECK_VERSION%" >nul 2>nul
if not errorlevel 1 goto have_python
set PY=python
%PY% -c "%CHECK_VERSION%" >nul 2>nul
if not errorlevel 1 goto have_python
echo.
echo  [X] Python 3.10 or newer was not found.
echo      Install it from https://www.python.org/downloads/
echo      and tick "Add python.exe to PATH", then double-click this file again.
goto failed

:have_python
%PY% -c "%CHECK_WAKEME%" >nul 2>nul
if not errorlevel 1 goto start
if not exist "%ROOT%\pyproject.toml" (
  echo  [X] pyproject.toml not found. Keep this file inside the WakeMe "launchers" folder.
  goto failed
)
echo  First run: installing WakeMe, this takes about a minute...
%PY% -m venv "%VENV%" >nul 2>nul
if errorlevel 1 goto user_install
set PY="%VENV%\Scripts\python.exe"
%PY% -m pip install --quiet --disable-pip-version-check -e "%ROOT%"
if errorlevel 1 goto install_failed
goto start

:user_install
%PY% -m pip install --quiet --disable-pip-version-check --user -e "%ROOT%"
if errorlevel 1 goto install_failed
goto start

:install_failed
echo.
echo  [X] Installation failed - see the message above.
goto failed

:start
echo.
echo  WakeMe: http://127.0.0.1:%WAKEME_PORT%
echo  Keep this window open while you use WakeMe. Close it to stop.
echo.
rem Start in .wakeme so daily Markdown briefings land next to the config.
if not exist "%USERPROFILE%\.wakeme" mkdir "%USERPROFILE%\.wakeme"
cd /d "%USERPROFILE%\.wakeme"
%PY% -m wakeme ui --open --port %WAKEME_PORT%
if not errorlevel 1 goto done
echo.
echo  [X] WakeMe stopped unexpectedly. Is port %WAKEME_PORT% used by another program?

:failed
echo.
pause
exit /b 1

:done
endlocal
exit /b 0
