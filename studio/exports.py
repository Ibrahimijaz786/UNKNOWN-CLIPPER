"""Cut-aware caption and editing-system exports.

All exports use the same kept segments and realigned words as the Studio edit.
No absolute server paths are put into a download: XML refers to the raw clip's
safe file name, and the MP4/SRT can be placed beside it by the editor.
"""
import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

from . import config, editing


FORMATS = {
    "srt": ("application/x-subrip", ".srt"),
    "fcpxml": ("application/xml", ".fcpxml"),
    "xmeml": ("application/xml", ".xml"),
}


def safe_stem(clip, fallback="clip"):
    """A portable attachment/XML name, never a path or an empty header value."""
    text = unicodedata.normalize("NFKC", str(clip.get("title") or clip.get("hook") or fallback))
    text = re.sub(r"[^\w ._-]", "", text, flags=re.UNICODE)
    text = re.sub(r"\s+", "-", text.strip()).strip(" ._-")
    text = text[:80].strip(" ._-")
    fallback_name = re.sub(r"[^\w-]", "", str(fallback)).strip(" ._-")[:60]
    return text or fallback_name or "clip"


def export_name(clip, kind, fallback="clip"):
    if kind not in FORMATS:
        raise ValueError("Unknown export format.")
    return safe_stem(clip, fallback) + FORMATS[kind][1]


def _seconds(value):
    return f"{max(0.0, float(value)):.3f}".rstrip("0").rstrip(".") + "s"


def _srt_time(value):
    milliseconds = max(0, int(round(float(value) * 1000)))
    hours, milliseconds = divmod(milliseconds, 3600000)
    minutes, milliseconds = divmod(milliseconds, 60000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}"


def _cues(words):
    """Group words into readable captions without changing their spelling."""
    groups, current = [], []
    for word in words:
        text = str(word.get("w", "")).strip()
        if not text:
            continue
        if current:
            previous = current[-1]
            proposed = " ".join(str(x.get("w", "")).strip() for x in current + [word])
            gap = float(word.get("s", 0)) - float(previous.get("e", 0))
            # A larger gap (especially one left by a cut) starts a new cue;
            # never make one caption span a discontinuous edit.
            if (word.get("_segment") != previous.get("_segment") or len(proposed) > 84
                    or len(current) >= 14 or gap > .8):
                # A cut is a hard caption boundary even when the remaining
                # words happen to be close together in the new timeline.
                groups.append(current)
                current = []
        current.append(word)
    if current:
        groups.append(current)
    cues = []
    for i, group in enumerate(groups):
        start = max(0.0, float(group[0].get("s", 0)))
        end = max(start + 0.08, float(group[-1].get("e", start + 0.2)) + 0.12)
        if i + 1 < len(groups):
            # Never extend a caption into the next one. In particular, a very
            # short cut can leave adjacent words only a few milliseconds apart;
            # the minimum display duration must not reintroduce an overlap.
            end = min(end, float(groups[i + 1][0].get("s", end)))
        end = max(start, end)
        cues.append((start, end, " ".join(str(w.get("w", "")).strip() for w in group)))
    return cues


def srt(job, clip):
    """SRT with cut words removed and all remaining times moved to the edit."""
    words, _segments, duration = editing.realigned_words(job, clip)
    cues = _cues(words)
    if not cues:
        raise ValueError("This clip has no caption words to export.")
    lines = []
    for number, (start, end, text) in enumerate(cues, 1):
        lines.extend((str(number), f"{_srt_time(start)} --> {_srt_time(min(end, duration))}", text, ""))
    return "\n".join(lines).rstrip() + "\n"


def _xml_root(name, attrs=None):
    root = ET.Element(name, attrs or {})
    return root


def _xml_bytes(root):
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n" +
            ET.tostring(root, encoding="unicode", short_empty_elements=True) + "\n").encode("utf-8")


def fcpxml(job, clip):
    """Resolve/Final Cut compatible FCPXML with one asset-clip per kept segment."""
    raw_name = Path(str(clip.get("file") or "clip.mp4")).name
    duration = editing.duration_of(clip)
    _words, segments, output_duration = editing.realigned_words(job, clip)
    fps = config.OUT_FPS
    root = _xml_root("fcpxml", {"version": "1.9"})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(resources, "format", {
        "id": "r1", "name": f"FFVideoFormat{config.OUT_H}p{fps}", "frameDuration": f"1/{fps}s",
        "width": str(config.OUT_W), "height": str(config.OUT_H),
    })
    ET.SubElement(resources, "asset", {
        "id": "r2", "name": safe_stem(clip, Path(raw_name).stem), "src": raw_name,
        "start": "0s", "duration": _seconds(duration), "hasVideo": "1", "hasAudio": "1", "mediaType": "video",
    })
    sequence = ET.SubElement(resources, "sequence", {
        "id": "r3", "format": "r1", "duration": _seconds(output_duration), "name": safe_stem(clip),
    })
    spine = ET.SubElement(sequence, "spine")
    offset = 0.0
    for a, b in segments:
        ET.SubElement(spine, "asset-clip", {
            "ref": "r2", "offset": _seconds(offset), "start": _seconds(a),
            "duration": _seconds(b - a), "enabled": "1",
        })
        offset += b - a
    return _xml_bytes(root)


def xmeml(job, clip):
    """Final Cut Pro 7 / Premiere-compatible XML edit list (xmeml version 4)."""
    raw_name = Path(str(clip.get("file") or "clip.mp4")).name
    duration = editing.duration_of(clip)
    _words, segments, output_duration = editing.realigned_words(job, clip)
    fps = config.OUT_FPS
    root = _xml_root("xmeml", {"version": "4"})
    sequence = ET.SubElement(root, "sequence", {"id": "unknown-clipper-edit"})
    ET.SubElement(sequence, "name").text = safe_stem(clip)
    ET.SubElement(sequence, "duration").text = str(max(1, round(output_duration * fps)))
    rate = ET.SubElement(sequence, "rate")
    ET.SubElement(rate, "timebase").text = str(fps)
    ET.SubElement(rate, "ntsc").text = "FALSE"
    media_node = ET.SubElement(sequence, "media")
    video = ET.SubElement(media_node, "video")
    track = ET.SubElement(video, "track")
    offset = 0.0
    for number, (a, b) in enumerate(segments, 1):
        item = ET.SubElement(track, "clipitem", {"id": f"clipitem-{number}"})
        ET.SubElement(item, "name").text = raw_name
        ET.SubElement(item, "duration").text = str(max(1, round(duration * fps)))
        item_rate = ET.SubElement(item, "rate")
        ET.SubElement(item_rate, "timebase").text = str(fps)
        ET.SubElement(item_rate, "ntsc").text = "FALSE"
        ET.SubElement(item, "start").text = str(round(offset * fps))
        ET.SubElement(item, "end").text = str(round((offset + b - a) * fps))
        ET.SubElement(item, "in").text = str(round(a * fps))
        ET.SubElement(item, "out").text = str(round(b * fps))
        file_node = ET.SubElement(item, "file", {"id": f"file-{number}"})
        ET.SubElement(file_node, "name").text = raw_name
        ET.SubElement(file_node, "path").text = raw_name
        ET.SubElement(file_node, "duration").text = str(max(1, round(duration * fps)))
        file_rate = ET.SubElement(file_node, "rate")
        ET.SubElement(file_rate, "timebase").text = str(fps)
        ET.SubElement(file_rate, "ntsc").text = "FALSE"
        file_media = ET.SubElement(file_node, "media")
        file_video = ET.SubElement(file_media, "video")
        ET.SubElement(file_video, "sampletype").text = "20"
        ET.SubElement(item, "masterclipid").text = f"file-{number}"
        offset += b - a
    return _xml_bytes(root)


def make(kind, job, clip):
    if kind not in FORMATS:
        raise ValueError("Choose SRT, FCPXML or xmeml XML.")
    _words, segments, _duration = editing.realigned_words(job, clip)
    if not segments:
        raise ValueError("Keep at least one moment before exporting this clip.")
    if kind == "srt":
        return srt(job, clip).encode("utf-8")
    if kind == "fcpxml":
        return fcpxml(job, clip)
    if kind == "xmeml":
        return xmeml(job, clip)
    raise ValueError("Choose SRT, FCPXML or xmeml XML.")
