#!/usr/bin/env python3
"""Flow / Gemini / Google Vids bridge between bot and Muse's browser.

Reality: Google Vids has no programmatic API the bot can call, and the
bot holds no Google password. The signed-in Vids session lives in
Muse's cloud browser (desktop view). So the bot queues each map as a
file job under scenarios/vids-queue/<job_id>/:

    blueprint.json   scenario extracted from the map (OCR, local)
    prompts.json     one Vids prompt per scene + generation settings
    prompts.txt      same, human-readable for the browser operator
    map.<ext>        the storyboard image as received
    refs/scene-XX.*  panel reference image per scene (when cut)
    inbox/           generated clips land here: scene-01.mp4, ...
    status.json      queued -> generating -> assembling -> done/failed

Muse drives the chosen tool from its signed-in browser session (Gemini
may also use the connected API key for map understanding), drops the
generated clips into inbox/, and the bot's watcher assembles them
automatically (Arabic headlines + SFX at storyboard timings) and sends
the video. One account, no rotation, no password anywhere in the bot.
"""
import json
import os
import re
import shutil
import time

import pipeline

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.path.join(BASE, "scenarios", "vids-queue")
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv")

# Verified in the signed-in session 2026-12-27: balance 497 seconds,
# Omni model, 720p, vertical available, 10s per clip, up to 3 ingredient
# images. Balance changes with use; the operator re-checks it in Vids.
VIDS_SETTINGS = {
    "tool": "google-vids-only",
    "model": "Omni",
    "resolution": "720p",
    "aspect": "vertical 9:16",
    "clip_seconds": 10,
    "variants": 1,
    "max_ingredient_images": 3,
    "balance_seconds_seen_2026_12_27": 497,
    "operator": "Muse signed-in cloud browser session (desktop view); "
                "the bot itself has no Vids API and no Google password",
}


TOOL_NAMES = {"flow": "Flow", "gemini": "Gemini", "vids": "Google Vids"}
TOOL_SETTINGS = {
    "flow": {"tool": "flow", "aspect": "vertical 9:16", "resolution": "720p",
             "clip_seconds": 8, "variants": 1,
             "balance_seen_2026_12_27": "Pro, 8 credits, resets 11 Jan 18:52",
             "operator": "Muse signed-in browser session; no password in bot"},
    "gemini": {"tool": "gemini", "aspect": "vertical 9:16",
               "clip_seconds": 8, "variants": 1,
               "operator": "Muse signed-in browser session / connected "
                           "Gemini API key for map understanding; "
                           "no password in bot"},
    "vids": VIDS_SETTINGS,
}


def _write_json(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def job_dir(job_id):
    return os.path.join(QUEUE_DIR, job_id)


def create_job(chat_id, scenario, map_image="", tool="vids"):
    """Queue one map for Flow/Gemini/Vids generation. Returns job."""
    tool = tool if tool in TOOL_SETTINGS else "vids"
    settings = TOOL_SETTINGS[tool]
    name = TOOL_NAMES[tool]
    os.makedirs(QUEUE_DIR, exist_ok=True)
    job_id = f"{tool}-{int(time.time())}-{chat_id}"
    root = job_dir(job_id)
    refs_dir = os.path.join(root, "refs")
    inbox = os.path.join(root, "inbox")
    os.makedirs(refs_dir, exist_ok=True)
    os.makedirs(inbox, exist_ok=True)

    prompts = []
    for p in pipeline.build_prompts(scenario):
        ref_copy = ""
        ref = p.get("reference") or ""
        ref_path = ref if os.path.isabs(ref) else os.path.join(BASE, ref)
        if ref and os.path.isfile(ref_path):
            ext = os.path.splitext(ref_path)[1].lower() or ".png"
            ref_copy = os.path.join(refs_dir, f"scene-{p['scene']:02d}{ext}")
            shutil.copyfile(ref_path, ref_copy)
        prompts.append({
            "scene": p["scene"],
            "headline": p["headline"],
            "map_duration_seconds": p["duration"],
            "bg": p["bg"],
            "reference_image": os.path.relpath(ref_copy, root) if ref_copy else "",
            "prompt": p.get(f"{tool}_prompt") or p["vids_prompt"],
            "vids_prompt": p["vids_prompt"],
            "expected_clip": f"inbox/scene-{p['scene']:02d}.mp4",
        })

    map_copy = ""
    if map_image and os.path.isfile(map_image):
        ext = os.path.splitext(map_image)[1].lower() or ".jpg"
        map_copy = os.path.join(root, f"map{ext}")
        shutil.copyfile(map_image, map_copy)

    job = {
        "job_id": job_id,
        "chat_id": chat_id,
        "brand": scenario.get("brand", ""),
        "scenes": len(prompts),
        "status": "queued",
        "created_at": int(time.time()),
        "tool": tool,
        "vids_gen": tool == "vids",
        "settings": settings,
        "estimated_vids_seconds": len(prompts) * settings["clip_seconds"],
        "estimated_seconds": len(prompts) * settings["clip_seconds"],
        "inbox": inbox,
        "expected_clips": [p["expected_clip"] for p in prompts],
    }
    _write_json(os.path.join(root, "blueprint.json"), scenario)
    _write_json(os.path.join(root, "prompts.json"),
                {"tool": tool,
        "settings": settings, "scenes": prompts})
    _write_json(os.path.join(root, "status.json"), job)
    with open(os.path.join(root, "prompts.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"{name} job {job_id} — {job['brand']} "
                 f"({job['scenes']} scenes)\n"
                 f"Settings: vertical 9:16, 1 variant. "
                 f"Upload refs/scene-XX as reference/ingredient image, "
                 f"paste the prompt, generate, save clip as "
                 f"inbox/scene-XX.mp4.\n"
                 f"No Arabic text inside generation; headlines are added "
                 f"by the bot in assembly.\n\n")
        for p in prompts:
            fh.write(f"--- Scene {p['scene']}: {p['headline']} "
                     f"(ref: {p['reference_image'] or 'none'})\n"
                     f"{p['prompt']}\n\n")
    with open(os.path.join(root, "README.txt"), "w", encoding="utf-8") as fh:
        fh.write(
            f"{name} queue job. Muse generates each scene in {name} "
            "from its signed-in browser session (Gemini may also use "
            "the connected API key for map understanding) and drops "
            "clips into inbox/ as scene-01.mp4, scene-02.mp4, ... "
            "The bot watcher then assembles automatically (Arabic "
            "headlines + SFX) and sends the video to the chat in "
            "status.json. One account, no rotation, no password in "
            "the bot. If this tool's limit is exhausted, suggest the "
            "other tools to the user.\n")
    return job


def set_status(job_id, status, **extra):
    path = os.path.join(job_dir(job_id), "status.json")
    job = _read_json(path) or {"job_id": job_id}
    job["status"] = status
    job.update(extra)
    job["updated_at"] = int(time.time())
    _write_json(path, job)
    return job


def list_jobs(statuses=("queued", "generating")):
    jobs = []
    if not os.path.isdir(QUEUE_DIR):
        return jobs
    for name in sorted(os.listdir(QUEUE_DIR)):
        job = _read_json(os.path.join(QUEUE_DIR, name, "status.json"))
        if job and job.get("status") in statuses:
            job["_dir"] = os.path.join(QUEUE_DIR, name)
            jobs.append(job)
    return jobs


CLOSED_DIR = os.path.join(BASE, "scenarios", "vids-queue-closed")


def close_previous_jobs(chat_id=None):
    """Close every previous queued job and clean it out of the queue.

    Each job's status.json is marked "closed" (so the Flow/Vids/
    assembly watchers, which only touch queued/generating, never pick
    it up again) and its folder is moved to scenarios/vids-queue-closed/
    — archived, not deleted, so generated clips are recoverable.
    Scoped to one chat when chat_id is given, so one user cannot close
    another's jobs. A job mid-assembly is left to finish (it is seconds
    from sending) and reported in "skipped".

    Returns {"closed": [job, ...], "skipped": [job, ...]}.
    """
    closed, skipped = [], []
    if not os.path.isdir(QUEUE_DIR):
        return {"closed": closed, "skipped": skipped}
    os.makedirs(CLOSED_DIR, exist_ok=True)
    for name in sorted(os.listdir(QUEUE_DIR)):
        root = os.path.join(QUEUE_DIR, name)
        if not os.path.isdir(root):
            continue
        job = _read_json(os.path.join(root, "status.json")) or {}
        if chat_id is not None and job.get("chat_id") != chat_id:
            continue
        job.setdefault("job_id", name)
        if job.get("status") == "assembling":
            skipped.append(job)
            continue
        job["previous_status"] = job.get("status", "")
        job["status"] = "closed"
        job["closed_at"] = int(time.time())
        job["updated_at"] = job["closed_at"]
        try:
            _write_json(os.path.join(root, "status.json"), job)
        except OSError:
            pass
        dest = os.path.join(CLOSED_DIR, name)
        if os.path.exists(dest):
            dest = f"{dest}-{int(time.time())}"
        try:
            shutil.move(root, dest)
            job["_archived_to"] = dest
        except OSError as exc:
            job["_archive_error"] = str(exc)[:200]
        closed.append(job)
    return {"closed": closed, "skipped": skipped}


def inbox_clips(job):
    """{scene: path} for stable, non-empty clips in the job inbox.

    Preferred names scene-01.mp4..; any other videos are taken in
    sorted order only when no scene-named clip exists at all.
    A clip counts only if untouched for 3+ seconds (download done)."""
    inbox = os.path.join(job["_dir"], "inbox")
    if not os.path.isdir(inbox):
        return {}
    now = time.time()
    named, others = {}, []
    for name in sorted(os.listdir(inbox)):
        path = os.path.join(inbox, name)
        if not os.path.isfile(path) or not name.lower().endswith(VIDEO_EXTS):
            continue
        if os.path.getsize(path) == 0 or now - os.path.getmtime(path) < 3:
            continue
        m = re.search(r"scene[-_ ]?(\d+)", name.lower())
        if m:
            named[int(m.group(1))] = path
        else:
            others.append(path)
    if named:
        return named
    return {i + 1: p for i, p in enumerate(others)}


def ready_jobs():
    """Queued/generating jobs whose every scene clip has arrived."""
    ready = []
    for job in list_jobs():
        clips = inbox_clips(job)
        if len(clips) >= int(job.get("scenes") or 0) > 0:
            job["_clips"] = clips
            ready.append(job)
    return ready


def assemble_job(job):
    """Assemble a ready job; returns pipeline.assemble result + out path."""
    scenario = _read_json(os.path.join(job["_dir"], "blueprint.json")) or {}
    clips = job.get("_clips") or inbox_clips(job)
    out = os.path.join(BASE, "output", f"{job['job_id']}.mp4")
    result = pipeline.assemble(scenario, clips, out)
    result["out"] = out
    result["scenario"] = scenario
    return result
