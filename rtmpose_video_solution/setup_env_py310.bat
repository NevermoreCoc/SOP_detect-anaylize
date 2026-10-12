@echo off
setlocal enabledelayedexpansion

echo ===================================================
echo [1/5] Cleaning up old environment...
echo ===================================================
if exist .venv_rtm (
    echo Removing existing .venv_rtm...
    rmdir /s /q .venv_rtm
)

echo ===================================================
echo [2/5] Creating virtual environment with Python 3.10...
echo ===================================================
:: Ensure Python 3.10 is available via 'py -3.10'
py -3.10 --version >nul 2>&1
if %errorlevel% neq 0 (
    echo Error: Python 3.10 launcher 'py -3.10' not found.
    echo Please ensure Python 3.10 is installed and added to PATH.
    pause
    exit /b 1
)

py -3.10 -m venv .venv_rtm
if %errorlevel% neq 0 (
    echo Failed to create virtual environment.
    pause
    exit /b %errorlevel%
)

echo ===================================================
echo [3/5] Upgrading build tools...
echo ===================================================
:: Use absolute path to ensure we use the venv's python
.venv_rtm\Scripts\python.exe -m pip install --upgrade pip setuptools wheel

echo ===================================================
echo [4/5] Installing base dependencies...
echo ===================================================
.venv_rtm\Scripts\python.exe -m pip install torch torchvision opencv-python numpy matplotlib

echo ===================================================
echo [5/5] Installing OpenMMLab stack...
echo ===================================================
:: Install openmim first
.venv_rtm\Scripts\python.exe -m pip install -U openmim

:: Install MMLab packages using the venv's mim executable
echo Installing mmengine...
.venv_rtm\Scripts\mim.exe install mmengine

echo Installing mmcv...
.venv_rtm\Scripts\mim.exe install "mmcv>=2.0.0"

echo Installing mmdet...
.venv_rtm\Scripts\mim.exe install "mmdet>=3.0.0"

echo Installing mmpose...
.venv_rtm\Scripts\mim.exe install "mmpose>=1.1.0"

echo ===================================================
echo Installation Complete!
echo ===================================================
echo.
echo To run the video processor:
echo 1. Activate: .venv_rtm\Scripts\activate
echo 2. Run: python process_video.py --input input.mp4
echo.
pause
