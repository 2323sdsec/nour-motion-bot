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
import subprocess
import sys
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
    _state("load")
    import vids_gen
    if vids_gen.auth_ready():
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
        send_message(chat_id, "✅ تم الدخول وحفظت الجلسة مشفّرة. "
                              "أرسل الخريطة وأولّد وحدي.")
    else:
        send_message(chat_id, "ما اكتمل الدخول. اضغط «🔐 دخول Vids "
                              "عند البوت» في «حسابي» وحاول مرة ثانية.")


def mode_vids_gen(chat_id, file_id, map_url=""):
    os.makedirs(os.path.join(BASE, "scenarios", "inbox"), exist_ok=True)
    image = os.path.join(BASE, "scenarios", "inbox", "map.jpg")
    if file_id:
        download_telegram_file(file_id, image)
    elif map_url and map_url.startswith("http"):
        with urllib.request.urlopen(map_url, timeout=120) as resp, \
                open(image, "wb") as fh:
            fh.write(resp.read())
    else:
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
    _state("load")
    if not vids_gen.auth_ready():
        send_message(
            chat_id,
            "⚠️ بصراحة: جلسة Vids لسه ما تسجّلت عندي. اضغط "
            "«🔐 دخول Vids عند البوت» في «حسابي» مرة واحدة، "
            "وبعدها أعد إرسال الخريطة وأولّد وحدي.")
        return
    vids_gen.set_notify(lambda cid, txt: send_message(cid, txt))
    done = vids_gen.process_job(vids_bridge.job_dir(job["job_id"]))
    _state("save")  # refreshed cookies, encrypted
    if len(done) < int(job["scenes"]):
        send_message(chat_id, "تعثّر توليد بعض المشاهد في Vids "
                              "(%d/%d). ما أعيد المحاولة تلقائيًا "
                              "حتى لا يُخصم رصيدك مرتين."
                     % (len(done), job["scenes"]))
        return
    job2 = dict(job)
    job2["_dir"] = vids_bridge.job_dir(job["job_id"])
    job2["_clips"] = vids_bridge.inbox_clips(job2)
    result = vids_bridge.assemble_job(job2)
    if chat_id:
        send_video(chat_id, result["out"],
                   caption="⚡ %s — Google Vids + تجميع البوت"
                   % job.get("brand", ""))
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
    if mode.startswith("vids-login://"):
        mode_vids_login(args.chat_id)
        return
    if mode.startswith("vids-gen://"):
        mode_vids_gen(args.chat_id, args.file_id)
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
        while ran < 3 and _time.time() < deadline:
            try:
                job = job_queue.claim()
            except Exception as exc:
                print("queue claim failed:", str(exc)[:160], flush=True)
                break
            if not job:
                break
            ran += 1
            print("queue job:", job.get("mode"), flush=True)
            if str(job.get("mode", "")).startswith("vids-login://"):
                mode_vids_login(job.get("chat_id", ""))
            elif str(job.get("mode", "")).startswith("vids-gen://"):
                mode_vids_gen(job.get("chat_id", ""),
                              job.get("file_id", ""))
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
