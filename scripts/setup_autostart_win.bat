@echo off
REM alert_weather をWindowsログイン時に自動起動するよう登録する(スタートアップフォルダ方式)。
setlocal enabledelayedexpansion

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "PROJECT_ROOT=%%~fI"

if exist "%PROJECT_ROOT%\.venv\Scripts\pythonw.exe" (
    set "PYTHONW_BIN=%PROJECT_ROOT%\.venv\Scripts\pythonw.exe"
) else (
    for %%P in (pythonw.exe) do set "PYTHONW_BIN=%%~$PATH:P"
)
echo 使用する Python: %PYTHONW_BIN%

set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "LAUNCHER=%STARTUP_DIR%\alert_weather.bat"

> "%LAUNCHER%" (
    echo @echo off
    echo cd /d "%PROJECT_ROOT%"
    echo start "" "%PYTHONW_BIN%" -m alert_weather.apps.wx_app
)
echo 自動起動を登録しました: %LAUNCHER%
echo 次回ログイン時から自動起動します。

set "DESKTOP_DIR=%USERPROFILE%\Desktop"

if exist "%DESKTOP_DIR%\wx-toggle.bat" del "%DESKTOP_DIR%\wx-toggle.bat"
for /f "usebackq delims=" %%L in ("%SCRIPT_DIR%wx-toggle.bat.template") do (
    set "line=%%L"
    set "line=!line:{{PROJECT_ROOT}}=%PROJECT_ROOT%!"
    set "line=!line:{{PYTHONW_BIN}}=%PYTHONW_BIN%!"
    >> "%DESKTOP_DIR%\wx-toggle.bat" echo(!line!
)
echo デスクトップショートカットを作成しました: %DESKTOP_DIR%\wx-toggle.bat

if exist "%DESKTOP_DIR%\wx-quit.bat" del "%DESKTOP_DIR%\wx-quit.bat"
for /f "usebackq delims=" %%L in ("%SCRIPT_DIR%wx-quit.bat.template") do (
    set "line=%%L"
    set "line=!line:{{PROJECT_ROOT}}=%PROJECT_ROOT%!"
    set "line=!line:{{PYTHONW_BIN}}=%PYTHONW_BIN%!"
    >> "%DESKTOP_DIR%\wx-quit.bat" echo(!line!
)
echo デスクトップショートカットを作成しました: %DESKTOP_DIR%\wx-quit.bat

endlocal
