#!/usr/bin/env python3
"""Dispatch heavy work to GitHub Actions from the Render front-end bot.

Uses the EXISTING render.yml workflow (no new workflow file needed):
the mode is encoded in the map_url input, e.g. "vids-login://",
"vids-gen://<job_id>", "render://<file_id>". actions_render.py branches
on that prefix.

Token: the owner adds it hidden inside Telegram (حسابي ← إضافة التوكن);
it is kept encrypted in Cloudflare KV (token_store.py). The
GH_DISPATCH_TOKEN env var remains a fallback. Either way whitespace is
stripped -- a phone paste with newlines inside the PAT used to break
the Authorization header and leak the value into the error message.
Errors returned here never contain the token.
"""
import json
import os
import urllib.error
import urllib.request

import job_queue
import token_store

REPO = os.environ.get("GH_REPO", "2323sdsec/nour-motion-bot")


def dispatch(mode, chat_id="", file_id=""):
    token = token_store.resolve_token()
    if not token:
        return False, "التوكن غير مضبوط"
    url = (f"https://api.github.com/repos/{REPO}"
           "/actions/workflows/render.yml/dispatches")
    payload = {"ref": "main", "inputs": {
        "file_id": str(file_id), "chat_id": str(chat_id),
        "map_url": mode}}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (compatible; NourMotionBot/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status in (201, 204), f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        if exc.code != 403:
            return False, f"GitHub رفض الطلب (HTTP {exc.code})"
    except Exception:
        return False, "تعذّر الوصول إلى GitHub"
    # workflow_dispatch needs Actions:write; repository_dispatch needs
    # Contents:write instead. A PAT may hold either one, so try the
    # other door before falling back to the scheduled queue.
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/dispatches",
        data=json.dumps({"event_type": "render-map", "client_payload": {
            "file_id": str(file_id), "chat_id": str(chat_id),
            "map_url": mode}}).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "User-Agent": "Mozilla/5.0 (compatible; NourMotionBot/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status in (201, 204), f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"GitHub رفض الطلب (HTTP {exc.code})"
    except Exception:
        return False, "تعذّر الوصول إلى GitHub"


def dispatch_or_queue(mode, chat_id="", file_id=""):
    """Instant dispatch when a working PAT exists; otherwise queue the
    job in KV for the scheduled Actions run.
    Returns (ok, queued, note, job_id) -- job_id feeds the live status
    indicator either way. Works with NO PAT at all (max ~5 min wait)."""
    job_id = ""
    try:
        job_id = job_queue.track(mode, chat_id, file_id)
    except Exception:
        pass
    # Encode the job id in the mode so the runner can post progress.
    ok, note = dispatch(mode + job_id if job_id else mode,
                        chat_id, file_id)
    if ok:
        return True, False, note, job_id
    try:
        queued_id = job_queue.push(mode, chat_id, file_id, job_id)
        if queued_id:
            return True, True, "queued", queued_id
    except Exception:
        pass
    if job_id:
        job_queue.update(job_id, status="failed", stage="failed",
                         note=note, chat_id=chat_id)
    return False, False, note, job_id
