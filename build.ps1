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
$out = "dist\LeiaSR Viewer"
# The Large depth model (1.3 GB) is not shipped: the app downloads it into models\ when it is
# picked. PyInstaller empties $out, so one already there is set aside (same drive, so it is only
# a rename), kept out of the zip, and put back.
$large = "$out\models\depth_anything_v2_large.onnx"
$aside = "dist\depth_anything_v2_large.onnx.keep"
if (Test-Path $large) { Move-Item $large $aside -Force }
try {
    # Intermediate files go to %TEMP%: the half-built exe PyInstaller leaves there doesn't run.
    .venv\Scripts\pyinstaller --noconfirm --clean --workpath "$env:TEMP\LeiaSR-Viewer-build" "LeiaSR Viewer.spec"
    if (Test-Path build) {  # left by older builds; skip it if something still has it open
        try { Remove-Item build -Recurse -Force -ErrorAction Stop }
        catch { Write-Warning "Could not remove the old build folder (in use); delete it later. $_" }
    }
    New-Item -ItemType Directory -Force "$out\models" | Out-Null
    Copy-Item $model "$out\models\" -Force
    Copy-Item README.md, LICENSE, THIRD_PARTY.md $out -Force
    Copy-Item browser "$out\" -Recurse -Force  # the browser extension and the bookmark button
    Copy-Item assets "$out\" -Recurse -Force  # the example files
    Copy-Item plugins "$out\" -Recurse -Force  # the plugins that come along; yours are in %APPDATA%\LeiaSR Viewer\plugins
    Get-ChildItem "$out\plugins" -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
    # the help, with the pictures it shows
    New-Item -ItemType Directory -Force "$out\help\images" | Out-Null
    Copy-Item docs\help.html "$out\help\index.html" -Force
    Select-String -Path docs\help.html -Pattern 'src="(images/[^"]+)"' -AllMatches | ForEach-Object { $_.Matches } |
        ForEach-Object { Copy-Item "docs\$($_.Groups[1].Value)" "$out\help\images\" -Force }
    Compress-Archive -Path $out -DestinationPath "dist\LeiaSR-Viewer-portable.zip" -Force
}
finally {
    if (Test-Path $aside) {
        New-Item -ItemType Directory -Force "$out\models" | Out-Null
        Move-Item $aside $large -Force
    }
}
Write-Host "Built $out and dist\LeiaSR-Viewer-portable.zip"
