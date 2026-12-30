#!/usr/bin/env python3
"""Measure Unknown Clipper's local speech-to-text on this machine.

Scope: this runner measures the CPU-bound core of the pipeline — extracting 16 kHz audio with
ffmpeg and transcribing it with the local sherpa-onnx model via `studio.transcribe.transcribe`.
It deliberately does NOT measure AI moment selection (that is an external/local provider call),
caption rendering, or clip encoding; those depend on the chosen AI provider and layout. The
eval harness in ../evals/ covers end-to-end quality; this script covers "does it run, and how
heavy is speech recognition, on ordinary hardware?"

Example:
    python benchmarks/run_benchmark.py --source talk.mp4 --tier "8 GB RAM, CPU only" \
        --out benchmarks/results/my-run.json

Output fields are defined in results.schema.json. Every published result must come from a
real run of this script (or an equivalent documented measurement) — never typed in by hand.
"""
import argparse
import hashlib
import json
import os
import platform
import resource
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

TIERS = [
    "4 GB RAM, CPU only",
    "8 GB RAM, CPU only",
    "8 GB RAM + integrated graphics",
    "16 GB RAM, CPU only",
    "GPU-assisted",
]
SAMPLE_RATE = 16000  # studio/media.load_audio asserts 16 kHz


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def total_ram_gb() -> float | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / (1024 ** 3)
    except (ValueError, OSError, AttributeError):
        return None


def peak_rss_mb() -> float:
    """Peak resident set size of this process. ru_maxrss is KiB on Linux, bytes on macOS."""
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return rss / (1024 * 1024)
    return rss / 1024


def dir_size_mb(path: Path) -> float:
    total = 0
    for p in path.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total / (1024 * 1024)


def app_version() -> str:
    try:
        return (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"


def wait_for_model(lang: str, timeout_s: float = 3600.0) -> None:
    """fetch_model.ensure() may download in a thread; poll ready() so timing starts clean."""
    from studio import fetch_model

    fetch_model.ensure(lang)
    deadline = time.monotonic() + timeout_s
    while not fetch_model.ready(lang):
        if fetch_model.status(lang).startswith("downloading") is False and fetch_model.state[lang].get("error"):
            raise RuntimeError(f"speech model download failed: {fetch_model.state[lang]['error']}")
        if time.monotonic() > deadline:
            raise TimeoutError(f"speech model for {lang!r} not ready after {timeout_s:.0f}s")
        time.sleep(2)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", required=True, help="Source video/audio file to benchmark.")
    ap.add_argument("--tier", required=True, choices=TIERS, help="Hardware tier being measured (exact names).")
    ap.add_argument("--lang", default="en", help="Speech language code understood by studio.fetch_model (default: en).")
    ap.add_argument("--max-seconds", type=float, default=None,
                    help="Only transcribe the first N seconds (smoke tests). Recorded in the output.")
    ap.add_argument("--offline", choices=("yes", "no", "partial"), default="partial",
                    help="Offline/air-gapped behaviour of the measured setup: yes only if the model was already "
                         "downloaded and no network/provider was used; partial (default) for local speech with "
                         "any network use; no for hosted-AI setups (this runner alone never calls a hosted AI).")
    ap.add_argument("--gpu", default="", help="Free-text GPU note, e.g. 'none' or 'NVIDIA RTX 3060 (CUDA ASR)'.")
    ap.add_argument("--out", default=None, help="Write the JSON result here (also printed to stdout).")
    args = ap.parse_args()

    source = Path(args.source).expanduser().resolve()
    if not source.is_file():
        ap.error(f"source not found: {source}")
    sys.path.insert(0, str(REPO_ROOT))

    from studio import fetch_model, media

    if not fetch_model.known(args.lang):
        ap.error(f"unknown speech language {args.lang!r}; known: {', '.join(fetch_model.MODELS)}")

    model_was_ready = fetch_model.ready(args.lang)
    entry = fetch_model.MODELS[args.lang]
    declared_size_mb = entry[3] if len(entry) > 3 else None

    # One-time model download happens outside the timed region.
    wait_for_model(args.lang)
    model_dir_mb = dir_size_mb(fetch_model.folder(args.lang)) if fetch_model.ready(args.lang) else None

    import tempfile

    with tempfile.TemporaryDirectory(prefix="uc-bench-") as tmp:
        wav = Path(tmp) / "audio.wav"
        t_wall0 = time.monotonic()
        t_cpu0 = time.process_time()
        media.extract_audio(source, wav)
        extract_wall = time.monotonic() - t_wall0

        audio = media.load_audio(wav)
        if args.max_seconds:
            audio = audio[: int(args.max_seconds * SAMPLE_RATE)]
        duration_s = len(audio) / SAMPLE_RATE
        wav_mb = wav.stat().st_size / (1024 * 1024)

        from studio.transcribe import transcribe

        t_wall0 = time.monotonic()
        t_cpu0 = time.process_time()
        words = transcribe(audio, lang=args.lang)
        transcribe_wall = time.monotonic() - t_wall0
        transcribe_cpu = time.process_time() - t_cpu0

    cores = os.cpu_count() or 1
    total_wall = extract_wall + transcribe_wall

    result = {
        "schema_version": 1,
        "tool": "unknown-clipper",
        "tool_version": app_version(),
        "run_at": datetime.now(timezone.utc).isoformat(),
        "hardware_tier": args.tier,
        "machine": {
            "os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "cpu_count": cores,
            "total_ram_gb": round(total_ram_gb(), 2) if total_ram_gb() else None,
            "gpu": args.gpu or "not recorded",
        },
        "source": {
            "path": str(source),
            "sha256": sha256_of(source),
            "duration_s": round(duration_s, 2),
            "max_seconds_applied": args.max_seconds,
        },
        "model": {
            "lang": args.lang,
            "label": entry[0] if entry else args.lang,
            "declared_download_size_mb": declared_size_mb,
            "on_disk_size_mb": round(model_dir_mb, 1) if model_dir_mb is not None else None,
            "downloaded_this_run": not model_was_ready,
        },
        "metrics": {
            "extract_time_s": round(extract_wall, 3),
            "transcribe_time_s": round(transcribe_wall, 3),
            "total_time_s": round(total_wall, 3),
            "realtime_factor": round(transcribe_wall / duration_s, 4) if duration_s else None,
            "processing_time_per_10min_s": round(transcribe_wall * 600 / duration_s, 1) if duration_s else None,
            "peak_rss_mb": round(peak_rss_mb(), 1),
            "cpu_percent_of_one_core": round(transcribe_cpu / transcribe_wall * 100, 1) if transcribe_wall else None,
            "cpu_percent_of_machine": round(transcribe_cpu / transcribe_wall / cores * 100, 1) if transcribe_wall else None,
            "disk_required_mb": round(wav_mb, 2),
            "words_transcribed": len(words),
        },
        "offline_air_gapped": args.offline,
        "scope": "Local speech stage only (ffmpeg extract + sherpa-onnx transcribe). "
                 "AI moment selection, caption rendering and clip encoding are not measured here.",
    }

    text = json.dumps(result, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"Wrote {out}", file=sys.stderr)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
