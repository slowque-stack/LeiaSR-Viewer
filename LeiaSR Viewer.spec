# PyInstaller spec: portable one-folder build (dist\LeiaSR Viewer\LeiaSR Viewer.exe).
from PyInstaller.utils.hooks import collect_submodules, collect_dynamic_libs, collect_data_files

hidden = collect_submodules("OpenGL.platform") + collect_submodules("OpenGL.arrays") + [
    "OpenGL.GL", "OpenGL.WGL", "OpenGL.WGL.EXT.swap_control", "depth", "depth_models", "convert", "batch_ui", "toolbar", "nav", "waiting", "picture", "pano", "clipboard", "download", "panels", "live", "record", "weblink", "webvideo", "scene", "depthpro", "model3d", "model_view", "splat_view", "splat_files", "fbx_file", "anim", "glb_out", "mesh_out", "plugin_host", "plugin_worker", "plugin_ui", "zstandard"] + collect_submodules("yt_dlp") + collect_submodules("yt_dlp_ejs")

a = Analysis(
    ["app.py"],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[("app.ico", "."), ("sharp_worker.py", "."), ("depthpro_worker.py", "."), ("plugin_worker.py", ".")] + collect_data_files("yt_dlp_ejs"),  # run by the SHARP Python, not bundled code
    hiddenimports=hidden,
    excludes=["matplotlib", "PyQt5", "PySide6", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="LeiaSR Viewer", icon="app.ico",
          console=False, version=None)
coll = COLLECT(exe, a.binaries, a.datas, name="LeiaSR Viewer")
