"""tiktok-render: one-command high-quality TikTok export.

DaVinci Resolve -> Topaz Video AI -> DaVinci Resolve -> HandBrake -> Google Drive.

Stages (run in order, resumable with --from):
  clean     Render the open Resolve timeline with only Video 1 enabled (overlays,
            adjustment clips and every upper video track switched off), no audio,
            as uncompressed 10-bit AVI. Track states are restored afterwards.
  topaz     Enhance that render with Topaz Video AI's engine (Proteus, settings in
            config.json or a saved Topaz preset). Output ProRes 422 HQ.
  place     Copy the Resolve project to "<project> - TOPAZ <stamp>". In the copy,
            delete the raw clips on Video 1 and lay the single enhanced clip there,
            so upper tracks and all audio stay exactly as edited.
  final     Render the copy's timeline with audio as high-quality H.265 MP4, then
            reopen the original project.
  handbrake Re-encode with HandBrake (x265 slower, RF 16, CFR, AAC 256k) -> the file to post.
  drive     Copy it into Google Drive for desktop's "My Drive/TikTok Renders" (optional).

Usage:
  python render.py --setup        detect apps, write config.local.json, report what's missing
  python render.py --check        preflight only, changes nothing
  python render.py                full run on the timeline open in Resolve
  python render.py --from final --work-dir "<dir>"   resume / re-render later stages
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import shutil
import string
import subprocess
import sys
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
STAGES = ["clean", "topaz", "place", "final", "handbrake", "drive"]
IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"

# Built-in Resolve render settings, the fallback when the Resolve presets can't be used.
# Each entry: (format id, [codec ids in order of preference]).
CLEAN_RENDER = [("avi", ["YUV422_10", "YUV422_8"]), ("mov", ["YUV422_10", "ProRes4444XQ", "ProRes422HQ"])]
FINAL_RENDER = [("mp4", ["H265", "H265_NVIDIA", "H265_AMD", "H264", "H264_NVIDIA", "H264_AMD"]),
                ("mov", ["H265", "H264"])]


def log(msg: str) -> None:
    print(f"[{dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def die(msg: str, code: int = 1) -> None:
    log("ERROR: " + msg)
    sys.exit(code)


def exe(name: str) -> str:
    return name + ".exe" if IS_WIN else name


def safe_name(s: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", s).strip() or "render"


# ---------------------------------------------------------------- config

def load_config() -> dict:
    cfg = json.loads((SKILL_DIR / "config.json").read_text(encoding="utf-8"))
    local = SKILL_DIR / "config.local.json"
    if local.exists():
        cfg.update(json.loads(local.read_text(encoding="utf-8")))
    return cfg


def skill_path(p: str) -> Path:
    """Config paths may be relative to the skill folder (bundled presets)."""
    q = Path(os.path.expandvars(p))
    return q if q.is_absolute() else SKILL_DIR / q


def save_local(updates: dict) -> None:
    local = SKILL_DIR / "config.local.json"
    data = json.loads(local.read_text(encoding="utf-8")) if local.exists() else {}
    data.update(updates)
    local.write_text(json.dumps(data, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- detection

def first_existing(paths) -> str | None:
    for p in paths:
        if p and Path(p).exists():
            return str(Path(p))
    return None


def running_exe(name: str) -> str | None:
    if not IS_WIN:
        return None
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"(Get-Process {name} -ErrorAction SilentlyContinue | Select-Object -First 1).Path"],
                       capture_output=True, text=True)
    return r.stdout.strip() or None


def detect_resolve_lib(cfg: dict) -> str | None:
    cands = [cfg.get("resolve_script_lib"), os.environ.get("RESOLVE_SCRIPT_LIB")]
    if IS_WIN:
        running = running_exe("Resolve")
        if running:
            cands.append(str(Path(running).parent / "fusionscript.dll"))
        cands.append(r"C:\Program Files\Blackmagic Design\DaVinci Resolve\fusionscript.dll")
    elif IS_MAC:
        cands.append("/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so")
    else:
        cands.append("/opt/resolve/libs/Fusion/fusionscript.so")
    return first_existing(cands)


def detect_topaz(cfg: dict) -> tuple[str | None, str | None]:
    """Return (folder holding Topaz's ffmpeg, models folder)."""
    if cfg.get("topaz_dir"):
        d = cfg["topaz_dir"]
        return (d if (Path(d) / exe("ffmpeg")).exists() else None), cfg.get("topaz_models") or os.environ.get("TVAI_MODEL_DIR")
    for name in ("Topaz Video AI", "Topaz Video"):
        if IS_WIN:
            d = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Topaz Labs LLC" / name
            m = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Topaz Labs LLC" / name / "models"
        elif IS_MAC:
            d = Path(f"/Applications/{name}.app/Contents/MacOS")
            m = Path(f"/Applications/{name}.app/Contents/Resources/models")
        else:
            continue
        if (d / exe("ffmpeg")).exists():
            return str(d), cfg.get("topaz_models") or os.environ.get("TVAI_MODEL_DIR") or str(m)
    return None, None


def detect_handbrake(cfg: dict) -> str | None:
    cands = [cfg.get("handbrake_cli"), shutil.which("HandBrakeCLI")]
    if IS_WIN:
        cands += glob.glob(os.path.expandvars(
            r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\HandBrake.HandBrake.CLI*\HandBrakeCLI.exe"))
        cands.append(r"C:\Program Files\HandBrake\HandBrakeCLI.exe")
    else:
        cands += ["/opt/homebrew/bin/HandBrakeCLI", "/usr/local/bin/HandBrakeCLI"]
    return first_existing(cands)


def find_my_drive() -> Path | None:
    """Google Drive for desktop's 'My Drive' (streamed drive letter, mirrored folder, or macOS CloudStorage)."""
    if IS_WIN:
        for letter in string.ascii_uppercase:
            p = Path(f"{letter}:/My Drive")
            try:
                if p.is_dir():
                    return p
            except OSError:
                continue
    if IS_MAC:
        for p in glob.glob(str(Path.home() / "Library/CloudStorage/GoogleDrive-*/My Drive")):
            return Path(p)
    mirror = Path.home() / "My Drive"
    return mirror if mirror.is_dir() else None


# ---------------------------------------------------------------- Resolve connection

def load_fusionscript(lib: str):
    """Load Resolve's scripting library directly (works on Python 3.12+, unlike the stock shim)."""
    import importlib.machinery
    import importlib.util
    folder = str(Path(lib).parent)
    if IS_WIN:
        os.add_dll_directory(folder)
        os.environ["PATH"] = folder + os.pathsep + os.environ.get("PATH", "")
    loader = importlib.machinery.ExtensionFileLoader("fusionscript", lib)
    spec = importlib.util.spec_from_loader("fusionscript", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def python_candidates(cfg: dict) -> list[list[str]]:
    cands = []
    if cfg.get("python"):
        cands.append(list(cfg["python"]))
    cands.append([sys.executable])
    if IS_WIN and shutil.which("py"):
        cands += [["py", f"-{v}"] for v in ("3.13", "3.12", "3.14", "3.11", "3.10")]
    else:
        for n in ("python3.13", "python3.12", "python3.14", "python3"):
            if shutil.which(n):
                cands.append([shutil.which(n)])
    seen, out = set(), []
    for c in cands:
        if tuple(c) not in seen:
            seen.add(tuple(c))
            out.append(c)
    return out


def ensure_resolve_python(cfg: dict, lib: str) -> None:
    """Some Python builds crash loading fusionscript. Find one that works and re-run under it."""
    if os.environ.get("TIKTOK_RENDER_PY_OK"):
        return
    for cmd in python_candidates(cfg):
        try:
            r = subprocess.run(cmd + [__file__, "--probe-resolve-lib", lib], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0 and "FUSIONSCRIPT_OK" in r.stdout:
            if cfg.get("python") != cmd:
                save_local({"python": cmd})
            os.environ["TIKTOK_RENDER_PY_OK"] = "1"
            if cmd == [sys.executable]:
                return
            sys.exit(subprocess.call(cmd + [__file__, *sys.argv[1:]]))
    die("No installed Python could load Resolve's scripting library. Install Python 3.12 or 3.13 "
        "from python.org and run --setup again.")


def connect_resolve(cfg: dict):
    lib = detect_resolve_lib(cfg)
    if not lib:
        die("DaVinci Resolve's fusionscript library wasn't found. Open Resolve and run --setup, "
            "or set resolve_script_lib in config.local.json.")
    ensure_resolve_python(cfg, lib)
    resolve = load_fusionscript(lib).scriptapp("Resolve")
    if not resolve:
        die("Can't reach DaVinci Resolve. Open it with your project, and set Preferences > System > General > "
            "'External scripting using' to Local. (The free version of Resolve may not allow external scripting.)")
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        die("No project is open in Resolve.")
    return resolve, project


def load_project(resolve, name: str):
    pm = resolve.GetProjectManager()
    cur = pm.GetCurrentProject()
    if cur and cur.GetName() == name:
        return cur
    if cur:
        pm.SaveProject()
    proj = pm.LoadProject(name)
    if not proj:
        die(f"Resolve could not open project {name!r}.")
    log(f"Opened project '{name}'")
    return proj


def find_timeline(project, name: str):
    for i in range(1, project.GetTimelineCount() + 1):
        tl = project.GetTimelineByIndex(i)
        if tl and tl.GetName() == name:
            return tl
    return None


def tl_size(tl) -> tuple[int, int]:
    return int(tl.GetSetting("timelineResolutionWidth")), int(tl.GetSetting("timelineResolutionHeight"))


# ---------------------------------------------------------------- Resolve rendering

def choose_format(project, options) -> tuple[str, str]:
    formats = set((project.GetRenderFormats() or {}).values())
    for fmt, codecs in options:
        if fmt not in formats:
            continue
        have = set((project.GetRenderCodecs(fmt) or {}).values())
        for c in codecs:
            if c in have:
                return fmt, c
    raise RenderFailed(f"This Resolve can't render any of {options}.")


class RenderFailed(Exception):
    pass


def render(project, tl, target_dir: Path, name: str, *, preset: str, builtin, audio: bool,
           extras: dict | None = None) -> Path:
    """Render with the named preset; if it can't be used on this machine (e.g. an NVIDIA-only
    codec on a PC without NVIDIA), retry with the built-in settings."""
    if preset:
        try:
            return render_once(project, tl, target_dir, name, preset=preset, builtin=builtin, audio=audio)
        except RenderFailed as e:
            log(f"WARNING: preset '{preset}' didn't work here ({e}); retrying with built-in settings.")
    try:
        return render_once(project, tl, target_dir, name, preset="", builtin=builtin, audio=audio, extras=extras)
    except RenderFailed as e:
        die(str(e))


def render_once(project, tl, target_dir: Path, name: str, *, preset: str, builtin, audio: bool,
                extras: dict | None = None) -> Path:
    if preset:
        if not project.LoadRenderPreset(preset):
            raise RenderFailed(f"Resolve render preset not found: {preset!r}")
        how = f"preset '{preset}'"
    else:
        fmt, codec = choose_format(project, builtin)
        if not project.SetCurrentRenderFormatAndCodec(fmt, codec):
            raise RenderFailed(f"Resolve refused format {fmt}/{codec}.")
        how = f"built-in {fmt}/{codec}"
    project.SetCurrentRenderMode(1)  # single clip
    ok = project.SetRenderSettings({
        "SelectAllFrames": True, "TargetDir": str(target_dir), "CustomName": name,
        "ExportVideo": True, "ExportAudio": audio,
    })
    if not ok:
        raise RenderFailed("Resolve refused the render settings.")
    w, h = tl_size(tl)  # presets store a fixed size; always render at the timeline's size
    for k, v in {"FormatWidth": w, "FormatHeight": h, **(extras or {})}.items():
        if not project.SetRenderSettings({k: v}):
            log(f"  note: Resolve ignored render setting {k}={v}")
    job = project.AddRenderJob()
    if not job:
        raise RenderFailed("Resolve could not add the render job.")
    fmt_now = project.GetCurrentRenderFormatAndCodec() or {}
    log(f"Resolve rendering '{name}' ({how})")
    started = time.time()
    try:
        if not project.StartRendering([job], False):
            raise RenderFailed("Resolve did not start rendering.")
        last = -1
        while project.IsRenderingInProgress():
            pct = int((project.GetRenderJobStatus(job) or {}).get("CompletionPercentage", 0))
            if pct >= last + 10:
                log(f"  Resolve render {pct}%")
                last = pct
            time.sleep(2)
        st = project.GetRenderJobStatus(job) or {}
        if st.get("JobStatus") != "Complete":
            raise RenderFailed(f"Resolve render ended with status {st}")
    finally:
        project.DeleteRenderJob(job)
    ext = (fmt_now.get("format") or "").lower()
    found = [p for p in target_dir.glob(glob.escape(name) + ".*") if p.stat().st_mtime >= started - 5]
    found = sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)
    found = [c for c in found if c.suffix.lower() == "." + ext] or found
    if not found:
        raise RenderFailed(f"Resolve said Complete but no new '{name}.*' file is in {target_dir}")
    log(f"  -> {found[0]}")
    return found[0]


def stage_clean(cfg, resolve, state, work: Path) -> None:
    project = load_project(resolve, state["project"])
    tl = find_timeline(project, state["timeline"])
    project.SetCurrentTimeline(tl)
    n = tl.GetTrackCount("video")
    before = {i: tl.GetIsTrackEnabled("video", i) for i in range(1, n + 1)}
    if not before.get(1, True):
        die("Video 1 is disabled on this timeline; enable it first.")
    w, h = tl_size(tl)
    frames = tl.GetEndFrame() - tl.GetStartFrame()
    need = int(frames * w * h * 8 / 3 * 1.1) + 3 * 1024**3  # 10-bit 4:2:2 + ProRes + headroom
    free = shutil.disk_usage(work).free
    if free < need:
        die(f"Not enough disk space in {work}: need about {need / 1024**3:.0f} GB, have {free / 1024**3:.0f} GB. "
            "Set output_dir in config.local.json to a bigger drive.")
    disabled = []
    try:
        for i in range(2, n + 1):
            if before[i]:
                tl.SetTrackEnable("video", i, False)
                disabled.append(i)
        log(f"Disabled upper video tracks for the clean pass: {disabled or 'none'}")
        state["clean_avi"] = str(render(project, tl, work, state["name"] + " for topaz",
                                        preset=cfg.get("resolve_preset_clean"), builtin=CLEAN_RENDER, audio=False))
    finally:
        for i in disabled:
            tl.SetTrackEnable("video", i, True)
        log("Restored track states.")


def audio_snapshot(tl) -> list:
    return [(i, it.GetName(), it.GetStart(), it.GetEnd())
            for i in range(1, tl.GetTrackCount("audio") + 1)
            for it in (tl.GetItemListInTrack("audio", i) or [])]


def stage_place(cfg, resolve, state, work: Path) -> None:
    """Copy the whole project, then in the copy swap Video 1's raw clips for the one enhanced clip."""
    pm = resolve.GetProjectManager()
    load_project(resolve, state["project"])
    pm.SaveProject()
    copy_name = f"{state['project']} - TOPAZ {state['stamp']}"
    drp = work / f"{safe_name(state['project'])}.drp"
    if not pm.ExportProject(state["project"], str(drp), False):
        die("Resolve could not export the project for copying.")
    if not pm.ImportProject(str(drp), copy_name):
        die(f"Resolve could not create the project copy {copy_name!r}.")
    drp.unlink(missing_ok=True)
    state["topaz_project"] = copy_name
    log(f"Copied project -> '{copy_name}' (the original project is untouched)")
    project = load_project(resolve, copy_name)

    tl = find_timeline(project, state["timeline"])
    if not tl:
        die(f"Timeline {state['timeline']!r} not found in the copy.")
    project.SetCurrentTimeline(tl)
    mp = project.GetMediaPool()
    root = mp.GetRootFolder()
    bin_name = cfg.get("enhanced_bin", "Topaz Enhanced")
    folder = next((f for f in (root.GetSubFolderList() or []) if f.GetName() == bin_name), None)
    mp.SetCurrentFolder(folder or mp.AddSubFolder(root, bin_name))
    items = mp.ImportMedia([state["enhanced"]])
    if not items:
        die(f"Resolve could not import {state['enhanced']}")
    frames = int(state["enhanced_frames"])

    audio_before = audio_snapshot(tl)
    raw = tl.GetItemListInTrack("video", 1) or []
    if raw and not tl.DeleteClips(raw, False):
        die("Could not remove the raw clips from Video 1 in the copy.")
    log(f"Removed {len(raw)} raw clips from Video 1")
    if audio_snapshot(tl) != audio_before:
        die("Removing the Video 1 clips also changed the audio tracks (linked audio). "
            f"Stopped; the copy '{copy_name}' shows what happened, the original is fine.")
    placed = mp.AppendToTimeline([{
        "mediaPoolItem": items[0], "startFrame": 0, "endFrame": frames - 1,
        "trackIndex": 1, "recordFrame": tl.GetStartFrame(), "mediaType": 1,
    }])
    if not placed:
        die("Could not place the enhanced clip on Video 1.")
    got = tl.GetItemListInTrack("video", 1) or []
    if len(got) != 1 or got[0].GetStart() != tl.GetStartFrame():
        die(f"Enhanced clip landed in the wrong place: {[(g.GetStart(), g.GetEnd()) for g in got]}")
    if audio_snapshot(tl) != audio_before:
        die("Placing the enhanced clip changed the audio tracks.")
    pm.SaveProject()
    log(f"Video 1 is now the single enhanced clip ({frames} frames; timeline is "
        f"{tl.GetEndFrame() - tl.GetStartFrame()} frames). Upper tracks and audio kept.")


def stage_final(cfg, resolve, state, work: Path) -> None:
    project = load_project(resolve, state["topaz_project"])
    tl = find_timeline(project, state["timeline"])
    if not tl:
        die(f"Timeline {state['timeline']!r} not found in '{state['topaz_project']}'.")
    project.SetCurrentTimeline(tl)
    state["resolve_final"] = str(render(
        project, tl, work, state["name"] + " for handbrake", preset=cfg.get("resolve_preset_final"),
        builtin=FINAL_RENDER, audio=True,
        extras={"AudioCodec": "aac", "AudioSampleRate": 48000}))
    load_project(resolve, state["project"])


# ---------------------------------------------------------------- Topaz

def probe(ffprobe: str, path: str) -> dict:
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_packets",
                          "-show_entries", "stream=width,height,r_frame_rate,nb_read_packets",
                          "-of", "json", path], capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    return {"w": int(s["width"]), "h": int(s["height"]), "fps": s["r_frame_rate"],
            "frames": int(s.get("nb_read_packets") or 0)}


def enhance_settings(cfg: dict) -> dict:
    if cfg.get("topaz_preset_file"):
        pre = json.loads(skill_path(cfg["topaz_preset_file"]).read_text(encoding="utf-8"))
        s = pre["settings"]
        for k in ("slowmo", "stabilize", "motionblur", "hdr", "grain"):
            if s.get(k, {}).get("active"):
                log(f"WARNING: Topaz preset has '{k}' on; only Enhance is applied.")
        if not s["enhance"].get("active"):
            die("The Topaz preset has Enhance turned off.")
        return s["enhance"]
    return cfg["topaz_enhance"]


def topaz_filter(e: dict, w: int, h: int) -> str:
    """Build the tvai_up filter the Topaz Video AI app runs for these Enhance sliders.

    Mapping read from the app's own log: sliders are /100, sharpen->blur,
    anti-alias/deblur->preblur, recover original detail->blend, 'auto' mode->estimate=8."""
    p = {
        "model": e["model"], "scale": 0, "w": w, "h": h,
        "preblur": e.get("deblur", 0) / 100, "noise": e.get("denoise", 0) / 100,
        "details": e.get("detail", 0) / 100, "halo": e.get("dehalo", 0) / 100,
        "blur": e.get("sharpen", 0) / 100, "compression": e.get("compress", 0) / 100,
    }
    if e.get("auto", 1):
        p["estimate"] = 8
    p["blend"] = e.get("recoverOriginalDetailValue", 0) / 100
    p.update({"device": -2, "vram": 1, "instances": 1})
    fmt = lambda v: f"{v:g}" if isinstance(v, float) else str(v)  # noqa: E731
    return "tvai_up=" + ":".join(f"{k}={fmt(v)}" for k, v in p.items())


def stage_topaz(cfg, state, work: Path) -> None:
    tdir, models = detect_topaz(cfg)
    if not tdir:
        die("Topaz Video AI wasn't found. Install it, or set topaz_dir in config.local.json.")
    ffmpeg, ffprobe = str(Path(tdir) / exe("ffmpeg")), str(Path(tdir) / exe("ffprobe"))
    src = state["clean_avi"]
    info = probe(ffprobe, src)
    e = enhance_settings(cfg)
    if models and not (Path(models) / f"{e['model']}.json").exists():
        log(f"WARNING: model {e['model']} not found in {models}; Topaz may try to download it.")
    filt = topaz_filter(e, info["w"], info["h"])
    out = work / f"{state['name']} for divinci.mov"
    env = dict(os.environ)
    if models:
        env.update(TVAI_MODEL_DATA_DIR=models, TVAI_MODEL_DIR=models)
    log(f"Topaz enhancing {info['frames']} frames ({info['w']}x{info['h']} @ {info['fps']})")
    log(f"  {filt}")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-nostats", "-loglevel", "error",
           "-progress", "pipe:1", "-i", src,
           "-sws_flags", "spline+accurate_rnd+full_chroma_int", "-filter_complex", filt,
           "-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le", "-vendor", "apl0",
           "-an", "-map_metadata", "0", "-fps_mode:v", "passthrough", str(out)]
    t0 = time.time()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    last_report = 0.0
    for line in proc.stdout:
        if line.startswith("frame=") and time.time() - last_report > 15:
            f = int(line.split("=", 1)[1] or 0)
            fps = f / max(time.time() - t0, 1e-6)
            eta = (info["frames"] - f) / fps if fps > 0 and info["frames"] else 0
            log(f"  Topaz frame {f}/{info['frames']}  {fps:.1f} fps  ~{eta / 60:.1f} min left")
            last_report = time.time()
    err = proc.stderr.read()
    if proc.wait() != 0:
        hint = " (sign in to the Topaz Video AI app once, then retry)" if re.search(r"auth|login|licen", err, re.I) else ""
        die(f"Topaz failed{hint}:\n" + err[-3000:])
    got = probe(ffprobe, str(out))
    if info["frames"] and got["frames"] != info["frames"]:
        die(f"Topaz output has {got['frames']} frames, expected {info['frames']}.")
    log(f"  -> {out} ({(time.time() - t0) / 60:.1f} min)")
    state["enhanced"] = str(out)
    state["enhanced_frames"] = got["frames"]
    if not cfg.get("keep_clean_avi"):
        Path(src).unlink(missing_ok=True)
        log("  removed the clean render (set keep_clean_avi to keep it)")


# ---------------------------------------------------------------- HandBrake

def handbrake_args(cfg: dict) -> tuple[list[str], str]:
    if cfg.get("handbrake_gui_preset"):
        return ["--preset-import-gui", "-Z", cfg["handbrake_gui_preset"]], cfg["handbrake_gui_preset"]
    name = cfg["handbrake_preset_name"]
    return ["--preset-import-file", str(skill_path(cfg["handbrake_preset_file"])), "-Z", name], name


def stage_handbrake(cfg, state, out_dir: Path) -> None:
    cli = detect_handbrake(cfg)
    if not cli:
        die("HandBrakeCLI wasn't found (it's separate from the HandBrake app). Run --setup.")
    src = state["resolve_final"]
    out = out_dir / f"{state['name']} TIKTOK.mp4"
    if out.exists():
        out = out_dir / f"{state['name']} TIKTOK {state['stamp']}.mp4"
    args, label = handbrake_args(cfg)
    log(f"HandBrake encoding with preset '{label}'")
    t0 = time.time()
    proc = subprocess.Popen([cli, *args, "-i", src, "-o", str(out)], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    buf, last_report, tail = "", 0.0, []
    while True:
        ch = proc.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            if buf:
                tail = (tail + [buf])[-30:]
                m = re.search(r"Encoding: task \d+ of \d+, ([\d.]+) %", buf)
                if m and time.time() - last_report > 15:
                    log(f"  HandBrake {m.group(1)}%")
                    last_report = time.time()
            buf = ""
        else:
            buf += ch
    if proc.wait() != 0 or not out.exists() or out.stat().st_size == 0:
        die("HandBrake failed:\n" + "\n".join(tail))
    log(f"  -> {out} ({out.stat().st_size / 1e6:.1f} MB, {(time.time() - t0) / 60:.1f} min)")
    state["output"] = str(out)


# ---------------------------------------------------------------- Google Drive

def stage_drive(cfg, state) -> None:
    if not cfg.get("drive_enabled", True):
        log("Google Drive upload is off (drive_enabled=false).")
        return
    my_drive = find_my_drive()
    if not my_drive:
        log("Google Drive for desktop isn't installed or signed in; skipping the upload. "
            "Install it, sign in, then run --from drive --work-dir to upload this render.")
        state["drive_skipped"] = True
        return
    src = Path(state["output"])
    dest_dir = my_drive / cfg.get("drive_folder", "TikTok Renders")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    log(f"Copying to Google Drive: {dest}")
    shutil.copy2(src, dest)
    if dest.stat().st_size != src.stat().st_size:
        die("The copy in the Drive folder is incomplete.")
    log("  Google Drive for desktop uploads it in the background.")
    state.update(drive_path=str(dest), drive_title=dest.name, drive_bytes=dest.stat().st_size)


# ---------------------------------------------------------------- bundled presets

RESOLVE_PRESET_KEYS = (("resolve_preset_clean", "resolve_preset_clean_file"),
                       ("resolve_preset_final", "resolve_preset_final_file"))


def ensure_resolve_presets(cfg: dict, resolve, project, install: bool = True) -> None:
    """Import the bundled Resolve render presets if missing; otherwise fall back to built-in settings.

    Resolve names an imported preset after the file, so each file is '<preset name>.xml'."""
    have = set(project.GetRenderPresetList() or [])
    for key, file_key in RESOLVE_PRESET_KEYS:
        name = cfg.get(key)
        if not name or name in have:
            continue
        f = skill_path(cfg[file_key]) if cfg.get(file_key) else None
        if install and f and f.exists() and resolve.ImportRenderPreset(str(f)):
            have = set(project.GetRenderPresetList() or [])
            if name in have:
                log(f"Installed Resolve render preset '{name}'")
                continue
        if install:
            log(f"WARNING: Resolve render preset '{name}' isn't available; using built-in settings instead.")
            cfg[key] = ""
        else:
            log(f"NOTE: Resolve render preset '{name}' will be installed on the first render.")


def install_topaz_preset(cfg: dict) -> None:
    """Copy the bundled Topaz preset into the Topaz Video AI app so it shows up there too."""
    src = skill_path(cfg["topaz_preset_file"]) if cfg.get("topaz_preset_file") else None
    _, models = detect_topaz(cfg)
    if not src or not src.exists() or not models:
        return
    dest_dir = Path(models).parent / "presets"
    if not dest_dir.is_dir():
        return
    data = json.loads(src.read_text(encoding="utf-8"))
    dest = dest_dir / f"{data.get('name', src.stem)}.json"
    if dest.exists():
        log(f"OK       Topaz preset already in the app: {dest.name}")
        return
    data["path"] = dest.as_posix()
    try:
        dest.write_text(json.dumps(data, indent=4), encoding="utf-8")
        log(f"Installed Topaz preset '{data.get('name')}' into the Topaz Video AI app")
    except OSError as e:
        log(f"NOTE: couldn't add the preset to the Topaz app ({e}); renders still use it.")


def handbrake_gui_presets_file() -> Path:
    if IS_WIN:
        return Path(os.environ.get("APPDATA", "")) / "HandBrake" / "presets.json"
    if IS_MAC:
        return Path.home() / "Library/Application Support/HandBrake/UserPresets.json"
    return Path.home() / ".config/ghb/presets.json"


def install_handbrake_gui_preset(cfg: dict, presets_file: Path | None = None) -> None:
    """Add the bundled HandBrake preset to the HandBrake app's Custom Presets (backup kept)."""
    if cfg.get("handbrake_gui_preset"):
        return
    f = presets_file or handbrake_gui_presets_file()
    if not f.exists():
        log("NOTE: HandBrake app presets not found (app not installed or never opened); "
            "renders use the bundled preset file anyway.")
        return
    if presets_file is None and IS_WIN and running_exe("HandBrake"):
        log("NOTE: close the HandBrake app to add the preset to it; renders use the bundled file anyway.")
        return
    preset = json.loads(skill_path(cfg["handbrake_preset_file"]).read_text(encoding="utf-8"))["PresetList"][0]
    data = json.loads(f.read_text(encoding="utf-8"))

    def names(items):
        for it in items:
            yield it.get("PresetName")
            yield from names(it.get("ChildrenArray") or [])

    if preset["PresetName"] in set(names(data.get("PresetList", []))):
        log(f"OK       HandBrake app already has preset '{preset['PresetName']}'")
        return
    shutil.copy2(f, f.with_name(f.name + ".bak-tiktok-render"))
    folder = next((x for x in data["PresetList"] if x.get("Folder") and x.get("PresetName") == "Custom Presets"), None)
    if not folder:
        folder = {"ChildrenArray": [], "Folder": True, "PresetName": "Custom Presets", "Type": 1}
        data["PresetList"].insert(0, folder)
    folder["ChildrenArray"].append(preset)
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")
    log(f"Installed HandBrake preset '{preset['PresetName']}' into the HandBrake app (backup: {f.name}.bak-tiktok-render)")


# ---------------------------------------------------------------- setup / check

def report_setup(cfg: dict, write: bool) -> bool:
    ok = True
    lib = detect_resolve_lib(cfg)
    tdir, models = detect_topaz(cfg)
    hb = detect_handbrake(cfg)
    md = find_my_drive()
    out_dir = Path(cfg.get("output_dir") or Path.home() / "Videos" / "TikTok Renders")

    def line(label, value, required=True, fix=""):
        nonlocal ok
        if value:
            log(f"OK       {label}: {value}")
        else:
            log(f"{'MISSING' if required else 'OPTIONAL'} {label}{' - ' + fix if fix else ''}")
            ok = ok and not required

    line("DaVinci Resolve scripting library", lib, fix="open Resolve (Studio) and run --setup again")
    line("Topaz Video AI engine", tdir, fix="install Topaz Video AI and sign in once")
    line("Topaz models", models if models and Path(models).is_dir() else None,
         fix="open Topaz Video AI once so it downloads models")
    line("HandBrakeCLI", hb, fix=("winget install --id HandBrake.HandBrake.CLI --exact" if IS_WIN
                                  else "brew install handbrake"))
    line("Google Drive for desktop", str(md) if md else None, required=False,
         fix="optional; install it and sign in to get renders on your phone")
    log(f"Output folder: {out_dir}")
    log("Resolve render presets: " + (f"'{cfg['resolve_preset_clean']}' then '{cfg['resolve_preset_final']}'"
                                      if cfg.get("resolve_preset_clean") else "built-in (uncompressed AVI -> H.265 MP4)"))
    log("Topaz settings: " + (f"preset {skill_path(cfg['topaz_preset_file']).name}" if cfg.get("topaz_preset_file")
                              else "built-in " + json.dumps(cfg["topaz_enhance"])))
    log("HandBrake preset: " + handbrake_args(cfg)[1])
    if write:
        updates = {k: v for k, v in {"resolve_script_lib": lib, "topaz_dir": tdir, "topaz_models": models,
                                       "handbrake_cli": hb}.items() if v}
        if updates:
            save_local(updates)
            log(f"Saved detected paths to {SKILL_DIR / 'config.local.json'}")
    return ok


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--setup", action="store_true", help="detect apps and save their paths")
    ap.add_argument("--check", action="store_true", help="preflight only, changes nothing")
    ap.add_argument("--from", dest="start", choices=STAGES, default="clean")
    ap.add_argument("--to", dest="stop", choices=STAGES, default="drive")
    ap.add_argument("--work-dir", help="existing work dir (required with --from after clean)")
    ap.add_argument("--name", help="output base name (default: project + timeline)")
    ap.add_argument("--timeline", help="timeline to render (default: the one open in Resolve)")
    ap.add_argument("--out-dir", help="output folder (default: output_dir in config)")
    ap.add_argument("--no-drive", action="store_true", help="don't copy the result to Google Drive")
    ap.add_argument("--probe-resolve-lib", help=argparse.SUPPRESS)
    a = ap.parse_args()

    if a.probe_resolve_lib:
        load_fusionscript(a.probe_resolve_lib)
        print("FUSIONSCRIPT_OK")
        return

    cfg = load_config()
    if a.setup:
        lib = detect_resolve_lib(cfg)
        if lib:
            ensure_resolve_python(cfg, lib)  # may re-run setup under a Python that can load Resolve
        ok = report_setup(cfg, write=True)
        cfg = load_config()
        install_topaz_preset(cfg)
        install_handbrake_gui_preset(cfg)
        resolve = load_fusionscript(lib).scriptapp("Resolve") if lib else None
        proj = resolve.GetProjectManager().GetCurrentProject() if resolve else None
        if proj:
            ensure_resolve_presets(cfg, resolve, proj)
            log("OK       Resolve render presets ready")
        else:
            log("NOTE: Resolve isn't open with a project (or external scripting is off); "
                "its render presets get installed on the first render.")
        sys.exit(0 if ok else 2)

    resolve, project = connect_resolve(cfg)
    cur = project.GetCurrentTimeline()
    tw = th = 0
    if cur:
        tw, th = tl_size(cur)
        if tw > th:
            log(f"WARNING: timeline '{cur.GetName()}' is horizontal ({tw}x{th}). TikTok wants 1080x1920; "
                "vertical footage will get black bars on the sides.")
    problems = []
    ensure_resolve_presets(cfg, resolve, project, install=not a.check)
    if cfg.get("topaz_preset_file") and not skill_path(cfg["topaz_preset_file"]).exists():
        problems.append(f"Topaz preset file missing: {cfg['topaz_preset_file']}")
    if not detect_topaz(cfg)[0]:
        problems.append("Topaz Video AI not found")
    if not detect_handbrake(cfg):
        problems.append("HandBrakeCLI not found")

    if a.check:
        log(f"Resolve: {resolve.GetProductName()} {resolve.GetVersionString()}, project '{project.GetName()}'")
        if cur:
            log(f"Timeline: '{cur.GetName()}', {tw}x{th} @ {cur.GetSetting('timelineFrameRate')}, "
                f"{cur.GetEndFrame() - cur.GetStartFrame()} frames, {cur.GetTrackCount('video')} video tracks")
        report_setup(cfg, write=False)
        for p in problems:
            log("PROBLEM: " + p)
        log("Preflight OK" if not problems else "Preflight found problems")
        sys.exit(1 if problems else 0)
    if problems:
        die("; ".join(problems))

    out_dir = Path(a.out_dir or cfg.get("output_dir") or Path.home() / "Videos" / "TikTok Renders")
    if a.work_dir:
        work = Path(a.work_dir)
        state = json.loads((work / "state.json").read_text(encoding="utf-8"))
    else:
        if a.start != "clean":
            die("--from needs --work-dir (the folder printed by the earlier run).")
        tl = find_timeline(project, a.timeline) if a.timeline else cur
        if not tl:
            die("No timeline is open in Resolve." if not a.timeline else f"Timeline {a.timeline!r} not found.")
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        name = safe_name(a.name or f"{project.GetName()} - {tl.GetName()}")
        work = out_dir / "_work" / f"{name} {stamp}"
        state = {"project": project.GetName(), "timeline": tl.GetName(), "name": name, "stamp": stamp}
    if project.GetName() not in (state.get("project"), state.get("topaz_project")):
        die(f"Resolve has project '{project.GetName()}' open; this work dir belongs to '{state['project']}'.")
    work.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    log(f"Project '{state['project']}', timeline '{state['timeline']}'")
    log(f"Work dir: {work}")
    t0 = time.time()

    def save():
        (work / "state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")

    save()
    for stage in STAGES[STAGES.index(a.start): STAGES.index(a.stop) + 1]:
        log(f"=== {stage} ===")
        if stage == "clean":
            stage_clean(cfg, resolve, state, work)
        elif stage == "topaz":
            stage_topaz(cfg, state, work)
        elif stage == "place":
            stage_place(cfg, resolve, state, work)
        elif stage == "final":
            stage_final(cfg, resolve, state, work)
        elif stage == "handbrake":
            stage_handbrake(cfg, state, out_dir)
        elif stage == "drive":
            if a.no_drive:
                log("Skipping Google Drive (--no-drive)")
            else:
                stage_drive(cfg, state)
        state["done"] = stage
        save()
    log(f"DONE in {(time.time() - t0) / 60:.1f} min")
    if state.get("output"):
        log(f"OUTPUT: {state['output']}")
    if state.get("drive_path"):
        log(f"DRIVE: {state['drive_path']} ({state['drive_bytes']} bytes)")


if __name__ == "__main__":
    main()
