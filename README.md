# LeiaSR Viewer

A standalone Windows 11 app that shows photos and videos in glasses-free 3D on a LeiaSR lenticular monitor, such as the Samsung Odyssey 3D (G90XF). It's the standalone sibling of [ComfyUI-LeiaSR-Viewer](https://github.com/slowque-stack/ComfyUI-LeiaSR-Viewer) and uses the same eye-tracked weaving, video player and 2D+depth view synthesis. You don't need ComfyUI.

- **Stereo files** are shown as they are: side-by-side (full or half), crossed, top-bottom, `.mpo` camera photos, `.jps`, and `name_L` / `name_R` pairs.
- **2D + depth files** use their depth map: a packed `image | depth` picture, or `photo.png` next to `photo_depth.png`.
- **Ordinary 2D photos and videos** get an AI depth map from Depth Anything V2 Small on the GPU, through DirectML. Any DirectX 12 GPU works, and you don't need to install CUDA. Videos are converted live while they play.

![A 2D picture and the depth map the viewer generates for it](docs/images/ai_depth.png)

*A plain 2D picture (left) and the depth map LeiaSR Viewer makes for it with Depth Anything V2 Small (right, white = near). The viewer uses the depth map to build a left and a right eye view, and the monitor weaves them into glasses-free 3D.*

## Screenshots

![The viewer window on a Samsung Odyssey 3D showing the sample picture in 3D](docs/images/viewer_window.png)

*The same picture in the viewer window on a Samsung Odyssey 3D (G90XF), captured from the screen. A screen capture records the interlaced image sent to the lenticular lens, not the 3D effect, so the picture looks doubled here. The floor near the horizon has little disparity and stays sharp, while the spheres show double edges.*

![3x close-up of the interlaced eye views at the edge of the blue sphere](docs/images/weave_detail.png)

*3× close-up at the edge of the blue sphere: the two eye views are woven together in fine slanted stripes that follow the lens and your tracked eye position.*

![The help screen listing the keys](docs/images/help_screen.png)

*The start screen (`F1`). It has no disparity, so it looks sharp on the 3D monitor too.*

## Download

**[Download LeiaSR-Viewer-portable.zip](https://github.com/slowque-stack/LeiaSR-Viewer/releases/latest/download/LeiaSR-Viewer-portable.zip)** (about 210 MB, includes the depth model). Release notes and older versions are on the [Releases page](https://github.com/slowque-stack/LeiaSR-Viewer/releases).

## Requirements

- Windows 10/11 x64 with a DirectX 12 GPU.
- The LeiaSR platform software for your 3D monitor, with the *Simulated Reality Service* running. The app looks for it in `C:\Program Files\LeiaSR\Platform\bin`. Set `LEIASR_BIN` if it's installed somewhere else.

## Use

Unzip the [downloaded](#download) `LeiaSR-Viewer-portable.zip` anywhere and run **LeiaSR Viewer.exe**. To open a file, drop it on the window, press **O**, or start the app with the file (`"LeiaSR Viewer.exe" photo.jpg`, or *Open with* in Explorer).

| Key | |
|---|---|
| `O` | Open a file |
| `N` / `P`, mouse wheel | Next / previous file in the folder |
| `F11`, double-click | Fullscreen ↔ window (3D works in both) |
| `L` | Layout: Auto → 2D→3D (AI depth) → SBS → SBS crossed → top-bottom → bottom-top → image\|depth |
| `H` | Format: Auto → Half (each view squeezed to half width / height, e.g. HSBS) → Full. Kept for the next files |
| `S` | Swap eyes |
| `←` / `→` | Convergence (`Shift` ×5), `0` resets it |
| `↑` / `↓` | 3D strength for depth-based views (`Shift` ×10) |
| `PgUp` / `PgDn` | Depth focus: which depth sits on the screen plane |
| `F` | Fit: contain / cover / stretch |
| `Space`, `,` `.`, `[` `]`, `Home`, `M` | Video: pause, step frame, ±10 s, restart, mute |
| `F1` | Help |
| `Esc` | Quit |

The title bar shows the file, the detected layout and the current settings. Auto detection uses the file name first (`SBS`, `HSBS`, `TB`, `OU`, `RL`, `crossed`, `RGBD`, …), then the picture itself: it compares the two halves, and a 16:9 frame holding two views is treated as half-width. If it guesses wrong, press `L` for the layout and `H` for half or full size; the title bar shows `Half` or `Full`, with `(auto)` while it is detected.

Settings (fit, convergence, swap, 3D strength, focus, fullscreen, last folder) are kept in `%APPDATA%\LeiaSR Viewer\settings.json`. If something goes wrong, `%APPDATA%\LeiaSR Viewer\viewer.log` has the details.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This creates `.venv` (Python 3.12), downloads the depth model (about 99 MB), and builds `dist\LeiaSR Viewer\` plus `dist\LeiaSR-Viewer-portable.zip` with PyInstaller.

To run from source: `.venv\Scripts\python app.py [file]`.

The README images can be regenerated on a 3D monitor: `docs\make_sample.py` renders the sample picture, and `docs\capture.py` opens it in the app and captures the window.

`leiasr_core.py` is `sr_viewer.py` from ComfyUI-LeiaSR-Viewer @ 5ce9a0d, with small hooks added (a per-frame video callback, a title prefix, optional bring-to-front).

## License

MIT. See [THIRD_PARTY.md](THIRD_PARTY.md) for the bundled components.
