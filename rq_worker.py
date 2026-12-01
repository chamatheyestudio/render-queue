"""
Render Queue worker. This script runs INSIDE Blender, started by the Render Queue app:

    blender -b [-y|-Y] file.blend [-S scene] --python rq_worker.py -- --mode inspect --out report.json
    blender -b [-y|-Y] file.blend [-S scene] --python rq_worker.py -- --mode render  --job job.json

It is written to work on Blender 2.83 and every version after it (Python 3.7+ syntax only).
The .blend file is never saved, so nothing in the user's project changes.
Lines that start with "@@RQ " are messages for the app.
"""
import bpy
import glob
import json
import os
import sys
import time
import traceback

MOVIE_FORMATS = {"FFMPEG", "AVI_JPEG", "AVI_RAW", "H264", "XVID", "THEORA", "QUICKTIME"}
CONTAINER_EXT = {
    "MPEG4": ".mp4", "QUICKTIME": ".mov", "MKV": ".mkv", "WEBM": ".webm", "AVI": ".avi",
    "OGG": ".ogv", "FLASH": ".flv", "MPEG1": ".mpg", "MPEG2": ".mpg", "DV": ".dv", "H264": ".mp4",
}


class JobError(Exception):
    def __init__(self, message, code=4, retry=False):
        Exception.__init__(self, message)
        self.code = code
        self.retry = retry


# ----------------------------------------------------------------------------------------- helpers

def emit(kind, data=None):
    sys.stdout.write("@@RQ " + kind + " " + json.dumps(data if data is not None else {}) + "\n")
    sys.stdout.flush()


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    out = {}
    i = 0
    while i < len(argv):
        if argv[i].startswith("--") and i + 1 < len(argv):
            out[argv[i][2:]] = argv[i + 1]
            i += 2
        else:
            i += 1
    return out


def abspath(path, library=None):
    if not path:
        return ""
    try:
        p = bpy.path.abspath(path, library=library) if library else bpy.path.abspath(path)
    except TypeError:
        p = bpy.path.abspath(path)
    return os.path.normpath(p)


def strips_of(sed, all_levels=True):
    if sed is None:
        return []
    for attr in (("strips_all", "sequences_all") if all_levels else ("strips", "sequences")):
        coll = getattr(sed, attr, None)
        if coll is not None:
            return coll
    return []


def comp_tree(scene):
    tree = getattr(scene, "compositing_node_group", None)  # Blender 5.0+
    if tree is None:
        tree = getattr(scene, "node_tree", None)
    return tree


def comp_enabled(scene):
    if not scene.render.use_compositing:
        return False
    if hasattr(scene, "compositing_node_group"):
        return scene.compositing_node_group is not None
    return bool(getattr(scene, "use_nodes", False)) and scene.node_tree is not None


def iter_nodes(tree, seen=None):
    if tree is None:
        return
    if seen is None:
        seen = set()
    key = tree.as_pointer()
    if key in seen:
        return
    seen.add(key)
    for node in tree.nodes:
        yield node
        sub = getattr(node, "node_tree", None)
        if node.type == "GROUP" and sub is not None:
            for n in iter_nodes(sub, seen):
                yield n


def file_output_nodes(scene):
    if not comp_enabled(scene):
        return []
    found = []
    for node in iter_nodes(comp_tree(scene)):
        if node.type != "OUTPUT_FILE" or node.mute:
            continue
        if hasattr(node, "base_path"):
            raw = node.base_path
        else:  # Blender 5.0+
            raw = os.path.join(getattr(node, "directory", "") or "", getattr(node, "file_name", "") or "")
        found.append({"node": node, "name": node.name, "path": abspath(raw)})
    return found


def safe_name(text):
    keep = []
    for ch in text:
        keep.append(ch if (ch.isalnum() or ch in "-_ .") else "_")
    return "".join(keep).strip() or "output"


def set_media_type(image_settings, kind):
    # Blender 5.0+ needs the media type set before an image or video format can be chosen
    if hasattr(image_settings, "media_type"):
        try:
            image_settings.media_type = kind
        except Exception:
            pass


def samples_of(scene):
    eng = scene.render.engine
    if eng == "CYCLES":
        return scene.cycles.samples
    if eng.startswith("BLENDER_EEVEE"):
        return scene.eevee.taa_render_samples
    return None


def engine_id(choice):
    items = [i.identifier for i in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    if choice == "CYCLES":
        return "CYCLES"
    if choice == "WORKBENCH":
        return "BLENDER_WORKBENCH"
    if choice == "EEVEE":
        for want in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
            if want in items:
                return want
        for ident in items:
            if ident.startswith("BLENDER_EEVEE"):
                return ident
    raise JobError("This Blender version has no '%s' render engine." % choice, 2)


def gpu_info():
    """What Blender's own preferences say about GPU rendering (we follow them, never change them)."""
    info = {"compute": "NONE", "devices": [], "gpu_on": False}
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
    except Exception:
        return info
    # Background mode does not always load the device list, so ask Cycles to refresh it.
    for fn in ("refresh_devices", "get_devices"):
        try:
            getattr(prefs, fn)()
            break
        except Exception:
            continue
    info["compute"] = getattr(prefs, "compute_device_type", "NONE")
    for d in getattr(prefs, "devices", []):
        info["devices"].append({"name": d.name, "type": d.type, "use": bool(d.use)})
    info["gpu_on"] = info["compute"] != "NONE" and any(
        d["use"] and d["type"] == info["compute"] for d in info["devices"])
    return info


def missing_files():
    out = []

    def check(kind, name, path, library=None, packed=False):
        if not path or packed or path.startswith("<builtin>"):
            return
        p = abspath(path, library)
        if "<UDIM>" in p or "<UVTILE>" in p:
            if glob.glob(p.replace("<UDIM>", "*").replace("<UVTILE>", "*")):
                return
        elif os.path.exists(p):
            return
        out.append({"type": kind, "name": name, "path": p})

    for img in bpy.data.images:
        if img.users == 0 or img.source not in ("FILE", "SEQUENCE", "MOVIE", "TILED"):
            continue
        packed = bool(getattr(img, "packed_file", None)) or len(getattr(img, "packed_files", [])) > 0
        check("Image", img.name, img.filepath, img.library, packed)
    for lib in bpy.data.libraries:
        check("Linked file", lib.name, lib.filepath, None, bool(getattr(lib, "packed_file", None)))
    for snd in bpy.data.sounds:
        if snd.users:
            check("Sound", snd.name, snd.filepath, snd.library, bool(snd.packed_file))
    for clip in bpy.data.movieclips:
        if clip.users:
            check("Movie clip", clip.name, clip.filepath, clip.library)
    for vol in getattr(bpy.data, "volumes", []):
        if vol.users:
            check("Volume", vol.name, vol.filepath, vol.library, bool(getattr(vol, "packed_file", None)))
    for cache in bpy.data.cache_files:
        if cache.users:
            check("Cache file", cache.name, cache.filepath, cache.library)
    for font in bpy.data.fonts:
        if font.users:
            check("Font", font.name, font.filepath, font.library, bool(font.packed_file))
    return out


def has_simulation_zone(tree, seen=None):
    if seen is None:
        seen = set()
    if tree is None or tree.as_pointer() in seen:
        return False
    seen.add(tree.as_pointer())
    for node in tree.nodes:
        if node.bl_idname in ("GeometryNodeSimulationOutput", "GeometryNodeBake"):
            return True
        if getattr(node, "node_tree", None) is not None and has_simulation_zone(node.node_tree, seen):
            return True
    return False


def dir_has_files(path):
    if not path or not os.path.isdir(path):
        return False
    for _root, _dirs, files in os.walk(path):
        if files:
            return True
    return False


def unbaked_simulations(scene):
    issues = []

    def point_cache(obj, what, cache):
        if cache is not None and not cache.is_baked:
            issues.append({"object": obj, "what": what})

    for ob in scene.objects:
        for md in ob.modifiers:
            if not md.show_render:
                continue
            t = md.type
            if t in ("CLOTH", "SOFT_BODY"):
                point_cache(ob.name, md.name, md.point_cache)
            elif t == "PARTICLE_SYSTEM":
                ps = md.particle_system
                st = ps.settings
                if (st.type == "EMITTER" and st.physics_type not in ("NO", "KEYED")) or \
                        (st.type == "HAIR" and ps.use_hair_dynamics):
                    point_cache(ob.name, md.name, ps.point_cache)
            elif t == "FLUID" and getattr(md, "fluid_type", "") == "DOMAIN":
                ds = md.domain_settings
                if not dir_has_files(abspath(ds.cache_directory)):
                    issues.append({"object": ob.name, "what": md.name + " (fluid)"})
            elif t == "DYNAMIC_PAINT" and md.canvas_settings is not None:
                for surf in md.canvas_settings.canvas_surfaces:
                    if surf.surface_format == "VERTEX":
                        point_cache(ob.name, md.name, surf.point_cache)
            elif t == "NODES" and md.node_group is not None and has_simulation_zone(md.node_group):
                baked = False
                for bake in getattr(md, "bakes", []):
                    if getattr(bake, "bake_target", "") == "PACKED" or len(getattr(bake, "data_blocks", [])) > 0:
                        baked = True
                bake_dir = getattr(md, "bake_directory", "")
                if bake_dir and dir_has_files(abspath(bake_dir)):
                    baked = True
                if not bake_dir:  # default location next to the .blend file
                    stem = os.path.splitext(bpy.path.basename(bpy.data.filepath))[0]
                    default = os.path.join(os.path.dirname(bpy.data.filepath), "blendcache_" + stem)
                    if dir_has_files(default):
                        baked = True
                if not baked:
                    issues.append({"object": ob.name, "what": md.name + " (simulation nodes)"})
    rbw = scene.rigidbody_world
    if rbw is not None and rbw.enabled and rbw.point_cache is not None and not rbw.point_cache.is_baked:
        if rbw.collection is not None and len(rbw.collection.objects):
            issues.append({"object": "Scene", "what": "Rigid body world"})
    return issues


def scripted_driver_count():
    count = 0
    pools = ("objects", "meshes", "materials", "node_groups", "shape_keys", "armatures",
             "cameras", "lights", "worlds", "scenes", "curves")
    for pool in pools:
        for idb in getattr(bpy.data, pool, []):
            ad = getattr(idb, "animation_data", None)
            if ad is None:
                continue
            for fc in ad.drivers:
                drv = fc.driver
                if drv.type == "SCRIPTED" and not getattr(drv, "is_simple_expression", False):
                    count += 1
    return count


# ----------------------------------------------------------------------------------------- inspect

def scene_report(scene):
    r = scene.render
    ims = r.image_settings
    is_movie = bool(getattr(r, "is_movie_format", ims.file_format in MOVIE_FORMATS))
    try:
        first_path = r.frame_path(frame=scene.frame_start)
    except Exception:
        first_path = abspath(r.filepath)
    sed = scene.sequence_editor
    has_audio = any(s.type == "SOUND" and not s.mute for s in strips_of(sed))
    return {
        "name": scene.name,
        "engine": r.engine,
        "samples": samples_of(scene),
        "device": scene.cycles.device if r.engine == "CYCLES" else None,
        "frame_start": scene.frame_start,
        "frame_end": scene.frame_end,
        "frame_step": scene.frame_step,
        "fps": round(r.fps / r.fps_base, 3),
        "res_x": r.resolution_x,
        "res_y": r.resolution_y,
        "res_pct": r.resolution_percentage,
        "camera": scene.camera.name if scene.camera else "",
        "cameras": sorted(o.name for o in scene.objects if o.type == "CAMERA"),
        "view_layers": [{"name": vl.name, "use": bool(vl.use)} for vl in scene.view_layers],
        "output_raw": r.filepath,
        "output_abs": abspath(r.filepath),
        "first_frame_path": first_path,
        "file_format": ims.file_format,
        "color_depth": getattr(ims, "color_depth", ""),
        "is_movie": is_movie,
        "has_audio": has_audio,
        "uses_sequencer": bool(r.use_sequencer) and len(strips_of(sed, False)) > 0,
        "file_outputs": [{"name": f["name"], "path": f["path"]} for f in file_output_nodes(scene)],
        "unbaked": unbaked_simulations(scene),
        "multiview": bool(r.use_multiview),
    }


def run_inspect(out_path):
    report = {
        "blender": bpy.app.version_string,
        "file_version": list(bpy.data.version),
        "active_scene": bpy.context.scene.name,
        "scenes": [scene_report(s) for s in bpy.data.scenes],
        "missing": missing_files(),
        "gpu": gpu_info(),
        "has_scripts": any(getattr(t, "use_module", False) for t in bpy.data.texts),
        "scripted_drivers": scripted_driver_count(),
    }
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, indent=1)
    os.replace(tmp, out_path)
    emit("result", {"ok": True})


# ----------------------------------------------------------------------------------------- render

def frame_files(scene, frame):
    r = scene.render
    if r.use_multiview and r.views_format == "INDIVIDUAL":
        paths = []
        for view in r.views:
            if view.use:
                try:
                    paths.append(r.frame_path(frame=frame, view=view.name))
                except TypeError:
                    paths.append(r.frame_path(frame=frame))
        if paths:
            return paths
    return [r.frame_path(frame=frame)]


def good_file(path):
    try:
        return os.path.getsize(path) > 0
    except OSError:
        return False


class Manifest:
    """Remembers which frames THIS job has finished, so a retry never trusts old or half written files."""

    def __init__(self, path, run_id):
        # Kept in the app's own data folder, never in the render folder.
        self.path = path
        folder = os.path.dirname(path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.run_id = run_id
        self.frames = set()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("run") == run_id:
                self.frames = set(int(f) for f in data.get("frames", []))
        except Exception:
            pass

    def add(self, frame):
        self.frames.add(frame)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"run": self.run_id, "frames": sorted(self.frames)}, fh)
        os.replace(tmp, self.path)


def apply_overrides(scene, job):
    r = scene.render
    cam = job.get("camera")
    if cam:
        ob = bpy.data.objects.get(cam)
        if ob is None or ob.type != "CAMERA":
            raise JobError("The camera '%s' is not in this file anymore." % cam, 2)
        scene.camera = ob
    if scene.camera is None and not (r.use_sequencer and len(strips_of(scene.sequence_editor, False))):
        raise JobError("This scene has no active camera, so there is nothing to render.", 2)
    for key, attr in (("frame_start", "frame_start"), ("frame_end", "frame_end"), ("frame_step", "frame_step")):
        if job.get(key) not in (None, ""):
            setattr(scene, attr, int(job[key]))
    if scene.frame_end < scene.frame_start:
        raise JobError("The end frame is before the start frame.", 2)
    for key, attr in (("res_x", "resolution_x"), ("res_y", "resolution_y"), ("res_pct", "resolution_percentage")):
        if job.get(key) not in (None, ""):
            setattr(r, attr, int(job[key]))
    if job.get("engine"):
        r.engine = engine_id(job["engine"])
    if job.get("samples") not in (None, ""):
        n = int(job["samples"])
        if r.engine == "CYCLES":
            scene.cycles.samples = n
        elif r.engine.startswith("BLENDER_EEVEE"):
            scene.eevee.taa_render_samples = n


def video_name(scene, job):
    """Where the final video goes when it is made from frames."""
    r = scene.render
    ext = CONTAINER_EXT.get(r.ffmpeg.format, ".mp4") if r.image_settings.file_format == "FFMPEG" else ".avi"
    blend_stem = os.path.splitext(bpy.path.basename(bpy.data.filepath))[0] or "render"
    if job.get("output_dir"):
        folder = job["output_dir"]
        stem = safe_name(job.get("output_name") or blend_stem).replace("#", "")
    else:
        full = abspath(r.filepath)
        if r.filepath.endswith(("/", "\\")) or os.path.isdir(full):
            folder, stem = full, blend_stem
        else:
            folder, stem = os.path.dirname(full), os.path.basename(full)
        stem = stem.replace("#", "").rstrip("_-. ") or blend_stem
    return os.path.join(folder, stem + ext), os.path.join(folder, stem + "_frames"), stem


def capture_movie_settings(r):
    ff = {}
    for prop in r.ffmpeg.bl_rna.properties:
        if prop.identifier == "rna_type" or prop.is_readonly:
            continue
        try:
            ff[prop.identifier] = getattr(r.ffmpeg, prop.identifier)
        except Exception:
            pass
    return {"file_format": r.image_settings.file_format, "color_mode": r.image_settings.color_mode,
            "ffmpeg": ff, "use_file_extension": r.use_file_extension}


def encode_video(src, frame_paths, movie, final_path, work_dir):
    """Join the finished frames into the video format the .blend file asked for, using Blender itself."""
    emit("stage", {"text": "Making the video"})
    sr = src.render
    enc = bpy.data.scenes.new("RQ_Encode")
    er = enc.render
    er.resolution_x, er.resolution_y = sr.resolution_x, sr.resolution_y
    er.resolution_percentage = sr.resolution_percentage
    er.pixel_aspect_x, er.pixel_aspect_y = sr.pixel_aspect_x, sr.pixel_aspect_y
    er.fps, er.fps_base = sr.fps, sr.fps_base
    enc.frame_start = 1
    enc.frame_end = len(frame_paths)
    # The frames already contain the colour look, so show them untouched
    try:
        enc.view_settings.view_transform = "Standard"
        enc.view_settings.look = "None"
        enc.view_settings.exposure = 0.0
        enc.view_settings.gamma = 1.0
        enc.sequencer_colorspace_settings.name = "sRGB"
    except Exception:
        pass
    sed = enc.sequence_editor_create()
    coll = getattr(sed, "strips", None)
    if coll is None:
        coll = sed.sequences
    strip = coll.new_image(name="frames", filepath=frame_paths[0], channel=1, frame_start=1)
    for p in frame_paths[1:]:
        strip.elements.append(os.path.basename(p))
    try:
        strip.colorspace_settings.name = "sRGB"
    except Exception:
        pass
    # Bring the sound from the original scene along, if it had any
    if src.frame_step == 1:
        for s in strips_of(src.sequence_editor):
            if s.type != "SOUND" or s.mute or s.sound is None:
                continue
            try:
                snd = coll.new_sound(name=s.name, filepath=abspath(s.sound.filepath, s.sound.library),
                                     channel=min(s.channel + 1, 128),
                                     frame_start=int(s.frame_start - src.frame_start + 1))
                snd.sound = s.sound
                snd.volume = s.volume
                snd.frame_offset_start = s.frame_offset_start
                snd.frame_offset_end = s.frame_offset_end
            except Exception as exc:
                emit("warn", {"text": "Could not add the sound '%s' to the video: %s" % (s.name, exc)})
    ims = er.image_settings
    set_media_type(ims, "VIDEO")
    ims.file_format = movie["file_format"]
    try:
        ims.color_mode = movie["color_mode"]
    except Exception:
        pass
    ff = movie["ffmpeg"]
    for key in ["format", "codec"] + [k for k in ff if k not in ("format", "codec")]:
        if key in ff:
            try:
                setattr(er.ffmpeg, key, ff[key])
            except Exception:
                pass
    er.use_sequencer = True
    er.use_compositing = False
    er.use_file_extension = True
    os.makedirs(os.path.dirname(final_path), exist_ok=True)
    # Write the video in the app's work folder first, so a half made file never sits next to the renders.
    os.makedirs(work_dir, exist_ok=True)
    er.filepath = os.path.join(work_dir, "encoding_")
    res = bpy.ops.render.render(animation=True, scene=enc.name)
    if "FINISHED" not in res:
        raise JobError("Blender could not make the video file.", 5, retry=True)
    written = er.frame_path(frame=enc.frame_start)
    if not good_file(written):
        raise JobError("The video file was not written.", 5, retry=True)
    import shutil
    if os.path.exists(final_path):
        os.remove(final_path)
    shutil.move(written, final_path)
    return final_path


def run_render(job):
    scene = bpy.data.scenes.get(job.get("scene") or "") or bpy.context.scene
    if job.get("scene") and scene.name != job["scene"]:
        raise JobError("The scene '%s' is not in this file anymore." % job["scene"], 2)
    try:
        if bpy.context.window is not None:
            bpy.context.window.scene = scene
    except Exception:
        pass
    r = scene.render
    apply_overrides(scene, job)

    # GPU: follow Blender's own preferences, but say clearly what will be used
    if r.engine == "CYCLES":
        g = gpu_info()
        if scene.cycles.device == "GPU" and g["gpu_on"]:
            names = [d["name"] for d in g["devices"] if d["use"] and d["type"] == g["compute"]]
            emit("device", {"text": "GPU (%s): %s" % (g["compute"], ", ".join(names))})
        elif scene.cycles.device == "GPU":
            emit("device", {"text": "CPU", "warn": "The file asks for GPU, but no GPU is turned on in this "
                                                   "Blender version's preferences, so it is rendering on the CPU."})
        else:
            emit("device", {"text": "CPU"})
    else:
        emit("device", {"text": r.engine.replace("BLENDER_", "").replace("_NEXT", "").title()})

    # Output
    is_movie = bool(getattr(r, "is_movie_format", r.image_settings.file_format in MOVIE_FORMATS))
    movie = None
    final_video = None
    if is_movie and job.get("safe_video", True):
        movie = capture_movie_settings(r)
        final_video, frames_dir, stem = video_name(scene, job)
        ims = r.image_settings
        set_media_type(ims, "IMAGE")
        ims.file_format = "PNG"
        ims.color_mode = movie["color_mode"] if movie["color_mode"] in ("BW", "RGB", "RGBA") else "RGB"
        ims.color_depth = "8"
        ims.compression = 15
        r.use_file_extension = True
        r.filepath = os.path.join(frames_dir, stem + "_")
        is_movie = False
    elif job.get("output_dir"):
        name = safe_name(job.get("output_name") or os.path.splitext(bpy.path.basename(bpy.data.filepath))[0])
        if "#" not in name:
            name += "_"
        r.filepath = os.path.join(job["output_dir"], name)
    r.use_overwrite = True
    r.use_placeholder = False

    # File Output nodes keep their own folder unless the user asked to send them to the job folder
    nodes = file_output_nodes(scene)
    if nodes and job.get("redirect_file_outputs"):
        base = job.get("output_dir") or os.path.dirname(abspath(r.filepath))
        for f in nodes:
            target = os.path.join(base, safe_name(f["name"])) + os.sep
            if hasattr(f["node"], "base_path"):
                f["node"].base_path = target
            else:
                f["node"].directory = target
            f["path"] = target
    for f in nodes:
        emit("file_output", {"name": f["name"], "path": f["path"]})

    step = scene.frame_step
    frames = list(range(scene.frame_start, scene.frame_end + 1, max(1, step)))
    if is_movie:
        # The user chose to render straight to video. It cannot resume, so it renders in one go.
        out = r.frame_path(frame=scene.frame_start)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        emit("start", {"total": len(frames), "done": 0, "folder": os.path.dirname(out), "video": out})
        state = {"n": 0}

        def on_post(_scene, *_a):
            state["n"] += 1
            emit("frame", {"frame": _scene.frame_current, "done": state["n"], "total": len(frames)})
        bpy.app.handlers.render_post.append(on_post)
        res = bpy.ops.render.render(animation=True, scene=scene.name)
        if "FINISHED" not in res or not good_file(out):
            raise JobError("The video render did not finish.", 4, retry=True)
        emit("result", {"ok": True, "outputs": [out]})
        return

    first = frame_files(scene, frames[0])[0]
    folder = os.path.dirname(first)
    os.makedirs(folder, exist_ok=True)
    manifest = Manifest(job["manifest"], job["run_id"])
    skip_mode = job.get("existing", "replace") == "skip"

    def finished(frame):
        files = frame_files(scene, frame)
        if not all(good_file(p) for p in files):
            return False
        return skip_mode or frame in manifest.frames

    todo = [f for f in frames if not finished(f)]
    emit("start", {"total": len(frames), "done": len(frames) - len(todo), "folder": folder,
                   "manifest": manifest.path, "first_file": first})

    done = len(frames) - len(todo)
    for f in todo:
        t0 = time.time()
        # Each frame is rendered as a one frame animation: Blender names and saves it exactly
        # like a normal animation render, in every Blender version.
        scene.frame_start = f
        scene.frame_end = f
        scene.frame_step = 1
        res = bpy.ops.render.render(animation=True, scene=scene.name)
        if "FINISHED" not in res:
            raise JobError("Blender stopped while rendering frame %d." % f, 4, retry=True)
        if not all(good_file(p) for p in frame_files(scene, f)):
            raise JobError("Frame %d did not save to %s" % (f, frame_files(scene, f)[0]), 4, retry=True)
        manifest.add(f)
        done += 1
        emit("frame", {"frame": f, "done": done, "total": len(frames), "seconds": round(time.time() - t0, 2)})

    scene.frame_start, scene.frame_end, scene.frame_step = frames[0], frames[-1], max(1, step)
    missing = [f for f in frames if not all(good_file(p) for p in frame_files(scene, f))]
    if missing:
        raise JobError("%d frames are missing after the render (first: %d)." % (len(missing), missing[0]), 3,
                       retry=True)

    outputs = [folder]
    if movie is not None:
        paths = [frame_files(scene, f)[0] for f in frames]
        outputs.append(encode_video(scene, paths, movie, final_video, job["work_dir"]))
    emit("result", {"ok": True, "outputs": outputs})


# ----------------------------------------------------------------------------------------- estimate

def run_estimate(job, out_dir):
    """Render one frame with the job's settings into a temporary folder and report how long it took.
    Nothing is written to the job's real output, and compositor File Output nodes are switched off."""
    scene = bpy.data.scenes.get(job.get("scene") or "") or bpy.context.scene
    if job.get("scene") and scene.name != job["scene"]:
        raise JobError("The scene '%s' is not in this file anymore." % job["scene"], 2)
    r = scene.render
    apply_overrides(scene, job)
    if r.engine == "CYCLES":
        gpu_info()  # same device setup as a real render
    ims = r.image_settings
    if bool(getattr(r, "is_movie_format", ims.file_format in MOVIE_FORMATS)):
        set_media_type(ims, "IMAGE")
        ims.file_format = "PNG"
        ims.color_mode = "RGB"
    os.makedirs(out_dir, exist_ok=True)
    r.filepath = os.path.join(out_dir, "estimate_")
    r.use_overwrite = True
    r.use_placeholder = False
    for f in file_output_nodes(scene):
        f["node"].mute = True
    frame = scene.frame_start
    scene.frame_start = scene.frame_end = frame
    scene.frame_step = 1
    t0 = time.time()
    res = bpy.ops.render.render(animation=True, scene=scene.name)
    first = time.time() - t0
    if "FINISHED" not in res:
        raise JobError("Blender couldn't render the test frame.", 4)
    # The first frame in a session also pays one-off setup (loading the render engine, preparing shaders).
    # When it was quick, render it once more to see what every later frame really costs.
    second = None
    if first < 60:
        t1 = time.time()
        bpy.ops.render.render(animation=True, scene=scene.name)
        second = time.time() - t1
    steady = min(first, second) if second is not None else first
    make_preview(r.frame_path(frame=frame), os.path.join(out_dir, "preview.png"))
    emit("result", {"ok": True, "seconds": round(steady, 3), "first": round(first, 3),
                    "second": round(second, 3) if second is not None else None, "frame": frame})


def make_preview(src, dest, width=480):
    """A small copy of the test frame for the app to show. Best effort: no preview is not an error."""
    try:
        img = bpy.data.images.load(src)
        w, h = img.size
        if w and h:
            img.scale(width, max(1, int(round(h * width / float(w)))))
        img.filepath_raw = dest
        img.file_format = "PNG"
        img.save()
    except Exception as exc:
        emit("warn", {"text": "No preview: %s" % exc})


# ----------------------------------------------------------------------------------------- main

def main():
    args = parse_args()
    mode = args.get("mode", "render")
    try:
        if mode == "inspect":
            run_inspect(args["out"])
        elif mode == "estimate":
            with open(args["job"], "r", encoding="utf-8") as fh:
                job = json.load(fh)
            run_estimate(job, args["out"])
        else:
            with open(args["job"], "r", encoding="utf-8") as fh:
                job = json.load(fh)
            run_render(job)
    except JobError as exc:
        emit("result", {"ok": False, "error": str(exc), "retry": exc.retry})
        sys.stdout.flush()
        sys.exit(exc.code)
    except Exception as exc:
        traceback.print_exc()
        emit("result", {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "retry": True})
        sys.stdout.flush()
        sys.exit(4)


main()
