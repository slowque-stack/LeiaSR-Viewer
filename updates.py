"""
Newer versions: what GitHub's latest release of the viewer is, and putting it in place of this one.

The check asks GitHub's public API, without signing in (60 questions an hour per address, plenty for once a start).
An update downloads the release's portable zip, and a small Windows PowerShell script, started as the viewer quits,
waits for it to end, copies the new files over the old folder and starts the new viewer. Files that are only in the
old folder stay, such as the Large depth model in models\\; your settings and plugins are in %APPDATA% anyway.
Running from source, or from a folder this user can't write to, the release page opens instead.
"""

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

REPO = "slowque-stack/LeiaSR-Viewer"
PAGE = "https://github.com/%s/releases" % REPO
API = "https://api.github.com/repos/%s/releases/latest" % REPO
ZIP = "LeiaSR-Viewer-portable.zip"
TOP = "LeiaSR Viewer"  # the folder inside the zip


class Cancelled(Exception):
    pass


def version_tuple(text):
    """"v1.33.1" -> (1, 33, 1); what can't be read counts as 0."""
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:3]) or (0,)


def newer(latest, current):
    return version_tuple(latest) > version_tuple(current)


def latest(current):
    """GitHub's newest release: {"version", "date", "url", "zip", "size", "notes"}; raises when it can't be asked."""
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "LeiaSR-Viewer/%s" % current})
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.loads(r.read().decode("utf-8"))
    asset = next((a for a in d.get("assets", []) if a.get("name") == ZIP), None)
    return {"version": (d.get("tag_name") or "").lstrip("vV"), "date": _local_day(d.get("published_at")),
            "url": d.get("html_url") or PAGE, "zip": asset and asset.get("browser_download_url"),
            "size": asset and asset.get("size") or 0, "notes": d.get("body") or ""}


def _local_day(stamp):
    """GitHub's "2026-12-17T05:33:52Z" as the day it was here: "2026-12-16" west of Greenwich."""
    try:
        return datetime.datetime.fromisoformat((stamp or "").replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return (stamp or "")[:10]


def can_install(app_dir):
    """Whether this viewer can replace itself: the built program, in a folder this user may write to."""
    if not getattr(sys, "frozen", False):
        return False
    try:
        probe = tempfile.NamedTemporaryFile(dir=app_dir, prefix=".update-probe-", delete=True)
        probe.close()
        return True
    except OSError:
        return False


def download(url, progress, stop, current):
    """The zip into %TEMP%: its path. progress(done, total); stop() -> True to give up (Cancelled)."""
    folder = os.path.join(tempfile.gettempdir(), "LeiaSR-Viewer-update")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, ZIP)
    req = urllib.request.Request(url, headers={"User-Agent": "LeiaSR-Viewer/%s" % current})
    with urllib.request.urlopen(req, timeout=30) as r, open(path + ".part", "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if stop():
                raise Cancelled()
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            progress(done, total)
    if total and done != total:
        raise OSError("the download stopped at %d of %d bytes" % (done, total))
    os.replace(path + ".part", path)
    return path


SCRIPT = r"""
param([int]$Id, [string]$Zip, [string]$Dir, [string]$Exe, [string]$Log)
$ErrorActionPreference = "Continue"
Start-Transcript -Path $Log -Force | Out-Null
try { Wait-Process -Id $Id -Timeout 120 -ErrorAction SilentlyContinue } catch {}
Start-Sleep -Milliseconds 500
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("LeiaSR-Viewer-new-" + [guid]::NewGuid())
try {
    Expand-Archive -Path $Zip -DestinationPath $tmp -Force
    $src = Join-Path $tmp "%s"
    if (-not (Test-Path (Join-Path $src "LeiaSR Viewer.exe"))) { throw "the zip has no LeiaSR Viewer.exe" }
    robocopy $src $Dir /E /R:5 /W:1 /NFL /NDL /NJH /NP
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed with $LASTEXITCODE" }
    Remove-Item $Zip -Force -ErrorAction SilentlyContinue
    Write-Host "updated"
} catch { Write-Host "update failed: $_" }
finally {
    Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
    Start-Process -FilePath $Exe
    Stop-Transcript | Out-Null
}
""" % TOP


def install(zip_path, app_dir, log):
    """Start the script that puts the new files in place once this viewer has ended. The caller then quits."""
    script = os.path.join(os.path.dirname(zip_path), "install-update.ps1")
    with open(script, "w", encoding="utf-8-sig") as f:
        f.write(SCRIPT)
    exe = os.path.join(app_dir, "LeiaSR Viewer.exe")
    args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", script,
            "-Id", str(os.getpid()), "-Zip", zip_path, "-Dir", app_dir, "-Exe", exe, "-Log", log]
    # Not DETACHED_PROCESS: Windows PowerShell started without a console doesn't run at all. Out of the viewer's job
    # object, if it is in one that allows that, so that the viewer ending doesn't end the script with it.
    flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP, CREATE_NO_WINDOW
    # Started from PowerShell 7, the viewer has its module path, and Windows PowerShell would load PowerShell 7's
    # Expand-Archive, which fails there: without it, Windows PowerShell uses its own.
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("PSMODULEPATH", "PYTHONPATH", "PYTHONHOME")}
    try:
        subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True, env=env)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        subprocess.Popen(args, creationflags=flags, close_fds=True, env=env)
