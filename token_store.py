#!/usr/bin/env python3
"""Hidden GitHub dispatch token, added by the owner inside Telegram.

The owner pastes the PAT in the bot chat; bot.py deletes that message
immediately and hands the value here. It is stored only in the existing
Cloudflare Worker KV, AES-GCM encrypted with a key derived from the
Telegram bot token (see cloudflare-worker.js /gh-token), so it survives
Render spin-downs/restarts without living in Render env vars, the public
repo, or any log. The Worker only releases it to a caller presenting
the bot token (or the proxy key) -- i.e. this bot itself.

Resolution order for dispatch: token saved from Telegram first (newest,
owner-entered), then GH_DISPATCH_TOKEN env var as fallback. Both are
whitespace-stripped: a PAT pasted from a phone often arrives with
newlines inside it, which used to break the Authorization header.
"""
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

# The owner's existing Worker. The URL alone grants nothing: every
# endpoint requires the proxy key, a login session token, or the bot
# token. LOGIN_WORKER_URL overrides it.
DEFAULT_WORKER_URL = "https://nour-motion-proxy.fsnoufh40.workers.dev"

_TOKEN_RE = re.compile(r"(github_pat_[A-Za-z0-9_]{20,}|ghp_[A-Za-z0-9]{20,})")

_cache = {"token": "", "owner": None, "at": 0.0}
_CACHE_TTL = 300


def clean_token(text):
    """Extract a PAT from pasted text, removing all whitespace/newlines."""
    if not text:
        return ""
    squashed = re.sub(r"\s+", "", str(text))
    m = _TOKEN_RE.search(squashed)
    return m.group(1) if m else ""


def looks_like_token(text):
    return bool(clean_token(text))


def _worker_url():
    return (os.environ.get("LOGIN_WORKER_URL", "").strip().rstrip("/")
            or DEFAULT_WORKER_URL)


def _auth_headers():
    headers = {"Content-Type": "application/json",
               "User-Agent": "Mozilla/5.0 (compatible; NourMotionBot/1.0)"}
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if bot_token:
        headers["X-Bot-Token"] = bot_token
    proxy_key = os.environ.get("LOGIN_PROXY_KEY", "").strip()
    if proxy_key:
        headers["X-Proxy-Key"] = proxy_key
    return headers


def _call(method, path, payload=None, timeout=20):
    """curl transport (urllib is unreliable through some egress proxies);
    auth headers go in a 600 temp config, never on argv."""
    data = json.dumps(payload).encode() if payload is not None else None
    fd, cfg = tempfile.mkstemp(prefix="token-store-", suffix=".cfg")
    try:
        os.chmod(cfg, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for name, value in _auth_headers().items():
                esc = str(value).replace("\\", "\\\\").replace('"', '\\"')
                fh.write(f'header = "{name}: {esc}"\n')
        cmd = ["curl", "-sS", "--max-time", str(timeout), "-K", cfg,
               "-X", method, "-w", "\n%{http_code}"]
        if data is not None:
            cmd += ["--data-binary", "@-"]
        cmd.append(_worker_url() + path)
        proc = subprocess.run(cmd, input=data, capture_output=True,
                              timeout=timeout + 15)
        out = proc.stdout.decode("utf-8", "replace")
        body, _, code = out.rpartition("\n")
        if proc.returncode != 0 or not code.startswith("2"):
            raise RuntimeError(f"worker HTTP {code or proc.returncode}")
        return json.loads(body) if body else {}
    finally:
        try:
            os.unlink(cfg)
        except OSError:
            pass


def status(force=False):
    """{'set': bool, 'owner': chat_id|None} -- never returns the token."""
    if not force and time.time() - _cache["at"] < _CACHE_TTL \
            and _cache["owner"] is not None:
        return {"set": bool(_cache["token"]), "owner": _cache["owner"]}
    try:
        data = _call("GET", "/gh-token/status")
        _cache["owner"] = data.get("owner")
        if not data.get("set"):
            _cache["token"] = ""
        _cache["at"] = time.time()
        return {"set": bool(data.get("set")), "owner": data.get("owner")}
    except Exception:
        return {"set": bool(_cache["token"]), "owner": _cache["owner"]}


def save(chat_id, token):
    """Store the token encrypted in KV, claimed by this chat. Raises on failure."""
    token = clean_token(token)
    if not token:
        raise ValueError("bad token format")
    _call("POST", "/gh-token", {"action": "save", "owner": str(chat_id), "token": token})
    _cache.update(token=token, owner=str(chat_id), at=time.time())


def delete(chat_id):
    _call("POST", "/gh-token", {"action": "delete", "owner": str(chat_id)})
    _cache.update(token="", owner=None, at=time.time())


def stored_token():
    if _cache["token"] and time.time() - _cache["at"] < _CACHE_TTL:
        return _cache["token"]
    try:
        data = _call("GET", "/gh-token")
        token = clean_token(data.get("token", ""))
        _cache.update(token=token, owner=data.get("owner"), at=time.time())
        return token
    except Exception:
        return _cache["token"]


def resolve_token():
    """Telegram-saved token first, cleaned env var as fallback."""
    return stored_token() or clean_token(
        os.environ.get("GH_DISPATCH_TOKEN", ""))


def verify_with_github(token, repo):
    """True only if the token can actually dispatch the workflow.

    A GET on the workflow proves nothing on a public repo (it succeeds
    with any token), which once let a permission-less PAT be saved as
    "valid" while every dispatch 403'd. Instead POST a dispatch with a
    deliberately nonexistent ref: GitHub checks permission first, so
    403 = missing Actions:write, while 422 (bad ref) = permission OK.
    Nothing runs, nothing is spent. Never logs the token.
    """
    token = clean_token(token)
    if not token:
        return False, 0
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}"
        "/actions/workflows/render.yml/dispatches",
        data=json.dumps({"ref": "verify-only-nonexistent-ref"}).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (compatible; NourMotionBot/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status in (201, 204), resp.status
    except urllib.error.HTTPError as exc:
        return exc.code == 422, exc.code
    except Exception:
        return False, 0
