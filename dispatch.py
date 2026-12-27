#!/usr/bin/env python3
"""Dispatch heavy work to GitHub Actions from the Render front-end bot.

Uses the EXISTING render.yml workflow (no new workflow file needed):
the mode is encoded in the map_url input, e.g. "vids-login://",
"vids-gen://<job_id>", "render://<file_id>". actions_render.py branches
on that prefix. GH_DISPATCH_TOKEN is a fine-grained PAT limited to
Actions: write on 2323sdsec/nour-motion-bot, set by the owner in
Render env vars only -- never in code or chat.
"""
import json
import os
import urllib.request

REPO = os.environ.get("GH_REPO", "2323sdsec/nour-motion-bot")


def dispatch(mode, chat_id="", file_id=""):
    token = os.environ.get("GH_DISPATCH_TOKEN", "").strip()
    if not token:
        return False, "GH_DISPATCH_TOKEN غير مضبوط"
    url = (f"https://api.github.com/repos/{REPO}"
           "/actions/workflows/render.yml/dispatches")
    payload = {"ref": "main", "inputs": {
        "file_id": str(file_id), "chat_id": str(chat_id),
        "map_url": mode}}
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status in (201, 204), f"HTTP {resp.status}"
    except Exception as exc:  # never log the token
        return False, str(exc)[:200]
