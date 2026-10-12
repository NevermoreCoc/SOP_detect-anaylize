#!/bin/bash

# Exit immediately if a command exits with a non-zero status.
set -e

echo "==================================================="
echo "[1/5] Creating virtual environment .venv_rtm..."
echo "==================================================="
if [ ! -d ".venv_rtm" ]; then
    python3 -m venv .venv_rtm
fi

echo "==================================================="
echo "[2/5] Activating virtual environment..."
echo "==================================================="
source .venv_rtm/bin/activate

echo "==================================================="
echo "[3/5] Upgrading pip and installing base dependencies..."
echo "==================================================="
# Upgrade pip and setuptools (fix for pkgutil.ImpImporter error in newer setuptools)
pip install --upgrade pip
pip install "setuptools<70.0.0"

# Install PyTorch and OpenCV
pip install torch torchvision opencv-python numpy

echo "==================================================="
echo "[4/5] Installing OpenMMLab dependencies..."
echo "==================================================="
# Install OpenMMLab packages in strict order
pip install -U openmim
mim install mmengine
mim install "mmcv>=2.0.0"
mim install "mmdet>=3.0.0"
mim install "mmpose>=1.1.0"

echo "==================================================="
echo "[5/5] Installation Complete!"
echo "==================================================="
echo ""
echo "To run the video processor:"
echo "1. Activate the environment: source .venv_rtm/bin/activate"
echo "2. Run the script: python process_video.py --input input.mp4"
echo ""
