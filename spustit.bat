@echo off
chcp 65001 >nul
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"

echo ==================================================
echo   Antigravity Sync - Spoustim lokalni aplikaci...
echo ==================================================
echo.

where python >nul 2>&1
if %errorlevel% neq 0 (
    where py >nul 2>&1
    if %errorlevel% neq 0 (
        echo [CHYBA] Python nebyl nalezen v PATH. Nainstaluj Python 3.10+.
        pause
        exit /b 1
    )
    py -3 "%~dp0app.py" %*
) else (
    python "%~dp0app.py" %*
)

if %errorlevel% neq 0 (
    echo.
    echo Aplikace skoncila s chybou (kod %errorlevel%).
    pause
)
