"""
Render Queue backend for the window. Everything the interface can do goes through the Api class:
in the desktop app it is called from the page through pywebview, and in testing through a small local
web server (python app.py --serve). The interface asks for the current state a few times a second.
"""
import base64
import collections
import os
import queue
import threading
import time
import uuid

import engine as E
import updater as U

LIVE = ("Starting", "Rendering", "Retrying", "Making video")
ENGINES = [("", "From file"), ("CYCLES", "Cycles"), ("EEVEE", "Eevee"), ("WORKBENCH", "Workbench")]
EXISTING = [("replace", "Replace them"), ("skip", "Keep them, render the rest")]


def nice_engine(e):
    if not e:
        return ""
    return {"CYCLES": "Cycles", "BLENDER_WORKBENCH": "Workbench"}.get(e, "Eevee" if "EEVEE" in e else e.title())


def dur(secs):
    if secs is None:
        return ""
    secs = max(1, int(round(secs)))
    if secs < 60:
        return "%ds" % secs
    if secs < 600:
        m, s = divmod(secs, 60)
        return "%dm %02ds" % (m, s) if s else "%dm" % m
    m = int(round(secs / 60.0))
    return "%dm" % m if m < 60 else "%dh %02dm" % divmod(m, 60)


def about(secs):
    return "about " + dur(secs)


def per(secs):
    if secs < 1:
        return "%.1fs" % secs
    if secs < 60:
        return "%ds" % round(secs)
    return E.fmt_duration(secs)


class Core:
    def __init__(self, argv=()):
        self.argv = list(argv)
        self.store = E.Store()
        self.lock = threading.RLock()
        self.console = collections.deque(maxlen=1000)
        self.console_seq = 0
        self.notices = []
        self.toast = None
        self.rates = {}
        self.inspect_q = queue.Queue()
        self.inspecting = set()
        self.estimating = set()
        self.est_gen = 0
        self.est_proc = None
        self.est_current = None
        self.pending_render = False
        self.update_info = None
        self.updating = False
        self.update_progress = None
        self.update_path = None
        self.shutdown_at = None
        self.close_requested = False
        self.scanned = False
        self.window = None
        self.quit_cb = None
        self.last_summary = None
        self.timers = {}
        self.confirm = None
        self.force_close = False
        self.runner = E.Runner(self.store, on_change=self._job_changed, on_line=self._line, on_done=self._done)
        self.history = self.runner.history
        U.after_update(self.argv)
        if "--updated" in self.argv:
            self.notice("updated", "ok", "Updated to Render Queue %s. Your queue and settings are just as you left "
                                         "them." % E.APP_VERSION)
        elif "--update-failed" in self.argv:
            self.notice("update-failed", "warn", "The update couldn't be installed, so you're still on version %s. "
                                                 "Nothing was lost." % E.APP_VERSION)
        elif self.store.was_interrupted:
            self.notice("interrupted", "warn", "The last queue was interrupted before it finished. Rendering "
                                               "continues from the last finished frame.", ("Continue rendering",
                                                                                           "render_all"))
        threading.Thread(target=self._inspect_loop, daemon=True).start()
        threading.Thread(target=self._scan_blenders, daemon=True).start()
        threading.Thread(target=self._watch_files, daemon=True).start()
        if self.store.settings.get("check_updates", True):
            threading.Timer(4.0, lambda: self.check_updates(silent=True)).start()
        for j in self.store.jobs:
            if not j.get("report") and os.path.exists(j["path"]):
                self._queue_inspect(j)

    # ------------------------------------------------------------------------------- helpers
    def notice(self, nid, kind, text, action=None):
        with self.lock:
            self.notices = [n for n in self.notices if n["id"] != nid]
            self.notices.insert(0, {"id": nid, "kind": kind, "text": text,
                                    "action": {"label": action[0], "call": action[1]} if action else None})

    def drop_notice(self, nid):
        with self.lock:
            self.notices = [n for n in self.notices if n["id"] != nid]

    def say(self, text):
        self.toast = {"id": uuid.uuid4().hex[:6], "text": text}

    def job(self, jid):
        for j in self.store.jobs:
            if j["id"] == jid:
                return j
        return None

    def _job_changed(self, job):
        pass  # the page asks for the state on its own

    def _line(self, job, line):
        with self.lock:
            self.console_seq += 1
            self.console.append((self.console_seq, line))

    def recheck(self):
        E.check_jobs(self.store.jobs, self.store.settings)
        self.store.save()

    # ------------------------------------------------------------------------- reading files
    def _queue_inspect(self, j):
        if j["id"] not in self.inspecting:
            self.inspecting.add(j["id"])
            self.inspect_q.put(("inspect", j, None))

    def _queue_estimate(self, j):
        if j["id"] not in self.estimating:
            self.estimating.add(j["id"])
            self.inspect_q.put(("estimate", j, self.est_gen))

    def maybe_time(self, j, force=False):
        """Time a test frame by itself when the file or a setting that changes speed has changed.
        Never while a queue renders, and never for projects that are done, off or skipped."""
        if not (force or self.store.settings.get("auto_time", True)):
            return
        if self.runner.running or self.pending_render or not j["enabled"]:
            return
        if j["status"] in LIVE or j["status"] in ("Done", "Skipped", "Waiting") or not j.get("report"):
            return
        if any(l == "block" for l, _ in j.get("issues") or []):
            return
        est = j.get("est") or {}
        if force or est.get("key") != E.estimate_key(j, self.store.settings, with_file=True):
            self._queue_estimate(j)

    def time_later(self, j, delay=2.5):
        """After a setting changes, wait for the typing to stop, then time it again."""
        t = self.timers.pop(j["id"], None)
        if t:
            t.cancel()
        t = threading.Timer(delay, lambda: (self.timers.pop(j["id"], None), self.maybe_time(j)))
        t.daemon = True
        self.timers[j["id"]] = t
        t.start()

    def time_all(self):
        for j in self.store.jobs:
            self.maybe_time(j)

    def _cancel_estimates(self):
        self.est_gen += 1
        self.estimating.clear()
        p = self.est_proc
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    def changed_on_disk(self, j):
        """Saved again in Blender since the app last read it."""
        try:
            return bool(j.get("report")) and os.path.getmtime(j["path"]) != j.get("report_mtime")
        except OSError:
            return False

    def refresh(self, j, force=False):
        """Read a project's file again when it was saved since; the test frame follows by itself.
        The old details stay on screen until the new ones are in."""
        if j["status"] in LIVE or j["status"] == "Waiting" or j["id"] in self.inspecting:
            return False
        if force:
            j["report"] = None
        elif j.get("report") and not self.changed_on_disk(j):
            return False
        self._queue_inspect(j)
        return True

    def _watch_files(self):
        """Every few seconds, pick up files saved again in Blender, so nobody has to add them again.
        Paused while a queue renders: Render all checks each file itself before it starts it."""
        while True:
            time.sleep(3)
            try:
                if self.runner.running or self.pending_render:
                    continue
                names = [os.path.basename(j["path"]) for j in list(self.store.jobs)
                         if self.changed_on_disk(j) and self.refresh(j)]
                if names:
                    self.toast = {"text": ("Picked up the new save of %s." % names[0]) if len(names) == 1
                                  else "Picked up new saves of %d files." % len(names)}
            except Exception:
                pass

    def _inspect_loop(self):
        while True:
            item = self.inspect_q.get()
            kind, j, gen = item
            if j not in self.store.jobs:
                self.inspecting.discard(j["id"])
                self.estimating.discard(j["id"])
                continue
            if not self.store.settings.get("blenders"):
                time.sleep(1.5)
                self.inspect_q.put(item)
                continue
            if kind == "estimate":
                self._run_estimate(j, gen)
                continue
            try:
                E.inspect_job(j, self.store.settings)
                if j.get("message", "").startswith("Couldn't read"):
                    j["message"] = ""
                exe, _ = E.resolve_blender(j, self.store.settings)
                if exe and (j.get("report") or {}).get("_exe") != exe:
                    E.inspect_job(j, self.store.settings)
            except Exception as exc:
                j["report"] = None
                j["message"] = "Couldn't read this file. " + str(exc)
            self.inspecting.discard(j["id"])
            self.recheck()
            self.maybe_time(j)
            if self.pending_render and not self.inspecting:
                self.pending_render = False
                self.render_all(confirmed=False, from_wait=True)

    def _run_estimate(self, j, gen):
        if gen != self.est_gen or self.runner.running:
            self.estimating.discard(j["id"])
            return
        try:
            if not j.get("report"):
                E.inspect_job(j, self.store.settings)
            est = j.get("est") or {}
            if est.get("key") != E.estimate_key(j, self.store.settings, with_file=True):
                self.est_current = os.path.basename(j["path"])
                E.estimate_job(j, self.store.settings, on_proc=lambda p: setattr(self, "est_proc", p))
            j["est_error"] = ""
        except Exception as exc:
            if gen == self.est_gen and str(exc) != "cancelled":
                j["est_error"] = str(exc)
        finally:
            self.est_current = None
            if gen == self.est_gen:
                self.estimating.discard(j["id"])
            self.store.save()

    def _scan_blenders(self):
        E.scan_blenders(self.store.settings)
        self.scanned = True
        self.store.save()
        if not self.store.settings.get("blenders"):
            self.notice("no-blender", "bad", "Blender wasn't found on this computer. Add it in Settings.",
                        ("Open settings", "open_settings"))
        else:
            self.drop_notice("no-blender")
        self._reread_changed_blender()
        self.time_all()

    def _reread_changed_blender(self):
        for j in self.store.jobs:
            if j["status"] in LIVE:
                continue
            exe = E.resolve_blender(j, self.store.settings)[0]
            if not j.get("report") or j["report"].get("_exe") != exe:
                self._queue_inspect(j)

    # -------------------------------------------------------------------------------- estimates
    def job_left(self, j, live_only=False):
        if j["status"] in LIVE:
            r = self.rates.get(j["id"])
            now = time.time()
            done = j.get("done") or 0
            if not r:
                self.rates[j["id"]] = (now, done)
            elif done > r[1] and now - r[0] >= 1:
                return (now - r[0]) / (done - r[1]) * max(0, (j.get("total") or 0) - done)
            if live_only:
                return None
        secs, _ = E.job_estimate(j, self.store.settings, self.history)
        return secs

    def queue_left(self):
        total, unknown = 0.0, 0
        for j in self.store.jobs:
            if not j["enabled"] or j["status"] in ("Done", "Skipped"):
                continue
            if self.runner.running and j["status"] == "Queued":
                continue
            secs = self.job_left(j)
            if secs is None:
                unknown += 1
            else:
                total += secs
        return total, unknown

    def schedule(self):
        """Tonight's order of work: each project that will render, how long it takes and when it ends."""
        segs, t, unknown = [], 0.0, 0
        for j in self.store.jobs:
            if not j["enabled"] or j["status"] in ("Done", "Skipped"):
                continue
            if self.runner.running and j["status"] == "Queued":
                continue
            secs = self.job_left(j)
            live = j["status"] in LIVE
            if secs is None:
                unknown += 1
                segs.append({"id": j["id"], "name": j.get("output_name") or os.path.basename(j["path"]), "secs": None, "live": live})
                continue
            t += secs
            segs.append({"id": j["id"], "name": j.get("output_name") or os.path.basename(j["path"]), "secs": secs, "live": live,
                         "ends": E.clock_time(t), "frac": ((j.get("done") or 0) / float(j.get("total") or 1))
                         if live else 0.0})
        return {"segs": segs, "total": t, "unknown": unknown, "ends": E.clock_time(t) if t else "",
                "now": E.clock_time(0), "running": self.runner.running}

    def estimate_text(self, j):
        if j["status"] == "Done" and j.get("started") and j.get("finished"):
            return "Took %s to render." % dur(j["finished"] - j["started"])
        if j["id"] in self.estimating:
            return "Timing a test frame..."
        if j["status"] in LIVE:
            left = self.job_left(j, live_only=True)
            return (about(left).capitalize() + " left.") if left is not None else "Measuring speed..."
        secs, src = E.job_estimate(j, self.store.settings, self.history)
        est = j.get("est") or {}
        if src == "test":
            return "%s to render. From a test frame on this computer: %s a frame, plus %s to start." % (
                about(secs).capitalize(), per(est["spf"]), per(est.get("overhead") or 0))
        if src == "history":
            t = "%s to render, going by the last time it rendered with these settings." % about(secs).capitalize()
            return t
        if j.get("est_error"):
            return "Couldn't time a test frame: %s" % j["est_error"]
        if est:
            return "Settings or the file changed. A new test frame will be timed shortly."
        if not self.store.settings.get("auto_time", True):
            return "Automatic timing is off. Use Time again in the project's menu to see how long this takes."
        return "Reading the file, then timing a test frame."

    # ------------------------------------------------------------------------------ the view
    def job_view(self, j, index):
        rep = j.get("report") or {}
        scene = E.job_scene(j) or {}
        exe, _ = E.resolve_blender(j, self.store.settings)
        ver = ""
        for b in self.store.settings.get("blenders", []):
            if exe and E.norm_key(b["path"]) == E.norm_key(exe):
                ver = E.vstr(b["version"][:2])
        if not ver and j.get("file_version"):
            ver = E.vstr(j["file_version"])
        fl = E.frame_list(j, scene) if scene else []
        issues = j.get("issues") or []
        status, kind = j["status"], "idle"
        if not j["enabled"]:
            status, kind = "Off", "off"
        elif j["status"] in LIVE:
            kind = "live"
        elif j["status"] == "Done":
            kind = "done"
        elif j["status"] == "Failed":
            kind = "bad"
        elif j["status"] in ("Stopped", "Interrupted", "Skipped"):
            kind = "warn"
        elif j["status"] in ("Queued", "Waiting"):
            if j["id"] in self.inspecting:
                status, kind = "Reading", "muted"
            elif any(l == "block" for l, _ in issues):
                status, kind = "Needs a fix", "bad"
            elif any(l == "warn" for l, _ in issues):
                status, kind = "Ready, see notes", "warn"
            elif rep:
                status, kind = "Ready", "ready"
            if j["status"] == "Waiting" and kind in ("ready", "warn"):
                status, kind = "Waiting", "muted"
        total = j.get("total") or len(fl)
        done = j.get("done") or 0
        time_text = ""
        if j["status"] == "Done" and j.get("started") and j.get("finished"):
            time_text = "took " + dur(j["finished"] - j["started"])
        elif j["id"] in self.estimating:
            time_text = "Timing"
        elif j["status"] in LIVE:
            left = self.job_left(j, live_only=True)
            time_text = (dur(left) + " left") if left is not None else "measuring"
        elif j["enabled"] and j["status"] not in ("Skipped",):
            secs = self.job_left(j)
            time_text = "" if secs is None else "≈ " + dur(secs)
        bits = ["Saves as " + j["output_name"]] if j.get("output_name") else []
        bits.append(scene.get("name") or j.get("scene") or "")
        cam = j.get("camera") or scene.get("camera")
        if cam:
            bits.append(cam)
        eng = nice_engine(j.get("engine") or scene.get("engine"))
        if eng:
            bits.append(eng)
        if scene:
            try:
                w = int(E.effective(j, "res_x", scene)) * int(E.effective(j, "res_pct", scene)) // 100
                h = int(E.effective(j, "res_y", scene)) * int(E.effective(j, "res_pct", scene)) // 100
                bits.append("%d × %d" % (w, h))
            except (TypeError, ValueError):
                pass
        return {
            "id": j["id"], "n": index, "name": os.path.basename(j["path"]), "folder": os.path.dirname(j["path"]),
            "sub": "  ·  ".join(b for b in bits if b), "blender": ver,
            "frames": ("%d to %d" % (fl[0], fl[-1]) if len(fl) > 1 else str(fl[0])) if fl else "",
            "count": len(fl), "status": status, "kind": kind, "time": time_text,
            "done": done, "total": total, "frac": (done / float(total)) if total else 0.0,
            "enabled": j["enabled"], "thumb_ver": j.get("thumb_ver") or 0, "device": j.get("device") or "",
            "message": j.get("message") or "",
            "can_edit": j["status"] not in LIVE and j["status"] != "Waiting",
        }

    def status_line(self):
        jobs = [j for j in self.store.jobs if j["enabled"]]
        bl = self.store.settings.get("blenders", [])
        left, unknown = self.queue_left()
        out = {"running": self.runner.running, "text": "", "eta": "", "finish": "", "frac": 0.0}
        if self.runner.running:
            cur = self.runner.current
            done = sum(1 for j in jobs if j["status"] == "Done")
            tot = sum(max(1, j.get("total") or 1) for j in jobs)
            out["frac"] = sum((j.get("done") or 0) if j["status"] != "Done" else max(1, j.get("total") or 1)
                              for j in jobs) / float(tot or 1)
            txt = "Rendering %d of %d" % (min(done + 1, len(jobs)), len(jobs))
            if cur:
                txt += ": %s" % os.path.basename(cur["path"])
                if cur.get("device"):
                    txt += " on " + cur["device"]
            out["text"] = txt
            if left:
                out["eta"] = about(left).capitalize() + " left" + (" (plus %d not timed)" % unknown if unknown else "")
                out["finish"] = "Done around " + E.clock_time(left)
        else:
            ready = sum(1 for j in jobs if j["status"] != "Done")
            if not bl:
                out["text"] = ("Blender wasn't found. Add it in Settings." if self.scanned
                               else "Looking for Blender on this computer...")
            elif self.estimating:
                out["text"] = "Timing test frames: %s (%d left)" % (self.est_current or "starting",
                                                                    len(self.estimating))
            elif self.pending_render:
                out["text"] = "Reading files before rendering..."
            else:
                out["text"] = "%d in the queue, %d to render" % (len(self.store.jobs), ready)
                if left:
                    out["eta"] = "Whole queue " + about(left) + (", %d not timed yet" % unknown if unknown else "")
                    out["finish"] = "Done around %s if you start now" % E.clock_time(left)
                elif ready:
                    out["eta"] = "Timing test frames" if self.estimating else ""
        return out

    # ------------------------------------------------------------------------- render flow
    def render_all(self, confirmed=False, from_wait=False):
        if self.runner.running:
            return {"ok": False}
        self.drop_notice("interrupted")
        if self.estimating:
            self._cancel_estimates()
        jobs = [j for j in self.store.jobs if j["enabled"] and j["status"] != "Done"]
        if not jobs:
            self.say("Nothing to render. Add files, or use Render again on a finished project.")
            return {"ok": False}
        for j in jobs:
            if j.get("report") and os.path.exists(j["path"]) and os.path.getmtime(j["path"]) != j.get("report_mtime"):
                j["report"] = None
            if not j.get("report") and j["id"] not in self.inspecting:
                self._queue_inspect(j)
        if any(j["id"] in self.inspecting for j in jobs):
            self.pending_render = True
            return {"ok": True, "waiting": True}
        self.recheck()
        blocked = [j for j in jobs if any(l == "block" for l, _ in j["issues"])]
        warned = [j for j in jobs if j not in blocked and any(l == "warn" for l, _ in j["issues"])]
        ready = [j for j in jobs if j not in blocked]
        if (blocked or warned) and not confirmed:
            self.confirm = {
                "blocked": [{"name": os.path.basename(j["path"]), "items": [t for l, t in j["issues"] if l == "block"]}
                            for j in blocked],
                "warned": [{"name": os.path.basename(j["path"]), "items": [t for l, t in j["issues"] if l == "warn"]}
                           for j in warned],
                "ready": len(ready),
            }
            return {"ok": True, "confirm": self.confirm}
        for j in blocked:
            j["status"] = "Skipped"
            j["message"] = "Skipped: " + "; ".join(t for l, t in j["issues"] if l == "block")
        if not ready:
            self.store.save()
            return {"ok": False}
        self.rates.clear()
        with self.lock:
            self.console.clear()
        self.confirm = None
        self.runner.start(ready)
        return {"ok": True, "started": True}

    def _done(self, summary):
        self.last_summary = summary
        msg = "Queue finished in %s. %d done" % (E.fmt_duration(summary["seconds"]), summary["done"])
        if summary["failed"]:
            msg += ", %d failed. Open a failed project to see why" % summary["failed"]
        if summary["stopped"]:
            msg = "Stopped. Render all continues from the last finished frame."
        self.say(msg if msg.endswith(".") else msg + ".")
        if not summary["stopped"] and self.store.settings.get("shutdown_when_done"):
            self.shutdown_at = time.time() + 60
            threading.Thread(target=self._shutdown_timer, daemon=True).start()
        elif self.update_info:
            self._offer_update(self.update_info)

    def _shutdown_timer(self):
        while self.shutdown_at:
            if time.time() >= self.shutdown_at:
                self.shutdown_at = None
                E.shutdown_now()
                return
            time.sleep(0.5)

    # ------------------------------------------------------------------------------- updates
    def check_updates(self, silent=True):
        def work():
            try:
                info = U.check()
                if info:
                    self._offer_update(info)
                elif not silent:
                    self.say("You're on the latest version (%s)." % E.APP_VERSION)
            except Exception as exc:
                if not silent:
                    self.say("Couldn't check for updates: %s" % exc)
        threading.Thread(target=work, daemon=True).start()

    def _offer_update(self, info):
        self.update_info = info
        if self.updating:
            return
        note = ""
        for line in (info.get("notes") or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            line = line.lstrip("*-• ").strip()
            if line and not line.lower().startswith(("what's changed", "full changelog", "**full changelog")):
                note = " " + line
                break
        if info["automatic"]:
            self.notice("update", "accent", "Render Queue %s is ready.%s" % (info["version"], note),
                        ("Update now", "install_update"))
        else:
            self.notice("update", "accent", "Render Queue %s is available.%s" % (info["version"], note),
                        ("Download", "open_update_page"))

    def install_update(self):
        info = self.update_info
        if not info or self.updating:
            return
        if self.runner.running:
            self.notice("update", "accent", "The update will be ready to install when this queue finishes. "
                                            "Updating now would stop the render.")
            return
        if self.update_path and os.path.exists(self.update_path):
            return self._restart_into_update(self.update_path)
        self.updating = True
        self.notice("update", "accent", "Downloading Render Queue %s..." % info["version"])

        def work():
            try:
                def prog(g, t):
                    pct = " %d%%" % (g * 100 // t) if t else ""
                    self.notice("update", "accent", "Downloading Render Queue %s...%s" % (info["version"], pct))
                path = U.download(info, progress=prog)
                self._restart_into_update(path)
            except Exception as exc:
                self.updating = False
                self.notice("update", "warn", "The update wasn't installed: %s Your current version is untouched."
                            % exc, ("Try again", "install_update"))
        threading.Thread(target=work, daemon=True).start()

    def _restart_into_update(self, path):
        self.update_path = path
        if self.runner.running:
            self.updating = False
            self.notice("update", "accent", "The update is downloaded and will install after this queue.")
            return
        try:
            self.store.save()
            U.start_install(path)
        except Exception as exc:
            self.updating = False
            self.notice("update", "warn", "The update couldn't start: %s" % exc, ("Try again", "install_update"))
            return
        if self.quit_cb:
            self.quit_cb()


class Api:
    """What the page can call. Only plain values go in and out."""

    def __init__(self, core):
        self._c = core

    # state
    def state(self, since=0):
        c = self._c
        with c.lock:
            lines = [l for s, l in c.console if s > since]
            seq = c.console_seq
            notices = list(c.notices)
        jobs = [c.job_view(j, i + 1) for i, j in enumerate(c.store.jobs)]
        toast, c.toast = c.toast, None
        return {
            "jobs": jobs, "status": c.status_line(), "console": lines, "seq": seq, "notices": notices,
            "toast": toast, "shutdown_in": max(0, int(c.shutdown_at - time.time())) if c.shutdown_at else None,
            "settings": {"shutdown_when_done": bool(c.store.settings.get("shutdown_when_done")),
                         "keep_awake": bool(c.store.settings.get("keep_awake", True)),
                         "sounds": bool(c.store.settings.get("sounds", True))},
            "schedule": c.schedule(), "timing": sorted(c.estimating),
            "close_requested": c.close_requested, "version": E.APP_VERSION, "credit": E.CREDIT,
            "selftest": "--selftest" in c.argv,
            "has_blender": bool(c.store.settings.get("blenders")),
        }

    def detail(self, jid):
        c = self._c
        j = c.job(jid)
        if not j:
            return None
        rep = j.get("report") or {}
        scene = E.job_scene(j) or {}
        bl = c.store.settings.get("blenders", [])
        auto, note = E.pick_blender(j.get("file_version"), bl)
        blenders = [{"value": "", "label": "Match the file" + (" (%s)" % E.vstr(auto["version"]) if auto else "")}]
        blenders += [{"value": b["path"], "label": "Blender %s" % E.vstr(b["version"]), "hint": b["path"]} for b in bl]
        out = E.predicted_output(j, scene) if scene else None
        file_vals = {k: scene.get(k) for k in ("frame_start", "frame_end", "frame_step", "res_x", "res_y", "res_pct",
                                               "samples")} if scene else {}
        issues = sorted(j.get("issues") or [], key=lambda x: {"block": 0, "warn": 1, "info": 2}.get(x[0], 3))
        return {
            "id": j["id"], "name": os.path.basename(j["path"]), "path": j["path"],
            "saved_in": E.vstr(j.get("file_version")) if j.get("file_version") else "",
            "estimate": c.estimate_text(j), "can_edit": j["status"] not in LIVE and j["status"] != "Waiting",
            "status": j["status"], "message": j.get("message") or "", "has_log": bool(j.get("log")),
            "values": {k: j.get(k) for k in ("blender", "scene", "camera", "engine", "samples", "frame_start",
                                             "frame_end", "frame_step", "res_x", "res_y", "res_pct", "output_dir",
                                             "output_name", "existing", "safe_video", "redirect_file_outputs",
                                             "allow_scripts")},
            "file": file_vals, "reading": j["id"] in c.inspecting and not rep,
            "blenders": blenders, "blender_note": note if not j.get("blender") else "",
            "scenes": [{"value": "", "label": "From file (%s)" % rep.get("active_scene", "...")}] +
                      [{"value": s["name"], "label": s["name"]} for s in rep.get("scenes", [])],
            "cameras": [{"value": "", "label": "From file (%s)" % (scene.get("camera") or "none")}] +
                       [{"value": n, "label": n} for n in scene.get("cameras", [])],
            "engines": [{"value": "", "label": "From file (%s)" % (nice_engine(scene.get("engine")) or "...")}] +
                       [{"value": v, "label": l} for v, l in ENGINES[1:]],
            "existings": [{"value": v, "label": l} for v, l in EXISTING],
            "output": os.path.join(out[0], out[1]) if out else "", "output_is_file": not j.get("output_dir"),
            "is_movie": bool(scene.get("is_movie")), "movie_format": scene.get("file_format") or "",
            "issues": [{"level": l, "text": t} for l, t in issues],
            "thumb_ver": j.get("thumb_ver") or 0,
        }

    def update_job(self, jid, changes):
        c = self._c
        j = c.job(jid)
        if not j or j["status"] in LIVE:
            return self.detail(jid)
        for k, v in (changes or {}).items():
            if k not in E.JOB_FIELDS:
                continue
            if k in ("frame_start", "frame_end", "frame_step", "res_x", "res_y", "res_pct", "samples"):
                v = str(v or "").strip()
                if v and not v.isdigit():
                    continue
            if k == "scene" and v != j.get("scene"):
                j["camera"] = ""
            j[k] = v
        if "blender" in (changes or {}):
            j["report"] = None
            c._queue_inspect(j)
        c.recheck()
        if set(changes or {}) & {"scene", "camera", "engine", "samples", "res_x", "res_y", "res_pct", "blender",
                                 "allow_scripts"}:
            c.time_later(j)
        return self.detail(jid)

    def time_again(self, jid):
        j = self._c.job(jid)
        if j:
            j["est_error"] = ""
            self._c.maybe_time(j, force=True)
        return True

    def thumb(self, jid):
        j = self._c.job(jid)
        p = j and j.get("thumb")
        if not p or not os.path.exists(p):
            return None
        with open(p, "rb") as fh:
            return "data:image/png;base64," + base64.b64encode(fh.read()).decode("ascii")

    # queue
    def add_paths(self, paths):
        c = self._c
        found = []
        for p in paths or []:
            if os.path.isdir(p):
                for base, _d, files in os.walk(p):
                    found += [os.path.join(base, f) for f in files if f.lower().endswith(".blend")]
            elif str(p).lower().endswith(".blend"):
                found.append(p)
        added = c.store.add(found)
        for j in added:
            c._queue_inspect(j)
        if not added and paths:
            c.say("Only .blend files can be added.")
        return [j["id"] for j in added]

    def pick_files(self):
        c = self._c
        if not c.window:
            return []
        import webview
        paths = c.window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=True,
                                            file_types=("Blender files (*.blend)",)) or []
        return self.add_paths(list(paths))

    def pick_output(self, jid):
        c = self._c
        j = c.job(jid)
        if not c.window or not j:
            return None
        import webview
        start = j.get("output_dir") or os.path.dirname(j["path"])
        res = c.window.create_file_dialog(webview.FOLDER_DIALOG, directory=start)
        if res:
            return self.update_job(jid, {"output_dir": os.path.normpath(res[0] if isinstance(res, (list, tuple))
                                                                         else res)})
        return None

    def remove(self, jid):
        c = self._c
        j = c.job(jid)
        if j and j["status"] not in LIVE and j["status"] != "Waiting":
            old = getattr(c, "removed", None)
            idx = c.store.jobs.index(j)
            c.store.jobs.remove(j)
            c.removed = (j, idx)          # kept for Undo; its preview is cleared when the next one is removed
            if old and old[0].get("thumb") and os.path.exists(old[0]["thumb"]):
                try:
                    os.remove(old[0]["thumb"])
                except OSError:
                    pass
            c.recheck()
            return True
        return False

    def undo_remove(self):
        c = self._c
        r = getattr(c, "removed", None)
        if not r:
            return None
        j, idx = r
        c.removed = None
        c.store.jobs.insert(min(idx, len(c.store.jobs)), j)
        c.recheck()
        return j["id"]

    def move(self, jid, index):
        c = self._c
        j = c.job(jid)
        if j:
            jobs = c.store.jobs
            jobs.remove(j)
            jobs.insert(max(0, min(len(jobs), int(index))), j)
            c.recheck()
        return True

    def duplicate(self, jid):
        c = self._c
        j = c.job(jid)
        if j:
            twin = c.store.duplicate(j)
            c.recheck()
            return twin["id"]
        return None

    def reset(self, jid):
        j = self._c.job(jid)
        if j and j["status"] not in LIVE:
            self._c.store.reset(j)
            self._c.rates.pop(jid, None)
            self._c.recheck()
        return True

    def toggle(self, jid):
        j = self._c.job(jid)
        if j and j["status"] not in LIVE and j["status"] != "Waiting":
            j["enabled"] = not j["enabled"]
            self._c.recheck()
            self._c.maybe_time(j)
        return True

    def reread(self, jid):
        j = self._c.job(jid)
        if j:
            self._c.refresh(j, force=True)
        return True

    def refresh_all(self):
        """The Refresh button: read every file again, so changes made in Blender show up."""
        c = self._c
        if c.runner.running:
            c.toast = {"text": "Files are checked again by themselves when each one starts rendering."}
            return 0
        n = sum(1 for j in list(c.store.jobs) if c.refresh(j))
        c.recheck()   # textures and output folders are looked at again too
        c.toast = {"text": ("Reading %d changed file%s again." % (n, "" if n == 1 else "s")) if n
                   else "Everything is up to date with the saved files."}
        return n

    def check_all(self):
        c = self._c
        for j in c.store.jobs:
            if j["status"] in LIVE:
                continue
            if j.get("report") and os.path.exists(j["path"]) and os.path.getmtime(j["path"]) != j.get("report_mtime"):
                j["report"] = None
            if not j.get("report"):
                c._queue_inspect(j)
        if not c.runner.running:
            for j in c.store.jobs:
                if j["enabled"] and j["status"] not in LIVE and j["status"] not in ("Done", "Skipped"):
                    c._queue_estimate(j)
        c.recheck()
        return True

    def render_all(self, confirmed=False):
        return self._c.render_all(confirmed=bool(confirmed))

    def stop(self):
        threading.Thread(target=self._c.runner.stop, daemon=True).start()
        return True

    # logs
    def read_log(self, jid=None, tail=400):
        c = self._c
        j = c.job(jid) if jid else None
        path = j.get("log") if j else None
        if not path or not os.path.exists(path):
            return {"title": "Log", "text": "This project hasn't rendered yet, so there's no log.", "path": ""}
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        lines = [l for l in lines if not l.startswith("@@RQ ")][-int(tail):]
        head = ""
        if j["status"] == "Failed" and j.get("message"):
            head = "Why it stopped: " + j["message"]
        return {"title": os.path.basename(j["path"]), "text": "\n".join(lines), "head": head, "path": path}

    def open_log_file(self, jid):
        j = self._c.job(jid)
        if j and j.get("log"):
            E.open_path(j["log"])
        return True

    def open_logs_folder(self):
        E.open_path(os.path.join(E.data_dir(), "logs"))
        return True

    def open_output(self, jid):
        j = self._c.job(jid)
        if j:
            E.open_path(E.output_folder(j))
        return True

    def show_file(self, jid):
        j = self._c.job(jid)
        if j:
            E.open_path(os.path.dirname(j["path"]))
        return True

    # notices, toggles, settings
    def dismiss(self, nid):
        self._c.drop_notice(nid)
        return True

    def set_toggle(self, key, value):
        if key in ("shutdown_when_done", "keep_awake"):
            self._c.store.settings[key] = bool(value)
            self._c.store.save()
        return True

    def cancel_shutdown(self):
        self._c.shutdown_at = None
        return True

    def settings(self):
        st = self._c.store.settings
        return {
            "blenders": [{"path": b["path"], "version": E.vstr(b["version"]), "manual": bool(b.get("manual"))}
                         for b in st.get("blenders", [])],
            "retries": st.get("retries", 2), "freeze_minutes": st.get("freeze_minutes", 30),
            "edited_files": st.get("edited_files", "latest"), "check_updates": st.get("check_updates", True),
            "auto_time": st.get("auto_time", True), "sounds": st.get("sounds", True),
            "version": E.APP_VERSION, "credit": E.CREDIT, "system": E.system_name(), "is_windows": E.IS_WIN,
        }

    def save_settings(self, changes):
        st = self._c.store.settings
        try:
            if "retries" in changes:
                st["retries"] = max(0, min(5, int(changes["retries"])))
            if "freeze_minutes" in changes:
                st["freeze_minutes"] = max(5, min(600, int(changes["freeze_minutes"])))
        except (TypeError, ValueError):
            pass
        if changes.get("edited_files") in ("latest", "skip"):
            st["edited_files"] = changes["edited_files"]
        if "check_updates" in changes:
            st["check_updates"] = bool(changes["check_updates"])
        if "sounds" in changes:
            st["sounds"] = bool(changes["sounds"])
        if "auto_time" in changes:
            st["auto_time"] = bool(changes["auto_time"])
            if st["auto_time"]:
                self._c.time_all()
        self._c.store.save()
        return self.settings()

    def add_blender(self, path=None):
        c = self._c
        if not path:
            if not c.window:
                return self.settings()
            import webview
            ft = ("Blender (blender.exe)",) if E.IS_WIN else ()
            res = c.window.create_file_dialog(webview.OPEN_DIALOG, file_types=ft) if ft else \
                c.window.create_file_dialog(webview.OPEN_DIALOG)
            if not res:
                return self.settings()
            path = res[0]
        if E.IS_MAC and path.endswith(".app"):
            path = os.path.join(path, "Contents", "MacOS", "Blender")
        ver = E.blender_version_of(path)
        if not ver:
            c.say("That doesn't look like Blender.")
            return self.settings()
        st = c.store.settings
        st["blenders"] = [b for b in st.get("blenders", []) if E.norm_key(b["path"]) != E.norm_key(path)]
        st["blenders"].append({"path": path, "version": list(ver), "mtime": os.path.getmtime(path), "manual": True})
        st["blenders"].sort(key=lambda b: b["version"], reverse=True)
        c.store.save()
        c.drop_notice("no-blender")
        c._reread_changed_blender()
        return self.settings()

    def remove_blender(self, path):
        st = self._c.store.settings
        st["blenders"] = [b for b in st.get("blenders", []) if b["path"] != path]
        self._c.store.save()
        self._c._reread_changed_blender()
        return self.settings()

    def rescan_blenders(self):
        self._c._scan_blenders()
        return self.settings()

    def open_windows_update(self):
        if E.IS_WIN:
            os.startfile("ms-settings:windowsupdate")  # noqa
        return True

    def check_updates(self):
        self._c.check_updates(silent=False)
        return True

    def install_update(self):
        self._c.install_update()
        return True

    def open_update_page(self):
        info = self._c.update_info
        if info:
            import webbrowser
            webbrowser.open(info["page"])
        return True

    # closing
    def close_answer(self, stop_and_close):
        c = self._c
        c.close_requested = False
        if stop_and_close:
            c.runner.stop()
            c.store.save()
            if c.quit_cb:
                c.quit_cb()
        return True

    def selftest_ok(self):
        """Used by the build check: the page loaded and can talk to the app."""
        c = self._c
        if "--selftest" in c.argv:
            with open(os.path.join(E.data_dir(), "selftest.ok"), "w") as fh:
                fh.write(E.APP_VERSION)
            if c.quit_cb:
                threading.Timer(0.5, c.quit_cb).start()
        return True
