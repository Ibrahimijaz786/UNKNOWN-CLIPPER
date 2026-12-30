# Optional Unknown Clipper MCP server

This directory is **not imported by the web app** and is not started by the default Compose deployment. It exposes five stdio tools through the official Python MCP SDK/FastMCP:

- `get_status`
- `add_clip_job`
- `list_jobs`
- `get_job`
- `export_clip_srt`

## Configure

Set `UNKNOWN_CLIPPER_URL` to the app address (for example `http://127.0.0.1:8765`, or a Cloudflare Quick Tunnel URL when a public MCP client needs one). Sign in to Unknown Clipper, open **Settings → MCP access**, and create a token for this client. Copy the raw token once and put it in the client environment:

```bash
export UNKNOWN_CLIPPER_URL='http://127.0.0.1:8765'
export UNKNOWN_CLIPPER_MCP_TOKEN='the-token-shown-once-in-settings'
```

The token belongs to that signed-in user, including a standard/non-admin user. The app stores only its SHA-256 hash; Settings shows token metadata but never returns the raw token again. Revoking the token, changing the account password, or disabling the account stops access. No user ID or shared server owner token is needed.

Alternatively, use the existing Discord bot token and link the Discord account first:

```bash
export UNKNOWN_CLIPPER_BOT_TOKEN='the-token-shown-to-the-bot'
export UNKNOWN_CLIPPER_DISCORD_ID='123456789012345678'
```

The client sends the per-user token as `X-API-Token` (and bearer auth), or the bot token as `X-Bot-Token`. Never put either token in a URL or commit it. MCP tools cover only status and clipper jobs (create/list/get and SRT export); they do not expose AI provider settings or AI-key management.

## Run locally

```bash
python -m venv .venv-mcp
. .venv-mcp/bin/activate
pip install -r mcp_server/requirements.txt
python -m mcp_server.server
```

Configure the MCP client to run that command in the repository root, with the environment variables above. The server uses stdio; it does not open a public port itself.

## Optional Compose profile

```bash
docker compose --profile mcp up -d --build mcp
```

The `mcp` profile is opt-in and adds only the small MCP container. It reaches the app at `http://app:8765` by default. Set `UNKNOWN_CLIPPER_URL` and your own `UNKNOWN_CLIPPER_MCP_TOKEN` in the client environment, or use `UNKNOWN_CLIPPER_BOT_TOKEN`/`UNKNOWN_CLIPPER_DISCORD_ID` for the legacy linked-Discord method. Do not put a shared API token or owner user ID in the app environment. A Quick Tunnel is needed only when the MCP client is outside the app's network and cannot reach the private URL; test the tunnel before relying on it.

## REST endpoints used by the wrapper

The wrapper calls token-guarded `/api/bot/mcp/` routes. They apply the same per-user job ownership checks as the web app. The browser-session routes `/api/mcp/tokens` create, list, and revoke only the signed-in user's tokens. SRT downloads include an attachment filename and UTF-8 `Content-Disposition` header.
