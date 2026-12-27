#!/usr/bin/env python3
"""Local MCP server (stdio, JSON-RPC 2.0) for the Arabic motion bot.

Exposes the bot's Flow / Gemini / Google Vids queue to any MCP client
(Claude Code, Cursor, ...). No password, no token, no publishing:
generation itself still happens in the owner's signed-in Google session
(Flow/Vids have no API the bot can call); this server queues jobs with
per-scene prompts + panel references, reports status/balances, and
assembles finished clips exactly like the Telegram bot watcher does.

Run:  python3 mcp_server.py        (stdio transport)
"""
import base64
import json
import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
os.chdir(BASE)

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "arabic-motion-bot", "version": "1.0.0"}

# Balances last verified in the owner's signed-in session 2026-12-27.
# They change with use; re-check in the tool before generating.
ACCOUNT_STATUS = {
    "account": "one Google account (Pro), no rotation, no password held",
    "tools": {
        "flow": {"name": "Flow", "plan": "Pro",
                 "balance_last_verified": "8 credits, resets 11 Jan 18:52",
                 "verified_at": "2026-12-27",
                 "generation": "signed-in browser session; no public API"},
        "gemini": {"name": "Gemini",
                   "balance_last_verified": "per-plan daily limit; "
                                            "API key connected for map "
                                            "understanding only",
                   "verified_at": "2026-12-27",
                   "generation": "signed-in browser session / API key"},
        "vids": {"name": "Google Vids", "model": "Omni", "resolution": "720p",
                 "balance_last_verified": "487 seconds remaining "
                                          "(497 seen, 10 used for scene 1)",
                 "verified_at": "2026-12-27",
                 "generation": "signed-in browser session (desktop view); "
                               "no public API"},
    },
    "note": "Balances are last-verified snapshots, not live. "
            "No secrets are stored or returned by this server.",
}


def _bridge():
    import vids_bridge
    return vids_bridge


def _job_view(job):
    bridge = _bridge()
    view = {k: job.get(k) for k in
            ("job_id", "chat_id", "brand", "scenes", "status", "tool",
             "created_at", "updated_at", "estimated_seconds", "output",
             "missing", "error") if job.get(k) is not None}
    root = job.get("_dir") or bridge.job_dir(job["job_id"])
    clips = bridge.inbox_clips({**job, "_dir": root})
    view["clips_received"] = sorted(clips)
    view["clips_missing"] = [i for i in range(1, int(job.get("scenes") or 0) + 1)
                             if i not in clips]
    view["job_dir"] = root
    view["inbox"] = os.path.join(root, "inbox")
    view["prompts_file"] = os.path.join(root, "prompts.txt")
    return view


def _all_jobs():
    bridge = _bridge()
    return bridge.list_jobs(statuses=("queued", "generating", "assembling",
                                       "done", "failed"))


def _find_job(job_id):
    for job in _all_jobs():
        if job.get("job_id") == job_id:
            return job
    return None


def _submit_map(args, tool=None):
    """Extract a storyboard/map and queue it for one generation tool."""
    tool = tool or args.get("tool") or "vids"
    if tool not in ("flow", "gemini", "vids"):
        raise ValueError("tool must be one of: flow, gemini, vids")
    map_path = args.get("map_path") or ""
    if args.get("map_base64"):
        ext = (args.get("map_ext") or ".jpg").lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            raise ValueError("map_ext must be .jpg/.jpeg/.png/.webp")
        os.makedirs(os.path.join(BASE, "scenarios", "inbox"), exist_ok=True)
        map_path = os.path.join(
            BASE, "scenarios", "inbox",
            f"mcp-{int(time.time())}{ext}")
        with open(map_path, "wb") as fh:
            fh.write(base64.b64decode(args["map_base64"]))
    if not map_path or not os.path.isfile(map_path):
        raise ValueError("map_path must point to an existing local image, "
                         "or pass map_base64")
    chat_id = args.get("chat_id") or 0

    from ingest import save_scenario
    from map_extract import _extract_map_ocr
    try:
        info = _extract_map_ocr(map_path)
    except Exception:
        info = {"brand": "علامتي", "pack": "coffee", "scenes": 6,
                "headlines": [], "code": "", "site": "", "palette": None,
                "durations": [], "duration": None, "frames": None}
    scenario = save_scenario(
        map_path, info.get("brand", "علامتي"), info.get("pack", "coffee"),
        info.get("code", ""), info.get("site", ""),
        info.get("headlines", []), scenes=info.get("scenes"),
        palette=info.get("palette"), durations=info.get("durations"),
        duration=info.get("duration"), frames=info.get("frames"),
        scene_elements=info.get("scene_elements"),
        scene_captions=info.get("scene_captions"),
        price=info.get("price", ""), cta=info.get("cta", ""),
        scene_images=info.get("scene_images"),
        bg_color=info.get("bg_color"), scene_bgs=info.get("scene_bgs"))
    job = _bridge().create_job(chat_id, scenario, map_path, tool=tool)
    view = _job_view(job)
    view["next_step"] = (
        f"Generate each scene in {_bridge().TOOL_NAMES[tool]} from the "
        "owner's signed-in session using prompts.txt (+ refs/), drop "
        "clips into inbox/ as scene-01.mp4..., then call assemble_job "
        "(the Telegram bot watcher also assembles automatically and "
        "sends the video when chat_id is set).")
    return view


def tool_submit_map(args):
    return _submit_map(args)


def tool_generate_flow(args):
    return _submit_map(args, tool="flow")


def tool_generate_gemini(args):
    return _submit_map(args, tool="gemini")


def tool_generate_vids(args):
    return _submit_map(args, tool="vids")


def tool_job_status(args):
    job = _find_job(args.get("job_id") or "")
    if not job:
        raise ValueError(f"job not found: {args.get('job_id')}")
    return _job_view(job)


def tool_list_jobs(args):
    status = args.get("status")
    jobs = _all_jobs()
    if status:
        jobs = [j for j in jobs if j.get("status") == status]
    return {"jobs": [_job_view(j) for j in jobs], "count": len(jobs)}


def tool_account_status(args):
    result = json.loads(json.dumps(ACCOUNT_STATUS))
    chat_id = args.get("chat_id")
    if chat_id:
        import pipeline
        account = pipeline.load_account(chat_id)
        # non-secret card only (whitelist in pipeline.save_account)
        result["saved_card"] = {
            "email": account.get("email", ""),
            "tools_enabled": account.get("tools", []),
            "points_manual": account.get("points", {}),
        }
    jobs = _all_jobs()
    result["queue"] = {
        s: sum(1 for j in jobs if j.get("status") == s)
        for s in ("queued", "generating", "assembling", "done", "failed")}
    return result


def tool_assemble_job(args):
    bridge = _bridge()
    job = _find_job(args.get("job_id") or "")
    if not job:
        raise ValueError(f"job not found: {args.get('job_id')}")
    if job.get("status") == "done" and job.get("output"):
        return {"job_id": job["job_id"], "status": "done",
                "output": job["output"], "already_assembled": True}
    view = _job_view(job)
    if view["clips_missing"]:
        return {"job_id": job["job_id"], "status": job.get("status"),
                "assembled": False,
                "clips_received": view["clips_received"],
                "clips_missing": view["clips_missing"],
                "inbox": view["inbox"],
                "note": "Drop the missing scene clips into inbox/ first."}
    bridge.set_status(job["job_id"], "assembling")
    try:
        result = bridge.assemble_job(job)
    except Exception as exc:
        bridge.set_status(job["job_id"], "failed", error=str(exc)[:200])
        raise
    bridge.set_status(job["job_id"], "done", output=result["out"],
                      missing=result["missing"])
    return {"job_id": job["job_id"], "status": "done", "assembled": True,
            "output": result["out"], "missing": result["missing"],
            "note": "Assembled locally (Arabic headlines + SFX). "
                    "Manual MCP assembly does not send to Telegram; "
                    "the bot watcher sends automatically for jobs it "
                    "assembles itself."}


_MAP_PROPS = {
    "map_path": {"type": "string",
                 "description": "Local path to the storyboard/map image"},
    "map_base64": {"type": "string",
                   "description": "Alternative: base64-encoded map image"},
    "map_ext": {"type": "string", "enum": [".jpg", ".jpeg", ".png", ".webp"],
                "description": "Extension for map_base64 (default .jpg)"},
    "chat_id": {"type": "integer",
                "description": "Telegram chat id to send the final video "
                               "to (optional)"},
}
_MAP_SCHEMA = {"type": "object", "properties": _MAP_PROPS}

TOOLS = [
    {"name": "submit_map",
     "description": "Queue a storyboard/map for generation in Flow, "
                    "Gemini or Google Vids (per-scene prompts + panel "
                    "references are prepared; generation runs in the "
                    "owner's signed-in session, assembly is automatic).",
     "inputSchema": {"type": "object", "properties": {
         **_MAP_PROPS,
         "tool": {"type": "string", "enum": ["flow", "gemini", "vids"],
                  "description": "Generation tool (default vids)"}}}},
    {"name": "generate_flow",
     "description": "Queue a storyboard/map for Flow generation "
                    "(Pro account, signed-in session).",
     "inputSchema": _MAP_SCHEMA},
    {"name": "generate_gemini",
     "description": "Queue a storyboard/map for Gemini generation "
                    "(signed-in session / connected API key).",
     "inputSchema": _MAP_SCHEMA},
    {"name": "generate_vids",
     "description": "Queue a storyboard/map for Google Vids generation "
                    "(Omni, 720p vertical, signed-in session).",
     "inputSchema": _MAP_SCHEMA},
    {"name": "job_status",
     "description": "Status of one queued generation job, including "
                    "which scene clips arrived / are missing.",
     "inputSchema": {"type": "object", "properties": {
         "job_id": {"type": "string"}}, "required": ["job_id"]}},
    {"name": "list_jobs",
     "description": "List generation jobs in the bot queue, "
                    "optionally filtered by status.",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string",
                    "enum": ["queued", "generating", "assembling",
                             "done", "failed"]}}}},
    {"name": "account_status",
     "description": "Flow/Gemini/Vids account status and last-verified "
                    "balances (no secrets), plus queue counts.",
     "inputSchema": {"type": "object", "properties": {
         "chat_id": {"type": "integer",
                     "description": "Optional: include the saved "
                                    "non-secret account card"}}}},
    {"name": "assemble_job",
     "description": "Assemble a job whose scene clips are all in its "
                    "inbox (Arabic headlines + SFX at storyboard "
                    "timings); reports missing clips otherwise.",
     "inputSchema": {"type": "object", "properties": {
         "job_id": {"type": "string"}}, "required": ["job_id"]}},
]

HANDLERS = {
    "submit_map": tool_submit_map,
    "generate_flow": tool_generate_flow,
    "generate_gemini": tool_generate_gemini,
    "generate_vids": tool_generate_vids,
    "job_status": tool_job_status,
    "list_jobs": tool_list_jobs,
    "account_status": tool_account_status,
    "assemble_job": tool_assemble_job,
}


def handle(request):
    method = request.get("method", "")
    req_id = request.get("id")
    params = request.get("params") or {}
    if method == "initialize":
        result = {
            "protocolVersion": params.get("protocolVersion")
                               or PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name", "")
        handler = HANDLERS.get(name)
        if handler is None:
            return {"jsonrpc": "2.0", "id": req_id,
                    "error": {"code": -32602,
                              "message": f"unknown tool: {name}"}}
        try:
            value = handler(params.get("arguments") or {})
            result = {"content": [{"type": "text",
                                   "text": json.dumps(value,
                                                      ensure_ascii=False,
                                                      indent=1)}],
                      "isError": False}
        except Exception as exc:
            result = {"content": [{"type": "text",
                                   "text": f"error: {exc}"}],
                      "isError": True}
    elif method.startswith("notifications/"):
        return None
    else:
        return {"jsonrpc": "2.0", "id": req_id,
                "error": {"code": -32601,
                          "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except Exception:
            continue
        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
