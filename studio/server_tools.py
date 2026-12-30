"""Admin-managed ClamAV and Cloudflare WARP settings for one deployment.

The setting is stored beside the app's other server data, not in a user's
account settings.  Installing/removing packages and changing system services
always requires root (or passwordless sudo); the web process never receives a
command from the browser.
"""
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

from . import config, ensure_tools

TOOLS = {
    "warp": {
        "name": "Cloudflare WARP",
        "description": "Route YouTube downloads through Cloudflare WARP when enabled.",
    },
    "clamav": {
        "name": "ClamAV",
        "description": "Virus-scan uploads. The built-in file and video checks always stay on.",
    },
}
_DEFAULT_ENABLED = {"warp": True, "clamav": True}
_state_lock = threading.RLock()
_action_lock = threading.Lock()
_busy = set()


class ToolError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _state_file() -> Path:
    return config.DATA_DIR / "server-tools.json"


def _read_state() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = {}
    for tool, default in _DEFAULT_ENABLED.items():
        value = data.get(tool, {})
        if isinstance(value, dict):
            value = value.get("enabled", default)
        out[tool] = value if isinstance(value, bool) else default
    return out


def _write_enabled(tool: str, enabled: bool) -> None:
    if tool not in TOOLS:
        raise ToolError(400, "Unknown server tool.")
    with _state_lock:
        state = _read_state()
        state[tool] = bool(enabled)
        path = _state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps({k: {"enabled": v} for k, v in state.items()}, indent=1), encoding="utf-8")
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(path)


def warp_enabled() -> bool:
    """Whether the app may use WARP.  The binary and connection are checked separately."""
    return _read_state()["warp"]


def clam_enabled() -> bool:
    """Whether uploads should be virus-scanned when ClamAV is installed."""
    return _read_state()["clamav"]


def _warp_version() -> str:
    if not ensure_tools.warp_present():
        return ""
    rc, out = ensure_tools._run(["warp-cli", "--version"], timeout=20)
    if rc:
        return ""
    match = re.search(r"warp-cli\s+([^\s]+)", out, re.I)
    return match.group(1) if match else out.splitlines()[0][:80] if out else ""


def _warp_info(sudo=None) -> dict:
    """Only booleans and a service name are returned; never return account or license details."""
    if not ensure_tools.warp_present():
        return {"registered": False, "connected": False, "service": "not-installed"}
    if sudo is None:
        sudo = ensure_tools._sudo() or []
    rc, out = ensure_tools._run([*sudo, "warp-cli", "--accept-tos", "status"], timeout=20)
    connected = rc == 0 and re.search(r"Status update:\s*Connected\b", out or "", re.I) is not None
    reg_rc, reg_out = ensure_tools._run([*sudo, "warp-cli", "--accept-tos", "registration", "show"], timeout=20)
    registered = reg_rc == 0 and "Account type:" in (reg_out or "")
    svc_rc, svc_out = ensure_tools._run([*sudo, "systemctl", "is-active", "warp-svc"], timeout=20)
    service = "active" if svc_rc == 0 and (svc_out or "").strip() == "active" else "inactive"
    return {"registered": registered, "connected": connected, "service": service}


def status() -> dict:
    """A safe, JSON-friendly snapshot for the admin Tools page."""
    state = _read_state()
    warp_installed = ensure_tools.warp_present()
    warp = _warp_info() if warp_installed else {"registered": False, "connected": False, "service": "not-installed"}
    clam_installed = bool(ensure_tools.clam_exe())
    if not warp_installed:
        warp_message = "Not installed"
    elif not state["warp"]:
        warp_message = "Disabled"
    elif warp["service"] != "active":
        warp_message = "Installed, but its service is stopped"
    elif not warp["registered"]:
        warp_message = "Registration required on the server"
    elif not warp["connected"]:
        warp_message = "Installed, but not connected"
    else:
        warp_message = "Connected through the local proxy"
    if not clam_installed:
        clam_message = "Not installed"
    elif not state["clamav"]:
        clam_message = "Virus scanning disabled"
    else:
        clam_message = "Virus scanning enabled"
    return {"tools": {
        "warp": {
            "id": "warp", **TOOLS["warp"], "installed": warp_installed,
            "enabled": state["warp"], "active": bool(warp_installed and state["warp"] and warp["connected"]),
            "registered": warp["registered"], "connected": warp["connected"], "service": warp["service"],
            "version": _warp_version(), "busy": "warp" in _busy, "message": warp_message,
        },
        "clamav": {
            "id": "clamav", **TOOLS["clamav"], "installed": clam_installed,
            "enabled": state["clamav"], "active": bool(clam_installed and state["clamav"]),
            "version": ensure_tools.clam_version() if clam_installed else "", "busy": "clamav" in _busy,
            "message": clam_message,
        },
    }}


def _sudo_for_system() -> list:
    if not sys.platform.startswith("linux"):
        raise ToolError(400, "Server-tool changes are supported on Linux only.")
    sudo = ensure_tools._sudo()
    if sudo is None:
        raise ToolError(403, "Root or passwordless sudo is required to change server tools.")
    return sudo


def _apt_for_system() -> list:
    if not shutil.which("apt-get"):
        raise ToolError(400, "This server does not use apt; install or remove the tool with its system package manager.")
    return _sudo_for_system()


def _warp_command(sudo: list, *args: str, timeout: int = 60) -> tuple:
    return ensure_tools._run([*sudo, "warp-cli", "--accept-tos", *args], timeout=timeout)


def _warp_wait_daemon(sudo: list) -> None:
    """systemctl returns before warp-svc is ready to answer warp-cli."""
    for _ in range(30):
        _, out = ensure_tools._run([*sudo, "warp-cli", "--accept-tos", "status"], timeout=10)
        if "Status update:" in (out or ""):
            return
        time.sleep(1)
    raise ToolError(500, "WARP's system service did not become ready. Check the server log.")


def _warp_on() -> None:
    sudo = _sudo_for_system()
    rc, _ = ensure_tools._run([*sudo, "systemctl", "enable", "--now", "warp-svc"], timeout=60)
    if rc:
        raise ToolError(500, "WARP could not start its system service.")
    _warp_wait_daemon(sudo)
    rc, out = _warp_command(sudo, "proxy", "port", "40000", timeout=30)
    if rc:
        raise ToolError(500, "WARP could not configure its local proxy port.")
    rc, out = _warp_command(sudo, "mode", "proxy", timeout=30)
    if rc:
        raise ToolError(400, "WARP could not enter proxy mode. Registration may be required; run warp-cli registration new on the server.")
    rc, out = _warp_command(sudo, "connect", timeout=60)
    if rc:
        raise ToolError(400, "WARP could not connect. Registration may be required; run warp-cli registration new on the server.")
    # A successful connect command can still be followed by a short startup
    # delay.  Give the daemon a little time before reporting the result.
    for _ in range(15):
        if _warp_info(sudo)["connected"]:
            return
        time.sleep(1)
    raise ToolError(400, "WARP did not become connected. Check its registration and server logs.")


def _warp_off() -> None:
    if not ensure_tools.warp_present():
        return
    try:
        sudo = _sudo_for_system()
    except ToolError:
        return
    _warp_command(sudo, "disconnect", timeout=30)
    ensure_tools._run([*sudo, "systemctl", "disable", "--now", "warp-svc"], timeout=60)


def _clam_off() -> None:
    try:
        sudo = ensure_tools._sudo()
    except Exception:
        sudo = None
    if sudo is not None and shutil.which("systemctl"):
        ensure_tools._run([*sudo, "systemctl", "disable", "--now", "clamav-daemon", "clamav-daemon.socket", "clamav-freshclam"], timeout=60)


def _set_enabled(tool: str, enabled: bool) -> str:
    if tool == "warp":
        if enabled:
            if not ensure_tools.warp_present():
                raise ToolError(400, "Install Cloudflare WARP first.")
            try:
                _warp_on()
            except Exception:
                # Do not leave the saved setting on when the daemon did not
                # become usable; stop any partially started service as well.
                _write_enabled(tool, False)
                _warp_off()
                raise
            _write_enabled(tool, True)
            return "Cloudflare WARP is on."
        # Disable app use first, so a service-command problem cannot leave the
        # downloader using a tool the admin asked to turn off.
        _write_enabled(tool, False)
        _warp_off()
        return "Cloudflare WARP is off; YouTube downloads use the normal connection."
    if tool == "clamav":
        if enabled and not ensure_tools.clam_exe():
            raise ToolError(400, "Install ClamAV first.")
        _write_enabled(tool, enabled)
        if not enabled:
            _clam_off()
        return "ClamAV virus scanning is on." if enabled else "ClamAV virus scanning is off; built-in file checks remain on."
    raise ToolError(400, "Unknown server tool.")


def _install(tool: str) -> str:
    sudo = _apt_for_system()
    if tool == "warp":
        if not ensure_tools._ensure_warp(sudo):
            raise ToolError(500, "Cloudflare WARP could not be installed. Check the server package logs.")
        # A fresh WARP installation needs registration before it can connect.
        # Leave it off if that step is not possible, rather than claiming it is on.
        _write_enabled(tool, False)
        try:
            _set_enabled(tool, True)
            return "Cloudflare WARP was installed and turned on."
        except ToolError as exc:
            return f"Cloudflare WARP was installed, but it is off: {exc}"
    if tool == "clamav":
        if not ensure_tools._ensure_clam(sudo):
            raise ToolError(500, "ClamAV could not be installed. Check the server package logs.")
        _write_enabled(tool, True)
        return "ClamAV was installed and virus scanning is on."
    raise ToolError(400, "Unknown server tool.")


def _remove(tool: str, confirm: bool) -> str:
    if confirm is not True:
        raise ToolError(400, "Confirm that you want to remove this server tool.")
    _write_enabled(tool, False)
    if tool == "warp":
        _warp_off()
        if not ensure_tools.warp_present():
            return "Cloudflare WARP is off and is not installed."
        sudo = _apt_for_system()
        rc, _ = ensure_tools._apt(sudo, "remove", "-y", "cloudflare-warp", timeout=900)
        if rc or ensure_tools.warp_present():
            raise ToolError(500, "Cloudflare WARP is off, but its package could not be removed.")
        return "Cloudflare WARP was removed and is off."
    if tool == "clamav":
        _clam_off()
        if not ensure_tools.clam_exe():
            return "ClamAV is off and is not installed."
        sudo = _apt_for_system()
        # freshclam is a separate package name on some Ubuntu releases.  Try
        # the complete set first, then the core scanner packages if necessary.
        rc, _ = ensure_tools._apt(sudo, "remove", "-y", "clamav", "clamav-freshclam", "clamdscan", "freshclam", timeout=900)
        if rc:
            rc, _ = ensure_tools._apt(sudo, "remove", "-y", "clamav", "clamav-freshclam", "clamdscan", timeout=900)
        if rc or ensure_tools.clam_exe():
            raise ToolError(500, "ClamAV is off, but its package could not be removed.")
        return "ClamAV was removed and virus scanning is off."
    raise ToolError(400, "Unknown server tool.")


def perform_action(tool: str, action: str, enabled=None, confirm: bool = False) -> dict:
    """Validate and perform one fixed admin action; no browser-supplied command runs."""
    if not isinstance(tool, str) or tool not in TOOLS:
        raise ToolError(400, "Unknown server tool.")
    if not isinstance(action, str) or action not in {"set", "install", "remove"}:
        raise ToolError(400, "Unknown server-tool action.")
    if action == "set" and not isinstance(enabled, bool):
        raise ToolError(400, "Choose whether the tool should be on or off.")
    if not _action_lock.acquire(blocking=False):
        raise ToolError(409, "Another server-tool change is already running. Try again when it finishes.")
    _busy.add(tool)
    notice = ""
    try:
        if action == "set":
            notice = _set_enabled(tool, enabled)
        elif action == "install":
            notice = _install(tool)
        else:
            notice = _remove(tool, confirm)
    except ToolError:
        raise
    except Exception:
        # Do not return package-manager output (which can contain paths or
        # account details) to the browser.  The server log retains the failure.
        import traceback
        traceback.print_exc()
        raise ToolError(500, f"{TOOLS[tool]['name']} could not be changed. Check the server log.")
    finally:
        _busy.discard(tool)
        _action_lock.release()
    return {"ok": True, "notice": notice, "status": status()}
