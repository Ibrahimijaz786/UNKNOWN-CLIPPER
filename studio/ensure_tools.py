"""Optional Linux server tools: ClamAV (1.5.5) and Cloudflare WARP.

Installation is opt-in. Set UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=1 to check on startup and download whatever
is missing with apt — ClamAV pinned to 1.5.5 first, falling back to the distro's version where 1.5.5 is not
offered, and Cloudflare WARP from Cloudflare's own apt repository. The default (unset or 0) never downloads
server tools. When enabled, nothing blocks startup: uploads and downloads keep working with the built-in
checks while installation runs, and a failure is only logged here.

It needs root (or passwordless sudo), apt and network access. It does nothing on Windows/macOS or on a system
without apt-get. `install-tools.sh` in the repo root does the same steps by hand. Once installed the tools stay
installed, so later enabled starts only check and move on. ClamAV itself is not left running: uploads use the
standalone `clamscan` binary for that one file and it exits straight after (the admin's own uploads skip even
that — see `_malware_check` in server.py).
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CLAM_WANT = "1.5.5"
_LOCK_STALE = 3600        # a lock younger than this means a download is already running


def _log(msg):
    print(f"  [tools] {msg}", flush=True)


def _run(cmd, timeout=900, input_bytes=None):
    """(returncode, combined output). Never raises."""
    try:
        r = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
        return r.returncode, ((r.stdout or b"") + (r.stderr or b"")).decode("utf-8", "replace").strip()
    except Exception as e:  # noqa: BLE001 - reported by the caller, never fatal
        return 1, str(e)


def _curl(url):
    """The bytes at a URL, or None. Only used for Cloudflare's WARP signing key."""
    try:
        r = subprocess.run(["curl", "-fsSL", url], capture_output=True, timeout=120)
        return r.stdout if r.returncode == 0 and r.stdout else None
    except Exception:  # noqa: BLE001
        return None


def _sudo():
    """[] as root, ["sudo", "-n"] with passwordless sudo, else None (cannot install anything)."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    if shutil.which("sudo") and _run(["sudo", "-n", "true"], timeout=15)[0] == 0:
        return ["sudo", "-n"]
    return None


def _apt(sudo, *args, timeout=900):
    return _run([*sudo, "apt-get", *args], timeout=timeout)


def _write_file(sudo, path, content: bytes) -> bool:
    if sudo:
        return _run([*sudo, "tee", path], input_bytes=content, timeout=60)[0] == 0
    try:
        Path(path).write_bytes(content)
        return True
    except OSError:
        return False


def clam_exe():
    return shutil.which("clamdscan") or shutil.which("clamscan")


def clam_version() -> str:
    """The installed ClamAV version ("1.5.5"), or "" when ClamAV is not there."""
    exe = clam_exe()
    if not exe:
        return ""
    _, out = _run([exe, "--version"], timeout=20)
    m = re.search(r"(\d+\.\d+\.\d+)", out.splitlines()[0] if out else "")
    return m.group(1) if m else ""


def warp_present() -> bool:
    return bool(shutil.which("warp-cli"))


def _codename() -> str:
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VERSION_CODENAME="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


def _ensure_clam(sudo) -> bool:
    v = clam_version()
    if v.startswith(CLAM_WANT):
        _log(f"ClamAV {v} already installed.")
        return True
    if v:
        _log(f"ClamAV {v} is installed; Unknown Clipper wants {CLAM_WANT} and will try to move to it.")
    pinned = [f"clamav={CLAM_WANT}*", f"clamav-freshclam={CLAM_WANT}*", f"clamdscan={CLAM_WANT}*"]
    rc, _ = _apt(sudo, "install", "-y", *pinned)
    if rc != 0 or not clam_version().startswith(CLAM_WANT):
        _log("ClamAV 1.5.5 packages were not offered here; installing the distro's ClamAV instead.")
        _apt(sudo, "install", "-y", "clamav", "freshclam", "clamdscan")
    if not clam_exe():
        _log("ClamAV could not be installed; uploads still get the built-in video checks (see _malware_check).")
        return False
    _log(f"ClamAV {clam_version() or '?'} installed.")
    if shutil.which("systemctl"):   # no ClamAV daemon stays running: standalone clamscan runs per upload, then closes
        _run([*sudo, "systemctl", "disable", "--now", "clamav-daemon", "clamav-daemon.socket"], timeout=180)
        _run([*sudo, "systemctl", "disable", "--now", "clamav-freshclam"], timeout=180)
    if shutil.which("freshclam") and not (Path("/var/lib/clamav/main.cvd").exists() or Path("/var/lib/clamav/main.cld").exists()):
        _log("Downloading ClamAV virus signatures (one time, in the background)...")
        _run([*sudo, "freshclam", "--stdout"], timeout=1800)
    return True


def _ensure_warp(sudo) -> bool:
    if warp_present():
        _, out = _run(["warp-cli", "--version"], timeout=20)
        _log(f"Cloudflare WARP already installed ({out.splitlines()[0] if out else 'warp-cli'}).")
        return True
    code = _codename()
    if not code:
        _log("Could not tell this distro's codename; WARP was not installed.")
        return False
    if not shutil.which("curl") or not shutil.which("gpg"):
        _apt(sudo, "install", "-y", "curl", "gnupg")
    keyring = "/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg"
    key = _curl("https://pkg.cloudflareclient.com/pubkey.gpg")
    if key is None or _run([*sudo, "gpg", "--batch", "--yes", "--dearmor", "-o", keyring], input_bytes=key, timeout=120)[0] != 0:
        _log("Cloudflare's WARP signing key could not be installed; WARP was not installed.")
        return False
    src = f"deb [signed-by={keyring}] https://pkg.cloudflareclient.com/ {code} main\n"
    if not _write_file(sudo, "/etc/apt/sources.list.d/cloudflare-warp.list", src.encode()):
        _log("Cloudflare's WARP apt source could not be written; WARP was not installed.")
        return False
    _apt(sudo, "update", timeout=600)
    _apt(sudo, "install", "-y", "cloudflare-warp")
    _log(f"Cloudflare WARP installed: {warp_present()}. Admins can enable or disable it in Admin → Server tools.")
    return warp_present()


def auto_install_enabled() -> bool:
    """Only an explicit 1 opts in; an unset or blank variable is safe for containers and lightweight installs."""
    return os.environ.get("UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS", "0").strip() == "1"


def ensure_all():
    """Download missing server tools only when explicitly enabled; never raises or blocks the server."""
    try:
        if not auto_install_enabled():
            _log("Auto-install is off (set UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS=1 to enable); no tools will be downloaded.")
            return
        if not sys.platform.startswith("linux"):
            _log("ClamAV/WARP auto-install is for Linux servers; skipping here.")
            return
        if not shutil.which("apt-get"):
            _log("No apt-get on this server; ClamAV/WARP auto-install skipped.")
            return
        sudo = _sudo()
        if sudo is None:
            _log("Root or passwordless sudo is needed to download ClamAV/WARP; skipping (run install-tools.sh as root).")
            return
        lock = Path(tempfile.gettempdir()) / "unknown-clipper-tools.lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() - lock.stat().st_mtime < _LOCK_STALE:
                _log("A ClamAV/WARP download is already running; leaving it to finish.")
                return
            lock.unlink(missing_ok=True)
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            if clam_version().startswith(CLAM_WANT) and warp_present():
                _log(f"ClamAV {CLAM_WANT} and Cloudflare WARP are already installed.")
                if shutil.which("systemctl"):   # keep it that way: no ClamAV daemon stays running between uploads
                    _run([*sudo, "systemctl", "disable", "--now", "clamav-daemon", "clamav-daemon.socket"], timeout=180)
                    _run([*sudo, "systemctl", "disable", "--now", "clamav-freshclam"], timeout=180)
                return
            _apt(sudo, "update", timeout=600)
            _ensure_clam(sudo)
            _ensure_warp(sudo)
            _log(f"Server tools ready: ClamAV {clam_version() or 'missing'}, WARP {'installed' if warp_present() else 'missing'}.")
        finally:
            lock.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 - tool downloads must never take the server down
        _log(f"Server tool auto-install stopped: {e}")


def start_background():
    """Start the optional check/download thread only when installation was explicitly enabled."""
    if not auto_install_enabled():
        return
    threading.Thread(target=ensure_all, daemon=True, name="ensure-tools").start()
