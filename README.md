# LeiaSR Viewer

A standalone Windows 11 app that shows photos and videos in glasses-free 3D on a LeiaSR lenticular monitor, such as the Samsung Odyssey 3D (G90XF). It's the standalone sibling of [ComfyUI-LeiaSR-Viewer](https://github.com/slowque-stack/ComfyUI-LeiaSR-Viewer) and uses the same eye-tracked weaving, video player and 2D+depth view synthesis. You don't need ComfyUI.

- **Stereo files** are shown as they are: side-by-side (full or half), crossed, top-bottom, `.mpo` camera photos, `.jps`, and `name_L` / `name_R` pairs.
- **2D + depth files** use their depth map: a packed `image | depth` picture, or `photo.png` next to `photo_depth.png`.
- **Ordinary 2D photos and videos** get an AI depth map from Depth Anything V2 Small on the GPU, through DirectML. Any DirectX 12 GPU works, and you don't need to install CUDA. Videos are converted live while they play.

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
| `H` | Toggle half-width / half-height input |
| `S` | Swap eyes |
| `←` / `→` | Convergence (`Shift` ×5), `0` resets it |
| `↑` / `↓` | 3D strength for depth-based views (`Shift` ×10) |
| `PgUp` / `PgDn` | Depth focus: which depth sits on the screen plane |
| `F` | Fit: contain / cover / stretch |
| `Space`, `,` `.`, `[` `]`, `Home`, `M` | Video: pause, step frame, ±10 s, restart, mute |
| `F1` | Help |
| `Esc` | Quit |

The title bar shows the file, the detected layout and the current settings. Auto detection uses the file name first (`SBS`, `HSBS`, `TB`, `OU`, `RL`, `crossed`, `RGBD`, …), then the picture itself: it compares the two halves, and a 16:9 frame holding two views is treated as half-width. If it guesses wrong, press `L` and `H`.

Settings (fit, convergence, swap, 3D strength, focus, fullscreen, last folder) are kept in `%APPDATA%\LeiaSR Viewer\settings.json`. If something goes wrong, `%APPDATA%\LeiaSR Viewer\viewer.log` has the details.

## Build

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This creates `.venv` (Python 3.12), downloads the depth model (about 99 MB), and builds `dist\LeiaSR Viewer\` plus `dist\LeiaSR-Viewer-portable.zip` with PyInstaller.

To run from source: `.venv\Scripts\python app.py [file]`.

`leiasr_core.py` is `sr_viewer.py` from ComfyUI-LeiaSR-Viewer @ 5ce9a0d, with small hooks added (a per-frame video callback, a title prefix, optional bring-to-front).

## License

MIT. See [THIRD_PARTY.md](THIRD_PARTY.md) for the bundled components.
