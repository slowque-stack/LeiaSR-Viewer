# Builds the portable app: dist\LeiaSR Viewer\ (zip it or copy it anywhere).
# Run from the repo:  powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) {
    py -3.12 -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt pyinstaller
}
$model = "models\depth_anything_v2_small.onnx"
if (-not (Test-Path $model)) {
    New-Item -ItemType Directory -Force models | Out-Null
    Invoke-WebRequest "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx" -OutFile $model
}
.venv\Scripts\pyinstaller --noconfirm --clean "LeiaSR Viewer.spec"
$out = "dist\LeiaSR Viewer"
New-Item -ItemType Directory -Force "$out\models" | Out-Null
Copy-Item $model "$out\models\" -Force
Copy-Item README.md, LICENSE, THIRD_PARTY.md $out -Force
Compress-Archive -Path $out -DestinationPath "dist\LeiaSR-Viewer-portable.zip" -Force
Write-Host "Built $out and dist\LeiaSR-Viewer-portable.zip"
