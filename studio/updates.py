"""Is there a newer Unknown Clipper? Compares the version running here with the latest on GitHub, once a minute.

The version here is the git commit this folder was on when Unknown Clipper started (read straight from .git, no git
program needed). Each minute, in the background, Unknown Clipper asks GitHub which commit the project is on now: one small
request to the same address `git` itself uses, which has no hourly allowance to run out of. Only when that commit
changes does it ask GitHub's API what was added, to show the list. Nothing about this computer or its users is
sent. The owner sees a notice in the dashboard within a minute or two, with no restart.

    UNKNOWN_CLIPPER_UPDATE_REPO     where to look (default: the project's own repository; a fork points at itself)
    UNKNOWN_CLIPPER_UPDATE_BRANCH   which branch (default: main)
    UNKNOWN_CLIPPER_UPDATE_CHECK=0  never look

The owner can also update from **Admin → Updates** (**Update now**), or switch on **Update automatically** (off by default).
Updating is `git pull`, then the requirements if they changed, then Unknown Clipper starts itself again. It only happens while
nothing is recording or making clips, and if the new version can't start, the old one is put back."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

from . import config

REPO = (config.env("UNKNOWN_CLIPPER_UPDATE_REPO") or "Ibrahimijaz786/UNKNOWN-CLIPPER").strip().strip("/")
BRANCH = (config.env("UNKNOWN_CLIPPER_UPDATE_BRANCH") or "main").strip()
ON = config.env("UNKNOWN_CLIPPER_UPDATE_CHECK", "1") != "0" and bool(re.fullmatch(r"[\w.\-]+/[\w.\-]+", REPO))
EVERY = 60
UA = {"User-Agent": "Unknown Clipper-update-check"}
_state = {"checked": 0.0, "result": None, "seen": "", "notes": None, "top": "", "reachable": False, "tried": False}
_lock = threading.Lock()
_started = False


def current() -> str:
    """The commit this folder is on now, or "" when it was not installed with git (a downloaded zip, for example)."""
    g = config.ROOT / ".git"
    try:
        if g.is_file():                      # a worktree or submodule: .git points somewhere else
            g = (config.ROOT / g.read_text(encoding="utf-8").split(":", 1)[1].strip()).resolve()
        head = (g / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40}", head) else ""
        ref = head.split(":", 1)[1].strip()
        places = [g]
        if (g / "commondir").is_file():      # a worktree keeps its branches in the main repository's folder
            places.append((g / (g / "commondir").read_text(encoding="utf-8").strip()).resolve())
        for d in places:
            f = d / ref
            if f.is_file():
                return f.read_text(encoding="utf-8").strip()
            packed = d / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        return parts[0]
    except (OSError, IndexError):
        pass
    return ""


RUNNING = current()       # the code in memory: what Unknown Clipper is actually running until it is restarted


def newest() -> str:
    """The commit the project is on right now, from the address git itself asks. "" if it cannot be told."""
    r = httpx.get(f"https://github.com/{REPO}.git/info/refs", params={"service": "git-upload-pack"}, headers=UA, timeout=15)
    if r.status_code != 200:
        return ""                            # a private repository, or GitHub is having a moment
    m = re.search(rb"([0-9a-f]{40}) refs/heads/" + re.escape(BRANCH).encode() + rb"[\x00\n]", r.content)
    return m.group(1).decode() if m else ""


def _what_changed(here: str):
    """(how many commits newer, their first lines, newest first), or None if GitHub's API will not say right now."""
    r = httpx.get(f"https://api.github.com/repos/{REPO}/compare/{here}...{BRANCH}", timeout=20,
                  headers={"Accept": "application/vnd.github+json", **UA})
    if r.status_code != 200:
        return None
    d = r.json()
    notes = []
    for c in reversed(d.get("commits") or []):
        msg = str((c.get("commit") or {}).get("message") or "").strip().splitlines()
        notes.append({"sha": str(c.get("sha") or "")[:7], "title": (msg[0] if msg else "")[:140],
                      "date": str(((c.get("commit") or {}).get("committer") or {}).get("date") or "")[:10]})
    return int(d.get("ahead_by") or 0), notes[:20]


def check(force: bool = False):
    """Look once. Returns what the dashboard should say, or None when this copy is up to date (or it cannot be told)."""
    if not ON:
        return None
    with _lock:
        now = time.time()
        if not force and now - _state["checked"] < EVERY:
            return _state["result"]
        _state["checked"] = now
        here, on_disk = RUNNING, current()
        try:
            top = newest() if here else ""
        except Exception:  # noqa: BLE001 - offline: what was known stays, and it is asked again in a minute
            _state.update(tried=True, reachable=False)
            return _state["result"]
        _state["tried"] = True
        if not top:
            _state["reachable"] = False   # GitHub could not be asked: keep what was known, and say so (see state())
            return _state["result"]
        _state.update(reachable=True, top=top)
        if top == here:
            _state.update(result=None, seen=top)
            return None
        if top == _last_upstream():
            _state.update(result=None, seen=top)   # hand-made changes kept on top of exactly this version: nothing new to fetch
            return None
        if top != _state["seen"] or _state["notes"] is None:      # a commit not seen before: ask what it brought, once
            _state["seen"] = top
            try:
                _state["notes"] = _what_changed(here)
            except Exception:  # noqa: BLE001
                _state["notes"] = None
        got = _state["notes"]
        if got and got[0] == 0:
            _state["result"] = None          # this copy has its own newer commits: nothing to fetch
            return None
        _state["result"] = {"current": here[:7], "latest": top[:7], "behind": got[0] if got else None,
                            "notes": got[1] if got else [], "url": f"https://github.com/{REPO}/commits/{BRANCH}",
                            # the new files are already in the folder (git pull was run): only a restart is left
                            "restart": on_disk == top}
        return _state["result"]


def latest():
    """For the pages: what the last look found. Never waits on GitHub."""
    return _state["result"] if ON else None


# ---------------------------------------------------------------- updating from the dashboard
_inst = {"doing": "", "error": "", "failed": "", "restart": False, "note": "", "uptodate": False, "upstream": ""}  # step, error, failed target, restart/outcome, last upstream installed
_idle = lambda: True                                 # noqa: E731 - set by the server: is nothing recording or being made?
_inst_lock = threading.Lock()


def _settings_file():
    return config.DATA_DIR / "update.json"


def _outcome_file():
    return config.DATA_DIR / "update_outcome.json"


def _save_outcome():
    """Remember how an update turned out, in a file: the restart replaces this process, so memory alone would
    forget the outcome (for example where the hand-made changes were backed up) before the page can show it."""
    try:
        version = _git("rev-parse", "HEAD", timeout=30)     # the version about to run (after any merge-back)
    except Exception:  # noqa: BLE001
        version = RUNNING
    try:
        _outcome_file().write_text(json.dumps({"note": _inst.get("note", ""), "version": version,
                                                "upstream": _inst.get("upstream", ""), "at": time.time()}), encoding="utf-8")
    except OSError:
        pass


def _clear_outcome():
    try:
        _outcome_file().unlink()
    except OSError:
        pass


def _last_upstream() -> str:
    """The upstream commit the last update installed, if it was remembered. A copy that kept hand-made changes
    on top of it has a HEAD GitHub has never seen, so the compare check alone would claim an update forever;
    this is how check() knows the content is already exactly that version."""
    try:
        d = json.loads(_outcome_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(d.get("upstream") or "") if isinstance(d, dict) else ""


def _saved_outcome() -> dict:
    """The last update's outcome, while it is still about this running version and still fresh."""
    try:
        d = json.loads(_outcome_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if isinstance(d, dict) and d.get("version") == RUNNING and time.time() - float(d.get("at") or 0) < 3600:
        return d
    return {}


def auto_on() -> bool:
    try:
        return bool(json.loads(_settings_file().read_text(encoding="utf-8")).get("auto"))
    except (OSError, ValueError, AttributeError):
        return False


def set_auto(on: bool):
    _settings_file().write_text(json.dumps({"auto": bool(on)}), encoding="utf-8")
    if on:
        threading.Thread(target=_act_now, daemon=True).start()      # an update already waiting is installed now


def _act_now():
    try:
        found = check(force=True)
        if found and not _inst["doing"] and can_install()[0]:
            install()
    except Exception:  # noqa: BLE001 - the once-a-minute check tries again
        pass


# ---- "Unknown Clipper was updated": the version that last ran is remembered, so a new one is noticed however it got here
_updated = {}


def note_version(used_before: bool):
    """Called once at start. `used_before`: this copy already has someone's work, so no record means it was updated
    from a version that kept none."""
    if not RUNNING:
        return
    f = config.DATA_DIR / "version.json"
    try:
        had = json.loads(f.read_text(encoding="utf-8"))
        had = had if isinstance(had, dict) else {}
    except (OSError, ValueError):
        had = {}
    if had.get("version") != RUNNING:
        had = {"version": RUNNING, "updated": time.time() if had.get("version") or used_before else 0}
        try:
            f.write_text(json.dumps(had), encoding="utf-8")
        except OSError:
            pass
    _updated.clear()
    if had.get("updated") and time.time() - had["updated"] < 7 * 86400:
        _updated.update(version=RUNNING[:7], at=had["updated"])


def updated():
    if not _updated:
        return None
    shown = dict(_updated)
    shown["version"] = display_version()   # people see the release version (1.4), not the commit
    return shown


def _git_out(*args, timeout=300) -> str:
    """git's standard output exactly as printed (not stripped: porcelain status lines start with a meaningful space)."""
    r = subprocess.run(["git", *args], cwd=config.ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0",
                       "GIT_AUTHOR_NAME": "Unknown Clipper", "GIT_AUTHOR_EMAIL": "updates@unknown-clipper.local",
                       "GIT_COMMITTER_NAME": "Unknown Clipper", "GIT_COMMITTER_EMAIL": "updates@unknown-clipper.local",
                       "GIT_EDITOR": "true"})
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-300:] or "git failed")
    return r.stdout


def _git(*args, timeout=300) -> str:
    return _git_out(*args, timeout=timeout).strip()


def can_install():
    """(can this copy update itself, and if not, why in plain words)."""
    if not ON:
        return False, "Update checks are switched off on this copy."
    if Path("/.dockerenv").exists():
        return False, "This copy runs in Docker, so it is updated from outside Unknown Clipper, not from this page."
    if not current() or not shutil.which("git"):
        return False, "This copy wasn't installed with git, so it can't update itself from this page. Download the new version from GitHub instead."
    try:
        if _git("rev-parse", "--abbrev-ref", "HEAD", timeout=30) != BRANCH:
            return False, f"This folder is on another branch than {BRANCH}, so it is left alone."
        # Files changed by hand no longer block the update: _preserve_local() backs them up and commits them to a
        # preserved/<date> branch before the pull, then _merge_back() puts them back on the new version.
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return False, "git didn't answer in the Unknown Clipper folder."
    return True, ""


STEPS = (("Getting ready", 8), ("Waiting", 12), ("Backing up", 18), ("Downloading", 30), ("Installing", 55), ("Putting", 68), ("Checking", 75), ("Restarting", 90))


def display_version() -> str:
    """The release version shown to a person: the VERSION file (1.4), not the commit hash this copy runs.
    Update detection still compares commit hashes internally; this is only the displayed version."""
    try:
        v = (config.ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        v = ""
    return v or (RUNNING or "")[:7]


def state() -> dict:
    ok, why = can_install()
    note = _inst.get("note", "")
    if not note and not _inst["doing"] and not _inst["error"]:
        note = _saved_outcome().get("note", "")     # fresh memory after an update's restart: the file remembers
    return {"can": ok, "why": why, "auto": auto_on(), "doing": _inst["doing"], "error": _inst["error"],
            "restart": _inst["restart"], "note": note, "uptodate": bool(_inst.get("uptodate")),
            "percent": next((n for start, n in STEPS if _inst["doing"].startswith(start)), 0),
            "version": display_version(),
            # What the last look actually established, so the page never claims "up to date" on no evidence:
            # tried/reachable say whether GitHub could be asked at all, latest_known is the newest commit it saw.
            "latest_known": str(_state.get("top") or "")[:7], "reachable": bool(_state.get("reachable")),
            "tried": bool(_state.get("tried"))}


def _starts_ok():
    """Does the new code at least load? Tried in a separate process with an empty, throwaway data folder."""
    with tempfile.TemporaryDirectory(prefix="pc-update-", ignore_cleanup_errors=True) as d:
        r = subprocess.run([sys.executable, "-c", "import studio.server"], cwd=config.ROOT, capture_output=True, text=True,
                           timeout=180, env={**os.environ, "UNKNOWN_CLIPPER_DATA": d, "UNKNOWN_CLIPPER_UPDATE_CHECK": "0", "DATABASE_URL": ""})
    if r.returncode != 0:
        raise RuntimeError("The new version did not start, so the one you had was kept.")


def _abort_merge():
    """Best-effort: leave no half-merged tree behind (a no-op when no merge is in progress)."""
    try:
        _git("merge", "--abort", timeout=60)
    except Exception:  # noqa: BLE001
        pass


def _changed_files() -> list:
    """Tracked files changed by hand in this folder. Untracked files are left alone, and data/, keys and
    settings never appear here: .gitignore keeps them out of git, so an update can never touch them."""
    out = []
    for line in _git_out("status", "--porcelain", "--untracked-files=no", timeout=60).splitlines():
        p = line[3:].strip() if len(line) > 3 else ""
        if " -> " in p:                             # a rename: keep the new name
            p = p.split(" -> ", 1)[1].strip()
        p = p.strip('"')                            # git quotes paths with odd characters
        if p:
            out.append(p)
    return out


def _stamp() -> str:
    """A folder/branch stamp unique to this update, even when two updates run within the same second."""
    return time.strftime("%Y%m%d_%H%M%S") + f"_{int((time.time() % 1) * 1000):03d}"


def _preserve_local() -> str:
    """Hand-made changes are committed to a preserved/<date> branch and copied to backups/<date>_preupdate/,
    then the folder is put back to the last downloaded version so the pull can run. Returns the branch name, or
    (branch, backup folder) -- both "" when nothing was changed by hand. Nothing is thrown away: the branch
    and the backup folder keep the changes."""
    if not _changed_files():
        return "", ""
    _inst["doing"] = "Backing up your changed files"
    ts = _stamp()
    branch = f"preserved/{ts}"
    dest = config.ROOT / "backups" / f"{ts}_preupdate"
    dest.mkdir(parents=True, exist_ok=True)
    for rel in _changed_files():
        src = config.ROOT / rel
        if src.is_file():
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    (dest / "status.txt").write_text(_git("status", "--porcelain", "--untracked-files=no", timeout=60) + "\n", encoding="utf-8")
    try:
        (dest / "changes.diff").write_text(_git("diff", "HEAD", timeout=120), encoding="utf-8")
    except (RuntimeError, OSError):
        pass                                        # the copied files and the branch already hold the changes
    _git("checkout", "-b", branch, timeout=60)
    _git("add", "-u", timeout=60)
    _git("-c", "user.name=Unknown Clipper", "-c", "user.email=updates@unknown-clipper.local", "commit",
         "--quiet", "-m", f"Local changes preserved before the {ts} update (kept safe, nothing lost)")
    _git("checkout", BRANCH, timeout=60)
    _git("reset", "--hard", "HEAD", timeout=60)
    _inst["note"] = f"Your changed files were backed up to backups/{ts}_preupdate before updating, just in case."
    return branch, str(dest)


def _merge_back(branch: str) -> bool:
    """Put the preserved hand-made changes back on top of the new version. True when they are back in place
    (or there were none). On a conflict the merge is aborted and the new version stands alone; the changes stay
    safe on the preserved branch and in the backup folder, and the pop-up says where they are."""
    if not branch:
        return True
    _inst["doing"] = "Putting your changed files back"
    r = subprocess.run(["git", "merge", "--no-edit", branch], cwd=config.ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true",
                            "GIT_AUTHOR_NAME": "Unknown Clipper", "GIT_AUTHOR_EMAIL": "updates@unknown-clipper.local",
                            "GIT_COMMITTER_NAME": "Unknown Clipper", "GIT_COMMITTER_EMAIL": "updates@unknown-clipper.local"})
    if r.returncode != 0:
        _abort_merge()
        _inst["note"] = ("Your changed files could not be put back on their own, so the new version was installed without them. "
                         f"They are saved in the backup folder from before the update and on the {branch} branch.")
        return False
    _inst["note"] = (_inst.get("note", "") + " They are back in place.").strip()
    return True


def _clear_untracked_collisions(old: str, dest: str):
    """Files the new version adds that this folder already has, untracked, would stop the pull ("would be
    overwritten by merge"). Identical ones are dropped (the pull brings the same content); different ones are
    moved into the backup folder's untracked/ corner first, so nothing is lost and the pull can proceed."""
    try:
        _git("fetch", "--quiet", timeout=600)
        added = _git("diff", "--name-only", "--diff-filter=A", old, f"origin/{BRANCH}", timeout=120).splitlines()
    except Exception:  # noqa: BLE001 - offline or alike: the pull itself will say what is wrong
        return
    for rel in (r.strip() for r in added):
        if not rel:
            continue
        p = config.ROOT / rel
        if not p.is_file() or _git("ls-files", "--", rel, timeout=30):
            continue                                # not here, or tracked (hand-made tracked changes are _preserve_local's job, already done)
        r = subprocess.run(["git", "show", f"origin/{BRANCH}:{rel}"], cwd=config.ROOT, capture_output=True, timeout=120)
        if r.returncode != 0:
            continue
        if p.read_bytes() == r.stdout:
            p.unlink()                              # the pull brings exactly this content back
            continue
        _inst["doing"] = "Backing up your changed files"
        if not dest:                                # no tracked changes were preserved: this folder is the backup
            dest = str(config.ROOT / "backups" / f"{_stamp()}_preupdate")
        keep = Path(dest) / "untracked" / rel
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(keep))
        _inst["note"] = (_inst.get("note", "") + f" {rel} was already in the folder with different content, so it was saved in the backup folder and the new version's file was installed.").strip()


def _download():
    """Fetch the new version and what it needs. Puts the old one back if anything fails. True when something changed."""
    old = _git("rev-parse", "HEAD", timeout=30)
    branch, dest = _preserve_local()
    _inst["doing"] = "Downloading the new version"
    try:
        _clear_untracked_collisions(old, dest)
        _git("pull", "--no-rebase", "--quiet", timeout=600)   # an explicit merge (not --ff-only): a copy that kept its changed files has diverged, and must be able to update again next time
    except Exception:
        _abort_merge()
        _merge_back(branch)                         # put the hand-made changes back before giving up
        raise
    new = _git("rev-parse", "HEAD", timeout=30)
    upstream_sha = _git("rev-parse", "origin/" + BRANCH, timeout=30)   # after a merge-pull HEAD is a local merge commit: upstream is origin's own sha
    _inst["upstream"] = upstream_sha
    if new == old and not branch:
        return new != RUNNING                       # already downloaded earlier: only a restart is left
    try:
        if new != old and _git("diff", "--name-only", old, upstream_sha, "--", "requirements.txt", timeout=60):
            _inst["doing"] = "Installing what it needs"
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-r", "requirements.txt"], cwd=config.ROOT,
                               capture_output=True, text=True, timeout=1800)
            if r.returncode != 0:
                raise RuntimeError("Installing the requirements failed: " + (r.stderr or "").strip()[-200:])
        if branch and _merge_back(branch):
            try:
                if _git("rev-parse", "HEAD^{tree}", timeout=30) == _git("rev-parse", upstream_sha + "^{tree}", timeout=30):
                    _git("reset", "--hard", upstream_sha, timeout=60)   # the hand-made changes were identical to the new version: stay exactly on it, so the next check sees "up to date", not a phantom update
            except Exception:  # noqa: BLE001 - staying on the merge commit is fine too
                pass
        _inst["doing"] = "Checking the new version"
        _starts_ok()
    except Exception:
        _abort_merge()
        _git("reset", "--keep", old)                # back to the version that works; the preserved branch still holds any hand-made changes
        raise
    return new != RUNNING


def _restart():
    """Start Unknown Clipper again, with the same Python, and end this one."""
    if config.env("UNKNOWN_CLIPPER_AUTO_RELOAD") == "1":
        return                                      # it restarts itself when the files change
    args = [sys.executable, "-m", "studio.server"]
    env = {**os.environ, "UNKNOWN_CLIPPER_RESTARTING": "1"}
    if os.name != "nt":
        os.chdir(config.ROOT)
        os.execve(sys.executable, args, env)
    import ctypes
    seen = bool(ctypes.windll.kernel32.GetConsoleWindow()) and bool(sys.stdout and sys.stdout.isatty())
    subprocess.Popen(args, cwd=config.ROOT, env=env,
                     creationflags=subprocess.CREATE_NEW_CONSOLE if seen else subprocess.CREATE_NO_WINDOW)
    os._exit(0)


def _install_locked():
    """Run one update while the caller holds ``_inst_lock``.

    The lock is claimed before a background worker is started.  That makes a
    double-click, the automatic updater and a manual update compete for one
    worker instead of leaving a second worker with a stuck progress label.
    """
    target = (_state["result"] or {}).get("latest", "")
    try:
        _inst.update(error="", doing="Getting ready", restart=False, note="", uptodate=False, upstream="")
        _clear_outcome()
        ok, why = can_install()
        if not ok:
            raise RuntimeError(why)
        while not _idle():
            _inst["doing"] = "Waiting for recordings and videos to finish"
            time.sleep(15)
        if _download():
            _inst["doing"] = "Restarting Unknown Clipper"
            while not _idle():
                time.sleep(10)
            time.sleep(2)
            _inst["restart"] = True
            _save_outcome()
            _restart()
        else:
            _inst["uptodate"] = True                # downloaded already: the running code is the latest
        # With auto-reload, _restart() returns after asking the reloader to
        # restart.  Otherwise a successful exec never returns to this process.
        _inst["doing"] = ""
    except Exception as e:  # noqa: BLE001 - the admin page must see the reason, in plain words where possible
        msg = " ".join(str(e).split())
        if msg.lower().startswith(("error:", "fatal:")):
            msg = msg.split(":", 1)[1].strip()
        _inst.update(doing="", error=msg[:300], failed=target, restart=False)


def _install_worker():
    try:
        _install_locked()
    finally:
        # ``install_soon`` acquires the lock before creating this thread.
        # Python's primitive Lock may be released by this different thread.
        _inst_lock.release()


def install():
    """Run an update synchronously; return False if another one owns the lock."""
    if not _inst_lock.acquire(blocking=False):
        return False
    try:
        _install_locked()
    finally:
        _inst_lock.release()
    return True


def install_soon():
    """Queue one update and return whether a worker was started.

    Claiming the lock here, rather than inside the new thread, closes the race
    where two requests both set ``doing`` and then one thread returns without
    clearing it.  The HTTP route can therefore report a real busy state.
    """
    if _inst["doing"] or not _inst_lock.acquire(blocking=False):
        return False
    _inst.update(error="", doing="Getting ready", restart=False, note="", uptodate=False, upstream="")
    _clear_outcome()
    try:
        threading.Thread(target=_install_worker, daemon=True).start()
    except Exception:
        _inst_lock.release()
        _inst.update(doing="", error="Could not start the update worker.", restart=False)
        raise
    return True


def start(idle=None):
    """Look every minute, in the background, for as long as Unknown Clipper runs; update by itself if the owner asked for that."""
    global _started, _idle
    if idle:
        _idle = idle
    if not ON or _started:
        return
    _started = True

    def loop():
        while True:
            try:
                found = check()
                if found and auto_on() and found["latest"] != _inst["failed"] and not _inst["doing"] and _idle() and can_install()[0]:
                    install()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True).start()
