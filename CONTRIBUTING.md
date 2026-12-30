# Contributing to Unknown Clipper

Thanks for helping. Unknown Clipper is a free, open-source, self-hosted AI clipper —
"Professional AI clipping. Ordinary hardware." Contributions that keep it runnable on
ordinary PCs are especially welcome.

## Setup

You need Python 3.10+ and `ffmpeg`/`ffprobe` on your PATH.

```bash
git clone https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER.git ~/unknown-clipper
cd ~/unknown-clipper
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # optional; edit with your settings
python -m studio.server            # http://127.0.0.1:8765
```

Docker alternative: `docker compose up -d --build`, then open http://localhost:8765.

## Running the tests

```bash
python -m unittest discover -s tests -p "test_*.py"
```

Some tests use Node.js when it is available and are skipped otherwise. Please run the suite
before opening a pull request and say so in the PR (see the PR template).

## Guidelines

- Keep changes focused; one concern per pull request is easier to review.
- Match the surrounding style: the web UI is plain HTML/CSS/JavaScript with no build step, and
  the server is `studio/`. Add tests next to the behaviour you change (`tests/`).
- Update the docs you touch: user-visible behaviour changes belong in `README.md`, notable
  changes in `CHANGELOG.md` (under **Unreleased**), and AI-agent-facing facts in `llms.txt`.
- **Never invent benchmark or quality numbers.** Hardware results belong in `benchmarks/` as
  real runner output, and comparative quality scores only via the `evals/` harness. If you did
  not measure it, mark it `pending benchmark run` — see `benchmarks/README.md`.
- Never commit `.env`, API keys, cookies files, tokens, or user data. `.gitignore` covers the
  usual suspects; check `git status` before committing.
- Report security problems privately — see [SECURITY.md](SECURITY.md). Do not open a public
  issue for a vulnerability.

## Reporting bugs and suggesting features

Use the issue templates under `.github/ISSUE_TEMPLATE/`. Include your Unknown Clipper version
(Admin → Updates or the `VERSION` file), how you installed it (source or Docker), and steps to
reproduce. Redact keys, cookies and personal data from any logs you paste.

## Licence

By contributing, you agree your contribution is released under the project's MIT licence
(see [LICENSE](LICENSE)). Unknown Clipper is a modified version of PeakCut by Haziq Qasmi,
also under MIT.
