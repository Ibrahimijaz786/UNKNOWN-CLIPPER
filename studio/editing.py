"""Non-destructive, word-level Studio edits.

A rendered clip remains the source of truth.  Cuts are stored as ranges on that
original clip's timeline; an edited MP4 is a separate derivative.  Removing a
cut therefore never has to reconstruct or overwrite the original render.
"""
import json
import math
import shutil
import tempfile
import traceback
from pathlib import Path

from . import config


class EditError(ValueError):
    pass


def _number(value, default=0.0):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def duration_of(clip):
    return max(0.0, _number(clip.get("end"), 0) - _number(clip.get("start"), 0))


def clean_cuts(value, duration=None):
    """Validate and merge cut ranges, always in original-clip seconds."""
    duration = duration_of({"start": 0, "end": duration}) if duration is not None else 0.0
    if not isinstance(value, (list, tuple)):
        raise EditError("Cuts must be a list of start and end times.")
    ranges = []
    for item in value[:300]:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise EditError("Each cut needs a start and an end time.")
        a, b = _number(item[0], -1), _number(item[1], -1)
        if a < 0 or b <= a or (duration and b > duration + 0.05):
            raise EditError("A cut is outside the clip. Choose words inside the transcript.")
        a, b = max(0.0, a), min(duration, b) if duration else b
        if b - a >= 0.02:
            ranges.append((round(a, 3), round(b, 3)))
    ranges.sort()
    merged = []
    for a, b in ranges:
        if merged and a <= merged[-1][1] + 0.02:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return [[a, b] for a, b in merged]


def kept_segments(duration, cuts=None):
    """The complementary kept ranges after cuts, in original-clip time."""
    duration = max(0.0, _number(duration, 0))
    cuts = clean_cuts(cuts or [], duration) if cuts else []
    out, at = [], 0.0
    for a, b in cuts:
        a = max(at, min(duration, a))
        if a - at >= 0.02:
            out.append([round(at, 3), round(a, 3)])
        at = max(at, min(duration, b))
    if duration - at >= 0.02:
        out.append([round(at, 3), round(duration, 3)])
    return out


def _word(word, at=0.0):
    try:
        text = str(word.get("w") or word.get("text") or "").strip()
        start, end = _number(word.get("s")), _number(word.get("e"), _number(word.get("s")) + 0.2)
    except (AttributeError, TypeError, ValueError):
        return None
    if not text or end <= start:
        return None
    # Keep negative/late coordinates until the caller has selected the clip
    # window; clamping too early would make words from neighbouring clips look
    # like they belong to this one.
    return {"w": text, "s": round(start - at, 3), "e": round(end - at, 3)}


def _source_words(job, clip):
    """Find the caption words closest to what the renderer actually drew.

    New renders save ``edit_words`` in clip-local time.  The other sources are
    kept for older job files and use the video's source timeline.
    """
    saved = clip.get("edit_words")
    if isinstance(saved, list):
        # An explicitly saved empty list means captions were off (or there were
        # no words); do not resurrect words from an older transcript source.
        words = [w for w in (_word(x) for x in saved) if w and w["e"] > 0]
        return sorted(words, key=lambda w: w["s"])
    start = _number(clip.get("start"), 0)
    end = _number(clip.get("end"), start + duration_of(clip))
    candidates = []
    span = [round(start, 2), round(end, 2), "en2"]
    heard = clip.get("heard") if isinstance(clip.get("heard"), dict) else {}
    if isinstance(heard.get("words"), list):
        covers = _number(heard.get("a"), start) - .5 <= start and end <= _number(heard.get("b"), end) + .5
        candidates.append((4 if covers else 1, heard["words"]))
    if isinstance(clip.get("trans_words"), list):
        candidates.append((5 if (clip.get("trans_for") or [])[:3] == span else 2, clip["trans_words"]))
    if isinstance(clip.get("fixed_words"), list):
        candidates.append((5 if clip.get("fixed_for") == span else 2, clip["fixed_words"]))
    try:
        transcript = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
        if isinstance(transcript, list):
            candidates.append((0, transcript))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    best, best_key = [], (-1, -1)
    for priority, words in candidates:
        converted = []
        for raw in words:
            if not isinstance(raw, dict):
                continue
            w = _word(raw, start)
            if w and w["s"] < duration_of(clip) and w["e"] > 0:
                converted.append(w)
        converted.sort(key=lambda w: w["s"])
        key = (priority, len(converted))
        if key > best_key:
            best, best_key = converted, key
    return best


def caption_words(job, clip):
    """Public word/phrase timings, relative to the unedited rendered MP4."""
    words = _source_words(job, clip)
    duration = duration_of(clip)
    words = sorted((w for w in words if w["e"] > 0 and w["s"] < duration), key=lambda w: w["s"])
    clamped = []
    for word in words:
        word["s"] = round(min(duration, max(0.0, word["s"])), 3)
        word["e"] = round(min(duration, max(word["s"], word["e"])), 3)
        if word["e"] > word["s"]:
            clamped.append(word)
    # A word's end should not run into the next word's start. If two bad
    # timestamps leave no visible interval, omit that word rather than emit a
    # reversed or out-of-range caption cue.
    kept = []
    for i, word in enumerate(clamped):
        if i + 1 < len(clamped):
            word["e"] = round(min(word["e"], clamped[i + 1]["s"]), 3)
        if word["e"] > word["s"]:
            kept.append(word)
    return kept


def realigned_words(job, clip):
    """Caption words after cuts, with every timestamp moved to the new MP4.

    Each kept source segment gets its own output offset.  Words crossing a cut
    boundary are clipped to the kept part, so SRT and XML never retain a cut
    word or an old timestamp.
    """
    duration = duration_of(clip)
    cuts = clean_cuts(clip.get("edit_cuts") or [], duration) if clip.get("edit_cuts") else []
    segments = kept_segments(duration, cuts)
    words = caption_words(job, clip)
    out, offset = [], 0.0
    for segment_index, (a, b) in enumerate(segments):
        for word in words:
            start, end = max(word["s"], a), min(word["e"], b)
            if end - start < 0.02:
                continue
            out.append({"w": word["w"], "s": round(start - a + offset, 3),
                        "e": round(end - a + offset, 3), "_segment": segment_index})
        offset += b - a
    out.sort(key=lambda w: w["s"])
    return out, segments, offset


def _render_filter(segments):
    """FFmpeg graph which trims both streams together and resets each segment."""
    n = len(segments)
    if n == 1:
        a, b = segments[0]
        return (f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v];"
                f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a]")
    video = "".join(f"[v{i}]" for i in range(n))
    audio = "".join(f"[a{i}]" for i in range(n))
    parts = [f"[0:v]split={n}{video}", f"[0:a]asplit={n}{audio}"]
    for i, (a, b) in enumerate(segments):
        parts.append(f"[v{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[tv{i}]")
        parts.append(f"[a{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[ta{i}]")
    pairs = "".join(f"[tv{i}][ta{i}]" for i in range(n))
    parts.append(f"{pairs}concat=n={n}:v=1:a=1[v][a]")
    return ";".join(parts)


def _render_from_source(job, clip, segments, temporary):
    """Re-draw kept segments from the source, returning False only when unavailable.

    New renders keep the exact caption words and render extras on the clip.
    Those inputs let us draw captions again at the new segment boundaries. A
    failure after this point is reported to the caller: silently trimming the
    old MP4 would leave removed words visible in its burned-in captions.
    """
    from . import broll, media, render

    src = Path(clip["src"]) if clip.get("src") else Path(job.get("source_path") or "")
    if not src.is_file() or "render_extras" not in clip:
        return False
    width, height = job.get("width"), job.get("height")
    if not width or not height:
        try:
            info = media.probe(src)
            width, height = info.get("width"), info.get("height")
        except Exception:
            return False
    if not width or not height:
        return False
    off = _number(clip.get("src_offset"), 0) if clip.get("src") else 0.0
    base = _number(clip.get("start"), 0) - off
    words = caption_words(job, clip)
    try:
        with tempfile.TemporaryDirectory(prefix="uc-edit-") as tmp:
            folder = Path(tmp)
            _carry_music(job, clip, folder)
            made = []
            for i, (a, b) in enumerate(segments):
                start, end = base + a, base + b
                segment_words = []
                for word in words:
                    ws, we = base + word["s"], base + word["e"]
                    if we <= start or ws >= end:
                        continue
                    ws, we = max(start, ws), min(end, we)
                    if we - ws >= .02:
                        segment_words.append(dict(word, s=round(ws, 3), e=round(we, 3)))
                segment_clip = dict(clip, start=start, end=end,
                                    hook=clip.get("render_hook", clip.get("hook") or ""),
                                    script=clip.get("render_script", ""), cap_lang=clip.get("render_cap_lang", ""))
                # B-roll times are clip-local: re-base them onto this kept segment.
                if isinstance(clip.get("broll"), list):
                    segment_clip["broll"] = broll.shift_for_segment(clip["broll"], a, b)
                # The song runs on from where the last kept segment left it; its fades belong to the edit's ends.
                if isinstance(clip.get("music"), dict):
                    mus = dict(clip["music"], at=max(0.0, float(clip["music"].get("at") or 0) + a))
                    if i > 0:
                        mus["fade_in"] = 0
                    if i < len(segments) - 1:
                        mus["fade_out"] = 0
                    segment_clip["music"] = mus
                name = f"{clip['id']}.segment{i}"
                out = render.render_clip(src, folder, name, segment_clip, segment_words,
                                         int(width), int(height), extras=clip.get("render_extras") or {})
                made.append(folder / out["file"])
            if not made:
                raise EditError("Keep at least one moment in the clip.")
            if len(made) == 1:
                shutil.copyfile(made[0], temporary)
            else:
                cmd = ["ffmpeg", "-y", "-v", "error"]
                for piece in made:
                    cmd += ["-i", str(piece)]
                pairs = "".join(f"[{i}:v][{i}:a]" for i in range(len(made)))
                cmd += ["-filter_complex", f"{pairs}concat=n={len(made)}:v=1:a=1[v][a]",
                        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                        "-pix_fmt", "yuv420p", "-threads", str(max(1, config.RENDER_THREAD_BUDGET)),
                        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(temporary)]
                media.run(cmd, timeout=900)
        return True
    except EditError:
        raise
    except Exception as exc:
        traceback.print_exc()
        raise EditError("The edited video could not be drawn from the original source. Make the clip again and try the edit once more.") from exc


def _raw_trim_is_caption_free(job, clip):
    """Whether trimming the old MP4 cannot leave a removed caption behind."""
    if clip.get("captions") is False:
        return True
    look = clip.get("look")
    if isinstance(look, dict) and (look.get("cap") or {}).get("show") is False:
        return True
    # A new render explicitly saved an empty word list when captions were off.
    # Older clips do not have that guarantee and must not use this fallback.
    return "render_extras" in clip and isinstance(clip.get("edit_words"), list) and not clip["edit_words"]


def _carry_music(job, clip, folder: Path) -> None:
    """An uploaded song lives beside the clip in the job's clips folder, named for it (studio/music.py);
    segment renders run in a work folder, so carry the song in under the same name or it would be lost."""
    name = clip.get("music_file")
    if not name:
        return
    srcf = Path(job["dir"]) / "clips" / name
    if srcf.is_file():
        shutil.copyfile(srcf, folder / name)


def render_edit(job, clip):
    """Render the current cuts into ``edited_file`` without touching ``file``.

    The caller queues this on the normal render worker.  The original MP4 and
    cover are deliberately never opened for writing.
    """
    from . import jobs, media  # deferred: jobs imports this module

    raw_name = Path(str(clip.get("file") or "")).name
    raw = Path(job["dir"]) / "clips" / raw_name
    if not raw.is_file():
        raise EditError("The original clip is no longer kept, so this edit cannot be made. Re-make the clip first.")
    duration = duration_of(clip)
    cuts = clean_cuts(clip.get("edit_cuts") or [], duration)
    segments = kept_segments(duration, cuts)
    if not segments:
        raise EditError("Keep at least one moment in the clip.")
    clip["edit_status"] = "rendering"
    clip["edit_error"] = None
    jobs.save(job)
    jobs.write_clip_sidecar(job, clip)
    folder = raw.parent
    stem = f"{clip['id']}.edited"
    temporary = folder / f"{stem}.tmp.mp4"
    cover_tmp = folder / f"{stem}.tmp.jpg"
    final = folder / f"{stem}.mp4"
    cover = folder / f"{stem}.jpg"
    try:
        if not _render_from_source(job, clip, segments, temporary):
            if not _raw_trim_is_caption_free(job, clip):
                raise EditError("This older clip has burned-in captions but no saved source render inputs. Make the clip again before removing words; the raw clip is still unchanged.")
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(raw), "-filter_complex", _render_filter(segments),
                       "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                       "-pix_fmt", "yuv420p", "-threads", str(max(1, config.RENDER_THREAD_BUDGET)),
                       "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(temporary)], timeout=900)
        at = min(1.2, max(0.0, sum(b - a for a, b in segments) / 2))
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{at:.2f}", "-i", str(temporary),
                   "-frames:v", "1", "-q:v", "3", str(cover_tmp)], timeout=120)
        temporary.replace(final)
        cover_tmp.replace(cover)
        clip.update(edited_file=final.name, edited_cover=cover.name, edit_segments=segments,
                    edit_status="done", edit_error=None, edit_version=int(clip.get("edit_version") or 0) + 1)
        jobs.jlog(job, f"clip {clip['id']} edited: {len(cuts)} cut(s), {len(segments)} kept segment(s)")
    finally:
        temporary.unlink(missing_ok=True)
        cover_tmp.unlink(missing_ok=True)
    jobs.save(job)
    jobs.write_clip_sidecar(job, clip)
    return clip


def remove_derivative(job, clip):
    """Delete only an edited derivative, never the original render or cover."""
    folder = Path(job["dir"]) / "clips"
    raw_name = Path(str(clip.get("file") or "")).name
    raw_cover = Path(str(clip.get("cover") or "")).name
    for key, raw in (("edited_file", raw_name), ("edited_cover", raw_cover)):
        name = Path(str(clip.get(key) or "")).name
        if name and name != raw:
            (folder / name).unlink(missing_ok=True)


def clear_edit(clip, job=None):
    """Return to the raw render while retaining the original file and cover.

    When the job is supplied, only the separate derivative is removed. The
    original MP4/cover are never candidates for deletion.
    """
    if job is not None:
        remove_derivative(job, clip)
    clip["edit_cuts"] = []
    clip["edit_segments"] = [[0.0, round(duration_of(clip), 3)]]
    clip["edited_file"] = ""
    clip["edited_cover"] = ""
    clip["edit_status"] = "done"
    clip["edit_error"] = None
    clip["edit_version"] = int(clip.get("edit_version") or 0) + 1
