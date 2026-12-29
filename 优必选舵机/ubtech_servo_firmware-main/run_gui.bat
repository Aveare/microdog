@echo off
chcp 65001 >nul
rem ===========================================================================
rem  Launch the servo upper computer (scs_gui.py) from source.
rem  KEEP THIS FILE PURE ASCII, and NEVER put parentheses inside an echo that
rem  sits in a block -- cmd would close the block early and mis-parse the rest.
rem ===========================================================================
cd /d "%~dp0"

rem Force UTF-8 for python and for every helper script it spawns
rem  -- setid.py / restore_cfg.py print signs like OK that GBK cannot encode,
rem     which used to abort the flash-ID flow with UnicodeEncodeError.
set "PYTHONIOENCODING=utf-8"

set "PY=python"
where %PY% >nul 2>nul || set "PY=py"
where %PY% >nul 2>nul || goto nopy

%PY% -c "import tkinter" >nul 2>nul || goto notk
%PY% -c "import serial" >nul 2>nul || goto noser

echo Starting servo upper computer ... close this window to exit.
%PY% -c "import sys,serial;print('[OK] python:',sys.executable,'| pyserial',serial.VERSION)"
%PY% scs_gui.py %*
if errorlevel 1 goto crashed
exit /b 0

:nopy
echo == python not found ==
echo    Install from https://www.python.org/downloads/windows/
echo    Tick "Add python.exe to PATH" and "tcl/tk and IDLE".
echo.
pause
exit /b 1

:notk
echo == this python has no tkinter ==
echo    Re-run the installer and tick "tcl/tk and IDLE".
echo.
pause
exit /b 1

:noser
echo == pyserial missing, it is needed for the serial port ==
echo    run:  %PY% -m pip install pyserial
echo.
pause
exit /b 1

:crashed
echo.
echo == the GUI exited with an error ==
echo    copy the text above and send it to the developer
pause
exit /b 1
