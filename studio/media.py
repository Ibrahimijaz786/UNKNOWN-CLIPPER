"""Getting video in: link download, probing, audio extraction, loudness."""
import contextlib
import ipaddress
import json
import re
import shutil
import subprocess
import threading
import os
import time
import socket
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

from . import config, ctx
from .yt_dlp_plugins.sectionmerge import SectionOffsetPP, SectionMergePP

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# ---------------------------------------------------------------- ytdlnis-ported YouTube bypass mechanics
# ytdlnis rotates through YouTube player clients (web, web_safari, android, mweb, tv,
# mediaconnect) via the extractor_args `player_client`, and attaches per-client per-context
# PO tokens (web.gvs+..., web.player+..., web.subs+...). On a headless VPS we cannot run
# ytdlnis's Android WebView PoToken minter, so PO tokens must be supplied ready-made via
# UNKNOWN_CLIPPER_YT_PO_TOKENS (comma-separated "client.context+token"). Cookies can be supplied
# via UNKNOWN_CLIPPER_YT_COOKIES (Netscape cookies.txt path).
YT_PLAYER_CLIENTS = ["mediaconnect"]
_YT_PO_TOKENS: list = []
_yt_cookies_file: str | None = None
_yt_node_runtime: tuple | None = None        # (runtime name, executable path or None) for yt-dlp js_runtimes


def _load_yt_bypass_config():
    """Read UNKNOWN_CLIPPER_YT_PO_TOKENS and UNKNOWN_CLIPPER_YT_COOKIES from the environment once."""
    global _YT_PO_TOKENS, _yt_cookies_file, _yt_node_runtime
    raw = os.environ.get("UNKNOWN_CLIPPER_YT_PO_TOKENS", "").strip()
    if raw:
        _YT_PO_TOKENS = [t.strip() for t in raw.split(",") if t.strip()]
    cook = os.environ.get("UNKNOWN_CLIPPER_YT_COOKIES", "").strip()
    if cook:
        _yt_cookies_file = cook
    if not _yt_cookies_file:      # the cookies file kept beside the app: a signed-in session is what
        cand = Path(__file__).resolve().parent.parent / "yt_cookies.txt"   # YouTube's bot check asks for
        if cand.is_file():
            _yt_cookies_file = str(cand)
    # locate a JavaScript runtime yt-dlp can use to mint PO tokens natively
    _yt_node_runtime = _find_node_runtime()


def _find_node_runtime() -> tuple | None:
    """(name, path) for yt-dlp's js_runtimes if a usable JS runtime is on the system, else None.

    Node is preferred, but Deno mints the same web PO tokens, and on this server Deno was
    installed under ~/.deno/bin, which is not on the service's PATH, so the usual install
    spots are checked too and the executable path is passed through explicitly."""
    import shutil
    if shutil.which("node"):
        return "node", None
    deno = shutil.which("deno") or next(
        (cand for cand in ("/root/.deno/bin/deno", os.path.expanduser("~/.deno/bin/deno"), "/usr/local/bin/deno")
         if os.path.isfile(cand) and os.access(cand, os.X_OK)), None)
    if deno:
        return "deno", deno
    return None


def _yt_extractor_args() -> dict:
    """Build the youtube extractor_args dict (player_client + po_token) for yt-dlp."""
    args = {"player_client": list(YT_PLAYER_CLIENTS)}
    if _YT_PO_TOKENS:
        args["po_token"] = list(_YT_PO_TOKENS)
    return {"youtube": args}


def user_cookiefile() -> str | None:
    """The current user's own YouTube cookies (Settings, YouTube cookies), if they saved any.

    Downloads run inside the job owner's bound context and live resolves inside theirs, so these are that
    user's cookies, used ahead of the server-wide ones: a user's own sign-in is what gets their downloads
    past YouTube's bot check. None when nobody is signed in here or they saved none."""
    u = ctx.uid_or_none()
    if not u:
        return None
    try:
        from . import accounts
        return accounts.user_yt_cookiefile(u)
    except Exception:  # noqa: BLE001 - cookies must never break a download
        return None


def _yt_base_opts() -> dict:
    """Base yt-dlp options shared by every YouTube request: extractor args, cookies, timeout."""
    _load_yt_bypass_config()
    opts = {}
    ea = _yt_extractor_args()
    if ea["youtube"]:
        opts["extractor_args"] = ea
    mine = user_cookiefile()
    if mine:
        opts["cookiefile"] = mine          # the user's own sign-in beats the server-wide one
    elif _yt_cookies_file:
        opts["cookiefile"] = _yt_cookies_file
    if _yt_node_runtime:
        # yt-dlp uses a JS runtime to run YouTube's BotGuard and mint web PO tokens itself,
        # exactly what ytdlnis's WebPoTokenServer does via an Android WebView.
        _rt_name, _rt_path = _yt_node_runtime
        opts["js_runtimes"] = {_rt_name: ({"path": _rt_path} if _rt_path else {})}
        opts["remote_components"] = ["ejs:github"]   # let yt-dlp fetch current solver scripts for this runtime
    return opts


# ---------------------------------------------------------------- when YouTube refuses this server
# YouTube sometimes refuses a server's downloads altogether ("sign in to confirm you're not a bot"). It is a
# refusal of one way of asking from one address, not of the video. So YouTube is asked in several ways, in order:
# straight from this machine; from this machine as another YouTube app (YouTube often still answers those); then
# through each address in UNKNOWN_CLIPPER_YT_PROXIES, if you set any (optional: proxies of your own, comma-separated). A way
# that was refused is skipped for a few minutes. Only when every way is refused is the link turned away, with a
# clear message.
YT_PAUSE = 600
_yt_refused_until = 0.0
_ROUTE_REFUSED: dict = {}           # route name -> refused until
_ROUTE_LAST = ""                    # the last route that worked: tried first next time


def _routes() -> list:
    out = [("direct", {}), ("apps", {"extractor_args": {"youtube": {"player_client": ["mweb"]}}})]
    for n, p in enumerate(config.YT_PROXIES):
        out.append((f"via{n}", {"proxy": p}))
        out.append((f"via{n}-apps", {"proxy": p, "extractor_args": {"youtube": {"player_client": ["mweb"]}}}))
    if _ROUTE_LAST:
        out.sort(key=lambda r: r[0] != _ROUTE_LAST)
    return out


def _yt_route_opts(extra: dict) -> dict:
    """Merge a route's extra options with the ytdlnis-ported base options (player_client,
    po_token, cookies). Route-specific extractor_args are merged on top of the base."""
    merged = dict(_yt_base_opts())
    merged.update(extra)
    route_ea = extra.get("extractor_args", {})
    base_ea = merged.get("extractor_args", {})
    if route_ea or base_ea:
        merged["extractor_args"] = {**base_ea, **route_ea}
        # merge player_client lists instead of replacing
        if "youtube" in merged["extractor_args"]:
            yt_args = merged["extractor_args"]["youtube"]
            clients = list(yt_args.get("player_client", []))   # order matters: the best client stays first
            for c in route_ea.get("youtube", {}).get("player_client", []):
                if c not in clients:
                    clients.append(c)
            yt_args["player_client"] = clients
    return merged


def _warp_routes(proxy):
    return [("warp", {"proxy": proxy}),
            ("warp-apps", {"proxy": proxy, "extractor_args": {"youtube": {"player_client": ["mweb"]}}})]


def _warp_usable():
    from . import server_tools
    return server_tools.warp_enabled() and shutil.which("warp-cli") is not None


def _yt_routes(work, routes):
    """Try each route in turn until one is not refused; pause YouTube and raise YouTubeBlocked if all are."""
    global _yt_refused_until, _ROUTE_LAST
    now = time.time()
    if _ROUTE_LAST:      # the way that worked last time goes first, instead of re-trying refused ways every time
        routes = sorted(routes, key=lambda r: r[0] != _ROUTE_LAST)
    tried = 0
    for name, extra in routes:
        if _ROUTE_REFUSED.get(name, 0) > now:
            continue
        tried += 1
        try:
            try:
                got = work(_yt_route_opts(extra))
            except Exception as e:  # noqa: BLE001 - one refused download is often a hiccup: once more, on fresh links
                if not _DATA_REFUSED.search(str(e)) or _BOT_CHECK.search(str(e)):
                    raise
                time.sleep(3)
                got = work(_yt_route_opts(extra))
        except Exception as e:  # noqa: BLE001
            if _BOT_CHECK.search(str(e)) or _DATA_REFUSED.search(str(e)) or (extra.get("proxy") and _PROXY_DOWN.search(str(e))):
                _ROUTE_REFUSED[name] = time.time() + (90 if name.startswith("warp") else YT_PAUSE)   # a WARP refusal is often per-video: retry it far sooner than a direct address
                continue
            raise
        _ROUTE_LAST = name
        return got
    # every way is refused right now: turn YouTube links away for a little while instead of each one waiting to fail
    _yt_refused_until = time.time() + (YT_PAUSE if tried else 60)
    raise YouTubeBlocked(YT_BLOCKED)


def _yt(url, work, proxy=None):
    """Run one yt-dlp operation, optionally through an explicit WARP proxy.

    Routine metadata, preview, status and view requests deliberately call this
    without a proxy.  WARP is never started as a hidden fallback here: the
    source-download and platform-upload callers open ``warp_session`` themselves,
    which makes both the scope and the disconnect lifecycle explicit.
    """
    _load_yt_bypass_config()
    if not is_youtube(url):
        return work({})
    if proxy:
        return _yt_routes(work, _warp_routes(proxy) + _routes())
    if youtube_paused():
        raise YouTubeBlocked(YT_BLOCKED)
    return _yt_routes(work, _routes())


_PROXY_DOWN = re.compile(r"Unable to connect to proxy|ProxyError|Tunnel connection failed|Connection refused", re.I)
YT_BLOCKED = ("YouTube isn't letting Unknown Clipper download videos right now. Upload the video file instead, use a "
              "Twitch or Kick link. "
              "YouTube links will be tried again in a few minutes.")
_BOT_CHECK = re.compile(r"not a bot|confirm you.?re not|sign in to confirm(?! your age)", re.I)
# YouTube can also hand over the page and then refuse the video itself ("unable to download video data:
# HTTP Error 403: Forbidden"): that is a refusal too, so the next way is tried
_DATA_REFUSED = re.compile(r"HTTP Error 403|403: Forbidden|ffmpeg exited with code 8", re.I)   # a stretch of a video comes through ffmpeg, which reports the same refusal this way


class YouTubeBlocked(RuntimeError):
    pass


def is_youtube(url: str) -> bool:
    from urllib.parse import urlparse
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host in ("youtube.com", "youtu.be") or host.endswith((".youtube.com", ".youtu.be"))


def youtube_paused() -> bool:
    return time.time() < _yt_refused_until


def check_youtube(url: str):
    """Raise YouTubeBlocked straight away if YouTube is refusing this server right now."""
    if is_youtube(url) and youtube_paused():
        raise YouTubeBlocked(YT_BLOCKED)


def note_refusal(url: str, err) -> bool:
    """Is this error YouTube refusing the server? (The routes in _yt are already tried by then.)"""
    return bool(is_youtube(url) and (_BOT_CHECK.search(str(err)) or _DATA_REFUSED.search(str(err))))


def site_allowed(url: str) -> bool:
    """Links are fetched by the server, so only known video sites are accepted (never arbitrary addresses)."""
    from urllib.parse import urlparse
    try:
        u = urlparse(url.strip())
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme in ("http", "https") and any(host == s or host.endswith("." + s) for s in config.ALLOWED_SITES)


def run(cmd, cwd=None, timeout=3600):
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", creationflags=NO_WINDOW, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{Path(str(cmd[0])).name} took too long and was stopped.")
    if p.returncode != 0:
        raise RuntimeError(f"{Path(str(cmd[0])).name} failed: {p.stderr[-1500:]}")
    return p.stdout


class _Quiet:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


def _ydl(opts):
    import yt_dlp
    # merge the ytdlnis-ported base options (player_client rotation, po_token, cookies)
    # as the lowest priority; caller-supplied opts take precedence. youtube player_client
    # lists are unioned instead of replaced so route-specific clients add to the base.
    base = _yt_base_opts()
    merged = dict(base)
    for k, v in opts.items():
        if k == "extractor_args" and isinstance(v, dict) and isinstance(merged.get("extractor_args"), dict):
            merged_ea = dict(merged["extractor_args"])
            for ie, ie_args in v.items():
                if ie in merged_ea and isinstance(merged_ea[ie], dict) and isinstance(ie_args, dict):
                    merged_ie = dict(merged_ea[ie])
                    for ak, av in ie_args.items():
                        if ak == "player_client" and isinstance(av, list) and isinstance(merged_ie.get("player_client"), list):
                            merged_ie[ak] = list(merged_ie["player_client"]) + [c for c in av if c not in merged_ie["player_client"]]
                        else:
                            merged_ie[ak] = av
                    merged_ea[ie] = merged_ie
                else:
                    merged_ea[ie] = ie_args
            merged["extractor_args"] = merged_ea
        else:
            merged[k] = v
    opts = merged
    # a channel or playlist link is answered as "a list" straight away, never walked video by video
    return yt_dlp.YoutubeDL({"noplaylist": True, "quiet": True, "no_warnings": True, "logger": _Quiet(),
                             "extract_flat": "in_playlist", "playlistend": 1, "socket_timeout": 20,
                             "concurrent_fragment_downloads": 4,
                             # Windows can briefly lock a just-finished file (antivirus, OneDrive), so renaming it
                             # failed with "[WinError 5] Access is denied": the downloader now waits and tries again.
                             "file_access_retries": 10, **opts})


def _video_format(height):
    return f"bv*[height<={height}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={height}]+ba/b[height<={height}]/b"


def _biggest(job_dir: Path, stem: str) -> Path:
    files = sorted((p for p in job_dir.glob(stem + ".*") if p.suffix not in (".part", ".ytdl")),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        raise RuntimeError("Download finished but no file was produced.")
    return files[0]


def info(url: str, warp=False) -> dict:
    """Title, channel and length, without downloading anything.

    ``warp`` remains in the signature for older job records, but metadata is a
    routine view check and therefore always uses the direct route.
    """
    def work(x):
        with _ydl(x) as ydl:
            return ydl.extract_info(url, download=False)
    i = _yt(url, work)
    return {"title": i.get("title") or "", "uploader": i.get("uploader") or i.get("channel") or "",
            "duration": float(i.get("duration") or 0), "is_live": bool(i.get("is_live")),
            "thumbnail": i.get("thumbnail") or "", "kind": i.get("_type") or "video"}


def source_kind(url: str) -> str:
    """'playlist', 'channel' or '' for a link that is neither (a single video, or another site)."""
    import re as _re
    from urllib.parse import urlparse, parse_qs
    try:
        u = urlparse(str(url or "").strip())
    except (ValueError, AttributeError):
        return ""
    host = (u.hostname or "").lower()
    if host not in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        return ""
    path = (u.path or "").rstrip("/") or "/"
    if path == "/playlist" and parse_qs(u.query).get("list"):
        return "playlist"
    if _re.match(r"^/(channel/[^/]+|c/[^/]+|user/[^/]+|@[^/]+)(/(videos|streams|shorts|live|posts))?$", path):
        return "channel"
    return ""


def _channel_videos_url(url: str) -> str:
    from urllib.parse import urlparse
    import re as _re
    u = urlparse(str(url or "").strip())
    path = _re.sub(r"/(videos|streams|shorts|live|posts)$", "", (u.path or "").rstrip("/"))
    return u._replace(path=path + "/videos", query="", fragment="").geturl()


def expand_source(url: str, limit=5, warp=False) -> list:
    """The videos inside a playlist or channel link, as [{url, title, duration}] (first/newest first).

    One flat extraction, never a download per entry just to list them. Live and upcoming
    premieres are skipped: they cannot be clipped. [] when the link is neither."""
    kind = source_kind(url)
    if not kind:
        return []
    try:
        limit = max(1, min(50, int(limit or 5)))
    except (TypeError, ValueError):
        limit = 5
    target = _channel_videos_url(url) if kind == "channel" else str(url).strip()

    def work(x):
        opts = {**(x or {}), "noplaylist": False, "extract_flat": True, "playlistend": limit, "flat_playlist": True}
        with _ydl(opts) as ydl:
            return ydl.extract_info(target, download=False)

    # Listing a playlist/channel is metadata, not a source download.  Keep it
    # direct even when the job's download option has WARP enabled.
    i = _yt(target, work)
    out = []
    for e in (i.get("entries") or []):
        if not e or e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        eu = str(e.get("url") or "")
        if eu.startswith("http"):
            vurl = eu
        elif e.get("id"):
            vurl = "https://www.youtube.com/watch?v=" + str(e["id"])
        else:
            continue
        if "watch?v=" not in vurl:
            continue
        out.append({"url": vurl, "title": str(e.get("title") or ""), "duration": float(e.get("duration") or 0)})
        if len(out) >= limit:
            break
    return out


def youtube_words(url: str):
    """YouTube's own transcript of a video, word by word: ([{'w', 's', 'e'}, ...], language), or None if the video
    has none. Only the transcript in the language that was spoken is used, never a translation."""
    if not is_youtube(url):
        return None
    import json
    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            auto = i.get("automatic_captions") or {}
            # the track in the language that was spoken: never YouTube's translation of it into English
            lang = str(i.get("language") or "").strip().lower()
            base = lang.split("-")[0] if lang else ""
            candidates = [f"{lang}-orig", lang, f"{base}-orig", base]
            key = next((c for c in candidates if c and c in auto), None)
            if not key:
                key = next((k for k in auto if k.endswith("-orig")), None)
            track = next((f for f in auto.get(key) or [] if f.get("ext") == "json3" and f.get("url")), None) if key else None
            if not track:
                return None
            return ydl.urlopen(track["url"]).read(40_000_000), key
    got = _yt(url, work)
    if not got:
        return None
    raw, key = got
    return _caption_words(json.loads(raw)), key.replace("-orig", "")


def youtube_english_words(url: str):
    """YouTube's English captions of a video spoken in another language: ones a person wrote if there are any,
    otherwise YouTube's own translation of its transcript. Word list like youtube_words, or None."""
    if not is_youtube(url):
        return None
    import json
    def work(x):
        with _ydl(x) as ydl:
            i = ydl.extract_info(url, download=False)
            tracks = []
            for group in (i.get("subtitles") or {}, i.get("automatic_captions") or {}):
                for k in ("en", "en-US", "en-GB"):
                    tracks.append(next((f for f in group.get(k) or [] if f.get("ext") == "json3" and f.get("url")), None))
            track = next((t for t in tracks if t), None)
            return ydl.urlopen(track["url"]).read(40_000_000) if track else None
    raw = _yt(url, work)
    if not raw:
        return None
    words = _caption_words(json.loads(raw))
    return words or None


def _caption_words(data: dict) -> list:
    out = []
    for ev in data.get("events") or []:
        segs = [x for x in ev.get("segs") or [] if (x.get("utf8") or "").strip()]
        if not segs:
            continue
        t0, dur = float(ev.get("tStartMs") or 0), float(ev.get("dDurationMs") or 0)
        timed = len(segs) > 1 or "tOffsetMs" in segs[0]
        for x in segs:
            parts = x["utf8"].split()
            for n, w in enumerate(parts):
                if re.fullmatch(r"[\[(].*[\])]", w) or w in ("[", "]", "__"):
                    continue                      # [Music], [Applause], and words YouTube blanked out
                # a line with no word timings: its words are spread evenly over the time the line was on screen
                at = t0 + float(x.get("tOffsetMs") or 0) if timed else t0 + dur * n / max(1, len(parts))
                out.append({"w": w, "s": round(at / 1000, 2)})
    out.sort(key=lambda w: w["s"])
    for n, w in enumerate(out):
        nxt = out[n + 1]["s"] if n + 1 < len(out) else w["s"] + 0.4
        w["e"] = round(max(w["s"] + 0.08, min(nxt, w["s"] + 0.6)), 2)
    return out


_PREVIEWS: dict = {}


def _oembed(url: str) -> dict:
    """YouTube's public oEmbed answer for a video: title, channel and picture, without asking its player. Empty if
    it has none (a channel, a private video...)."""
    import urllib.parse
    import urllib.request
    try:
        q = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(urllib.request.Request(q, headers={"User-Agent": "Mozilla/5.0"}), timeout=8) as r:
            d = json.loads(r.read(200_000))
    except Exception:  # noqa: BLE001
        return {}
    if not d.get("title"):
        return {}
    return {"title": d["title"], "uploader": d.get("author_name") or "", "duration": 0.0, "kind": "video",
            "is_live": "/live/" in urllib.parse.urlparse(url).path, "thumbnail": d.get("thumbnail_url") or ""}


def _thumb_host_ok(url: str) -> bool:
    """May this address be fetched for a thumbnail? Only https, and never a name that points at this machine or
    a private network: the address comes from the video page's own metadata, which a hostile page could aim
    inward. Redirects are checked the same way (see _ThumbRedirect)."""
    try:
        p = urllib.parse.urlparse(url)
        host = p.hostname or ""
        if p.scheme != "https" or not host or host == "localhost" or host.endswith(".local"):
            return False
        try:
            return ipaddress.ip_address(host).is_global          # an IP address written in the link itself
        except ValueError:
            pass
        return all(ipaddress.ip_address(a[4][0]).is_global
                   for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP))
    except Exception:
        return False


class _ThumbRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl) if _thumb_host_ok(newurl) else None


def _thumb_open(url: str):
    return urllib.request.build_opener(_ThumbRedirect()).open(
        urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6)


def preview(url: str, deep: bool = True) -> dict:
    """What the user will get from a link, checked before any work starts. The thumbnail comes back inline
    (the page may only load images from this site). Cached, so retyping a link costs nothing. A YouTube link is
    looked up through oEmbed, never YouTube's player; with deep=False nothing else is ever asked."""
    url = url.strip()
    if url in _PREVIEWS:
        return _PREVIEWS[url]
    i = _oembed(url) if is_youtube(url) else {}
    if not i:
        if is_youtube(url) and not deep:
            raise ValueError("Couldn't open that video. Check the link is public and complete.")
        i = info(url)
    is_list = i["kind"] in ("playlist", "multi_video")
    if not is_list and (i["kind"] != "video" or not i["title"]):
        raise ValueError("That link is a channel or playlist, not a single video.")
    thumb = ""
    t = i.get("thumbnail") or ""
    if t.startswith("https://") and _thumb_host_ok(t):
        import base64
        try:
            with _thumb_open(t) as r:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip()
                data = r.read(600_000 + 1)
            if ctype in ("image/jpeg", "image/png", "image/webp") and len(data) <= 600_000:
                thumb = f"data:{ctype};base64," + base64.b64encode(data).decode()
        except Exception:
            thumb = ""
    if is_list:
        try:
            count = len(expand_source(url, 50))
        except Exception:
            count = 0
        out = {"title": (i.get("title") or url)[:200], "uploader": (i.get("uploader") or "")[:120], "duration": 0,
               "is_live": False, "thumb": thumb, "kind": source_kind(url) or i["kind"], "count": count}
    else:
        out = {"title": i["title"][:200], "uploader": i["uploader"][:120], "duration": i["duration"],
               "is_live": i["is_live"], "thumb": thumb}
    if len(_PREVIEWS) > 300:
        _PREVIEWS.pop(next(iter(_PREVIEWS)))
    _PREVIEWS[url] = out
    return out


def save_thumb(job_dir: Path, url: str = "", video: Path = None) -> bool:
    """A small picture for the video list: the link's own thumbnail, or a frame from an uploaded file."""
    import base64
    out = Path(job_dir) / "clips" / "thumb.jpg"
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if url:
            p = _PREVIEWS.get(url.strip()) or preview(url)
            if not p.get("thumb"):
                return False
            out.write_bytes(base64.b64decode(p["thumb"].split(",", 1)[1]))
            return True
        if video:
            d = probe(video).get("duration") or 0
            run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{min(3.0, d / 3):.2f}", "-i", str(video),
                 "-frames:v", "1", "-vf", "scale=480:-2", "-q:v", "4", str(out)])
            return out.is_file()
    except Exception:
        return False
    return False


def cached_audio(job_dir: Path) -> Path | None:
    """The audio a job already downloaded once (audio_src.*), if it is whole.

    Unfinished jobs keep their downloaded audio so retries and restarts reuse it instead of
    fetching a big video's audio again and again (a 24-hour stream is ~1.3 GB). A leftover
    .part from an interrupted download does not count: yt-dlp resumes those itself.
    """
    try:
        p = _biggest(job_dir, "audio_src")
    except RuntimeError:
        return None
    try:
        if p.stat().st_size == 0:
            return None
        if float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                      "-of", "csv=p=0", str(p)]).strip()) <= 0:
            return None
    except Exception:  # noqa: BLE001 - an unreadable cache file is just a cache miss
        return None
    return p


def download_audio(url: str, job_dir: Path, on_progress=None, warp=False) -> Path:
    """Audio only: a few seconds even for long videos, and all the AI needs to pick clips."""
    cached = cached_audio(job_dir)
    if cached is not None:   # this job already fetched its audio once: never fetch it again
        if on_progress:
            on_progress(1.0)
        return cached
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if on_progress and d.get("status") == "downloading" and total:
            on_progress(d.get("downloaded_bytes", 0) / total)

    def work(x):
        with _ydl({"format": "ba[ext=m4a]/ba/worst", "outtmpl": str(job_dir / "audio_src.%(ext)s"),
                   "progress_hooks": [hook], **x}) as ydl:
            ydl.download([url])
    if warp and is_youtube(url):
        with warp_session() as proxy:
            _yt(url, work, proxy=proxy)
    else:
        _yt(url, work)
    return _biggest(job_dir, "audio_src")


# ---------------------------------------------------------------- Cloudflare WARP downloads
# With the WARP option on and enabled by an admin, a YouTube download goes through Cloudflare WARP in proxy mode (a local
# SOCKS5 door, by default 127.0.0.1:40000): only that download uses it -- nothing else on the server
# is routed through the tunnel -- and WARP disconnects as soon as the download ends. Concurrent
# downloads share one connection (refcounted): it disconnects when the last one finishes.
_WARP_LOCK = threading.Lock()
_WARP_COUNT = 0
_WARP_PROXY = None
_WARP_OWNED = False
_WARP_GENERATION = 0       # invalidates leases from a tunnel that died underneath them


def _warp_cli(*args, timeout=60):
    exe = shutil.which("warp-cli")
    if not exe:
        return 1, "warp-cli not found"
    try:
        p = subprocess.run([exe, "--accept-tos", *args], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # noqa: BLE001 - reported to the caller as a failed command
        return 1, str(e)


def _warp_connected(text):
    return "Disconnected" not in (text or "") and re.search(r"\bConnected\b", text or "") is not None


def _warp_status():
    rc, out = _warp_cli("status", timeout=20)
    return out if rc == 0 else ""


def _warp_port(text=""):
    env = os.environ.get("UNKNOWN_CLIPPER_WARP_PROXY_PORT", "").strip()
    if env.isdigit():
        return env
    m = re.search(r"127\.0\.0\.1:(\d{2,5})", text or "")
    return m.group(1) if m else "40000"


def _warp_alive(proxy: str) -> bool:
    """Does something accept connections on the WARP door right now? warp-cli can say Connected while the local
    door is not actually listening yet — or any more — and a download sent to a dead door fails at once."""
    m = re.search(r":(\d+)\s*$", proxy or "")
    if not m:
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(m.group(1))), timeout=2):
            return True
    except OSError:
        return False


def _warp_connect():
    global _WARP_OWNED
    if not shutil.which("warp-cli"):
        raise RuntimeError("Cloudflare WARP isn't installed on this server, so the download can't go "
                           "through WARP. (Install cloudflare-warp to use WARP.)")
    if shutil.which("systemctl"):
        try:
            subprocess.run(["systemctl", "start", "warp-svc"], capture_output=True, timeout=60,
                           creationflags=NO_WINDOW)
        except Exception:  # noqa: BLE001 - the connect below reports it properly if the daemon is down
            pass
    # A tunnel that is already up (left connected by the watchdog or by hand) is used exactly as it is.
    # Touching registration or mode on a healthy tunnel is what knocks it off ("Settings Changed"), and
    # disconnecting first to "take over" did the same. Only a tunnel that is down — or up in some other
    # mode, so its door does not answer — is set to proxy mode and connected.
    _WARP_OWNED = False
    status = _warp_status()
    if _warp_connected(status):
        _, settings = _warp_cli("settings", timeout=20)
        proxy = f"socks5://127.0.0.1:{_warp_port(status + settings)}"
        if _warp_alive(proxy):
            return proxy       # externally owned: never disconnect the admin's tunnel at session end
    _warp_cli("mode", "proxy", timeout=30)
    rc, _ = _warp_cli("connect", timeout=60)
    if rc == 0:
        # From this point the session owns the connection, including the
        # timeout/error path below; otherwise a failed attempt could be left up.
        _WARP_OWNED = True
    deadline = time.time() + 30
    while time.time() < deadline:
        status = _warp_status()
        if _warp_connected(status):
            _, settings = _warp_cli("settings", timeout=20)
            proxy = f"socks5://127.0.0.1:{_warp_port(status + settings)}"
            if _warp_alive(proxy):
                return proxy
        time.sleep(1)
    _warp_disconnect()
    raise RuntimeError("Cloudflare WARP didn't connect, so the download was not started through WARP.")


def _warp_disconnect():
    global _WARP_OWNED
    if _WARP_OWNED:
        _warp_cli("disconnect", timeout=30)
    _WARP_OWNED = False


@contextlib.contextmanager
def warp_session():
    """Share one explicit WARP proxy session between concurrent operations.

    The last lease disconnects only a tunnel this module connected.  A tunnel
    that was already connected by an administrator is left alone.  Generation
    tracking prevents an old lease from disconnecting a replacement tunnel if
    the original one died while downloads were still running.
    """
    global _WARP_COUNT, _WARP_PROXY, _WARP_GENERATION
    if not _warp_usable():
        yield None
        return
    proxy, joined, generation = None, False, _WARP_GENERATION
    with _WARP_LOCK:
        if _WARP_COUNT and _WARP_PROXY and not _warp_alive(_WARP_PROXY):
            # Old leases belong to the dead generation and must not touch the
            # replacement connection when their finally blocks run.
            _WARP_GENERATION += 1
            _WARP_COUNT, _WARP_PROXY = 0, None
            _warp_disconnect()
        if _WARP_COUNT == 0:
            try:
                _WARP_PROXY = _warp_connect()
            except Exception as e:  # noqa: BLE001 - direct operation remains available
                _WARP_PROXY = None
                print(f"WARP unavailable ({e}); continuing without it.", flush=True)
        if _WARP_PROXY:
            _WARP_COUNT += 1
            joined, proxy, generation = True, _WARP_PROXY, _WARP_GENERATION
    try:
        yield proxy
    finally:
        if joined:
            with _WARP_LOCK:
                if generation == _WARP_GENERATION:
                    _WARP_COUNT = max(0, _WARP_COUNT - 1)
                    if _WARP_COUNT == 0:
                        _WARP_COUNT, _WARP_PROXY = 0, None
                        _warp_disconnect()


def download(url: str, job_dir: Path, height=720, warp=False, on_progress=None) -> Path:
    """The whole video. Used for shorter videos, where this is quicker than fetching pieces.
    With warp=True (YouTube links), the download goes through Cloudflare WARP and WARP disconnects
    as soon as it finishes."""
    def run_download(proxy):
        def work(x):
            merged = dict(x)
            if proxy:
                merged["proxy"] = proxy
            opts = {"format": _video_format(height), "merge_output_format": "mp4",
                    "outtmpl": str(job_dir / "source.%(ext)s"), **merged}
            if on_progress:
                def _hook(d, _cb=on_progress):
                    if d.get("status") == "downloading":
                        tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                        if tot:
                            _cb(d.get("downloaded_bytes", 0) / tot)
                opts["progress_hooks"] = [_hook]
            with _ydl(opts) as ydl:
                ydl.download([url])
        _yt(url, work, proxy=proxy)
        return _biggest(job_dir, "source")

    if warp and is_youtube(url):
        with warp_session() as proxy:
            return run_download(proxy)
    return run_download(None)


def _hls_playlist(url: str, height: int, proxy=None) -> tuple:
    """The playlist address for this video and the headers it is meant to be asked for with, or ("", {}) when
    it is not an HLS stream. Twitch VODs are HLS: one init piece plus thousands of ten-second pieces. ffmpeg
    cannot be asked to seek into that from the outside; it starts somewhere else entirely and hands back a
    file with no picture in it."""
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "socket_timeout": 20}
    if proxy:
        opts["proxy"] = proxy
    with _ydl(opts) as ydl:
        data = ydl.extract_info(url, download=False) or {}
        choose = ydl.build_format_selector(_video_format(height))
        try:
            picked = list(choose({"formats": data.get("formats") or []}, data))
        except TypeError:            # this call has changed shape between yt-dlp releases
            picked = list(choose(data))
    best = picked[0] if picked else None
    if not best or "m3u8" not in str(best.get("protocol") or ""):
        return "", {}
    # the headers this service wants its playlist asked with: the same ones yt-dlp would have sent
    headers = {str(k): str(v) for k, v in (best.get("http_headers") or {}).items()}
    return str(best.get("url") or ""), headers


def _http_only(address: str, base: str) -> str:
    """A piece's full address, or "" when ffmpeg must not be sent to it. The playlist comes from outside this
    machine, and ffmpeg opens a file: or data: address named in one as readily as a web address."""
    full = urllib.parse.urljoin(base, address)
    return full if urllib.parse.urlsplit(full).scheme.lower() in ("http", "https") else ""


def _read_playlist(text: str):
    """Every piece in a playlist as (seconds into the video, length, address), plus the init piece if the
    playlist has one. None when this is not the kind of playlist the shortcut below understands."""
    if "#EXT-X-BYTERANGE" in text:
        return None                  # pieces addressed by byte ranges: leave this one to yt-dlp
    pieces, init, at = [], "", 0.0
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    n = 0
    while n < len(lines):
        line = lines[n]
        if line.startswith("#EXT-X-MAP:"):
            found = re.search(r'URI="([^"]+)"', line)
            if found:
                init = found.group(1)
        elif line.startswith("#EXTINF:"):
            try:
                length = float(line.split(":", 1)[1].split(",")[0])
            except ValueError:
                return None
            n += 1
            while n < len(lines) and lines[n].startswith("#"):
                n += 1
            if n < len(lines):
                pieces.append((at, length, lines[n]))
                at += length
        n += 1
    return (pieces, init) if pieces else None


def _small_playlist(m3u8: str, start: float, end: float, where: Path, pad: float = 20.0, headers: dict | None = None):
    """A playlist of only the pieces one clip needs, written to disk. Returns (file, where it really starts),
    or (None, 0) when the playlist is not one this shortcut understands."""
    if urllib.parse.urlsplit(m3u8).scheme.lower() not in ("http", "https"):
        return None, 0.0             # not something ffmpeg is sent to
    try:
        asked = urllib.request.Request(m3u8, headers=headers or {})
        text = urllib.request.urlopen(asked, timeout=30).read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - no playlist read, no shortcut: yt-dlp takes over
        return None, 0.0
    read = _read_playlist(text)
    if not read:
        return None, 0.0
    pieces, init = read
    base = m3u8.split("?")[0].rsplit("/", 1)[0] + "/"
    low, high = max(0.0, start - pad), end + pad
    keep = [piece for piece in pieces if piece[0] + piece[1] > low and piece[0] < high]
    if not keep:
        return None, 0.0
    init_full = _http_only(init, base) if init else ""
    if init and not init_full:
        return None, 0.0             # an init piece ffmpeg must not open: leave this one to yt-dlp
    out = ["#EXTM3U", "#EXT-X-VERSION:6", f"#EXT-X-TARGETDURATION:{max(int(p[1]) for p in keep) + 1}",
           f"#EXT-X-MEDIA-SEQUENCE:{pieces.index(keep[0])}", "#EXT-X-PLAYLIST-TYPE:VOD"]
    if init_full:
        out.append(f'#EXT-X-MAP:URI="{init_full}"')
    for _, length, address in keep:
        full = _http_only(address, base)
        if not full:
            return None, 0.0         # a piece ffmpeg must not open: leave this one to yt-dlp
        out.append(f"#EXTINF:{length:.3f},")
        out.append(full)
    out.append("#EXT-X-ENDLIST")
    where.parent.mkdir(parents=True, exist_ok=True)
    where.write_text("\n".join(out) + "\n", encoding="utf-8")
    return where, keep[0][0]


def _fetch_hls_part(m3u8: str, headers: dict, out_dir: Path, stem: str, start: float, end: float, exact: bool):
    """One stretch of an HLS video, by giving ffmpeg a playlist that holds only that stretch. The seek is made
    inside those few pieces, so the init piece is never lost."""
    small, began = _small_playlist(m3u8, start, end, out_dir / ("_pieces_" + stem + ".m3u8"), headers=headers)
    if not small:
        return None
    target = out_dir / (stem + ".mp4")
    seek, span = max(0.0, start - began), max(0.2, end - start)
    # data: is left out on purpose: every address in this playlist is http or https, and a local playlist
    # must never be able to point ffmpeg at anything else.
    cmd = ["ffmpeg", "-y", "-v", "error", "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
           "-i", str(small), "-ss", f"{seek:.3f}", "-t", f"{span:.3f}"]
    if exact:
        # a cut at exactly the asked second: the picture has to be made again for that
        cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac"]
    else:
        cmd += ["-c", "copy", "-avoid_negative_ts", "make_zero"]
    cmd += ["-f", "mp4", str(target)]
    try:
        run(cmd)
    finally:
        small.unlink(missing_ok=True)
    if not target.is_file() or target.stat().st_size < 4096:
        raise RuntimeError("The video service sent no picture for this part of the video. Try it again, or "
                           "upload the video file and clip that instead.")
    return target


def download_section(url: str, out_dir: Path, stem: str, start: float, end: float, height=720, exact=False, warp=False) -> Path:
    if warp and is_youtube(url):
        with warp_session() as proxy:
            return _download_section_inner(url, out_dir, stem, start, end, height, exact, proxy)
    return _download_section_inner(url, out_dir, stem, start, end, height, exact)


def _download_section_inner(url: str, out_dir: Path, stem: str, start: float, end: float, height=720, exact=False, proxy=None) -> Path:
    """Just one stretch of the video. The cut lands on a keyframe, so find_offset() pins the true start; with
    exact=True the cut is made at exactly `start` instead (slower), for when there is nothing to match against."""
    out_dir.mkdir(parents=True, exist_ok=True)
    # An HLS video, as Twitch VODs are: fetch only the pieces this clip needs. Asking ffmpeg to seek into the
    # whole playlist is what used to come back as a file with no streams in it ("This file has no video track").
    try:
        m3u8, headers = _hls_playlist(url, height, proxy)
    except Exception:  # noqa: BLE001 - not HLS, or the service would not say: the usual way may still work
        m3u8, headers = "", {}
    if m3u8:
        piece = _fetch_hls_part(m3u8, headers, out_dir, stem, start, end, exact)
        if piece is not None:
            return piece
    from yt_dlp.utils import download_range_func
    opts = {"format": _video_format(height), "merge_output_format": "mp4", "outtmpl": str(out_dir / (stem + ".%(ext)s")),
            "download_ranges": download_range_func(None, [(max(0.0, start), end)])}
    if exact:
        opts["force_keyframes_at_cuts"] = True

    # ytdlnis-ported SectionOffsetPP: shift chapters/SponsorBlock onto the cut timeline,
    # so a clipped section keeps the right chapters instead of the whole video's.
    # (Registered on the downloader in work(): current yt-dlp only accepts dicts in the
    # "postprocessors" option, not instances, so passing [SectionOffsetPP()] there crashes.)
    def work(x):
        with _ydl({**opts, **x}) as ydl:
            ydl.add_post_processor(SectionOffsetPP(), "before_dl")
            ydl.download([url])
    _yt(url, work, proxy=proxy)
    return _biggest(out_dir, stem)


def find_offset(full: np.ndarray, part: np.ndarray, expected: float, search=20.0) -> float:
    """Where in the full audio (seconds) a downloaded piece really begins, by matching the sound itself."""
    n = min(len(part), 30 * 16000)
    a0 = max(0, int((expected - search) * 16000))
    hay = full[a0: int((expected + search) * 16000) + n].astype(np.float32)
    needle = part[:n].astype(np.float32)
    if n < 16000 or len(hay) < n or float(np.abs(needle).mean()) < 20:
        return expected  # too short or silent to match: trust the requested time
    size = 1 << (len(hay) + n).bit_length()
    corr = np.fft.irfft(np.fft.rfft(hay, size) * np.conj(np.fft.rfft(needle, size)), size)[: len(hay) - n + 1]
    return (a0 + int(np.argmax(corr))) / 16000


def probe(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    data = json.loads(out)
    v = next((s for s in data["streams"] if s["codec_type"] == "video"), None)
    if not v:
        raise RuntimeError("This file has no video track.")
    if not any(s["codec_type"] == "audio" for s in data["streams"]):
        raise RuntimeError("This file has no audio track, so there is nothing to transcribe.")
    w, h = int(v["width"]), int(v["height"])
    if w * h > 3840 * 2160 or w < 16 or h < 16:
        raise RuntimeError("This video's resolution isn't supported (4K is the largest).")
    rot = str((v.get("side_data_list") or [{}])[0].get("rotation", "0"))
    if rot.lstrip("-") in ("90", "270"):
        w, h = h, w
    return {"width": w, "height": h, "duration": float(data["format"]["duration"])}


def frames(video: Path, n: int = 12) -> list:
    """n small frames spread evenly over a video file, as JPEG bytes (only key frames are read, so this is quick)."""
    import tempfile
    d = max(1.0, probe(video)["duration"])
    with tempfile.TemporaryDirectory() as t:
        run(["ffmpeg", "-y", "-loglevel", "error", "-skip_frame", "nokey", "-i", str(video), "-an",
             "-vf", f"fps={n / d:.6f}:start_time={d / n / 2:.3f},scale=-2:240", "-frames:v", str(n), "-q:v", "4",
             str(Path(t) / "f%02d.jpg")], timeout=90)
        return [f.read_bytes() for f in sorted(Path(t).glob("f*.jpg"))]


def extract_audio(src: Path, wav: Path):
    # first_pts=0 pads any gap before the audio starts, so second 0 of the wav is second 0 of the file
    # -t: never more audio than the longest video allowed, whatever the file claims about itself
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", str(int(config.MAX_VIDEO_HOURS * 3600) + 60),
         "-af", "aresample=async=1:first_pts=0", "-c:a", "pcm_s16le", str(wav)])


def load_audio(wav: Path) -> np.ndarray:
    data, sr = sf.read(str(wav), dtype="int16")
    assert sr == 16000
    return data


LOUDNESS_PIECE = 600       # seconds of audio worked out at a time


def loudness_per_second(audio: np.ndarray) -> np.ndarray:
    """RMS level in dB for each second of audio.

    Worked out ten minutes at a time. All at once, a day-long video needs a table of several gigabytes (one
    float per sample), which most computers cannot find room for; this way it needs about 40 MB, whatever the length."""
    n = len(audio) // 16000
    if n == 0:
        return np.zeros(1, dtype=np.float32)
    out = np.empty(n, dtype=np.float32)
    for a in range(0, n, LOUDNESS_PIECE):
        b = min(n, a + LOUDNESS_PIECE)
        x = audio[a * 16000: b * 16000].reshape(b - a, 16000).astype(np.float32) / 32768.0
        out[a:b] = 20 * np.log10(np.sqrt((x ** 2).mean(axis=1) + 1e-10))
    return out
