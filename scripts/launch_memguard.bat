@echo off
setlocal enabledelayedexpansion

REM MemGuard auto-start launcher (runs safely at user privilege level).
REM Pass optional flags such as --dry-run, --no-browser-discard, or --config <path>.

set "REPO_DIR=%~dp0.."
cd /d "%REPO_DIR%" || exit /b 1

set "MEMGUARD_EXE=%REPO_DIR%\.venv\Scripts\memguard.exe"
if not exist "%MEMGUARD_EXE%" (
    where memguard >nul 2>&1
    if errorlevel 1 (
        echo [MemGuard] memguard executable not found. Run: pip install -e .
        exit /b 1
    )
    set "MEMGUARD_EXE=memguard"
)

echo [MemGuard] Verifying clean prior state before launch...
"%MEMGUARD_EXE%" restore-all --verify

echo [MemGuard] Starting adaptive controller (active mode, Ctrl+C to stop and restore)...
if "%~1"=="" (
    "%MEMGUARD_EXE%" run --active
) else (
    "%MEMGUARD_EXE%" run %*
)
set "EXIT_CODE=%ERRORLEVEL%"

echo [MemGuard] Ensuring all process priorities are restored...
"%MEMGUARD_EXE%" restore-all --verify
exit /b %EXIT_CODE%
