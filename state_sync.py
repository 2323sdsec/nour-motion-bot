#!/usr/bin/env python3
"""Encrypted Vids/Flow session persistence for ephemeral Actions runners.

Profile dirs are tarred (caches excluded), encrypted with Fernet
(STATE_KEY secret, owner-set in GitHub Actions secrets), split into
<20MiB chunks and stored in the existing Cloudflare KV namespace via
the Worker /state endpoints (X-Proxy-Key auth). Nothing plaintext --
and no secret value -- ever appears in the public repo or its logs.

Usage (inside Actions):
  python state_sync.py save   # after login / generation
  python state_sync.py load   # before login / generation
Env: LOGIN_WORKER_URL, LOGIN_PROXY_KEY, STATE_KEY
"""
import base64
import io
import os
import sys
import tarfile
import urllib.request

DIRS = ["vids-home/profile", "vids-home/.signed-in", "gflow-home"]
SKIP = ("Cache", "Code Cache", "GPUCache", "ShaderCache", "Crashpad")
CHUNK = 18 * 1024 * 1024


def _fernet():
    from cryptography.fernet import Fernet
    # STATE_KEY if set; otherwise derive from the bot token, which
    # already exists as a repo secret -- no extra secret to add.
    key = (os.environ.get("STATE_KEY", "").strip()
           or os.environ["TELEGRAM_BOT_TOKEN"].strip())
    if len(key) != 44:  # accept any passphrase, derive a Fernet key
        import hashlib
        key = base64.urlsafe_b64encode(
            hashlib.sha256(key.encode()).digest()).decode()
    return Fernet(key.encode())


def _call(method, path, data=None):
    base = (os.environ.get("LOGIN_WORKER_URL", "").strip().rstrip("/")
            or "https://nour-motion-proxy.fsnoufh40.workers.dev")
    headers = {}
    if os.environ.get("LOGIN_PROXY_KEY", "").strip():
        headers["X-Proxy-Key"] = os.environ["LOGIN_PROXY_KEY"].strip()
    if os.environ.get("TELEGRAM_BOT_TOKEN", "").strip():
        headers["X-Bot-Token"] = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    req = urllib.request.Request(
        base + path, data=data, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def save():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for d in DIRS:
            if os.path.isdir(d):
                tar.add(d, arcname=d,
                        filter=lambda i: None if any(s in i.name for s in SKIP) else i)
    blob = _fernet().encrypt(buf.getvalue())
    chunks = [blob[i:i + CHUNK] for i in range(0, len(blob), CHUNK)] or [b""]
    for i, chunk in enumerate(chunks):
        _call("PUT", f"/state/session/{i}", chunk)
    _call("PUT", "/state/session/count", str(len(chunks)).encode())
    print(f"session saved: {len(blob)} bytes in {len(chunks)} chunk(s)")


def load():
    try:
        count = int(_call("GET", "/state/session/count").decode() or 0)
    except Exception:
        count = 0
    if not count:
        print("no saved session yet")
        return
    blob = b"".join(_call("GET", f"/state/session/{i}") for i in range(count))
    raw = _fernet().decrypt(blob)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tar:
        tar.extractall(".")  # paths are our own DIRS only
    print(f"session restored: {len(raw)} bytes")


if __name__ == "__main__":
    {"save": save, "load": load}[sys.argv[1]]()
