#!/usr/bin/env python3
"""Job queue in Cloudflare KV -- the no-PAT path.

The Render front-end pushes {mode, chat_id, file_id} here; the
scheduled GitHub Actions run (cron */5 in render.yml) claims the
oldest job and executes it. No GitHub PAT is needed at all: auth is
the Telegram bot token, which already exists as a repo secret and a
Render env var. A valid PAT, when present, still gives instant
dispatch; the queue is the automatic fallback (max ~5 min wait).
"""
import token_store


def push(mode, chat_id, file_id=""):
    data = token_store._call("POST", "/queue/push", {
        "mode": str(mode), "chat_id": str(chat_id),
        "file_id": str(file_id or "")})
    return bool(data.get("ok"))


def claim():
    """Oldest queued job dict, or None when the queue is empty."""
    data = token_store._call("POST", "/queue/claim", {})
    if data.get("empty"):
        return None
    return data.get("job")


def pending():
    try:
        return int(token_store._call("GET", "/queue/status")
                   .get("pending", 0))
    except Exception:
        return -1
