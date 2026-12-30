"""Optional FastMCP server for Unknown Clipper.

Run with ``python -m mcp_server.server`` after installing mcp_server/requirements.txt.
The tools are thin REST wrappers; all rendering and ownership checks stay in the
Unknown Clipper app.
"""
try:  # Current standalone FastMCP package, with the official SDK fallback.
    from fastmcp import FastMCP
except ImportError:  # pragma: no cover - depends on the installed SDK version
    from mcp.server.fastmcp import FastMCP

from .client import ClipperClient


mcp = FastMCP("Unknown Clipper")


def _client():
    return ClipperClient()


@mcp.tool()
def get_status() -> dict:
    """Return Unknown Clipper service health and release information."""
    return _client().get_status()


@mcp.tool()
def add_clip_job(url: str, options: dict | None = None) -> dict:
    """Queue a YouTube, Twitch or Kick video clipping job.

    ``options`` uses the same option names as the web API (for example max_clips,
    min_len, max_len, style, layout and captions).
    """
    if not str(url or "").strip():
        raise ValueError("A video URL is required")
    return _client().add_clip_job(str(url).strip(), options)


@mcp.tool()
def list_jobs() -> list:
    """List the jobs belonging to the per-user token owner or linked Discord account."""
    return _client().list_jobs()


@mcp.tool()
def get_job(job_id: str) -> dict:
    """Return one job and its clips, including virality metadata and edit state."""
    if not str(job_id or "").strip():
        raise ValueError("job_id is required")
    return _client().get_job(str(job_id).strip())


@mcp.tool()
def export_clip_srt(job_id: str, clip_id: str) -> dict:
    """Export cut-aware SRT captions for one clip as filename and text content."""
    if not str(job_id or "").strip() or not str(clip_id or "").strip():
        raise ValueError("job_id and clip_id are required")
    return _client().export_clip_srt(str(job_id).strip(), str(clip_id).strip())


if __name__ == "__main__":  # stdio is the default MCP transport
    mcp.run()
