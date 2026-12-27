#!/usr/bin/env python3
"""Job queue + live status in Cloudflare KV -- the no-PAT path.

The Render front-end tracks/pushes {mode, chat_id, file_id} here; the
scheduled GitHub Actions run (cron */5 in render.yml) claims the
oldest job and executes it, posting stage/progress/heartbeat updates
back. The bot polls the job record to render a live indicator
(queued countdown / running progress / stale heartbeat = off).
No GitHub PAT needed: auth is the Telegram bot token, already a repo
secret and a Render env var.
"""
import token_store


def track(mode, chat_id, file_id=""):
    """Create a status record for an instantly-dispatched job -> id."""
    data = token_store._call("POST", "/queue/track", {
        "mode": str(mode), "chat_id": str(chat_id),
        "file_id": str(file_id or "")})
    return str(data.get("id") or "")


def push(mode, chat_id, file_id="", job_id=""):
    """Queue for the scheduled run -> job id ('' on failure)."""
    data = token_store._call("POST", "/queue/push", {
        "mode": str(mode), "chat_id": str(chat_id),
        "file_id": str(file_id or ""), "id": str(job_id or "")})
    return str(data.get("id") or "") if data.get("ok") else ""


def claim():
    """Oldest queued job dict, or None when the queue is empty."""
    data = token_store._call("POST", "/queue/claim", {})
    if data.get("empty"):
        return None
    return data.get("job")


def update(job_id, stage=None, status=None, progress=None, total=None,
           eta_seconds=None, note=None, chat_id=""):
    """Heartbeat/progress from the Actions runner. Best-effort."""
    if not job_id:
        return False
    payload = {"id": str(job_id), "chat_id": str(chat_id or "")}
    for key, value in (("stage", stage), ("status", status),
                       ("progress", progress), ("total", total),
                       ("eta_seconds", eta_seconds), ("note", note)):
        if value is not None:
            payload[key] = value
    try:
        return bool(token_store._call(
            "POST", "/queue/update", payload).get("ok"))
    except Exception:
        return False


def job_status(job_id="", chat_id=""):
    """{'job': {...}|None, 'pending': n, 'now': ms, 'next_cron_at': ms}"""
    query = ("?id=" + str(job_id)) if job_id else \
        ("?chat_id=" + str(chat_id))
    return token_store._call("GET", "/queue/job" + query)


def pending():
    try:
        return int(token_store._call("GET", "/queue/status")
                   .get("pending", 0))
    except Exception:
        return -1
