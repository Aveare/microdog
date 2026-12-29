@echo off
chcp 65001 >nul
rem Windows 双击启动【舵机上位机】（单舵机调试 / 总线总览 / 烧录固件 三页）
cd /d "%~dp0"

set "PY=python"
where %PY% >nul 2>nul || set "PY=py"
where %PY% >nul 2>nul || (
    echo == 没找到 python ==
    echo   去 https://www.python.org/downloads/windows/ 装一个，
    echo   安装时务必勾上 "Add python.exe to PATH" 和 "tcl/tk and IDLE"。
    echo.
    pause
    exit /b 1
)

%PY% -c "import tkinter" >nul 2>nul || (
    echo == 这个 python 没有 tkinter ==
    echo   重新跑安装程序，把 "tcl/tk and IDLE" 勾上。
    echo.
    pause
    exit /b 1
)

%PY% -c "import serial" >nul 2>nul || (
    echo == 缺 pyserial ^(读串口要用^) ==
    echo     %PY% -m pip install pyserial
    echo.
    pause
    exit /b 1
)

if not exist "openocd\bin\openocd.exe" (
    where openocd >nul 2>nul || echo （提示：没找到 openocd —— 第 3 页烧录要用它；前两页不受影响）
)

echo 启动舵机上位机…（关掉本窗口即可结束）
%PY% scs_gui.py %*
if errorlevel 1 (
    echo.
    echo == 上位机异常退出，把上面的报错贴给开发者 ==
    pause
)
