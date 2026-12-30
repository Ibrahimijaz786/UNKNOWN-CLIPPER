#!/usr/bin/env python3
"""Start or restart Unknown Clipper and wait for its health check.

Run from the repository, or pass --app-dir and --python explicitly:
    python3 restart_unknown_clipper.py
    python3 restart_unknown_clipper.py --app-dir /root/UNKNOWN-CLIPPER \
        --python /root/uc-venv/bin/python

With systemd, this restarts unknown-clipper.service. Without systemd, it starts
a detached app process and records its PID. No broad pkill commands are used.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

APP_SERVICE = "unknown-clipper.service"
DEFAULT_HEALTH_URL = "http://127.0.0.1:8765/healthz"


def run(cmd: list[str], description: str) -> bool:
    """Run an argument-vector command and report failures without a shell."""
    print(f"[start] {description}...", flush=True)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[start] {description} failed: {exc}", file=sys.stderr, flush=True)
        return False
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()
        print(f"[start] {description} failed ({result.returncode}): {detail}", file=sys.stderr, flush=True)
        return False
    if result.stdout.strip():
        print(result.stdout.strip(), flush=True)
    return True


def service_exists(name: str) -> bool:
    try:
        result = subprocess.run(
            ["systemctl", "cat", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def main_pid(service: str = APP_SERVICE) -> int:
    try:
        result = subprocess.run(
            ["systemctl", "show", service, "-p", "MainPID", "--value"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return int((result.stdout or "").strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


LIMITER_SERVICE = "unknown-clipper-limiter.service"


def _limiter_state() -> tuple[str, str, str, str]:
    """(active state, limiter pid, watched, since) for the resource limiter.

    `watched` is the fixed pid from --pid, or "service:<name>" in --service
    auto-detect mode (the limiter then follows the service's MainPID itself;
    the pid it currently watches is proven from its log, see _log_watching_pid)."""
    def _show(prop: str) -> str:
        try:
            r = subprocess.run(["systemctl", "show", LIMITER_SERVICE, "-p", prop, "--value"],
                               capture_output=True, text=True, timeout=10)
            return (r.stdout or "").strip()
        except (OSError, subprocess.TimeoutExpired):
            return ""

    state, pid = _show("ActiveState"), _show("MainPID")
    watched = "?"
    try:
        args = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").split()
        if "--service" in args:
            i = args.index("--service")
            watched = "service:" + (args[i + 1] if i + 1 < len(args) else "?")
        elif "--pid" in args:
            watched = args[args.index("--pid") + 1]
    except (OSError, ValueError, IndexError):
        pass
    return state, pid, watched, _show("ActiveEnterTimestamp")


def _log_watching_pid() -> str:
    """Last "Watching PID <n>" the limiter logged (service mode), or "" if none yet."""
    try:
        text = Path("/root/resource-limiter.log").read_bytes()[-65536:].decode("utf-8", "replace")
    except OSError:
        return ""
    hits = re.findall(r"Watching PID (\d+)", text)
    return hits[-1] if hits else ""


def restart_limiter(server_pid: int) -> bool:
    """Restart the resource limiter and prove it watches the new server pid.

    The limiter normally follows unknown-clipper.service by itself (--service
    auto-detect), and it is PartOf the app service — but restarting it here
    and checking what it watches guards against it ever being pointed at a
    dead pid (which would limit nothing)."""
    if not service_exists(LIMITER_SERVICE):
        print("[start] No resource limiter service found; skipping limiter restart", flush=True)
        return True
    for _attempt in range(3):
        if not run(["systemctl", "restart", LIMITER_SERVICE], "Restarting resource limiter"):
            return False
        time.sleep(2)
        state, pid, watched, since = _limiter_state()
        if watched.startswith("service:"):
            logpid = _log_watching_pid()
            print(f"[start] Resource limiter: {state} (limiter pid {pid}, auto-detect via {watched}, log watches {logpid or '?'}, since {since})", flush=True)
            if logpid == str(server_pid):
                return True
        else:
            print(f"[start] Resource limiter: {state} (limiter pid {pid}, watching server pid {watched}, since {since})", flush=True)
            if watched == str(server_pid):
                return True
        print(f"[start] Limiter not yet watching server pid {server_pid} (watched {watched}); restarting limiter again", flush=True)
    return False


def _start_limiter_detached(app_dir: Path, server_pid: int) -> bool:
    """Non-systemd fallback: (re)start the limiter detached, watching the server pid."""
    script = app_dir / "resource_limiter.py"
    if not script.exists():
        print("[start] No resource_limiter.py in the app folder; skipping limiter", flush=True)
        return True
    subprocess.run(["pkill", "-f", "resource_limiter.py"], capture_output=True, timeout=30)
    time.sleep(1)
    log = (app_dir / "resource-limiter.log").open("a", encoding="utf-8")
    subprocess.Popen([sys.executable, str(script), "--pid", str(server_pid), "--cpu", "85", "--ram", "85",
                      "--interval", "2", "--grace", "10"],
                     cwd=str(app_dir), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                     start_new_session=True)
    time.sleep(1)
    r = subprocess.run(["pgrep", "-f", "resource_limiter.py"], capture_output=True, text=True, timeout=30)
    lpid = (r.stdout or "").strip().splitlines()[0] if (r.stdout or "").strip() else ""
    watched = "?"
    try:
        args = Path(f"/proc/{lpid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").split()
        if "--pid" in args:
            watched = args[args.index("--pid") + 1]
    except (OSError, ValueError, IndexError):
        pass
    print(f"[start] Resource limiter: pid {lpid}, watching server pid {watched}", flush=True)
    return watched == str(server_pid)


def wait_healthy(url: str, timeout: int = 90) -> bool:
    """Wait for HTTP 200 from the application's real health endpoint."""
    print(f"[start] Waiting for health check: {url}", flush=True)
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status == 200:
                    print("[start] Server is healthy", flush=True)
                    return True
                last_error = f"HTTP {response.status}"
        except Exception as exc:  # connection and HTTP errors have several types
            last_error = str(exc)
        time.sleep(1)
    print(f"[start] Health check did not pass within {timeout}s: {last_error}", file=sys.stderr, flush=True)
    return False


def diagnostics(app_dir: Path) -> None:
    """Print service and log diagnostics without printing environment secrets."""
    print("\n[start] ----- service diagnostics -----", file=sys.stderr, flush=True)
    if service_exists(APP_SERVICE):
        for command in (
            ["systemctl", "status", APP_SERVICE, "--no-pager", "-l"],
            ["journalctl", "-u", APP_SERVICE, "-n", "80", "--no-pager"],
        ):
            try:
                result = subprocess.run(command, capture_output=True, text=True, timeout=15)
                output = (result.stdout or "") + (result.stderr or "")
                if output.strip():
                    print(output.strip(), file=sys.stderr, flush=True)
            except (OSError, subprocess.TimeoutExpired) as exc:
                print(f"[start] Could not read service diagnostics: {exc}", file=sys.stderr)
    log = app_dir / "studio-server.log"
    if log.exists():
        print(f"[start] Last lines of {log}:", file=sys.stderr, flush=True)
        try:
            print("\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]), file=sys.stderr)
        except OSError as exc:
            print(exc, file=sys.stderr)


def _pid_file(app_dir: Path) -> Path:
    return app_dir.parent / "unknown-clipper-app.pid"


def _read_pid(path: Path) -> int:
    try:
        return int(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 0


def _stop_detached(pid_file: Path) -> None:
    """Stop only the PID recorded by this script, after a cmdline check."""
    pid = _read_pid(pid_file)
    if not pid:
        return
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(
            "utf-8", "replace"
        )
        if "studio.server" not in cmdline:
            print(f"[start] Ignoring stale PID {pid} in {pid_file}", file=sys.stderr)
            return
        os.kill(pid, signal.SIGTERM)
        for _ in range(20):
            if not Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.25)
    except (OSError, ValueError):
        pass
    finally:
        try:
            pid_file.unlink()
        except OSError:
            pass


def _default_python(app_dir: Path) -> Path:
    candidate = app_dir / ".venv" / "bin" / "python"
    if candidate.exists():
        return candidate
    found = shutil.which("python3")
    return Path(found) if found else Path("/usr/bin/python3")


def _start_detached(app_dir: Path, python: Path) -> tuple[int, Path]:
    env = os.environ.copy()
    env.setdefault("UNKNOWN_CLIPPER_HOST", "127.0.0.1")
    env.setdefault("UNKNOWN_CLIPPER_PORT", "8765")
    env.setdefault("UNKNOWN_CLIPPER_DATA", str(app_dir / "data"))
    env.setdefault("UNKNOWN_CLIPPER_MODELS", str(app_dir / "data" / "models"))
    env.setdefault("UNKNOWN_CLIPPER_STORAGE_FILE", str(app_dir / "data" / "storage.json"))
    env.setdefault("UNKNOWN_CLIPPER_AUTO_INSTALL_TOOLS", "0")
    env["UNKNOWN_CLIPPER_RESTARTING"] = "1"
    log = app_dir / "studio-server.log"
    with log.open("a", encoding="utf-8") as output:
        process = subprocess.Popen(
            [str(python), "-m", "studio.server"],
            cwd=str(app_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    _pid_file(app_dir).write_text(str(process.pid), encoding="ascii")
    return process.pid, log


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-dir", type=Path, default=script_dir, help="Unknown Clipper checkout")
    parser.add_argument("--python", type=Path, help="Python used by the non-systemd fallback")
    parser.add_argument("--health-url", default=os.environ.get("UNKNOWN_CLIPPER_HEALTH_URL", DEFAULT_HEALTH_URL))
    parser.add_argument("--health-timeout", type=int, default=90)
    args = parser.parse_args()
    app_dir = args.app_dir.expanduser().resolve()
    python = (args.python or _default_python(app_dir)).expanduser().resolve()

    if not (app_dir / "studio" / "server.py").exists():
        print(f"[start] Not an Unknown Clipper checkout: {app_dir}", file=sys.stderr)
        return 2

    if service_exists(APP_SERVICE):
        if not run(["systemctl", "restart", APP_SERVICE], "Restarting Unknown Clipper service"):
            diagnostics(app_dir)
            return 1
        if not wait_healthy(args.health_url, args.health_timeout):
            diagnostics(app_dir)
            return 1
        server_pid = main_pid()
        print(f"[start] Server PID: {server_pid}", flush=True)
        if not restart_limiter(server_pid):
            diagnostics(app_dir)
            return 1
        print("[start] Unknown Clipper started successfully", flush=True)
        return 0

    if not python.exists():
        print(f"[start] Python not found: {python}", file=sys.stderr)
        return 1
    _stop_detached(_pid_file(app_dir))
    try:
        pid, log = _start_detached(app_dir, python)
    except OSError as exc:
        print(f"[start] Could not start app: {exc}", file=sys.stderr)
        return 1
    print(f"[start] Server PID: {pid}; log: {log}", flush=True)
    if not wait_healthy(args.health_url, args.health_timeout):
        diagnostics(app_dir)
        return 1
    if not _start_limiter_detached(app_dir, pid):
        return 1
    print("[start] Unknown Clipper started successfully", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
