@echo off
chcp 65001 >nul
setlocal EnableExtensions

cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "PY_EXE="

if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
)

if not defined PY_EXE (
    for %%V in (313 312 311) do (
        if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" (
            set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
        )
        if not defined PY_EXE if exist "C:\Python%%V\python.exe" (
            set "PY_EXE=C:\Python%%V\python.exe"
        )
    )
)

if not defined PY_EXE (
    where py >nul 2>&1
    if not errorlevel 1 (
        for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
            if exist "%%P" set "PY_EXE=%%P"
        )
    )
)

if not defined PY_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        echo %%P | findstr /i "WindowsApps" >nul
        if errorlevel 1 (
            if not defined PY_EXE set "PY_EXE=%%P"
        )
    )
)

if not defined PY_EXE (
    echo [ОШИБКА] Не найден установленный Python 3.11+.
    echo Установите Python 3.12 с https://www.python.org/downloads/ или через:
    echo   winget install Python.Python.3.12
    pause
    exit /b 1
)

"%PY_EXE%" "%~dp0setup_windows.py" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    pause
)
exit /b %RC%
