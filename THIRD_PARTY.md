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
| python-zstandard / Zstandard | BSD-3-Clause | Unpacking SPZ splat files |
| PyOpenGL | BSD-style | |
| Pillow | MIT-CMU (HPND) | MPO, fonts, icon |
| Python | PSF License | Runtime, bundled by PyInstaller |
| yt-dlp (with yt-dlp-ejs) | Unlicense | Reads YouTube pages to find the video's address |
| Tcl/Tk (tkinter) | Tcl/Tk License (BSD-style) | The batch convert window |

Apple Depth Pro 2 is not bundled. When you pick it as the depth model, the app runs `depthpro_worker.py` in a Python you provide (or Stereo3D Studio's), and that loads Apple's Depth Pro 2 code and the checkpoints from where they are installed. Apple licenses that code under its own terms and the models for research use only.

Apple SHARP is not bundled either. When you turn on 3D scenes (`G`), the app runs `sharp_worker.py` in a Python you provide (or Stereo3D Studio's), and that loads Apple's SHARP code and model (`sharp_2572gikvuh.pt`) from where they are installed. Apple licenses the SHARP code under its own terms and the model for research use only; see the license files that come with them.

Plugins run code and models that you add yourself, under their own licenses. The four that come with the app include no models; *Upscale (PyTorch)* uses PyTorch and spandrel from a Python you provide.

Rendering in 3D uses the LeiaSR platform runtime that your 3D monitor's software installs. That runtime is not bundled: the app loads it from `C:\Program Files\LeiaSR\Platform\bin`, or from the folder in `LEIASR_BIN`.
