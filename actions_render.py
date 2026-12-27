#!/usr/bin/env python3
"""GitHub Actions renderer: map in -> 1080x1920 MP4 -> Telegram.

Inputs (workflow_dispatch / repository_dispatch payload):
  file_id  Telegram photo file_id; downloaded here with the bot token
           secret, so the map never enters the (public) repository.
  chat_id  where to send the finished video (optional; artifact only
           when empty).
  map_url  alternative public image URL (manual tests).
  map_file local path (local tests only).
Secrets come from environment only: TELEGRAM_BOT_TOKEN, GEMINI_API_KEY.
Modes encoded in map_url (same workflow, no extra workflow file):
  vids-login://  one-time Vids sign-in in this runner's Chromium via
                 the login relay; session saved encrypted to KV.
  vids-gen://    map (file_id) -> Vids scenes -> assembly -> Telegram.
  render://      plain local-engine render (default).
Extra secrets for vids modes: LOGIN_WORKER_URL, LOGIN_PROXY_KEY,
STATE_KEY (owner-set in Actions secrets; never in repo/logs).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)


def _get_json(url):
    with urllib.request.urlopen(url, timeout=60) as resp:
        return json.loads(resp.read())


def download_telegram_file(file_id, dest):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    info = _get_json("https://api.telegram.org/bot%s/getFile?%s" % (
        token, urllib.parse.urlencode({"file_id": file_id})))
    path = info["result"]["file_path"]
    url = "https://api.telegram.org/file/bot%s/%s" % (token, path)
    with urllib.request.urlopen(url, timeout=120) as resp, \
            open(dest, "wb") as fh:
        fh.write(resp.read())
    return dest


def send_video(chat_id, video_path, caption="خلص الفيديو ✅"):
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    # Token in a 600 curl config, never on argv / logs.
    import tempfile
    fd, cfg = tempfile.mkstemp(suffix=".cfg")
    try:
        os.chmod(cfg, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write('url = "https://api.telegram.org/bot%s/sendVideo"\n'
                     % token)
        proc = subprocess.run(
            ["curl", "-sS", "--max-time", "300", "-K", cfg,
             "-F", "chat_id=%s" % chat_id,
             "-F", "caption=%s" % caption,
             "-F", "video=@%s;type=video/mp4" % video_path],
            capture_output=True, timeout=330)
        result = json.loads(proc.stdout or b"{}")
        if not result.get("ok"):
            raise RuntimeError("sendVideo failed: %s"
                               % result.get("description", proc.returncode))
    finally:
        try:
            os.unlink(cfg)
        except OSError:
            pass


def send_message(chat_id, text, url=None):
    if not chat_id:
        print("notify (no chat):", text[:120], flush=True)
        return
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    payload = {"chat_id": chat_id, "text": text}
    if url:
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": "🔐 دخول Vids عند البوت", "url": url}]]}
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/sendMessage" % token,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            resp.read()
    except Exception as exc:
        print("sendMessage error:", str(exc)[:160], flush=True)

# --- Live status indicator feed (KV job record the bot polls) ---
_JOB = {"id": "", "chat_id": "", "stage": "claimed", "progress": 0,
        "total": 0, "eta": 480}


def _progress(stage=None, status=None, progress=None, total=None,
              eta_seconds=None, note=None):
    if stage is not None:
        _JOB["stage"] = stage
    if progress is not None:
        _JOB["progress"] = progress
    if total is not None:
        _JOB["total"] = total
    if eta_seconds is not None:
        _JOB["eta"] = eta_seconds
    if not _JOB["id"]:
        return
    try:
        import job_queue
        job_queue.update(_JOB["id"], stage=_JOB["stage"], status=status,
                         progress=_JOB["progress"], total=_JOB["total"],
                         eta_seconds=_JOB["eta"], note=note,
                         chat_id=_JOB["chat_id"])
    except Exception:
        pass


def _heartbeat():
    """Keep the indicator's نبض fresh while this runner works."""
    while True:
        time.sleep(60)
        if _JOB["id"]:
            _progress(eta_seconds=max(0, _JOB["eta"] - 60))


def _begin_job(job_id, chat_id):
    _JOB.update(id=str(job_id or ""), chat_id=str(chat_id or ""),
                stage="claimed", progress=0, total=0, eta=480)
    if _JOB["id"]:
        _progress(status="running", eta_seconds=480)
        threading.Thread(target=_heartbeat, daemon=True).start()


def _state(cmd):
    """Load/save encrypted session via KV; False if secrets missing."""
    # No extra secrets needed: worker URL defaults in state_sync,
    # auth + encryption derive from TELEGRAM_BOT_TOKEN (repo secret).
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        print("state %s skipped: no bot token" % cmd, flush=True)
        return False
    proc = subprocess.run([sys.executable,
                           os.path.join(BASE, "state_sync.py"), cmd],
                          cwd=BASE, capture_output=True, text=True,
                          timeout=600)
    print(proc.stdout.strip()[-300:], flush=True)
    if proc.returncode != 0:
        print("state %s failed:" % cmd,
              (proc.stderr or "")[-300:], flush=True)
    return proc.returncode == 0


def mode_vids_login(chat_id):
    _progress(stage="login", eta_seconds=240)
    _state("load")
    import vids_gen
    if vids_gen.auth_ready():
        _progress(stage="done", status="done", eta_seconds=0)
        send_message(chat_id, "✅ جلسة Vids مسجلة عندي أصلًا، "
                              "أولّد من حسابك مباشرة.")
        return
    send_message(chat_id, "أفتح متصفح التوليد على Vids…")
    proc = subprocess.Popen(
        [sys.executable, os.path.join(BASE, "vids_login.py")],
        cwd=BASE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True)
    ok = False
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("LOGIN_URL="):
            send_message(
                chat_id,
                "🔐 سجّل دخولك مرة واحدة من هذا الرابط (متصفح "
                "التوليد نفسه، والجلسة تنحفظ مشفّرة — كلمة السر "
                "في صفحة قوقل فقط، لا هنا ولا تُحفظ). الرابط يموت "
                "بعد الدخول أو ١٥ دقيقة.",
                url=line.split("=", 1)[1])
        elif line.startswith("LOGIN_OK"):
            ok = True
        elif line.startswith("LOGIN_"):
            print(line, flush=True)
    proc.wait()
    if ok:
        _state("save")
        _progress(stage="done", status="done", eta_seconds=0)
        send_message(chat_id, "✅ تم الدخول وحفظت الجلسة مشفّرة. "
                              "أرسل الخريطة وأولّد وحدي.")
    else:
        _progress(stage="failed", status="failed", eta_seconds=0,
                  note="ما اكتمل دخول Vids")
        send_message(chat_id, "ما اكتمل الدخول. اضغط «🔐 دخول Vids "
                              "عند البوت» في «حسابي» وحاول مرة ثانية.")


def mode_vids_gen(chat_id, file_id, map_url=""):
    _progress(stage="extracting", eta_seconds=420)
    os.makedirs(os.path.join(BASE, "scenarios", "inbox"), exist_ok=True)
    image = os.path.join(BASE, "scenarios", "inbox", "map.jpg")
    if file_id:
        download_telegram_file(file_id, image)
    elif map_url and map_url.startswith("http"):
        with urllib.request.urlopen(map_url, timeout=120) as resp, \
                open(image, "wb") as fh:
            fh.write(resp.read())
    else:
        _progress(stage="failed", status="failed", eta_seconds=0,
                  note="وصل الطلب بلا خريطة")
        send_message(chat_id, "وصل طلب التوليد بلا خريطة. أعد إرسالها.")
        return
    from map_extract import extract_map
    from ingest import save_scenario
    import vids_bridge
    import vids_gen
    info = extract_map(image)
    print("brand=%s scenes=%s source=%s" % (
        info.get("brand"), info.get("scenes"),
        info.get("source", "gemini")), flush=True)
    sc = save_scenario(
        image, info["brand"], info["pack"], code=info.get("code", ""),
        site=info.get("site", ""), headlines=info.get("headlines"),
        scenes=info.get("scenes"), palette=info.get("palette"),
        durations=info.get("durations"), duration=info.get("duration"),
        frames=info.get("frames"),
        scene_elements=info.get("scene_elements"),
        scene_captions=info.get("scene_captions"),
        price=info.get("price", ""), cta=info.get("cta", ""),
        scene_images=info.get("scene_images"),
        bg_color=info.get("bg_color"), scene_bgs=info.get("scene_bgs"))
    job = vids_bridge.create_job(chat_id, sc, image, tool="vids")
    scenes = int(job.get("scenes") or info.get("scenes") or 6)
    _progress(stage="generating", progress=0, total=scenes,
              eta_seconds=60 + scenes * 40)
    _state("load")
    if not vids_gen.auth_ready():
        _progress(stage="failed", status="failed", eta_seconds=0,
                  note="جلسة Vids لسه ما تسجّلت — ادخل مرة من حسابي")
        send_message(
            chat_id,
            "⚠️ بصراحة: جلسة Vids لسه ما تسجّلت عندي. اضغط "
            "«🔐 دخول Vids عند البوت» في «حسابي» مرة واحدة، "
            "وبعدها أعد إرسال الخريطة وأولّد وحدي.")
        return
    _done_scenes = [0]

    def _notify(cid, txt):
        send_message(cid, txt)
        m = re.search(r"بدأت توليد (\d+)", txt)
        if m:
            _progress(stage="generating", progress=0,
                      total=int(m.group(1)),
                      eta_seconds=60 + int(m.group(1)) * 40)
        elif "مشهد" in txt and ("✅" in txt or "⚠️" in txt):
            _done_scenes[0] += 1
            left = max(0, scenes - _done_scenes[0])
            _progress(stage="generating", progress=_done_scenes[0],
                      total=scenes, eta_seconds=60 + left * 40)
        elif "أجمع الفيديو" in txt:
            _progress(stage="assembling", progress=scenes,
                      total=scenes, eta_seconds=90)
    vids_gen.set_notify(_notify)
    done = vids_gen.process_job(vids_bridge.job_dir(job["job_id"]))
    _state("save")  # refreshed cookies, encrypted
    if len(done) < int(job["scenes"]):
        _progress(stage="failed", status="failed", eta_seconds=0,
                  note="تعثّر توليد بعض المشاهد")
        send_message(chat_id, "تعثّر توليد بعض المشاهد في Vids "
                              "(%d/%d). ما أعيد المحاولة تلقائيًا "
                              "حتى لا يُخصم رصيدك مرتين."
                     % (len(done), job["scenes"]))
        return
    job2 = dict(job)
    job2["_dir"] = vids_bridge.job_dir(job["job_id"])
    job2["_clips"] = vids_bridge.inbox_clips(job2)
    _progress(stage="assembling", progress=scenes, total=scenes,
              eta_seconds=90)
    result = vids_bridge.assemble_job(job2)
    if chat_id:
        send_video(chat_id, result["out"],
                   caption="⚡ %s — Google Vids + تجميع البوت"
                   % job.get("brand", ""))
    _progress(stage="done", status="done", progress=scenes,
              total=scenes, eta_seconds=0)
    print("vids-gen done:", result["out"], flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file-id", default="")
    ap.add_argument("--chat-id", default="")
    ap.add_argument("--map-url", default="")
    ap.add_argument("--map-file", default="")
    ap.add_argument("--out", default=os.path.join(BASE, "output",
                                                  "actions-render.mp4"))
    args = ap.parse_args()

    mode = (args.map_url or "").strip()
    if mode.startswith(("vids-login://", "vids-gen://")):
        _begin_job(mode.split("://", 1)[1].strip(), args.chat_id)
        try:
            if mode.startswith("vids-login://"):
                mode_vids_login(args.chat_id)
            else:
                mode_vids_gen(args.chat_id, args.file_id)
        except Exception as exc:
            _progress(stage="failed", status="failed", eta_seconds=0,
                      note="خطأ أثناء التنفيذ")
            print("job failed:", str(exc)[:200], flush=True)
            raise
        return
    if mode.startswith(("flow-gen://", "gemini-gen://")):
        send_message(args.chat_id,
                     "التوليد المستقل الحين عبر Google Vids. "
                     "أرسل الخريطة لفيدز.")
        return
    if mode.startswith("render://"):
        args.map_url = ""
    if not args.file_id and not args.map_url and not args.map_file:
        # Scheduled run (cron */5): claim queued jobs -- this is the
        # no-PAT path. Empty queue = successful no-op.
        import time as _time
        import job_queue
        deadline = _time.time() + 25 * 60
        ran = 0
        seen = set()
        while ran < 3 and _time.time() < deadline:
            try:
                job = job_queue.claim()
            except Exception as exc:
                print("queue claim failed:", str(exc)[:160], flush=True)
                break
            if not job:
                break
            # Skip exact resends (same chat+mode+map) so duplicate
            # queue entries never generate twice or spend credit twice.
            key = (str(job.get("chat_id", "")), str(job.get("mode", "")),
                   str(job.get("file_id", "")))
            if key in seen:
                print("queue duplicate skipped", flush=True)
                continue
            seen.add(key)
            ran += 1
            print("queue job:", job.get("mode"), flush=True)
            _begin_job(job.get("id", ""), job.get("chat_id", ""))
            try:
                if str(job.get("mode", "")).startswith("vids-login://"):
                    mode_vids_login(job.get("chat_id", ""))
                elif str(job.get("mode", "")).startswith("vids-gen://"):
                    mode_vids_gen(job.get("chat_id", ""),
                                  job.get("file_id", ""))
            except Exception as exc:
                _progress(stage="failed", status="failed",
                          eta_seconds=0, note="خطأ أثناء التنفيذ")
                print("queue job failed:", str(exc)[:200], flush=True)
        print("queue drained: %d job(s)" % ran, flush=True)
        return

    os.makedirs(os.path.join(BASE, "output"), exist_ok=True)
    os.makedirs(os.path.join(BASE, "scenarios", "inbox"), exist_ok=True)
    image = args.map_file
    if args.file_id:
        image = download_telegram_file(
            args.file_id,
            os.path.join(BASE, "scenarios", "inbox", "map.jpg"))
    elif args.map_url:
        image = os.path.join(BASE, "scenarios", "inbox", "map.jpg")
        with urllib.request.urlopen(args.map_url, timeout=120) as resp, \
                open(image, "wb") as fh:
            fh.write(resp.read())
    if not image or not os.path.isfile(image):
        raise SystemExit("no map: pass file_id, map_url or map_file")

    from map_extract import extract_map
    from ingest import save_scenario
    from engine import render_scenario

    info = extract_map(image)  # Gemini blueprint, OCR fallback
    print("brand=%s pack=%s scenes=%s source=%s" % (
        info.get("brand"), info.get("pack"), info.get("scenes"),
        info.get("source", "gemini")), flush=True)
    sc = save_scenario(
        image, info["brand"], info["pack"], code=info.get("code", ""),
        site=info.get("site", ""), headlines=info.get("headlines"),
        scenes=info.get("scenes"), palette=info.get("palette"),
        durations=info.get("durations"), duration=info.get("duration"),
        frames=info.get("frames"),
        scene_elements=info.get("scene_elements"),
        scene_captions=info.get("scene_captions"),
        price=info.get("price", ""), cta=info.get("cta", ""),
        scene_images=info.get("scene_images"),
        bg_color=info.get("bg_color"), scene_bgs=info.get("scene_bgs"))
    result = render_scenario(sc, args.out)
    print("rendered:", result, flush=True)
    if args.chat_id:
        send_video(args.chat_id, args.out)
        print("sent to chat", flush=True)


if __name__ == "__main__":
    main()
