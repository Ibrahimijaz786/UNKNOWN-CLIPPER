# GitHub metadata and announcement drafts

## Suggested GitHub About description

Free, open-source AI clipper: long videos & streams to captioned Shorts/Reels/TikTok. Local speech models, your AI key or local Ollama — professional results on ordinary hardware, no subscription.

Character count: see the `gh` commands below (the command prints the length before you set it). Keep the final description comfortably under GitHub's repository-description limit.

GitHub homepage: https://unknownclipping.dpdns.org

## Positioning

**Professional AI clipping. Ordinary hardware.** Unknown Clipper is free, open-source (MIT),
local-first where it counts, and built to run on ordinary PCs — no subscription, no mandatory
GPU. Benchmark and quality claims follow the evidence rules in
[`benchmarks/README.md`](benchmarks/README.md) and [`evals/README.md`](evals/README.md):
measured and linked, or marked `pending benchmark run` / `[Planned]`.

## Recent feature highlights

- **v1.3 — context-aware viral scoring:** the clip scout now judges each moment in context (story, argument, surprising fact, emotional beat) across its whole arc and scores hook, pacing, completeness, standalone, payoff, emotion and novelty separately; the clip score is the weighted composite of that breakdown, incomplete or merely repetitive moments score down, and repeated tellings are filtered by transcript similarity as well as time overlap.
- **v1.3 — B-roll & visual storytelling with approval:** the Studio's **Suggest B-roll** proposes contextual zooms, emphasis punch-ins, transitions and B-roll image/video ideas with search queries. Nothing is inserted until the owner approves an idea (attaching their own media for B-roll) and re-renders.
- **v1.4 — follow-the-speaker framing, Auto styles, music and Russian/Vietnamese:** a layout (and the ready-made Stand-up style) that glides after a moving speaker; an Auto style the AI picks from a look at the video; per-clip background music (your upload or a built-in free-to-use track) mixed under the clip's sound; Russian speech recognition and Cyrillic/Vietnamese caption drawing.
- **v1.4.1 — cookies autosave and audit fixes:** Settings → YouTube cookies saves on paste/load with a visible "Saved N cookies" status; Discover Follow no longer crashes during setup; uploaded clip music survives word-by-word Studio edits; Auto style waits for a real frame before choosing; the Updates page shows the true version and latest commit, and says when GitHub could not be checked.
- **v1.4.2 — cookies box refuses page HTML:** pasting or loading copied page code into the cookies box is cleared with a plain explanation and never saved — on the page and on the server; previously saved cookies stay untouched.
- **v1.4.3 — refresh keeps your page:** refreshing or opening a direct link to any settings page (YouTube cookies, MCP access and Auto Schedule included) now lands on that page instead of bouncing to Home.
- **v1.3 — per-provider AI model routing:** models are dispatched as (provider, model) pairs, so the same model id saved under two services always uses that service's own key; the AI page's model map flags duplicate model names and incomplete setups.
- **Admin-only posting-app controls:** **Set up** and **Test** now live in **Admin → Connected apps**. Normal users see **Connect** and their connected accounts in **Settings → Connected apps**, with their own **Disconnect** action; server setup and test controls are not shown to them.
- **YouTube JSON and TXT cookies:** **Settings → YouTube cookies** accepts extractor JSON arrays or `{"cookies":[...]}` objects and Netscape `cookies.txt`. JSON is converted privately to the per-user Netscape file used by yt-dlp; TXT support remains, and saved cookies stay private and take precedence over the server-wide fallback.
- **PeakCut-style workflows:** Unknown Clipper also supports cut-aware XML exports for Premiere Pro/DaVinci Resolve (import the export into your editor), hands-free scheduled/automatic posting to connected YouTube, Instagram and TikTok accounts, and live rolling-buffer clipping.
- **Local AI and clip controls:** local Ollama, LM Studio and custom OpenAI-compatible endpoints can run without an API key; multiple hosted/local providers and failover are supported. Creator/campaign **What to look for** settings and API `options.focus` provide custom clip-selection guidance, not an unrestricted prompt editor.
- **Multilingual, hardware and output details:** Urdu-script and Roman Urdu/Hinglish captions are supported, but native Urdu speech recognition is not (English, Arabic, Hindi and Russian speech models are available). Optional CUDA speech recognition and Intel Quick Sync rendering with x264 fallback are available; GPU use is not universal. The renderer adds no automatic Unknown Clipper watermark, while optional campaign branding can be added.
- **Self-hosted limits:** processing is not automatically unlimited. The default active-job cap is five videos per user, with CPU/memory/disk/live-render limits; with accounts enabled, non-admin defaults are three source videos per calendar month and a one-hour source duration, while admins and the no-accounts/local-owner mode are exempt from those two non-admin policy limits.

## Recommended GitHub topics

```text
youtube-shorts, ai-video, video-clipper, self-hosted, open-source, local-first, speech-to-text, captions, ffmpeg, yt-dlp, sherpa-onnx, fastapi, docker, discord-bot, mcp-server, twitch-clips, roman-urdu, premiere-pro, davinci-resolve, b-roll
```

Add or remove topics to match the repository's actual feature set; do not add topics that imply a hosted service or a loudness-only fallback.

## Social preview image (OpenGraph)

GitHub shows a 1200×630-style card when the repository is linked elsewhere. There is no API
for this — it is a web-UI upload:

1. Artwork source: [`docs/assets/social-preview.svg`](docs/assets/social-preview.svg)
   (1280×640). Export it to a PNG (1280×640, kept light) with your image editor — GitHub
   accepts PNG/JPG/GIF, not SVG.
2. Exact on-image copy: **Unknown Clipper** · *Professional AI clipping. Ordinary hardware.* ·
   "Free & open-source (MIT) · self-hosted" · "Local speech models — no subscription, no
   mandatory GPU" · "Long videos & streams → captioned Shorts / Reels / TikTok".
3. Upload: repository **Settings → General → Social preview → Upload an image**.

## GitHub CLI (`gh`) commands for the metadata above

Run these yourself when ready (nothing here is run automatically):

```bash
# 1) About description + homepage (check the length first if you edit the text)
DESC="Free, open-source AI clipper: long videos & streams to captioned Shorts/Reels/TikTok. Local speech models, your AI key or local Ollama — professional results on ordinary hardware, no subscription."
printf '%s' "$DESC" | wc -c
gh repo edit Ibrahimijaz786/UNKNOWN-CLIPPER \
  --description "$DESC" \
  --homepage "https://unknownclipping.dpdns.org"

# 2) Topics (replace-all via the topics API)
gh api repos/Ibrahimijaz786/UNKNOWN-CLIPPER/topics -X PUT \
  -f names[]=youtube-shorts -f names[]=ai-video -f names[]=video-clipper \
  -f names[]=self-hosted -f names[]=open-source -f names[]=local-first \
  -f names[]=speech-to-text -f names[]=captions -f names[]=ffmpeg \
  -f names[]=yt-dlp -f names[]=sherpa-onnx -f names[]=fastapi \
  -f names[]=docker -f names[]=discord-bot -f names[]=mcp-server \
  -f names[]=twitch-clips -f names[]=roman-urdu -f names[]=premiere-pro \
  -f names[]=davinci-resolve -f names[]=b-roll

# 3) Social preview: web UI only — Settings → General → Social preview
#    (export docs/assets/social-preview.svg to a 1280×640 PNG first). No gh command exists.
```

## Release notes

- Source of truth: [`CHANGELOG.md`](CHANGELOG.md). Keep entries factual, dated by tag.
- Pushing a `v*` tag runs [`.github/workflows/release-packages.yml`](.github/workflows/release-packages.yml),
  which publishes a GitHub Release with zip/tar.gz source archives and `SHA256SUMS.txt`.
  Ready-to-install binaries are Roadmap item 2 (`[Planned]`), not part of the stub yet.
- For a manual release mirror of the same assets:

```bash
gh release edit vX.Y.Z --repo Ibrahimijaz786/UNKNOWN-CLIPPER \
  --title "Unknown Clipper vX.Y.Z" \
  --notes-file CHANGELOG.md
```

(Trim the notes file to the new version's section before using it.)

## Reddit announcement draft

**Suggested title:** Unknown Clipper: self-hosted AI clips from long streams, with captions and multi-key AI failover

**Body:**

I built Unknown Clipper, a free and open-source PeakCut fork for turning long YouTube, Twitch and Kick videos or live streams into captioned 9:16 clips.

It includes a multi-key AI provider vault with automatic failover, context-aware viral scoring (the AI follows the whole moment — story, argument, surprising fact, emotional beat — and scores completeness, payoff and more, not just loud words), owner-approved B-roll/zoom suggestions in the Studio, Urdu-script and Roman Urdu/Hinglish caption support (native Urdu speech recognition is not included), Arabic and Hindi speech recognition, custom clip-selection guidance, optional CUDA/QSV hardware paths, no automatic watermark, an optional Discord bot, and a lean Dockerfile with Compose profiles for the app, bot and optional ClamAV sidecar.

Hosted AI providers need your own API key. Ollama, LM Studio and custom OpenAI-compatible endpoints can run without one. There is no loudness-only fallback: without a working AI provider, clips are not made. Self-hosted processing still has active-job/resource limits and configurable account policies; it is not automatically unlimited.

Repository: https://github.com/Ibrahimijaz786/UNKNOWN-CLIPPER

ClamAV and Cloudflare WARP are optional and off by default. Please follow the subreddit's self-promotion rules before posting.

## AlternativeTo listing blurb

Unknown Clipper is a free, open-source, self-hosted alternative to hosted AI clipping tools. Paste a YouTube, Twitch or Kick link or upload a video to generate captioned vertical clips with AI-selected moments, hooks and metadata. Moments are scored in context — story, argument, surprising fact and emotional beats, each with completeness/payoff-aware scoring that filters repetitive or incomplete clips — and the Studio can suggest B-roll, zooms and transitions that are only inserted after your approval. It supports multiple AI keys and automatic provider failover, Urdu-script and Roman Urdu/Hinglish captions (native Urdu speech recognition is not included), Arabic and Hindi speech recognition, custom clip-selection guidance, optional CUDA/QSV hardware paths, no automatic watermark, live-stream clipping and an optional Discord bot. Run it with Python/ffmpeg or Docker Compose. Hosted AI providers require your own API key; local Ollama, LM Studio and custom endpoints can be used without one. Self-hosted processing still has configurable limits. ClamAV and Cloudflare WARP are optional, not required.

## Manual publishing steps

1. The README now displays the real screenshots in `docs/assets/`; replace them only with genuine interface captures and keep private details and key hints out.
2. Paste the About description and topics into GitHub repository Settings → About after checking the character count (or run the `gh` commands above), and set the homepage to `https://unknownclipping.dpdns.org`.
3. Export `docs/assets/social-preview.svg` to a 1280×640 PNG and upload it under Settings → General → Social preview.
4. Review and post the Reddit and AlternativeTo drafts yourself; they have not been published.
