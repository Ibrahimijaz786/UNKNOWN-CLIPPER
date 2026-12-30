"""Background music under a clip: a song the owner uploads for the clip, or one from the built-in library of
tracks anyone can use (all CC0, studio/library), mixed under the clip's own sound when the clip is rendered
(studio/render.py).

Settings live on the clip ("music"): {"vol": the music's volume %, "duck": the clip's own sound left at this %
while the music plays, "at": where in the song to start, "fade_in"/"fade_out": seconds}. An uploaded song is
kept beside the clip as <id>.music<ext> in the job's clips folder; a library pick is kept as "music_lib".
Nothing is drawn or mixed until a song is set here, and re-renders pick the settings up from the clip."""
import json
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

from .media import NO_WINDOW

MUSIC_MAX_MB = 40
MUSIC_TYPES = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".webm"}
LIB = Path(__file__).resolve().parent / "library"
DEFAULTS = {"vol": 35, "duck": 100, "at": 0.0, "fade_in": 0.5, "fade_out": 1.5}


def _num(v, lo, hi, d):
    try:
        x = float(v)
        return max(lo, min(hi, x)) if x == x else d
    except (TypeError, ValueError):
        return d


@lru_cache(maxsize=1)          # bundled and fixed: read once, however often clips ask (every sync tick does)
def library() -> dict:
    """The music anyone can use (all CC0): studio/library/library.json."""
    try:
        return json.loads((LIB / "library.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"music": []}


def lib_item(iid):
    return next((x for x in library().get("music", []) if x["id"] == iid), None)


def lib_file(iid):
    it = lib_item(iid)
    f = LIB / it["file"] if it else None
    return f if f and f.is_file() else None


def public_library() -> list:
    """What the page may see of the library: no file names."""
    return [{"id": t["id"], "name": t.get("name", t["id"]), "mood": t.get("mood", ""), "dur": t.get("dur"),
             "by": t.get("by", "")} for t in library().get("music", [])]


def clean(raw) -> dict:
    """Music settings, tidied: every value inside its range, missing ones at their plain value."""
    raw = raw if isinstance(raw, dict) else {}
    return {"vol": round(_num(raw.get("vol"), 0, 100, DEFAULTS["vol"])),
            "duck": round(_num(raw.get("duck"), 0, 100, DEFAULTS["duck"])),
            "at": round(_num(raw.get("at"), 0, 1800, 0), 1),
            "fade_in": round(_num(raw.get("fade_in"), 0, 5, DEFAULTS["fade_in"]), 1),
            "fade_out": round(_num(raw.get("fade_out"), 0, 5, DEFAULTS["fade_out"]), 1)}


def probe_audio(path: Path) -> float:
    """How long a sound file is, or 0 when it has no sound ffmpeg can read."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=30,
                             creationflags=NO_WINDOW).stdout.strip()
        return float(out or 0)
    except (ValueError, subprocess.SubprocessError, OSError):
        return 0.0


def _clips_dir(job) -> Path:
    return Path(job["dir"]) / "clips"


def _drop_upload(job, clip):
    st = clip.get("music_file")
    if st:
        (_clips_dir(job) / st).unlink(missing_ok=True)
    for f in _clips_dir(job).glob(f"{clip['id']}.music.*"):
        f.unlink(missing_ok=True)


def put_file(job, clip, tmp: Path, name: str) -> dict:
    """A song uploaded for this clip: kept beside it (the one before it, and any library pick, is dropped)."""
    dur = probe_audio(tmp)
    if dur < 1:
        raise ValueError("That file has no sound Unknown Clipper can read. Try an MP3 or M4A.")
    ext = Path(name or "").suffix.lower()
    ext = ext if ext in MUSIC_TYPES else ".mp3"
    _clips_dir(job).mkdir(parents=True, exist_ok=True)
    dst = _clips_dir(job) / f"{clip['id']}.music{ext}"
    _drop_upload(job, clip)
    shutil.move(str(tmp), dst)
    clip.pop("music_lib", None)
    clip.update(music_file=dst.name, music_name=(Path(name or "song").stem or "song")[:60], music_dur=round(dur, 2),
                music=clean(clip.get("music")))
    return clip["music"]


def use_library(job, clip, iid) -> dict:
    """A track from the library under this clip (an uploaded song before it is deleted)."""
    it = lib_item(iid)
    if not it or not lib_file(iid):
        raise ValueError("That track isn't in the library.")
    _drop_upload(job, clip)
    clip.pop("music_file", None)
    clip.update(music_lib=iid, music_name=it["name"], music_dur=it.get("dur") or probe_audio(lib_file(iid)),
                music=clean(clip.get("music")))
    return clip["music"]


def drop(job, clip):
    """No music under this clip any more: the upload goes, every music field with it."""
    _drop_upload(job, clip)
    for k in ("music_file", "music_lib", "music_name", "music_dur", "music"):
        clip.pop(k, None)


def update(job, clip, body: dict) -> dict:
    """Apply a settings change from the page: sliders, a library pick, or taking the music off."""
    body = body if isinstance(body, dict) else {}
    if body.get("remove"):
        drop(job, clip)
        return {}
    if "lib" in body:
        iid = str(body.get("lib") or "")
        if iid:
            use_library(job, clip, iid)
        else:
            clip.pop("music_lib", None)
            if not clip.get("music_file"):
                clip.pop("music_name", None)
    settings = clean({**clip.get("music", {}), **{k: body[k] for k in DEFAULTS if k in body}})
    if clip.get("music_file") or clip.get("music_lib"):
        clip["music"] = settings
    return clip.get("music") or {}


def resolve(clip, clips_dir: Path):
    """The song to mix under this clip when it renders: {"path", "vol", "duck", "at", "fade_in", "fade_out"},
    or None when the clip has no music (or the file is not there any more)."""
    f = lib_file(clip.get("music_lib") or "") if clip.get("music_lib") else None
    if f is None and clip.get("music_file"):
        f = Path(clips_dir) / clip["music_file"]
        if not f.is_file():
            f = None
    if f is None:
        return None
    return {"path": str(f), **clean(clip.get("music"))}
