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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file-id", default="")
    ap.add_argument("--chat-id", default="")
    ap.add_argument("--map-url", default="")
    ap.add_argument("--map-file", default="")
    ap.add_argument("--out", default=os.path.join(BASE, "output",
                                                  "actions-render.mp4"))
    args = ap.parse_args()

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
