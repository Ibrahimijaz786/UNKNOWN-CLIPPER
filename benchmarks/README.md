# Hardware benchmarks

**Professional AI clipping. Ordinary hardware.** — so here is the evidence plan: five hardware
tiers, one reproducible runner, one results schema. **No measured results are published yet.**
Every cell in the README hardware tables says `pending benchmark run` until a real run's JSON
is committed here. That is deliberate: this project does not publish invented numbers.

## Tiers (exact names)

| Tier | Meaning |
| --- | --- |
| `4 GB RAM, CPU only` | Minimum to try; nothing GPU-assisted |
| `8 GB RAM, CPU only` | Practical starting point on ordinary hardware |
| `8 GB RAM + integrated graphics` | Integrated graphics present (Intel Quick Sync rendering is tried automatically by the app when supported) |
| `16 GB RAM, CPU only` | Headroom tier, still no discrete GPU |
| `GPU-assisted` | CUDA speech recognition (`UNKNOWN_CLIPPER_ASR_PROVIDER=cuda` or the ASR worker) and/or QSV rendering observed |

## Metrics (per 10 minutes of source video)

The runner reports, and the README table publishes for each tier:

- **Processing time** — seconds to transcribe 10 minutes of source audio (normalised), plus raw time and realtime factor.
- **Peak RAM** — peak resident set size of the transcription process (`ru_maxrss`).
- **CPU usage** — process CPU as a percentage of one core and of the whole machine.
- **Disk required** — the 16 kHz mono WAV working file (plus the one-time model download below).
- **Model download sizes** — one-time per language: English ≈480 MB, Arabic ≈107 MB, Hindi ≈640 MB, Russian ≈170 MB (declared in `studio/fetch_model.py` `MODELS`; the runner also measures the on-disk folder).
- **Offline/air-gapped** — `yes` / `no` / `partial`. Speech recognition is local; moment selection needs an AI provider, so a fully offline run is only possible with a local model (Ollama/LM Studio/custom). This runner never calls a hosted AI.

## Scope — read this before comparing

`run_benchmark.py` measures the **local speech stage** (ffmpeg audio extraction + sherpa-onnx
transcription through `studio.transcribe.transcribe`). It does not measure AI moment
selection, caption drawing, or clip encoding, which depend on the chosen AI provider/layout.
End-to-end clip quality and timing belong to the [eval harness](../evals/README.md).

## Run it yourself

```bash
# from the repo root, with requirements installed (see README Quick start)
python benchmarks/run_benchmark.py --source your-video.mp4 \
    --tier "8 GB RAM, CPU only" --out benchmarks/results/my-run.json
```

Notes:

- The first run downloads the speech model once (English ≈480 MB) outside the timed region;
  later runs reuse it offline.
- Use the same source file (ideally the same 10-minute clip) across tiers so results compare.
  The runner records the source SHA-256 and duration. `--max-seconds 60` is for smoke tests;
  such runs are still valid records, with `max_seconds_applied` set.
- CPU-only tiers: make sure `UNKNOWN_CLIPPER_ASR_PROVIDER=cuda` is **not** set. The
  integrated-graphics tier exercises the speech stage the same way; QSV affects rendering,
  which this runner does not time.
- `--offline yes` only when the model was already downloaded and nothing was fetched;
  `--offline no` for hosted setups; default `partial`.

## Publishing a result

1. Run the command above; the JSON validates against [`results.schema.json`](results.schema.json).
2. Commit the JSON under `benchmarks/results/` (never hand-edit measured values) and open a PR.
3. Maintainers copy the values into the README hardware table, citing the run file.

Template with nulls: [`results/example-template.json`](results/example-template.json) — a shape
example only, **not** a measurement.
