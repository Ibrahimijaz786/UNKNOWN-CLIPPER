# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue:

- Preferred: GitHub → repository **Security** tab → **Report a vulnerability** (private
  security advisory), if enabled for this repository.
- Otherwise: contact the repository owner privately through GitHub and ask for a secure
  reporting channel before sending details.

Include what you found, how to reproduce it, and the Unknown Clipper version you tested
(Admin → Updates, or the `VERSION` file). Please redact API keys, cookies, tokens and
personal data from any logs or screenshots.

Do not open a public issue, pull request, or discussion containing exploit details until a
maintainer has had a reasonable chance to fix and release first.

## Supported versions

Only the latest tagged release on the `main` branch receives security fixes. Self-hosted
installations should keep up to date via Admin → Updates or `git pull`.

## Hardening notes for operators

- Anyone running Unknown Clipper without sign-in is the local owner: it listens on
  `127.0.0.1` only. Before exposing a server to anyone else, set
  `UNKNOWN_CLIPPER_ACCOUNTS=1` and put it behind HTTPS.
- Keep `.env`, YouTube cookie files and API keys private; they are git-ignored for a reason
  and must never be committed or pasted into issues.
- ClamAV scanning and the built-in upload checks reduce risk but are not infallible — see
  "Server tools" in the README.
