"""Small standard-library REST client used by the optional MCP tools."""
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


class ClipperClient:
    def __init__(self, base_url=None, api_token=None, bot_token=None, discord_id=None, timeout=120):
        self.base_url = (base_url or os.environ.get("UNKNOWN_CLIPPER_URL") or "http://127.0.0.1:8765").rstrip("/")
        self.api_token = api_token or os.environ.get("UNKNOWN_CLIPPER_MCP_TOKEN") or ""
        self.bot_token = bot_token or os.environ.get("UNKNOWN_CLIPPER_BOT_TOKEN") or ""
        self.discord_id = discord_id or os.environ.get("UNKNOWN_CLIPPER_DISCORD_ID") or ""
        self.timeout = timeout
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("UNKNOWN_CLIPPER_URL must be an http:// or https:// address")
        if not self.api_token and not self.bot_token:
            raise ValueError("Set UNKNOWN_CLIPPER_MCP_TOKEN or UNKNOWN_CLIPPER_BOT_TOKEN")

    def _query(self, extra=None):
        query = dict(extra or {})
        if self.discord_id:
            query["discord_id"] = self.discord_id
        return query

    def _request(self, method, path, payload=None, query=None, raw=False):
        url = self.base_url + path
        query = self._query(query)
        if query:
            url += ("&" if "?" in url else "?") + urlencode(query)
        headers = {"Accept": "application/json", "User-Agent": "unknown-clipper-mcp/1.0"}
        if self.api_token:
            headers["X-API-Token"] = self.api_token
            headers["Authorization"] = "Bearer " + self.api_token
        if self.bot_token:
            headers["X-Bot-Token"] = self.bot_token
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=self.timeout) as response:
                body = response.read()
                if raw:
                    return body, response.headers
                return json.loads(body.decode("utf-8")) if body else {}
        except HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:1000]
            raise RuntimeError(f"Unknown Clipper returned HTTP {error.code}: {detail}") from error
        except URLError as error:
            raise RuntimeError(f"Cannot reach Unknown Clipper at {self.base_url}: {error.reason}") from error

    def get_status(self):
        return self._request("GET", "/api/bot/mcp/status")

    def add_clip_job(self, url, options=None):
        return self._request("POST", "/api/bot/mcp/jobs", {"url": url, "options": options or {}})

    def list_jobs(self):
        return self._request("GET", "/api/bot/mcp/jobs")

    def get_job(self, job_id):
        return self._request("GET", "/api/bot/mcp/jobs/" + quote(str(job_id), safe=""))

    def export_clip_srt(self, job_id, clip_id):
        body, headers = self._request("GET", f"/api/bot/mcp/jobs/{quote(str(job_id), safe='')}/clips/{quote(str(clip_id), safe='')}/srt", raw=True)
        disposition = headers.get("Content-Disposition", "")
        match = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.I)
        if match:
            from urllib.parse import unquote
            filename = unquote(match.group(1))
        else:
            match = re.search(r'filename="([^"]+)"', disposition, re.I)
            filename = match.group(1) if match else "clip.srt"
        return {"filename": filename, "content": body.decode("utf-8")}
