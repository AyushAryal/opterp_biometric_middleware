@echo off
:: install.bat — Double-click launcher for Windows users who don't know PowerShell
:: This calls install.ps1 with execution policy bypass

echo.
echo  Biometric Connector Installer
echo  ==============================
echo.

:: Check for PowerShell
where powershell >nul 2>&1
if errorlevel 1 (
    echo  ERROR: PowerShell not found. Please install it from Microsoft Store.
    pause
    exit /b 1
)

set SCRIPT=%~dp0install.ps1

if not exist "%SCRIPT%" (
    echo  ERROR: install.ps1 not found next to this file.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" %*

echo.
pause