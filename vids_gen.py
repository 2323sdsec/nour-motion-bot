"""Bot-side Google Vids generation via Playwright (owner's Pro account).

No ready-made Vids tool is used (the candidate failed the safety check
2026-12-27 and was not installed). This module drives the real Vids
editor in a persistent Chromium profile on the bot server. The owner
signs in once himself (vids-login.sh); no password ever passes through
the bot or chat. Session lives in vids-home/ (700, gitignored).

Watcher: only NEW jobs flagged "vids_gen": true with tool == "vids"
(old queued jobs are never touched). Each missing scene is attempted
ONCE: the attempt is recorded in status.json before Generate is
clicked, so a crash can never double-charge the account. Clips land
in inbox/scene-XX.mp4; the assembly watcher then sends the video.
Without a signed-in profile nothing is generated, nothing spent.
"""
import glob
import shutil
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
from urllib.parse import unquote, urlparse
import time

BASE = os.path.dirname(os.path.abspath(__file__))
QUEUE_DIR = os.environ.get("VIDS_QUEUE_DIR") or os.path.join(
    BASE, "scenarios", "vids-queue")
VIDS_HOME = os.path.join(BASE, "vids-home")
PROFILE = os.path.join(VIDS_HOME, "profile")
def _chrome():
    """Chromium on any host: env, this VM, system, else Playwright's."""
    import shutil as _sh
    for cand in (os.environ.get("CHROME_BINARY"),
                 "/opt/hatch/bin/hatch-chromium-sandbox",
                 _sh.which("chromium"), _sh.which("chromium-browser"),
                 _sh.which("google-chrome"), _sh.which("google-chrome-stable")):
        if cand and os.path.isfile(cand):
            return cand
    return None  # Playwright bundled Chromium (playwright install)


CHROME = _chrome()
VIDS_URL = "https://vids.new"
CLIP_SECONDS = 10
PARALLEL = 3  # scenes generated at once (separate cloned profiles)
_notify = None
_notified_waiting = set()


def set_notify(fn):
    """fn(chat_id, text): instant status in chat, no silent waiting."""
    global _notify
    _notify = fn


def _say(status, text):
    if _notify and status.get("chat_id"):
        try:
            _notify(status["chat_id"], text)
        except Exception:
            pass


def _browser_proxy():
    raw = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if not raw:
        return None
    u = urlparse(raw)
    proxy = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        proxy["username"] = unquote(u.username)
        proxy["password"] = unquote(u.password or "")
    return proxy


def auth_ready():
    """True only after a completed sign-in AT THE BOT (flag written by
    vids_login.py on reaching the editor) with profile cookies present.
    A session in anyone else's browser does not count. Spends nothing."""
    if not os.path.isfile(os.path.join(VIDS_HOME, ".signed-in")):
        return False
    for root, _dirs, files in os.walk(PROFILE):
        if "Cookies" in files and os.path.getsize(
                os.path.join(root, "Cookies")) > 0:
            return True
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


def _click_text(page, texts, timeout=8000):
    for t in texts:
        loc = page.get_by_text(t, exact=False).first
        try:
            loc.wait_for(state="visible", timeout=timeout)
            loc.click()
            return t
        except Exception:
            continue
    return None


def generate_scene(prompt, dest, dry_run=False, shot_dir=None, profile=None):
    """Generate one vertical clip into dest. One attempt only."""
    if dry_run:
        return True, "dry-run: would drive Vids editor (vertical, 1 variant)"
    from playwright.sync_api import sync_playwright
    profile = profile or PROFILE
    os.makedirs(profile, exist_ok=True)
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            profile, executable_path=CHROME, headless=True,
            viewport={"width": 1600, "height": 1000},
            accept_downloads=True, proxy=__import__("egress_proxy").browser_proxy(),
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(VIDS_URL, wait_until="domcontentloaded",
                      timeout=120000)
            page.wait_for_timeout(8000)
            if "accounts.google.com" in page.url:
                return False, "not signed in: run vids-login.sh once"
            _click_text(page, ["AI clip", "مقطع بالذكاء الاصطناعي",
                               "Generate video", "إنشاء فيديو",
                               "AI video"], timeout=15000)
            page.wait_for_timeout(3000)
            _click_text(page, ["Vertical", "عمودي", "9:16"], timeout=5000)
            box = page.locator(
                "textarea, [contenteditable='true']").last
            box.click()
            box.fill(prompt)
            page.wait_for_timeout(1000)
            if not _click_text(page, ["Generate", "إنشاء", "توليد"],
                               timeout=10000):
                if shot_dir:
                    page.screenshot(path=os.path.join(
                        shot_dir, "vids-gen-fail.png"))
                return False, "Generate button not found (screenshot saved)"
            # wait for the clip, then export/download it
            deadline = time.time() + 900
            while time.time() < deadline:
                page.wait_for_timeout(15000)
                if _click_text(page, ["Download", "تنزيل", "Export",
                                      "تصدير"], timeout=3000):
                    break
            else:
                return False, "clip did not finish in 15 min"
            with page.expect_download(timeout=300000) as dl:
                _click_text(page, ["MP4", "Download", "تنزيل"],
                            timeout=10000)
            dl.value.save_as(dest)
            if os.path.isfile(dest) and os.path.getsize(dest) > 0:
                return True, "generated"
            return False, "download empty"
        except Exception as exc:
            if shot_dir:
                try:
                    page.screenshot(path=os.path.join(
                        shot_dir, "vids-gen-fail.png"))
                except Exception:
                    pass
            return False, f"vids_gen error: {str(exc)[:250]}"
        finally:
            ctx.close()


def _worker_profile(n):
    """Clone the signed-in profile so scenes can run in parallel
    (one Chromium profile = one instance). Cookies/session copied;
    lock files excluded."""
    dest = os.path.join(VIDS_HOME, f"worker-{n}")
    if os.path.isdir(dest):
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(PROFILE, dest, ignore=shutil.ignore_patterns(
        "Singleton*", "lockfile", "*.lock", "Cache", "Code Cache",
        "GPUCache", "Service Worker"))
    return dest


def process_job(job_dir, dry_run=False):
    status = _read(os.path.join(job_dir, "status.json")) or {}
    prompts = _read(os.path.join(job_dir, "prompts.json")) or {}
    scenes = prompts.get("scenes") or []
    inbox = os.path.join(job_dir, "inbox")
    os.makedirs(inbox, exist_ok=True)
    attempted = set(status.get("vids_attempted") or [])
    todo, done = [], []
    for sc in scenes:
        dest = os.path.join(inbox, f"scene-{sc['scene']:02d}.mp4")
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            done.append(sc["scene"])
        elif sc["scene"] in attempted and not dry_run:
            continue  # never re-charge a scene
        else:
            todo.append(sc)
    if not todo:
        return done
    _say(status, f"🎬 بدأت توليد {len(todo)} مشاهد في Vids "
                 f"({min(PARALLEL, len(todo))} معًا) — {status.get('brand','')}")
    if not dry_run:
        attempted.update(sc["scene"] for sc in todo)
        status["vids_attempted"] = sorted(attempted)
        status["status"] = "generating"
        _write(os.path.join(job_dir, "status.json"), status)
    profiles = {}
    if not dry_run:
        for n in range(min(PARALLEL, len(todo))):
            try:
                profiles[n] = _worker_profile(n)
            except Exception:
                profiles[n] = PROFILE

    counter = {"n": len(done)}
    clock = threading.Lock()

    def run(item):
        idx, sc = item
        dest = os.path.join(inbox, f"scene-{sc['scene']:02d}.mp4")
        prompt = sc.get("vids_prompt") or sc.get("prompt") or ""
        ok, note = generate_scene(
            prompt, dest, dry_run=dry_run, shot_dir=job_dir,
            profile=profiles.get(idx % PARALLEL) if profiles else None)
        print(f"vids_gen {status.get('job_id')} scene "
              f"{sc['scene']}: {note}", flush=True)
        with clock:
            counter["n"] += 1
            n = counter["n"]
        _say(status, f"{'✅' if ok else '⚠️'} مشهد {sc['scene']} "
                     f"{'خلص' if ok else 'تعثّر: ' + note[:120]} "
                     f"({n}/{len(scenes)})")
        return sc["scene"], ok, note

    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        for scene_no, ok, note in ex.map(run, enumerate(todo)):
            if ok:
                done.append(scene_no)
            else:
                status["vids_error"] = note
                _write(os.path.join(job_dir, "status.json"), status)
    if len(done) == len(scenes):
        _say(status, "🎬 كل المشاهد خلصت، أجمع الفيديو وأرسله…")
    return done


def scan_once(dry_run=False):
    touched = []
    if not dry_run and not auth_ready():
        for job_dir in sorted(glob.glob(os.path.join(QUEUE_DIR, "*"))):
            st = _read(os.path.join(job_dir, "status.json")) or {}
            if (st.get("tool") == "vids" and st.get("vids_gen")
                    and st.get("status") in ("queued", "generating")
                    and st.get("job_id") not in _notified_waiting):
                _notified_waiting.add(st.get("job_id"))
                _say(st, "⚠️ مهمتك منتظرة تسجيل دخول Vids عندي مرة "
                         "واحدة — اضغط «🔐 دخول Vids عند البوت» في "
                         "«حسابي» أو اكتب /vidslogin، وبعدها أولّد وحدي.")
        return touched
    for job_dir in sorted(glob.glob(os.path.join(QUEUE_DIR, "*"))):
        status = _read(os.path.join(job_dir, "status.json")) or {}
        if status.get("tool") != "vids" or not status.get("vids_gen"):
            continue
        if status.get("status") not in ("queued", "generating"):
            continue
        process_job(job_dir, dry_run=dry_run)
        touched.append(status.get("job_id"))
    return touched


def watcher():
    while True:
        try:
            scan_once()
        except Exception as exc:
            print("vids_gen watcher error:", exc, flush=True)
        time.sleep(20)


def start_watcher():
    threading.Thread(target=watcher, daemon=True).start()
    print("vids_gen watcher: on (Playwright, owner session)",
          flush=True)


if __name__ == "__main__":
    import sys
    dry = "--dry-run" in sys.argv
    print("auth ready:", auth_ready())
    print("jobs touched:", scan_once(dry_run=dry))
