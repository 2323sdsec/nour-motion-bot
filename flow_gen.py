"""Bot-side Flow generation via gflow-cli (owner's own Pro credits).

Installed by owner's explicit exception 2026-12-27 after a safety-check
stop. Telemetry is forced OFF in every subprocess env. No password is
ever handled here: the owner signs in once himself (gflow-login.sh);
the saved session lives in gflow-home/ (gitignored, chmod 700).

Watcher: jobs in scenarios/vids-queue/ with tool == "flow" and status
"queued"/"generating" get each missing scene generated once via
`gflow video t2v` (9:16, count 1) into inbox/scene-XX.mp4; the
existing assembly watcher then assembles and sends the video.
Without a signed-in profile nothing is generated and no credit spent.
"""
import glob
import json
import os
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
import time

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.path.join(BASE, "scenarios", "vids-queue")
_GFLOW_LOCAL = os.path.join(BASE, "vendor", "gflow-venv", "bin", "gflow")
GFLOW = _GFLOW_LOCAL if os.path.isfile(_GFLOW_LOCAL) else (
    shutil.which("gflow") or _GFLOW_LOCAL)
GFLOW_HOME = os.path.join(BASE, "gflow-home")
MAX_CREDITS_PER_SCENE = 15  # refuse a scene quoted above this
PARALLEL = 3
_notify = None


def set_notify(fn):
    global _notify
    _notify = fn


def _say(status, text):
    if _notify and status.get("chat_id"):
        try:
            _notify(status["chat_id"], text)
        except Exception:
            pass


def _env():
    env = dict(os.environ)
    env.update({
        "GFLOW_CLI_HOME": GFLOW_HOME,
        "GFLOW_CLI_TELEMETRY": "0",
        "DO_NOT_TRACK": "1",
        "GFLOW_CLI_UPDATE_CHECK": "0",
        "CHROME_BINARY": os.environ.get("CHROME_BINARY") or (
                "/opt/hatch/bin/hatch-chromium-sandbox"
                if os.path.isfile("/opt/hatch/bin/hatch-chromium-sandbox")
                else (shutil.which("chromium") or shutil.which("google-chrome") or "")),
    })
    return env


def auth_ready():
    """True when a gflow profile exists. Spends nothing."""
    if not os.path.isfile(GFLOW):
        return False
    try:
        r = subprocess.run([GFLOW, "auth", "status"], env=_env(),
                           capture_output=True, text=True, timeout=60)
        return "No profiles found" not in (r.stdout + r.stderr)
    except Exception:
        return False


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def generate_scene(prompt, dest, dry_run=False):
    """Generate one clip into dest. Returns (ok, note). One attempt."""
    if dry_run:
        return True, "dry-run: would run gflow video t2v (9:16, count 1)"
    out_dir = dest + ".gflow-out"
    os.makedirs(out_dir, exist_ok=True)
    cmd = [GFLOW, "video", "t2v", prompt, "--aspect", "9:16",
           "--count", "1", "--max-credits", str(MAX_CREDITS_PER_SCENE),
           "--out-dir", out_dir]
    r = subprocess.run(cmd, env=_env(), capture_output=True, text=True,
                       timeout=1800)
    clips = sorted(glob.glob(os.path.join(out_dir, "**", "*.mp4"),
                             recursive=True))
    if r.returncode == 0 and clips:
        shutil.move(clips[0], dest)
        shutil.rmtree(out_dir, ignore_errors=True)
        return True, "generated"
    tail = (r.stderr or r.stdout or "").strip()[-300:]
    return False, f"gflow exit {r.returncode}: {tail}"


def process_job(job_dir, dry_run=False):
    status = _read(os.path.join(job_dir, "status.json")) or {}
    prompts = _read(os.path.join(job_dir, "prompts.json")) or {}
    scenes = prompts.get("scenes") or []
    inbox = os.path.join(job_dir, "inbox")
    os.makedirs(inbox, exist_ok=True)
    todo, done = [], []
    for sc in scenes:
        dest = os.path.join(inbox, f"scene-{sc['scene']:02d}.mp4")
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            done.append(sc["scene"])
        else:
            todo.append(sc)
    if not todo:
        return done
    _say(status, f"🌊 بدأت توليد {len(todo)} مشاهد في Flow "
                 f"({min(PARALLEL, len(todo))} معًا) — {status.get('brand','')}")

    def run(sc):
        dest = os.path.join(inbox, f"scene-{sc['scene']:02d}.mp4")
        prompt = sc.get("flow_prompt") or sc.get("prompt") or ""
        ok, note = generate_scene(prompt, dest, dry_run=dry_run)
        print(f"flow_gen {status.get('job_id')} scene {sc['scene']}: "
              f"{note}", flush=True)
        _say(status, f"{'✅' if ok else '⚠️'} مشهد {sc['scene']} "
                     f"{'خلص' if ok else 'تعثّر: ' + note[:120]}")
        return sc["scene"], ok, note

    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        for scene_no, ok, note in ex.map(run, todo):
            if ok:
                done.append(scene_no)
            else:
                status["flow_error"] = note
                _write(os.path.join(job_dir, "status.json"), status)
    if len(done) == len(scenes):
        _say(status, "🌊 كل المشاهد خلصت، أجمع الفيديو وأرسله…")
    return done


def scan_once(dry_run=False):
    """One pass over queued Flow jobs. Returns list of job ids touched."""
    touched = []
    if not dry_run and not auth_ready():
        return touched
    for job_dir in sorted(glob.glob(os.path.join(QUEUE_DIR, "*"))):
        status = _read(os.path.join(job_dir, "status.json")) or {}
        if status.get("tool") != "flow":
            continue
        if status.get("status") not in ("queued", "generating"):
            continue
        if not dry_run:
            status["status"] = "generating"
            _write(os.path.join(job_dir, "status.json"), status)
        process_job(job_dir, dry_run=dry_run)
        touched.append(status.get("job_id"))
    return touched


def watcher():
    while True:
        try:
            scan_once()
        except Exception as exc:  # keep bot alive
            print("flow_gen watcher error:", exc, flush=True)
        time.sleep(20)


def start_watcher():
    threading.Thread(target=watcher, daemon=True).start()
    print("flow_gen watcher: on (gflow-cli, telemetry off)", flush=True)


if __name__ == "__main__":
    import sys
    dry = "--dry-run" in sys.argv
    print("gflow present:", os.path.isfile(GFLOW))
    print("auth ready:", auth_ready())
    print("jobs touched:", scan_once(dry_run=dry))
