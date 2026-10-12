@echo off
setlocal enabledelayedexpansion

echo ===================================================
echo [1/5] Creating virtual environment .venv_rtm...
echo ===================================================
python -m venv .venv_rtm
if %errorlevel% neq 0 (
    echo Failed to create virtual environment. Please check if python is installed.
    pause
    exit /b %errorlevel%
)

echo ===================================================
echo [2/5] Activating virtual environment...
echo ===================================================
call .venv_rtm\Scripts\activate.bat
if %errorlevel% neq 0 (
    echo Failed to activate virtual environment.
    pause
    exit /b %errorlevel%
)

echo ===================================================
echo [3/5] Upgrading pip and installing base dependencies...
echo ===================================================
:: Upgrade pip and setuptools (fix for pkgutil.ImpImporter error in newer setuptools)
python -m pip install --upgrade pip
python -m pip install "setuptools<70.0.0"

:: Install PyTorch and OpenCV
:: Note: Using stable PyTorch index. For GPU support, verify your CUDA version.
pip install torch torchvision opencv-python numpy

echo ===================================================
echo [4/5] Installing OpenMMLab dependencies...
echo ===================================================
:: Install OpenMMLab packages in strict order
pip install -U openmim
call mim install mmengine
call mim install "mmcv>=2.0.0"
call mim install "mmdet>=3.0.0"
call mim install "mmpose>=1.1.0"

echo ===================================================
echo [5/5] Installation Complete!
echo ===================================================
echo.
echo To run the video processor:
echo 1. Activate the environment: .venv_rtm\Scripts\activate
echo 2. Run the script: python process_video.py --input input.mp4
echo.
pause
