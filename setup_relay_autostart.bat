@echo off
setlocal
set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"

set "VBS_PATH=%REPO_DIR%\start_trueview_relay.vbs"
set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SHORTCUT_PATH=%STARTUP_DIR%\TrueviewCloudRelay.lnk"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%SHORTCUT_PATH%'); $s.TargetPath = 'wscript.exe'; $s.Arguments = '//B \"%VBS_PATH%\"'; $s.WorkingDirectory = '%REPO_DIR%'; $s.Description = 'Auto-start Trueview IP Camera Cloud Relay silently on Windows login'; $s.Save()"

schtasks /Create /TN "TrueviewCloudRelay" /SC ONLOGON /TR "wscript.exe //B \"%VBS_PATH%\"" /F >nul 2>&1
schtasks /Run /TN "TrueviewCloudRelay" >nul 2>&1
if errorlevel 1 (
    wscript.exe //B "%VBS_PATH%"
)

echo [OK] Trueview Cloud Relay auto-start installed and running in background!
echo      Shortcut: %SHORTCUT_PATH%
echo      Log file: %REPO_DIR%\storage\relay.log
pause
