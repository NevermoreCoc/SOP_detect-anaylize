# RTMPose Video Solution

Independent project for hand skeleton extraction and visualization using OpenMMLab (MMPose 1.x).

## Prerequisites

- Python 3.8+ (Recommended 3.10)
- CUDA 11.x/12.x (Optional, for GPU acceleration)

## Setup

1.  **Run the setup script** to create a virtual environment and install dependencies automatically.

    -   **Windows**:
        ```cmd
        setup_env.bat
        ```
    -   **Linux/Mac**:
        ```bash
        bash setup_env.sh
        ```

2.  **Activate the environment**:
    -   Windows: `.venv_rtm\Scripts\activate`
    -   Linux/Mac: `source .venv_rtm/bin/activate`

## Usage

Run the video processing script with your input video file:

```bash
python process_video.py --input path/to/your/video.mp4
```

### Optional Arguments

-   `--output`: Path to save the processed video (default: `output_rtmpose.mp4`)
-   `--device`: Specify device (e.g., `cuda:0` or `cpu`). Auto-detected if not specified.
-   `--vis-thr`: Visualization score threshold (default: 0.3).

## Features

-   **Automatic Model Download**: Uses `MMPoseInferencer` to fetch the default hand pose model (RTMPose-m).
-   **Wrist-Relative Normalization**: Extracts 21 keypoints, subtracts the wrist coordinate (Index 0), and pads Z-axis to 0 to form a 63-dim feature vector.
-   **Visualization**: Draws skeleton connections and keypoints on the video frames.
-   **FPS Display**: Real-time FPS monitoring on the output video.

## Troubleshooting

-   **`ModuleNotFoundError`**: Ensure you have activated the virtual environment (`.venv_rtm`) before running the script.
-   **`AttributeError: module 'pkgutil' has no attribute 'ImpImporter'`**: The setup script automatically installs `setuptools<70.0.0` to fix this known issue with `openmim`. If you encounter this, try running `pip install "setuptools<70.0.0"` manually.
