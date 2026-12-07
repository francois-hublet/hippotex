"""Two-way sync with Overleaf through its git bridge.

Activated automatically when the project is a git clone whose remote is
``git.overleaf.com``.  Authentication uses an Overleaf *git token* (Account
settings → Git integration), stored in the system keyring (GNOME Keyring /
KWallet) or, if there is none, in ``~/.config/hippotex/overleaf-token``
(mode 600).  The token is handed to git through GIT_ASKPASS, never written
into the repository or its remote URL.

One sync = save → commit local changes → fetch → merge → push.  Changes that
arrive from Overleaf are logged in the hippotex journal as "Overleaf" entries,
attributed to the collaborators who made them.
"""
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlparse

from PySide6.QtCore import QObject, Signal

from . import config
from .history import TRACKED_EXT

KEYRING_SERVICE = "hippotex-overleaf"
TOKEN_FILE = os.path.join(os.path.dirname(config.PATH), "overleaf-token")
ASSET_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".eps", ".pdf", ".tikz", ".csv", ".dat"}


# -- token storage --------------------------------------------------------------
def get_token():
    try:
        import keyring
        t = keyring.get_password(KEYRING_SERVICE, "git")
        if t:
            return t
    except Exception:  # noqa: BLE001 - no usable keyring backend
        pass
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def set_token(token):
    token = token.strip()
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, "git", token)
        if os.path.exists(TOKEN_FILE):
            os.remove(TOKEN_FILE)
        return "keyring"
    except Exception:  # noqa: BLE001
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token)
        return "file"


# -- git helpers ----------------------------------------------------------------
def _git(cwd, *args, env=None, check=False, timeout=120):
    r = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                       timeout=timeout)
    if check and r.returncode != 0:
        raise GitError(" ".join(args[:2]), r.stderr.strip() or r.stdout.strip())
    return r


class GitError(Exception):
    def __init__(self, stage, msg):
        super().__init__(f"{stage}: {msg}")
        self.stage = stage
        self.msg = msg


def detect(root):
    """Info about the Overleaf remote of ``root``, or None."""
    try:
        top = _git(root, "rev-parse", "--show-toplevel", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if top.returncode != 0:
        return None
    top = top.stdout.strip()
    remotes = _git(top, "remote", "-v", timeout=10).stdout
    for line in remotes.splitlines():
        parts = line.split()
        if len(parts) >= 2 and "git.overleaf.com" in parts[1]:
            name, url = parts[0], parts[1]
            branch = _git(top, "rev-parse", "--abbrev-ref", "HEAD", timeout=10).stdout.strip()
            if branch in ("", "HEAD"):
                branch = "master"
            u = urlparse(url) if "://" in url else None
            project_id = (u.path if u else url).rstrip("/").rsplit("/", 1)[-1]
            if project_id.endswith(".git"):
                project_id = project_id[:-4]
            embedded = bool(u and u.password)
            return {"top": top, "remote": name, "url": url, "branch": branch,
                    "project_id": project_id, "embedded_token": embedded,
                    "web": f"https://www.overleaf.com/project/{project_id}"}
    return None


def _askpass_env(token):
    """Environment that makes git authenticate with ``token`` (no prompts)."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        fd, path = tempfile.mkstemp(prefix="hippotex-askpass-", suffix=".sh")
        with os.fdopen(fd, "w") as f:
            f.write('#!/bin/sh\ncase "$1" in\n  Username*) echo git ;;\n'
                    '  *) printf "%s\\n" "$HIPPOTEX_OVERLEAF_TOKEN" ;;\nesac\n')
        os.chmod(path, stat.S_IRWXU)
        env["GIT_ASKPASS"] = path
        env["HIPPOTEX_OVERLEAF_TOKEN"] = token
        # do not let a credential helper store or override the token
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "credential.helper"
        env["GIT_CONFIG_VALUE_0"] = ""
    return env


def _ensure_excluded(top, root):
    """Keep hippotex's private folder out of the Overleaf repository."""
    excl = os.path.join(top, ".git", "info", "exclude")
    rel = os.path.relpath(os.path.join(root, ".hippotex"), top).replace(os.sep, "/")
    line = f"/{rel}/" if rel != "." else "/.hippotex/"
    try:
        os.makedirs(os.path.dirname(excl), exist_ok=True)
        cur = open(excl, encoding="utf-8").read() if os.path.exists(excl) else ""
        if line not in cur.split("\n"):
            with open(excl, "a", encoding="utf-8") as f:
                f.write(("" if cur.endswith("\n") or not cur else "\n") + line + "\n")
    except OSError:
        pass


def run_sync(info, root, token, message, strategy=None):
    """Blocking sync.  strategy: None | 'ours' | 'theirs' | 'markers'.
    Returns a result dict (never raises)."""
    top, remote, branch = info["top"], info["remote"], info["branch"]
    env = _askpass_env(None if info.get("embedded_token") else token)
    res = {"ok": False, "pulled": [], "authors": [], "pushed": False, "committed": False,
           "conflicts": [], "error": None, "auth": False, "offline": False, "markers": False}
    ident = []
    if not _git(top, "config", "user.email", timeout=10).stdout.strip():
        ident = ["-c", "user.name=hippotex", "-c", "user.email=hippotex@users.noreply.overleaf"]
    try:
        _ensure_excluded(top, root)
        # 0. finish a merge the user resolved by hand
        if os.path.exists(os.path.join(top, ".git", "MERGE_HEAD")):
            unresolved = _git(top, "diff", "--name-only", "--diff-filter=U").stdout.split()
            still = [f for f in unresolved
                     if re.search(r"^<<<<<<< ", _read(os.path.join(top, f)), re.M)]
            if still:
                res["conflicts"], res["markers"] = still, True
                res["error"] = "conflict markers left in " + ", ".join(still)
                return res
            _git(top, "add", "-u", check=True)
            _git(top, *ident, "commit", "--no-edit", check=True)
            res["committed"] = True
        # 1. commit local work
        _git(top, "add", "-u", check=True)
        untracked = _git(top, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
        tex_bases = {os.path.splitext(f)[0] for f in _git(top, "ls-files", "*.tex").stdout.split()}
        add = []
        for f in untracked:
            ext = os.path.splitext(f)[1].lower()
            if ext in TRACKED_EXT or (ext in ASSET_EXT and not (
                    ext == ".pdf" and os.path.splitext(f)[0] in tex_bases)):
                add.append(f)
        if add:
            _git(top, "add", "--", *add, check=True)
        if _git(top, "diff", "--cached", "--quiet").returncode == 1:
            _git(top, *ident, "commit", "-m", message, check=True)
            res["committed"] = True
        # 2. fetch
        f = _git(top, "fetch", remote, env=env)
        if f.returncode != 0:
            err = f.stderr.strip()
            res["auth"] = bool(re.search(r"auth|403|401|password|credential", err, re.I))
            res["offline"] = not res["auth"]
            raise GitError("fetch", err)
        upstream = f"{remote}/{branch}"
        has_upstream = _git(top, "rev-parse", "--verify", "-q", upstream).returncode == 0
        behind = int(_git(top, "rev-list", "--count", f"HEAD..{upstream}").stdout.strip() or 0) \
            if has_upstream else 0
        # 3. merge what came from Overleaf
        if behind:
            res["authors"] = sorted(set(_git(top, "log", "--format=%an", f"HEAD..{upstream}")
                                        .stdout.split("\n")) - {""})
            before = _git(top, "rev-parse", "HEAD").stdout.strip()
            args = ["merge", "--no-edit"]
            if strategy in ("ours", "theirs"):
                args += ["-X", strategy]
            m = _git(top, *ident, *args, upstream)
            if m.returncode != 0:
                res["conflicts"] = _git(top, "diff", "--name-only",
                                        "--diff-filter=U").stdout.split()
                if strategy == "markers":
                    res["markers"] = True
                    res["pulled"] = _git(top, "diff", "--name-only", before).stdout.split()
                    res["error"] = "conflicts to resolve"
                    return res
                _git(top, "merge", "--abort")
                res["error"] = "merge needed"
                return res
            res["pulled"] = _git(top, "diff", "--name-only", before, "HEAD").stdout.split()
        # 4. push
        ahead = int(_git(top, "rev-list", "--count", f"{upstream}..HEAD").stdout.strip() or 0) \
            if has_upstream else 1
        if ahead:
            p = _git(top, "push", remote, f"HEAD:{branch}", env=env)
            if p.returncode != 0:
                err = p.stderr.strip()
                res["auth"] = bool(re.search(r"auth|403|401|password|credential", err, re.I))
                raise GitError("push", err)
            res["pushed"] = True
        res["ok"] = True
    except GitError as e:
        res["error"] = str(e)
    except (OSError, subprocess.SubprocessError) as e:
        res["error"] = str(e)
        res["offline"] = True
    finally:
        if env.get("GIT_ASKPASS"):
            try:
                os.remove(env["GIT_ASKPASS"])
            except OSError:
                pass
    return res


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


class OverleafSync(QObject):
    """Owns the periodic sync of one project; results come back on ``done``."""
    done = Signal(object)
    state = Signal(str, str)    # state (idle|syncing|ok|conflict|error|offline|auth), text

    def __init__(self, info, root):
        super().__init__()
        self.info = info
        self.root = root
        self.running = False
        self.last_ok = None
        self.paused = False      # after an unresolved conflict
        self.settings_path = os.path.join(root, ".hippotex", "overleaf.json")
        self.settings = {"auto": True}
        try:
            with open(self.settings_path, encoding="utf-8") as f:
                self.settings.update(json.load(f))
        except (OSError, ValueError):
            pass

    def save_settings(self):
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(self.settings, f, indent=2)

    @property
    def auto(self):
        return self.settings.get("auto", True)

    def has_auth(self):
        return self.info.get("embedded_token") or bool(get_token())

    def start(self, message, strategy=None):
        if self.running:
            return False
        self.running = True
        self.state.emit("syncing", "syncing…")
        token = get_token()

        def work():
            res = run_sync(self.info, self.root, token, message, strategy)
            res["strategy"] = strategy
            self.done.emit(res)

        threading.Thread(target=work, daemon=True).start()
        return True

    def finished(self, res):
        self.running = False
        if res["ok"]:
            self.last_ok = time.time()
            self.paused = False
            self.state.emit("ok", "synced")
        elif res["conflicts"]:
            self.paused = True
            self.state.emit("conflict", "merge needed")
        elif res["auth"]:
            self.state.emit("auth", "token rejected")
        elif res["offline"]:
            self.state.emit("offline", "offline")
        else:
            self.state.emit("error", "sync failed")
