# Third-party components

The portable build bundles these components. Each one keeps its own license.

| Component | License | Notes |
|---|---|---|
| Depth Anything V2 Small (`models/depth_anything_v2_small.onnx`) | Apache-2.0 | ONNX export by onnx-community, from depth-anything/Depth-Anything-V2-Small |
| ONNX Runtime with DirectML | MIT | Microsoft |
| PyAV / FFmpeg | BSD-3-Clause / LGPL-2.1+ | Video and audio decoding |
| OpenCV (opencv-python-headless) | Apache-2.0 | Image and video I/O |
| NumPy | BSD-3-Clause | |
| PyOpenGL | BSD-style | |
| Pillow | MIT-CMU (HPND) | MPO, fonts, icon |
| Python | PSF License | Runtime, bundled by PyInstaller |

Rendering in 3D uses the LeiaSR platform runtime that your 3D monitor's software installs. That runtime is not bundled: the app loads it from `C:\Program Files\LeiaSR\Platform\bin`, or from the folder in `LEIASR_BIN`.
