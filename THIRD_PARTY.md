# Third-party components

The portable build bundles these components. Each one keeps its own license.

| Component | License | Notes |
|---|---|---|
| Depth Anything V2 Small (`models/depth_anything_v2_small.onnx`) | Apache-2.0 | ONNX export by onnx-community, from depth-anything/Depth-Anything-V2-Small |
| Depth Anything V2 Large (`models/depth_anything_v2_large.onnx`), not bundled | CC BY-NC 4.0 (non-commercial) | Downloaded by the app only when you pick it. ONNX export by onnx-community, from depth-anything/Depth-Anything-V2-Large |
| ONNX Runtime with DirectML | MIT | Microsoft |
| PyAV / FFmpeg | BSD-3-Clause / LGPL-3.0+ | Video and audio decoding, and encoding when converting (H.264 through x264) |
| OpenCV (opencv-python-headless) | Apache-2.0 | Image and video I/O |
| NumPy | BSD-3-Clause | |
| PyOpenGL | BSD-style | |
| Pillow | MIT-CMU (HPND) | MPO, fonts, icon |
| Python | PSF License | Runtime, bundled by PyInstaller |
| Tcl/Tk (tkinter) | Tcl/Tk License (BSD-style) | The batch convert window |

Rendering in 3D uses the LeiaSR platform runtime that your 3D monitor's software installs. That runtime is not bundled: the app loads it from `C:\Program Files\LeiaSR\Platform\bin`, or from the folder in `LEIASR_BIN`.
