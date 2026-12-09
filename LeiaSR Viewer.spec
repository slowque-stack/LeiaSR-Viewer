# PyInstaller spec: portable one-folder build (dist\LeiaSR Viewer\LeiaSR Viewer.exe).
from PyInstaller.utils.hooks import collect_submodules, collect_dynamic_libs

hidden = collect_submodules("OpenGL.platform") + collect_submodules("OpenGL.arrays") + [
    "OpenGL.GL", "OpenGL.WGL", "OpenGL.WGL.EXT.swap_control", "depth", "depth_models", "convert", "batch_ui", "toolbar", "clipboard", "download", "panels", "live", "record", "weblink", "scene", "depthpro"]

a = Analysis(
    ["app.py"],
    binaries=collect_dynamic_libs("onnxruntime"),
    datas=[("app.ico", "."), ("sharp_worker.py", "."), ("depthpro_worker.py", ".")],  # run by the SHARP Python, not bundled code
    hiddenimports=hidden,
    excludes=["matplotlib", "PyQt5", "PySide6", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="LeiaSR Viewer", icon="app.ico",
          console=False, version=None)
coll = COLLECT(exe, a.binaries, a.datas, name="LeiaSR Viewer")
