"""
Render Queue engine: everything except the window.
Finds Blender installs, reads .blend versions, checks jobs, runs the queue, keeps logs.

It also works from the command line:
    python engine.py add shot1.blend shot2.blend
    python engine.py list
    python engine.py run            (renders the saved queue, no window)
"""
import datetime
import glob
import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

APP_NAME = "Render Queue"
APP_VERSION = "1.1.1"
CREDIT = "Built by Matte Black"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW


# ------------------------------------------------------------------------------------------- paths

def resource_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def worker_script():
    return os.path.join(resource_dir(), "rq_worker.py")


def data_dir():
    if IS_WIN:
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        d = os.path.join(base, "RenderQueue")
    elif IS_MAC:
        d = os.path.expanduser("~/Library/Application Support/RenderQueue")
    else:
        d = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "render-queue")
    for sub in ("", "logs", "jobs", "reports"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    return d


def open_path(path):
    """Open a file or folder in Explorer / Finder / the file manager."""
    if not path:
        return
    target = path if os.path.exists(path) else os.path.dirname(path)
    if not target or not os.path.exists(target):
        return
    if IS_WIN:
        os.startfile(target)  # noqa
    elif IS_MAC:
        subprocess.Popen(["open", target])
    else:
        subprocess.Popen(["xdg-open", target])


def norm_key(path):
    p = os.path.normpath(os.path.abspath(path))
    return p.lower() if IS_WIN or IS_MAC else p


# ------------------------------------------------------------------------------- Blender installs

def _version_tuple(text):
    m = re.search(r"Blender\s+(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def blender_version_of(exe):
    try:
        out = subprocess.run([exe, "--factory-startup", "--version"], capture_output=True, text=True,
                             timeout=90, creationflags=NO_WINDOW, errors="replace")
        return _version_tuple(out.stdout + out.stderr)
    except Exception:
        return None


def candidate_blenders():
    found = []
    if IS_WIN:
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"),
                 os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                 os.environ.get("LOCALAPPDATA", "")]
        for root in roots:
            if not root:
                continue
            found += glob.glob(os.path.join(root, "Blender Foundation", "*", "blender.exe"))
            found += glob.glob(os.path.join(root, "Steam", "steamapps", "common", "Blender", "blender.exe"))
            found += glob.glob(os.path.join(root, "Programs", "Blender*", "blender.exe"))
        for drive in "CDEF":
            found += glob.glob(drive + r":\SteamLibrary\steamapps\common\Blender\blender.exe")
        found += glob.glob(os.path.expanduser(r"~\Documents\Blender*\blender.exe"))
        found += glob.glob(os.path.expanduser(r"~\Downloads\blender-*\blender.exe"))
    elif IS_MAC:
        for root in ("/Applications", os.path.expanduser("~/Applications")):
            found += glob.glob(os.path.join(root, "Blender*.app", "Contents", "MacOS", "Blender"))
            found += glob.glob(os.path.join(root, "*", "Blender*.app", "Contents", "MacOS", "Blender"))
    else:
        w = shutil.which("blender")
        if w:
            found.append(os.path.realpath(w))
        for pat in ("/usr/bin/blender", "/snap/bin/blender", "/opt/blender*/blender",
                    os.path.expanduser("~/blender*/blender"), os.path.expanduser("~/Applications/blender*/blender")):
            found += glob.glob(pat)
    seen, unique = set(), []
    for f in found:
        k = norm_key(f)
        if k not in seen and os.path.isfile(f):
            seen.add(k)
            unique.append(f)
    return unique


def scan_blenders(settings):
    """Refresh the list of Blender installs. Keeps ones the user added by hand."""
    known = {norm_key(b["path"]): b for b in settings.get("blenders", [])}
    paths = candidate_blenders() + [b["path"] for b in settings.get("blenders", []) if b.get("manual")]
    out = []
    for p in paths:
        if not os.path.isfile(p):
            continue
        k = norm_key(p)
        old = known.get(k)
        mtime = os.path.getmtime(p)
        if old and old.get("mtime") == mtime and old.get("version"):
            out.append(old)
            continue
        ver = blender_version_of(p)
        if ver:
            out.append({"path": p, "version": list(ver), "mtime": mtime, "manual": bool(old and old.get("manual"))})
    out.sort(key=lambda b: b["version"], reverse=True)
    dedup, seen = [], set()
    for b in out:
        if norm_key(b["path"]) not in seen:
            seen.add(norm_key(b["path"]))
            dedup.append(b)
    settings["blenders"] = dedup
    return dedup


def vstr(v):
    if not v:
        return "?"
    return "%d.%d" % (v[0], v[1]) + (".%d" % v[2] if len(v) > 2 and v[2] else "")


# ---------------------------------------------------------------------------------- .blend version

def _zstd_head(fh, n):
    try:
        from compression import zstd  # Python 3.14+
        return zstd.ZstdFile(fh).read(n)
    except ImportError:
        pass
    try:
        import zstandard
        return zstandard.ZstdDecompressor().stream_reader(fh).read(n)
    except ImportError:
        return None


def read_blend_version(path):
    """Which Blender version saved this file, read straight from the file header (no Blender needed)."""
    try:
        with open(path, "rb") as fh:
            magic = fh.read(4)
            fh.seek(0)
            if magic == b"\x28\xb5\x2f\xfd":
                head = _zstd_head(fh, 32)
            elif magic[:2] == b"\x1f\x8b":
                head = gzip.GzipFile(fileobj=fh).read(32)
            else:
                head = fh.read(32)
    except Exception:
        return None
    if not head or not head.startswith(b"BLENDER"):
        return None
    m = re.match(rb"BLENDER\d\d-\d\d[vV](\d\d)(\d\d)", head)  # Blender 5.0+
    if m:
        return [int(m.group(1)), int(m.group(2))]
    m = re.match(rb"BLENDER[_-][vV](\d)(\d\d)", head)  # Blender 2.x to 4.x
    if m:
        return [int(m.group(1)), int(m.group(2))]
    return None


def pick_blender(file_version, blenders):
    """Follow the file's version: the same version if installed, otherwise the closest newer one."""
    if not blenders:
        return None, "No Blender found on this computer. Add one in Settings."
    if not file_version:
        return blenders[0], ""
    fv = tuple(file_version[:2])
    same = [b for b in blenders if tuple(b["version"][:2]) == fv]
    if same:
        return same[0], ""
    newer = sorted([b for b in blenders if tuple(b["version"][:2]) > fv], key=lambda b: b["version"])
    if newer:
        return newer[0], "Saved in Blender %s, which isn't installed. Using %s instead." % (
            vstr(fv), vstr(newer[0]["version"]))
    older = blenders[0]
    return older, ("Saved in Blender %s, but the newest installed is %s. Newer features in the file may be "
                   "lost. Install Blender %s to be safe." % (vstr(fv), vstr(older["version"]), vstr(fv)))


# ------------------------------------------------------------------------------------------- store

DEFAULT_SETTINGS = {
    "blenders": [],
    "retries": 2,
    "keep_awake": True,
    "shutdown_when_done": False,
    "edited_files": "latest",      # "latest" or "skip"
    "freeze_minutes": 30,          # no output for this long = Blender is stuck
    "check_updates": True,         # look for a new version when the app opens
}

JOB_FIELDS = {
    "path": "", "enabled": True, "blender": "",
    "scene": "", "camera": "", "engine": "", "samples": "",
    "frame_start": "", "frame_end": "", "frame_step": "",
    "res_x": "", "res_y": "", "res_pct": "",
    "output_dir": "", "output_name": "",
    "safe_video": True, "redirect_file_outputs": False, "allow_scripts": True, "existing": "replace",
    "status": "Queued", "done": 0, "total": 0, "device": "", "message": "",
    "file_version": None, "report": None, "report_mtime": None, "issues": [],
    "log": "", "outputs": [], "started": None, "finished": None, "queued_mtime": None,
    "est": None, "est_error": "",
}


def new_job(path):
    job = json.loads(json.dumps(JOB_FIELDS))
    job["id"] = uuid.uuid4().hex[:8]
    job["run_id"] = uuid.uuid4().hex[:8]
    job["path"] = os.path.abspath(path)
    job["file_version"] = read_blend_version(path)
    return job


class Store:
    def __init__(self):
        self.dir = data_dir()
        self.file = os.path.join(self.dir, "queue.json")
        self.lock = threading.RLock()
        self.settings = dict(DEFAULT_SETTINGS)
        self.jobs = []
        self.load()

    def load(self):
        try:
            with open(self.file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            self.settings.update(data.get("settings", {}))
            for j in data.get("jobs", []):
                job = json.loads(json.dumps(JOB_FIELDS))
                job.update(j)
                self.jobs.append(job)
        except FileNotFoundError:
            pass
        except Exception:
            # keep a copy of a damaged queue file instead of losing it
            shutil.copy(self.file, self.file + ".damaged")
        interrupted = False
        for j in self.jobs:
            if j["status"] in ("Rendering", "Starting", "Retrying", "Making video"):
                j["status"] = "Interrupted"
                j["message"] = "The app or computer closed mid render. Render All will continue from the last finished frame."
                interrupted = True
            elif j["status"] in ("Checking", "Waiting"):
                j["status"] = "Queued"
        self.was_interrupted = interrupted

    def save(self):
        with self.lock:
            data = {"app": APP_VERSION, "settings": self.settings, "jobs": self.jobs}
            tmp = self.file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=1)
            os.replace(tmp, self.file)

    def add(self, paths):
        added = []
        with self.lock:
            for p in paths:
                if p.lower().endswith(".blend") and os.path.isfile(p):
                    j = new_job(p)
                    self.jobs.append(j)
                    added.append(j)
        self.save()
        return added

    def duplicate(self, job):
        with self.lock:
            twin = json.loads(json.dumps(job))
            twin["id"] = uuid.uuid4().hex[:8]
            twin["run_id"] = uuid.uuid4().hex[:8]
            for k in ("status", "done", "total", "message", "log", "outputs", "started", "finished", "device"):
                twin[k] = JOB_FIELDS[k]
            twin["output_name"] = (job.get("output_name") or "") and job["output_name"] + "_2"
            self.jobs.insert(self.jobs.index(job) + 1, twin)
        self.save()
        return twin

    def reset(self, job):
        """Render this job again from scratch (old frames get replaced)."""
        job["run_id"] = uuid.uuid4().hex[:8]
        for k in ("status", "done", "total", "message", "outputs", "started", "finished", "device"):
            job[k] = JOB_FIELDS[k]
        self.save()


# ------------------------------------------------------------------------------- running Blender

def blender_cmd(exe, job, mode, extra):
    cmd = [exe, "-b", "-y" if job.get("allow_scripts", True) else "-Y", job["path"]]
    if job.get("scene"):
        cmd += ["-S", job["scene"]]
    cmd += ["--python", worker_script(), "--", "--mode", mode] + extra
    return cmd


def child_env():
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def resolve_blender(job, settings):
    if job.get("blender"):
        if os.path.isfile(job["blender"]):
            return job["blender"], ""
        return None, "The Blender chosen for this job is no longer at %s." % job["blender"]
    b, note = pick_blender(job.get("file_version"), settings.get("blenders", []))
    return (b["path"] if b else None), note


def inspect_job(job, settings, timeout=900):
    """Open the file in Blender (in the background) and read its settings. Cached until the file changes."""
    exe, note = resolve_blender(job, settings)
    if not exe:
        raise RuntimeError(note)
    mtime = os.path.getmtime(job["path"])
    if job.get("report") and job.get("report_mtime") == mtime and job["report"].get("_exe") == exe:
        return job["report"]
    out = os.path.join(data_dir(), "reports", job["id"] + ".json")
    if os.path.exists(out):
        os.remove(out)
    probe = dict(job)
    probe["scene"] = ""  # read every scene
    cmd = blender_cmd(exe, probe, "inspect", ["--out", out])
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace",
                          creationflags=NO_WINDOW, env=child_env())
    if not os.path.exists(out):
        tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-8:])
        raise RuntimeError("Blender could not open this file.\n" + tail)
    with open(out, "r", encoding="utf-8") as fh:
        report = json.load(fh)
    report["_exe"] = exe
    job["report"] = report
    job["report_mtime"] = mtime
    if report.get("file_version"):
        job["file_version"] = report["file_version"][:2]
    return report


def job_scene(job):
    rep = job.get("report") or {}
    name = job.get("scene") or rep.get("active_scene")
    for s in rep.get("scenes", []):
        if s["name"] == name:
            return s
    return None


def effective(job, key, scene):
    v = job.get(key)
    if v not in (None, ""):
        return v
    return scene.get(key) if scene else None


def frame_list(job, scene):
    try:
        a = int(effective(job, "frame_start", scene))
        b = int(effective(job, "frame_end", scene))
        s = max(1, int(effective(job, "frame_step", scene) or 1))
        return list(range(a, b + 1, s))
    except (TypeError, ValueError):
        return []


def predicted_output(job, scene):
    """(folder, name) this job will write frames to, used to catch two jobs writing to the same place."""
    if not scene:
        return None
    stem = os.path.splitext(os.path.basename(job["path"]))[0]
    if scene.get("is_movie") and job.get("safe_video", True):
        if job.get("output_dir"):
            folder, name = job["output_dir"], (job.get("output_name") or stem)
        else:
            full = scene["output_abs"]
            if scene["output_raw"].endswith(("/", "\\")):
                folder, name = full, stem
            else:
                folder, name = os.path.dirname(full), os.path.basename(full)
        name = name.replace("#", "").rstrip("_-. ") or stem
        return os.path.join(folder, name + "_frames"), name
    if job.get("output_dir"):
        return job["output_dir"], (job.get("output_name") or stem)
    first = scene.get("first_frame_path") or scene["output_abs"]
    base = os.path.basename(first)
    name = re.sub(r"\d+(\.\w+)?$", "", base) if not scene.get("is_movie") else base
    return os.path.dirname(first), name


def output_folder(job):
    scene = job_scene(job)
    p = predicted_output(job, scene)
    return p[0] if p else (job.get("output_dir") or os.path.dirname(job["path"]))


def estimate_frame_bytes(job, scene):
    try:
        w = int(effective(job, "res_x", scene)) * int(effective(job, "res_pct", scene)) / 100.0
        h = int(effective(job, "res_y", scene)) * int(effective(job, "res_pct", scene)) / 100.0
    except (TypeError, ValueError):
        return 0
    fmt = "PNG" if scene.get("is_movie") else scene.get("file_format", "PNG")
    per_px = {"PNG": 2.0, "JPEG": 0.4, "OPEN_EXR": 6.0, "OPEN_EXR_MULTILAYER": 16.0, "TIFF": 4.0,
              "TARGA": 3.0, "BMP": 3.0, "WEBP": 0.8}.get(fmt, 3.0)
    if scene.get("color_depth") in ("16", "32"):
        per_px *= 2
    return w * h * per_px


def check_jobs(jobs, settings):
    """Look for every known problem before rendering. Each issue is (level, text): block, warn or info."""
    claimed = []
    for job in jobs:
        issues = []
        scene = job_scene(job)
        rep = job.get("report") or {}
        if not os.path.isfile(job["path"]):
            issues.append(("block", "The file is missing: " + job["path"]))
            job["issues"] = issues
            continue
        exe, note = resolve_blender(job, settings)
        if not exe:
            issues.append(("block", note))
        elif note:
            issues.append(("warn", note))
        if not rep:
            issues.append(("block", job.get("message") or "This file has not been read yet."))
            job["issues"] = issues
            continue
        if job.get("scene") and not scene:
            issues.append(("block", "The scene '%s' is not in this file anymore." % job["scene"]))
        if not scene:
            job["issues"] = issues
            continue
        if len(rep.get("scenes", [])) > 1 and not job.get("scene"):
            issues.append(("info", "This file has %d scenes. Rendering '%s' (the one it was saved on)."
                           % (len(rep["scenes"]), scene["name"])))
        if job.get("camera") and job["camera"] not in scene.get("cameras", []):
            issues.append(("block", "The camera '%s' is not in this scene anymore." % job["camera"]))
        if not (job.get("camera") or scene.get("camera")) and not scene.get("uses_sequencer"):
            issues.append(("block", "This scene has no active camera."))
        layers = [v["name"] for v in scene.get("view_layers", []) if v["use"]]
        if len(layers) > 1:
            issues.append(("info", "Renders %d view layers together: %s." % (len(layers), ", ".join(layers))))
        if not layers:
            issues.append(("block", "Every view layer is turned off for rendering in this scene."))
        frames = frame_list(job, scene)
        if not frames:
            issues.append(("block", "The frame range is not valid."))
        # Missing textures and linked files
        missing = rep.get("missing", [])
        if missing:
            shown = "; ".join("%s: %s" % (m["type"], m["path"]) for m in missing[:4])
            more = " and %d more" % (len(missing) - 4) if len(missing) > 4 else ""
            issues.append(("warn", "%d missing file(s). These will render pink or empty: %s%s"
                           % (len(missing), shown, more)))
        # Simulations
        for s in scene.get("unbaked", []):
            issues.append(("warn", "%s on '%s' is not baked. Fine for a full render from the first frame, but "
                                   "a retry or a partial range can look wrong. Bake it to be safe."
                           % (s["what"], s["object"])))
        # GPU
        eng = job.get("engine") or scene.get("engine")
        if eng in ("CYCLES",) and scene.get("device") == "GPU" and not rep.get("gpu", {}).get("gpu_on"):
            issues.append(("warn", "The file asks for GPU, but no GPU is turned on in this Blender version's "
                                   "preferences, so it will render on the CPU (much slower). Fix it in Blender > "
                                   "Preferences > System."))
        # Scripts
        if not job.get("allow_scripts", True) and (rep.get("has_scripts") or rep.get("scripted_drivers")):
            issues.append(("warn", "The file has scripts or drivers, but 'Allow scripts' is off. Rigs may not "
                                   "move correctly."))
        # Video output
        if scene.get("is_movie"):
            if job.get("safe_video", True):
                issues.append(("info", "Saved as a video in the file. Renders frames first, then makes the video, "
                                       "so a crash never ruins the whole render."))
                if scene.get("has_audio") and int(effective(job, "frame_step", scene) or 1) > 1:
                    issues.append(("warn", "Sound can't be added to the video when frame step is above 1."))
            else:
                issues.append(("warn", "Renders straight to video. If Blender crashes, the whole video has to "
                                       "render again. Turn on 'Frames first' to be safe."))
        # File Output nodes
        for fo in scene.get("file_outputs", []):
            if job.get("redirect_file_outputs"):
                issues.append(("info", "Compositor node '%s' will save into this job's folder." % fo["name"]))
            else:
                issues.append(("info", "Compositor node '%s' also saves files to %s" % (fo["name"], fo["path"])))
        # Output collisions (same place + overlapping frames)
        out = predicted_output(job, scene)
        if out:
            key = (norm_key(out[0]), out[1].lower())
            for other_job, other_key, other_frames in claimed:
                if other_key == key and set(frames) & set(other_frames):
                    issues.append(("block", "Saves to the same place as '%s' with overlapping frames, so one "
                                            "would overwrite the other. Give this job a different output name."
                                   % os.path.basename(other_job["path"])))
                    break
            claimed.append((job, key, frames))
            for fo in scene.get("file_outputs", []):
                if job.get("redirect_file_outputs"):
                    continue
                fkey = (norm_key(fo["path"]), "fileoutput")
                for other_job, other_key, other_frames in claimed:
                    if other_key == fkey and other_job is not job and set(frames) & set(other_frames):
                        issues.append(("warn", "Compositor node '%s' saves to the same folder as in '%s'. Turn on "
                                               "'Send compositor files to job folder'." %
                                       (fo["name"], os.path.basename(other_job["path"]))))
                claimed.append((job, fkey, frames))
            # Disk space
            try:
                remaining = max(0, len(frames) - int(job.get("done") or 0))
                need = estimate_frame_bytes(job, scene) * remaining
                probe = out[0]
                while probe and not os.path.exists(probe):
                    parent = os.path.dirname(probe)
                    if parent == probe:
                        break
                    probe = parent
                free = shutil.disk_usage(probe).free
                if need > free * 0.9:
                    issues.append(("warn", "May need about %.1f GB but the drive has %.1f GB free."
                                   % (need / 1e9, free / 1e9)))
            except Exception:
                pass
        job["issues"] = issues
    return jobs


# ------------------------------------------------------------------------------------- estimates

JOB_PAYLOAD_KEYS = ("id", "run_id", "scene", "camera", "engine", "samples", "frame_start", "frame_end", "frame_step",
                    "res_x", "res_y", "res_pct", "output_dir", "output_name", "safe_video", "redirect_file_outputs",
                    "existing")


def estimate_key(job, settings, with_file=False):
    """What decides how long one frame takes: file, scene, camera, size, quality, engine and Blender version.
    with_file also includes the file's last save, so a test frame is redone after the file changes."""
    scene = job_scene(job)
    if not scene:
        return None
    exe, _ = resolve_blender(job, settings)
    parts = [norm_key(job["path"]), scene["name"], job.get("camera") or scene.get("camera") or "",
             effective(job, "res_x", scene), effective(job, "res_y", scene), effective(job, "res_pct", scene),
             effective(job, "samples", scene), job.get("engine") or scene.get("engine"), norm_key(exe or "")]
    if with_file:
        try:
            parts.append(os.path.getmtime(job["path"]))
        except OSError:
            parts.append(0)
    return "|".join(str(p) for p in parts)


class History:
    """Seconds per frame from real renders, so a file rendered before shows an estimate straight away."""

    def __init__(self):
        self.path = os.path.join(data_dir(), "history.json")
        self.lock = threading.Lock()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                self.data = json.load(fh)
        except Exception:
            self.data = {}

    def get(self, key):
        return self.data.get(key) if key else None

    def add(self, key, seconds_per_frame, frames, overhead=None):
        if not key or frames < 1:
            return
        with self.lock:
            self.data[key] = {"spf": round(seconds_per_frame, 3), "frames": frames, "when": time.time(),
                              "overhead": round(overhead, 1) if overhead is not None else
                              (self.data.get(key) or {}).get("overhead")}
            if len(self.data) > 2000:  # keep the newest
                for k in sorted(self.data, key=lambda k: self.data[k].get("when", 0))[:500]:
                    del self.data[k]
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh)
            os.replace(tmp, self.path)


def estimate_job(job, settings, on_proc=None, timeout=4 * 3600):
    """Render one test frame in the background and save the result on the job."""
    exe, note = resolve_blender(job, settings)
    if not exe:
        raise RuntimeError(note)
    folder = os.path.join(data_dir(), "estimates", job["id"])
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(folder, exist_ok=True)
    jobfile = os.path.join(data_dir(), "jobs", job["id"] + "_estimate.json")
    with open(jobfile, "w", encoding="utf-8") as fh:
        json.dump({k: job.get(k) for k in JOB_PAYLOAD_KEYS}, fh)
    key = estimate_key(job, settings, with_file=True)
    cmd = blender_cmd(exe, job, "estimate", ["--job", jobfile, "--out", folder])
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", creationflags=NO_WINDOW, env=child_env())
    if on_proc:
        on_proc(proc)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise RuntimeError("The test frame took longer than %d hours." % (timeout // 3600))
    finally:
        if on_proc:
            on_proc(None)
        shutil.rmtree(folder, ignore_errors=True)
    wall = time.time() - t0
    result = None
    for line in out.splitlines():
        if line.startswith("@@RQ result "):
            try:
                result = json.loads(line[len("@@RQ result "):])
            except ValueError:
                pass
    if proc.returncode in (-9, -15, 1, 15) and not result:
        raise RuntimeError("cancelled")
    if not result or not result.get("ok"):
        reason = (result or {}).get("error") or "Blender stopped before the test frame finished."
        raise RuntimeError(reason)
    first = result.get("first", result["seconds"])
    rendered = first + (result.get("second") or 0)
    # overhead = opening the file + the first frame's one-off setup; spf = what each frame costs after that
    overhead = max(0.0, wall - rendered) + max(0.0, first - result["seconds"])
    job["est"] = {"spf": result["seconds"], "overhead": round(overhead, 1),
                  "key": key, "when": time.time()}
    return job["est"]


def job_estimate(job, settings, history):
    """(seconds left, where the estimate comes from) or (None, None) if there's nothing to go on yet."""
    scene = job_scene(job)
    frames = frame_list(job, scene) if scene else []
    if not frames or job["status"] == "Done":
        return None, None
    done = int(job.get("done") or 0) if job["status"] in ("Stopped", "Interrupted", "Failed", "Rendering",
                                                            "Retrying", "Starting") else 0
    left = max(0, len(frames) - done)
    est = job.get("est")
    if est and est.get("key") and est["key"] == estimate_key(job, settings, with_file=True):
        return est["spf"] * left + (est.get("overhead") or 0), "test"
    h = history.get(estimate_key(job, settings))
    if h:
        return h["spf"] * left + (h.get("overhead") or 10), "history"
    return None, None


def clock_time(seconds_from_now):
    """'3:40 AM', '3:40 AM tomorrow' or '3:40 AM on Mon 30 Nov'."""
    t = datetime.datetime.now() + datetime.timedelta(seconds=seconds_from_now)
    hm = t.strftime("%I:%M %p").lstrip("0")
    days = (t.date() - datetime.date.today()).days
    if days <= 0:
        return hm
    return hm + (" tomorrow" if days == 1 else t.strftime(" on %a %d %b"))


# ------------------------------------------------------------------------------------ queue runner

FATAL_PATTERNS = [
    (re.compile(r"out of (gpu|device) memory|CUDA_ERROR_OUT_OF_MEMORY|hipErrorOutOfMemory|"
                r"failed to allocate .* (device|gpu)", re.I),
     "The GPU ran out of memory. Try a lower resolution or fewer samples, simplify the scene, or set the "
     "file to render on CPU.", False),
    (re.compile(r"(CUDA|OptiX|HIP|Metal|oneAPI) error", re.I),
     "The graphics driver reported an error. Updating the GPU driver usually fixes this.", True),
]

CRASH_HINTS = [
    (re.compile(r"EXCEPTION_ACCESS_VIOLATION|Segmentation fault|SIGSEGV", re.I), "Blender crashed."),
    (re.compile(r"Error: Cannot read file|File format is not supported", re.I),
     "Blender could not open the file. It may be damaged or from a newer Blender."),
    (re.compile(r"MemoryError|Out of memory", re.I), "The computer ran out of memory (RAM)."),
]


def explain_exit(code):
    if code is None:
        return ""
    if code < 0:
        return "Blender was force closed by the system (signal %d), usually because RAM ran out." % -code
    if code in (3221225477, -1073741819):
        return "Blender crashed (access violation)."
    if code in (3221225725, -1073741571):
        return "Blender crashed (stack overflow)."
    if code == 3221226505:
        return "Blender crashed (heap corruption)."
    return "Blender exited with code %d." % code


class Runner:
    """Renders the queue one job after another in a background thread."""

    def __init__(self, store, on_change=None, on_line=None, on_done=None):
        self.store = store
        self.on_change = on_change or (lambda job: None)
        self.on_line = on_line or (lambda job, line: None)
        self.on_done = on_done or (lambda summary: None)
        self.proc = None
        self.thread = None
        self.stop_flag = threading.Event()
        self.current = None
        self.awake = None
        self.history = History()

    @property
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, jobs=None):
        if self.running:
            return
        self.stop_flag.clear()
        targets = jobs if jobs is not None else [
            j for j in self.store.jobs if j["enabled"] and j["status"] not in ("Done", "Skipped")]
        for j in targets:
            j["queued_mtime"] = os.path.getmtime(j["path"]) if os.path.exists(j["path"]) else None
            if j["status"] not in ("Interrupted", "Stopped", "Failed"):
                j["status"] = "Waiting"
            self.on_change(j)
        self.store.save()
        self.thread = threading.Thread(target=self._run, args=(targets,), daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _set(self, job, **kw):
        job.update(kw)
        self.store.save()
        self.on_change(job)

    def _run(self, jobs):
        started = time.time()
        awake = keep_awake_start() if self.store.settings.get("keep_awake", True) else None
        results = []
        try:
            for job in jobs:
                if self.stop_flag.is_set():
                    break
                if not job["enabled"] or job["status"] in ("Done", "Skipped"):
                    continue
                self.current = job
                self._run_job(job)
                results.append(job)
        finally:
            keep_awake_stop(awake)
            self.current = None
            for job in jobs:
                if job["status"] == "Waiting":
                    job["status"] = "Queued"
            self.store.save()
        summary = self._write_summary(results, started)
        self.on_done(summary)

    def _log_path(self, job):
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M")
        stem = os.path.splitext(os.path.basename(job["path"]))[0]
        return os.path.join(data_dir(), "logs", "%s_%s_%s.log" % (stamp, re.sub(r"[^\w\-]", "_", stem), job["id"]))

    def _run_job(self, job):
        settings = self.store.settings
        if not os.path.isfile(job["path"]):
            self._set(job, status="Failed", message="The file is missing: " + job["path"])
            return
        if job.get("queued_mtime") and os.path.getmtime(job["path"]) != job["queued_mtime"]:
            if settings.get("edited_files") == "skip":
                self._set(job, status="Skipped", message="The file was saved again after Render All was "
                                                         "pressed, so it was skipped (see Settings).")
                return
            job["message"] = "The file was saved again after Render All, so the latest save was rendered."
        exe, note = resolve_blender(job, settings)
        if not exe:
            self._set(job, status="Failed", message=note)
            return
        job["log"] = job.get("log") if job["status"] in ("Interrupted", "Stopped") and job.get("log") \
            else self._log_path(job)
        resume = job["status"] in ("Interrupted", "Stopped", "Failed")
        tries = int(settings.get("retries", 2)) + 1
        attempt = 0
        reason, retry = "", True
        self._set(job, status="Starting", started=job.get("started") or time.time(), finished=None)
        while attempt < tries and retry and not self.stop_flag.is_set():
            attempt += 1
            if attempt > 1:
                self._set(job, status="Retrying", message="Try %d of %d after: %s" % (attempt, tries, reason))
            ok, reason, retry = self._attempt(job, exe, resume or attempt > 1, attempt)
            if ok:
                self._set(job, status="Done", finished=time.time(), message=job.get("message", "")
                          if "latest save" in job.get("message", "") else "")
                return
        if self.stop_flag.is_set():
            self._set(job, status="Stopped", message="Stopped. Render All continues from the last finished frame.")
            return
        self._set(job, status="Failed", finished=time.time(), message=reason)
        self._save_failure_log(job, reason)

    def _attempt(self, job, exe, resume, attempt):
        jobfile = os.path.join(data_dir(), "jobs", job["id"] + ".json")
        payload = {k: job.get(k) for k in JOB_PAYLOAD_KEYS}
        payload["resume"] = resume
        with open(jobfile, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        cmd = blender_cmd(exe, job, "render", ["--job", jobfile])
        t_start = time.time()
        log = open(job["log"], "a", encoding="utf-8", errors="replace")
        log.write("\n===== %s | try %d | %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), attempt, " ".join(
            '"%s"' % c if " " in c else c for c in cmd)))
        log.flush()
        state = {"result": None, "fatal": None, "acked": set(), "manifest": None, "errors": [], "last": time.time(),
                 "secs": [], "first_frame_at": None}
        try:
            self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                         encoding="utf-8", errors="replace", bufsize=1, env=child_env(),
                                         creationflags=NO_WINDOW)
        except OSError as exc:
            log.close()
            return False, "Could not start Blender: %s" % exc, False
        watchdog = threading.Thread(target=self._watch, args=(self.proc, state), daemon=True)
        watchdog.start()
        self._set(job, status="Rendering")
        for line in self.proc.stdout:
            state["last"] = time.time()
            log.write(line)
            line = line.rstrip("\r\n")
            if line.startswith("@@RQ "):
                self._message(job, line[5:], state)
                continue
            self.on_line(job, line)
            if state["fatal"] is None:
                for rx, why, can_retry in FATAL_PATTERNS:
                    if rx.search(line):
                        state["fatal"] = (why, can_retry)
                        log.write("\n[Render Queue] Stopping this try: %s\n" % why)
                        try:
                            self.proc.kill()
                        except Exception:
                            pass
                        break
            if re.search(r"\b(Error|ERROR)\b", line) and len(state["errors"]) < 20:
                state["errors"].append(line.strip())
        code = self.proc.wait()
        self.proc = None
        log.write("\n[Render Queue] Blender exit code %s after %.0f s\n" % (code, time.time() - t_start))
        log.close()
        if state["fatal"] and state["manifest"]:
            self._trim_manifest(state)
        if state["secs"] and not state["fatal"]:
            secs = sorted(state["secs"])
            mid = secs[len(secs) // 2]  # the median ignores one odd slow or fast frame
            overhead = None
            if state["first_frame_at"]:
                overhead = max(0.0, state["first_frame_at"] - t_start - secs[0])
            try:
                self.history.add(estimate_key(job, self.store.settings), mid, len(secs), overhead)
            except Exception:
                pass
        res = state["result"]
        if self.stop_flag.is_set():
            return False, "Stopped", False
        if res and res.get("ok") and code == 0 and not state["fatal"]:
            job["outputs"] = res.get("outputs", [])
            return True, "", False
        if state.get("frozen"):
            return False, "Blender stopped responding for %s minutes." % self.store.settings.get(
                "freeze_minutes", 30), True
        if state["fatal"]:
            return False, state["fatal"][0], state["fatal"][1]
        if res and not res.get("ok"):
            return False, res.get("error", "Render failed."), bool(res.get("retry"))
        reason = self._crash_reason(job, code, state, t_start)
        return False, reason, True

    def _watch(self, proc, state):
        limit = max(5, int(self.store.settings.get("freeze_minutes", 30))) * 60
        while proc.poll() is None:
            if time.time() - state["last"] > limit:
                state["frozen"] = True
                try:
                    proc.kill()
                except Exception:
                    pass
                return
            time.sleep(5)

    def _message(self, job, text, state):
        kind, _, raw = text.partition(" ")
        try:
            data = json.loads(raw or "{}")
        except ValueError:
            return
        if kind == "start":
            state["manifest"] = data.get("manifest")
            self._set(job, total=data["total"], done=data["done"], status="Rendering")
        elif kind == "frame":
            state["acked"].add(data["frame"])
            job["done"], job["total"] = data["done"], data["total"]
            if data.get("seconds"):
                job["last_frame_seconds"] = data["seconds"]
                state["secs"].append(data["seconds"])
                if state["first_frame_at"] is None:
                    state["first_frame_at"] = time.time()
            self.on_change(job)
        elif kind == "device":
            msg = data["text"]
            if data.get("warn"):
                job["message"] = data["warn"]
            self._set(job, device=msg)
        elif kind == "stage":
            self._set(job, status="Making video")
        elif kind == "warn":
            self.on_line(job, "Warning: " + data.get("text", ""))
        elif kind == "result":
            state["result"] = data
        elif kind == "file_output":
            self.on_line(job, "Compositor node '%s' saves to %s" % (data["name"], data["path"]))

    def _trim_manifest(self, state):
        """After a GPU error, forget any frame not confirmed before the error (it may be black or broken)."""
        try:
            with open(state["manifest"], "r", encoding="utf-8") as fh:
                data = json.load(fh)
            data["frames"] = sorted(set(data.get("frames", [])) & state["acked"])
            with open(state["manifest"], "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        except Exception:
            pass

    def _crash_reason(self, job, code, state, t_start):
        text = ""
        try:
            with open(job["log"], "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()[-20000:]
        except Exception:
            pass
        reason = ""
        for rx, why in CRASH_HINTS:
            if rx.search(text):
                reason = why
                break
        crash = self._grab_crash_file(job, t_start)
        if crash:
            reason = reason or "Blender crashed."
            with open(job["log"], "a", encoding="utf-8", errors="replace") as fh:
                fh.write("\n===== Blender crash report (%s)\n%s\n" % crash)
        if not reason:
            reason = explain_exit(code) or "Blender stopped without finishing."
        if state["errors"]:
            reason += " Last error: " + state["errors"][-1][:200]
        return reason

    def _grab_crash_file(self, job, since):
        stem = os.path.splitext(os.path.basename(job["path"]))[0]
        for name in (stem + ".crash.txt", "blender.crash.txt"):
            p = os.path.join(tempfile.gettempdir(), name)
            try:
                if os.path.getmtime(p) >= since - 5:
                    with open(p, "r", encoding="utf-8", errors="replace") as fh:
                        return p, fh.read()[-15000:]
            except OSError:
                continue
        return None

    def _save_failure_log(self, job, reason):
        """Put a readable copy of the log next to the render, so the reason is easy to find."""
        try:
            folder = output_folder(job)
            os.makedirs(folder, exist_ok=True)
            stem = os.path.splitext(os.path.basename(job["path"]))[0]
            dest = os.path.join(folder, "RENDER FAILED - %s.txt" % stem)
            with open(dest, "w", encoding="utf-8") as out:
                out.write("Render Queue could not finish this render.\n\n")
                out.write("File:    %s\nReason:  %s\nWhen:    %s\nFrames:  %s of %s finished\n\n"
                          % (job["path"], reason, time.strftime("%Y-%m-%d %H:%M"), job.get("done"), job.get("total")))
                out.write("Full Blender log below.\n" + "=" * 70 + "\n")
                with open(job["log"], "r", encoding="utf-8", errors="replace") as fh:
                    out.write(fh.read())
            job["failure_log"] = dest
            self.store.save()
        except Exception:
            pass

    def _write_summary(self, jobs, started):
        lines = ["Render Queue summary  %s" % time.strftime("%Y-%m-%d %H:%M"),
                 "Total time: %s" % fmt_duration(time.time() - started), ""]
        for j in jobs:
            took = fmt_duration((j.get("finished") or time.time()) - (j.get("started") or time.time()))
            lines.append("%-8s %s  (%s, %s/%s frames)" % (j["status"], os.path.basename(j["path"]), took,
                                                        j.get("done"), j.get("total")))
            if j.get("message"):
                lines.append("         " + j["message"])
            if j.get("log"):
                lines.append("         Log: " + j["log"])
        text = "\n".join(lines)
        path = os.path.join(data_dir(), "logs", "summary_%s.txt" % time.strftime("%Y-%m-%d_%H-%M"))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        done = sum(1 for j in jobs if j["status"] == "Done")
        failed = sum(1 for j in jobs if j["status"] == "Failed")
        return {"text": text, "path": path, "done": done, "failed": failed, "stopped": self.stop_flag.is_set(),
                "count": len(jobs), "seconds": time.time() - started}


def fmt_duration(seconds):
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%dh %02dm" % (h, m)
    if m:
        return "%dm %02ds" % (m, s)
    return "%ds" % s


# ------------------------------------------------------------------------------- keep awake / power

def keep_awake_start():
    """Stop the computer sleeping while the queue runs (screen may still turn off)."""
    if IS_WIN:
        try:
            import ctypes
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_AWAYMODE_REQUIRED
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000040)
            return ("win", None)
        except Exception:
            return None
    if IS_MAC:
        try:
            return ("proc", subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())],
                                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        except Exception:
            return None
    if shutil.which("systemd-inhibit"):
        try:
            return ("proc", subprocess.Popen(["systemd-inhibit", "--what=sleep:idle", "--who=Render Queue",
                                              "--why=Rendering", "sleep", "infinity"],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL))
        except Exception:
            return None
    return None


def keep_awake_stop(handle):
    if not handle:
        return
    kind, obj = handle
    if kind == "win":
        try:
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        except Exception:
            pass
    elif obj is not None:
        try:
            obj.terminate()
        except Exception:
            pass


def shutdown_now():
    if IS_WIN:
        subprocess.Popen(["shutdown", "/s", "/t", "15", "/c", "Render Queue finished. Shutting down."],
                         creationflags=NO_WINDOW)
    elif IS_MAC:
        subprocess.Popen(["osascript", "-e", 'tell application "System Events" to shut down'])
    else:
        subprocess.Popen(["systemctl", "poweroff"])


def system_name():
    return "%s %s" % (platform.system(), platform.release())


# -------------------------------------------------------------------------------------------- CLI

def _cli():
    import argparse
    ap = argparse.ArgumentParser(prog="engine.py", description=APP_NAME + " command line")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("add", help="add .blend files to the queue")
    a.add_argument("files", nargs="+")
    sub.add_parser("list", help="show the queue")
    sub.add_parser("check", help="check every job")
    r = sub.add_parser("run", help="render the queue")
    r.add_argument("--shutdown", action="store_true", help="shut down when finished")
    sub.add_parser("clear", help="remove every job")
    sub.add_parser("blenders", help="find Blender installs")
    args = ap.parse_args()
    store = Store()
    if args.cmd in ("add", "check", "run", "blenders"):
        bl = scan_blenders(store.settings)
        store.save()
        if args.cmd == "blenders":
            for b in bl:
                print(vstr(b["version"]), b["path"])
            return
    if args.cmd == "add":
        for j in store.add(args.files):
            print("Added", j["path"], "(saved in Blender %s)" % vstr(j["file_version"]))
    elif args.cmd == "clear":
        store.jobs = []
        store.save()
    elif args.cmd in ("list", "check", "run"):
        if args.cmd in ("check", "run"):
            for j in store.jobs:
                try:
                    inspect_job(j, store.settings)
                except Exception as exc:
                    j["report"] = None
                    j["message"] = str(exc)
            check_jobs(store.jobs, store.settings)
            store.save()
        for i, j in enumerate(store.jobs, 1):
            print("%d. [%s] %s  %s/%s" % (i, j["status"], j["path"], j.get("done"), j.get("total")))
            for level, text in j.get("issues", []):
                print("     %-5s %s" % (level.upper(), text))
        if args.cmd == "run":
            ready = []
            for j in store.jobs:
                if any(l == "block" for l, _ in j.get("issues", [])):
                    j["status"] = "Skipped"
                    j["message"] = "; ".join(t for l, t in j["issues"] if l == "block")
                elif j["enabled"] and j["status"] != "Done":
                    ready.append(j)
            finished = threading.Event()
            last = {}

            def change(job):
                key = (job["status"], job.get("done"))
                if last.get(job["id"]) != key:
                    last[job["id"]] = key
                    print("  %-12s %s  %s/%s %s" % (job["status"], os.path.basename(job["path"]), job.get("done"),
                                                    job.get("total"), job.get("message") or ""), flush=True)

            def done(summary):
                print("\n" + summary["text"])
                finished.set()
            runner = Runner(store, on_change=change, on_done=done)
            runner.start(ready)
            try:
                while not finished.wait(0.5):
                    pass
            except KeyboardInterrupt:
                runner.stop()
                finished.wait(30)
            if args.shutdown and not runner.stop_flag.is_set():
                shutdown_now()
    else:
        ap.print_help()


if __name__ == "__main__":
    _cli()
