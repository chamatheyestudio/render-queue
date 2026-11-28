"""
Render Queue updates. New versions are published as GitHub Releases; the app checks the latest release,
downloads the file for this system, checks it against the published SHA-256, swaps itself and reopens.

Windows (the single Render Queue.exe):
    1. The new exe is downloaded next to the current one as ".Render Queue.update.exe".
    2. The current app closes and starts the new exe with --apply-update.
    3. The new exe waits for the old one to close, keeps the old one as a backup, copies itself into its place,
       and opens it. If anything fails, the backup is put back, so the app is never left broken.
    4. The updated app removes the backup and the downloaded file.
macOS (Render Queue.app): same idea with a short shell script that swaps the .app folder.
Linux (the one-file Render Queue binary): same as Windows.
Anything else (running from the source files): the app shows where to download the new version.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import engine as E

UPDATE_REPO = "chamatheyestudio/render-queue"
LATEST_URL = "https://api.github.com/repos/%s/releases/latest" % UPDATE_REPO
ASSET_WINDOWS = "Render-Queue-Windows.exe"
ASSET_MAC = "Render-Queue-Mac.zip"
ASSET_LINUX = "Render-Queue-Linux"
CHECKSUMS = "SHA256SUMS.txt"


def _latest_url():
    return os.environ.get("RQ_UPDATE_URL") or LATEST_URL  # RQ_UPDATE_URL is only for testing


def version_tuple(text):
    parts = []
    for p in str(text or "").strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in p if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def is_newer(remote, local=None):
    return version_tuple(remote) > version_tuple(local or E.APP_VERSION)


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "RenderQueue/" + E.APP_VERSION,
                                               "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout)


def frozen():
    return bool(getattr(sys, "frozen", False))


def single_file():
    """True for the one-file build (Windows .exe, Linux binary): the app unpacks itself to a temp folder."""
    meipass = getattr(sys, "_MEIPASS", "")
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    return frozen() and bool(meipass) and not os.path.abspath(meipass).startswith(exe_dir)


def install_target():
    """The file or .app this app runs from, or None when running from the source files."""
    if not frozen():
        return None
    exe = os.path.abspath(sys.executable)
    if E.IS_MAC:
        app = os.path.dirname(os.path.dirname(os.path.dirname(exe)))
        return app if app.endswith(".app") else None
    return exe if single_file() else None


def can_write(folder):
    try:
        probe = os.path.join(folder, ".rq_write_test_%d" % os.getpid())
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
        return True
    except OSError:
        return False


def check():
    """Ask GitHub for the latest release. Returns a dict when a newer version exists, otherwise None.
    Raises on network problems so the caller can say why."""
    with _get(_latest_url()) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = data.get("tag_name") or ""
    if data.get("draft") or data.get("prerelease") or not is_newer(tag):
        return None
    assets = {a.get("name"): a for a in data.get("assets", [])}
    want = ASSET_WINDOWS if E.IS_WIN else (ASSET_MAC if E.IS_MAC else ASSET_LINUX)
    asset = assets.get(want) if want else None
    target = install_target()
    notes = (data.get("body") or "").strip()
    return {
        "version": tag.lstrip("vV"),
        "notes": notes,
        "page": data.get("html_url") or "https://github.com/%s/releases/latest" % UPDATE_REPO,
        "asset_name": asset.get("name") if asset else None,
        "asset_url": asset.get("browser_download_url") if asset else None,
        "asset_size": asset.get("size") if asset else None,
        "sums_url": assets.get(CHECKSUMS, {}).get("browser_download_url"),
        "automatic": bool(asset and target and can_write(os.path.dirname(target))),
    }


def _expected_hash(info):
    if not info.get("sums_url"):
        return None
    with _get(info["sums_url"]) as resp:
        text = resp.read().decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == info["asset_name"]:
            return parts[0].lower()
    return None


def download(info, progress=None, cancel=None):
    """Download the new version next to the app. Checks the size and the SHA-256 before using it."""
    target = install_target()
    folder = os.path.dirname(target)
    suffix = ".exe" if E.IS_WIN else (".zip" if E.IS_MAC else ".bin")
    part = os.path.join(folder, ".Render Queue.update" + suffix + ".part")
    final = os.path.join(folder, ".Render Queue.update" + suffix)
    expected = _expected_hash(info)
    if not expected:
        raise RuntimeError("The release has no checksum file, so the download can't be verified.")
    sha = hashlib.sha256()
    got = 0
    total = info.get("asset_size") or 0
    with _get(info["asset_url"], timeout=60) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or total or 0)
        while True:
            if cancel and cancel():
                raise RuntimeError("Download cancelled.")
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            sha.update(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    if total and got != total:
        os.remove(part)
        raise RuntimeError("The download stopped early. Please try again.")
    if sha.hexdigest().lower() != expected:
        os.remove(part)
        raise RuntimeError("The downloaded file doesn't match the published checksum, so it was not used.")
    if os.path.exists(final):
        os.remove(final)
    os.replace(part, final)
    if not E.IS_WIN:
        os.chmod(final, 0o755)
    return final


def _wait_for_exit(pids, timeout=120):
    """Wait until the old app has fully closed (Windows keeps the exe locked until then)."""
    end = time.time() + timeout
    if E.IS_WIN:
        import ctypes
        k32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        for pid in pids:
            h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if h:
                left = max(0, int((end - time.time()) * 1000))
                k32.WaitForSingleObject(h, left)
                k32.CloseHandle(h)
    else:
        for pid in pids:
            while time.time() < end:
                try:
                    os.kill(int(pid), 0)
                    time.sleep(0.3)
                except OSError:
                    break


def _retry(fn, tries=40, delay=0.5):
    last = None
    for _ in range(tries):
        try:
            return fn()
        except OSError as exc:  # antivirus or Explorer can hold the file for a moment
            last = exc
            time.sleep(delay)
    raise last


def _log(msg):
    try:
        with open(os.path.join(E.data_dir(), "logs", "updates.log"), "a", encoding="utf-8") as fh:
            fh.write("%s  %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def start_install(downloaded):
    """Close this app and let the new version put itself in place. Call right before quitting."""
    target = install_target()
    pids = [str(os.getpid())]
    if single_file():
        pids.append(str(os.getppid()))  # the one-file build runs a small launcher process around the app
    if not E.IS_MAC:
        cmd = [downloaded, "--apply-update", target, ",".join(pids)]
        if E.IS_WIN:
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen(cmd, creationflags=flags, close_fds=True, cwd=os.path.dirname(target))
        else:
            subprocess.Popen(cmd, start_new_session=True, close_fds=True, cwd=os.path.dirname(target),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _log("Starting update from %s" % E.APP_VERSION)
        return
    if E.IS_MAC:
        work = tempfile.mkdtemp(prefix="rq_update_")
        subprocess.run(["ditto", "-x", "-k", downloaded, work], check=True)
        apps = [n for n in os.listdir(work) if n.endswith(".app")]
        if not apps:
            raise RuntimeError("The download did not contain the app.")
        new_app = os.path.join(work, apps[0])
        backup = target + ".old"
        script = os.path.join(work, "swap.sh")
        with open(script, "w") as fh:
            fh.write('#!/bin/sh\n'
                     'while kill -0 %(pid)s 2>/dev/null; do sleep 0.3; done\n'
                     'rm -rf "%(bak)s"\n'
                     'if mv "%(old)s" "%(bak)s" && mv "%(new)s" "%(old)s"; then\n'
                     '  rm -rf "%(bak)s" "%(zip)s"\n'
                     'else\n'
                     '  [ -d "%(old)s" ] || mv "%(bak)s" "%(old)s"\n'
                     'fi\n'
                     'open "%(old)s" --args --updated\n'
                     'rm -rf "%(work)s"\n' % {"pid": os.getpid(), "old": target, "bak": backup, "new": new_app,
                                             "zip": downloaded, "work": work})
        os.chmod(script, 0o755)
        subprocess.Popen(["/bin/sh", script], start_new_session=True)
        _log("Starting update from %s" % E.APP_VERSION)
        return
def apply_update(argv):
    """Runs inside the NEW exe (Windows): swap it into place, then open the updated app."""
    i = argv.index("--apply-update")
    target, pids = argv[i + 1], [p for p in argv[i + 2].split(",") if p]
    me = os.path.abspath(sys.executable)
    backup = target + ".old"
    _wait_for_exit(pids)
    try:
        if os.path.exists(backup):
            _retry(lambda: os.remove(backup))
        _retry(lambda: os.replace(target, backup))
        try:
            _retry(lambda: shutil.copy2(me, target))
        except Exception:
            if os.path.exists(target):
                os.remove(target)
            os.replace(backup, target)  # put the old version back
            raise
        _log("Installed new version over %s" % target)
        _launch([target, "--updated", me], target)
    except Exception as exc:
        _log("Update failed, kept the old version: %s" % exc)
        try:
            _launch([target, "--update-failed"], target)
        except Exception:
            pass


def _launch(cmd, target):
    if E.IS_WIN:
        subprocess.Popen(cmd, close_fds=True, cwd=os.path.dirname(target), creationflags=0x00000008)
    else:
        subprocess.Popen(cmd, close_fds=True, cwd=os.path.dirname(target), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def after_update(argv):
    """Runs in the updated app: tidy up the downloaded file and the backup."""
    target = install_target()
    leftovers = []
    if "--updated" in argv:
        i = argv.index("--updated")
        if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            leftovers.append(argv[i + 1])
    if target:
        leftovers.append(target + ".old")
        folder = os.path.dirname(target)
        for ext in (".exe", ".zip", ".bin"):
            for name in (".Render Queue.update" + ext, ".Render Queue.update" + ext + ".part"):
                leftovers.append(os.path.join(folder, name))

    def tidy():
        for p in leftovers:
            for _ in range(60):
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p)
                    elif os.path.exists(p):
                        os.remove(p)
                    break
                except OSError:
                    time.sleep(0.5)
    import threading
    threading.Thread(target=tidy, daemon=True).start()
