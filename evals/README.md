# Clip-quality evals

How Unknown Clipper's clip quality compares with hosted tools (e.g. OpusClip) and other
open-source clippers — measured, on identical sources, or not at all. **No scores are
published yet:** this harness ships with templates on purpose. Any number presented without a
filled-in run manifest (see below) is marketing, not evidence, and should not be quoted.

## Protocol

1. **Pick sources you have the rights to use** (your own recordings, CC-BY/CC0 talks, podcasts
   you own). Record each file's SHA-256 and duration in the manifest.
2. **Copy [`config.example.json`](config.example.json)** to your run folder and fill it in:
   sources, every tool's version/plan, AI provider + model for Unknown Clipper, hardware tier
   (exact tier names from [`../benchmarks/README.md`](../benchmarks/README.md)), and who scored.
3. **Run every tool on every source** with its default/best-practice settings. Record settings
   in the manifest — a comparison against a deliberately crippled configuration proves nothing.
4. **Score blind where you can**: export clips with tool names removed, shuffle, then score.
5. **Record metrics** — see the rubric. Processing time comes from wall-clock job time (for
   Unknown Clipper, time the job; or use [`../benchmarks/run_benchmark.py`](../benchmarks/run_benchmark.py)
   for the speech stage and say so). Cost is what you actually paid: API usage shown on
   Unknown Clipper's AI page, or the hosted plan's price for the run — state which.
6. **Publish the manifest + raw results next to any summary.** One source is an anecdote;
   say how many sources you ran.

## Rubric

| Dimension | How to score | Scale |
| --- | --- | --- |
| Highlight relevance | Would a stranger stop scrolling? Are moments complete (setup → payoff), non-repetitive, well-chosen for the stated goal? | 1–5 per clip, averaged |
| Caption accuracy | Compare burned captions/transcripts against the audio: word error rate if you have a reference transcript, otherwise count and quote errors (names, numbers, negation flips). Note script/language correctness (e.g. Roman Urdu vs Urdu script). | WER % and/or error notes |
| Face tracking | Does the face/subject stay sensibly framed (or is the follow-the-speaker crop right) without jarring jumps? | 1–5, or `n/a` for faceless sources |
| Clip quality | Overall: hook in first seconds, pacing, cuts, audio levels, caption readability, exports usable in an editor. | 1–5 per clip, averaged |
| Processing time | Wall-clock seconds per source video, on the recorded hardware tier. | seconds |
| Hardware requirements | Tier name (exact) + machine spec. Cloud-only tools: say so. | tier / text |
| Total cost | Money actually spent for the run (plan price or metered API usage). | USD, with basis noted |

Unknown Clipper's own virality/hook/pacing scores (0–100, with the context breakdown since
v1.3) are **not** a substitute for this rubric — they are the tool grading its own homework.
Record them in `notes` if useful, but compare tools on the human scores above.

## Files

| File | Purpose |
| --- | --- |
| [`config.example.json`](config.example.json) | Test-config manifest template — fill every `TBD` before scoring |
| [`results_template.csv`](results_template.csv) | One row per (source × tool); headers match the rubric |
| [`../benchmarks/run_benchmark.py`](../benchmarks/run_benchmark.py) | Speech-stage timing/peak-RAM measurement for the Unknown Clipper rows |

## Publishing rules

- Ship the filled manifest and the CSV together; summaries must link both.
- Mark `[Planned]`/unmeasured comparisons as such everywhere (README included).
- Competitor plans, prices and features change — record the plan name and the date observed.
- Don't publish a row you didn't run. Empty template cells stay empty.
