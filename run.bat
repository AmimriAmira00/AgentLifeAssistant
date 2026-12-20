@echo off
setlocal

set "PROJECT_DIR=%~dp0life_agent"
set "VENV_DIR=%PROJECT_DIR%\.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
set "PIP_EXE=%VENV_DIR%\Scripts\python.exe -m pip"
set "REQUIREMENTS=%PROJECT_DIR%\requirements.txt"
set "RUN_SCRIPT=%PROJECT_DIR%\run.py"

echo ============================================
echo  Life Agent - Windows launcher
echo ============================================
echo.

if not exist "%RUN_SCRIPT%" (
    echo [ERROR] Cannot find "%RUN_SCRIPT%".
    echo Make sure the life_agent folder is next to this run.bat file.
    goto :fail
)

if not exist "%PYTHON_EXE%" (
    echo [1/3] Virtual environment not found. Creating one...
    where py >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        py -3.12 -m venv "%VENV_DIR%" 2>nul
        if %ERRORLEVEL% NEQ 0 py -3 -m venv "%VENV_DIR%"
    ) else (
        where python >nul 2>nul
        if %ERRORLEVEL% EQU 0 (
            python -m venv "%VENV_DIR%"
        ) else (
            echo [ERROR] Python was not found on PATH. Install Python 3.11+ from python.org,
            echo         then re-run this script.
            goto :fail
        )
    )
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Failed to create the virtual environment.
        goto :fail
    )
) else (
    echo [1/3] Using existing virtual environment.
)

echo [2/3] Checking dependencies...
"%PYTHON_EXE%" -m pip --version >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    "%PYTHON_EXE%" -m ensurepip --upgrade >nul 2>nul
)

"%PYTHON_EXE%" -c "import fastapi, uvicorn, sqlalchemy, langgraph, langchain_ollama, apscheduler" >nul 2>nul
if %ERRORLEVEL% NEQ 0 (
    echo Installing Python dependencies from requirements.txt...
    "%PYTHON_EXE%" -m pip install --upgrade pip
    "%PYTHON_EXE%" -m pip install -r "%REQUIREMENTS%"
    if %ERRORLEVEL% NEQ 0 (
        echo [ERROR] Dependency installation failed.
        goto :fail
    )
) else (
    echo Dependencies already installed.
)

echo.
echo [3/3] Starting Life Agent...
echo.

set "TARGET=%~1"
if "%TARGET%"=="" set "TARGET=api"

if /I "%TARGET%"=="api" (
    echo Opening dashboard at http://127.0.0.1:8000
    echo Press Ctrl+C to stop the server.
    echo.
    cd /d "%PROJECT_DIR%"
    "%PYTHON_EXE%" "%RUN_SCRIPT%" api
) else if /I "%TARGET%"=="ui" (
    echo Launching optional Streamlit UI at http://127.0.0.1:8501
    echo Press Ctrl+C to stop the server.
    echo.
    cd /d "%PROJECT_DIR%"
    "%PYTHON_EXE%" "%RUN_SCRIPT%" ui
) else (
    echo [ERROR] Unknown target "%TARGET%". Use: run.bat [api^|ui]
    goto :fail
)

set "EXIT_CODE=%ERRORLEVEL%"
if %EXIT_CODE% NEQ 0 (
    echo.
    echo [ERROR] Life Agent exited with code %EXIT_CODE%.
    echo If chat fails, check that Ollama is running and that qwen3:4b is installed:
    echo   ollama pull qwen3:4b
)
endlocal & exit /b %EXIT_CODE%

:fail
echo.
echo Launch failed.
endlocal & exit /b 1
