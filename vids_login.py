#!/usr/bin/env python3
"""One-time Vids sign-in AT THE BOT, usable from the owner's iPhone.

The bot's own Chromium (persistent profile vids-home/profile) opens
Google Vids. Its screen is relayed through the owner's existing
Cloudflare Worker (/login routes, token-protected, 15 min) because
quick tunnels/SSH are blocked by this VM's egress; the bot sends the
link in Telegram. The owner taps/types on that page; the password goes
into Google's own page inside the bot's browser only — never through
Telegram, never logged or stored. On reaching the Vids editor the
session stays in the profile, vids-home/.signed-in is written, the
relay is closed, and the vids_gen watcher picks queued jobs up itself.
Run with vendor/gflow-venv/bin/python.
"""
import json
import os
import secrets
import time
import subprocess
from urllib.parse import unquote, urlparse
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
VIDS_HOME = os.path.join(BASE, "vids-home")
PROFILE = os.path.join(VIDS_HOME, "profile")
SIGNED_IN = os.path.join(VIDS_HOME, ".signed-in")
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
W, H = 1280, 800


def _proxy():
    # Independent host: worker URL defaults; auth is LOGIN_PROXY_KEY
    # if set, else the bot token (already a repo secret) -- no extra
    # secret needed. Returns (url, header_name, key).
    url = (os.environ.get("LOGIN_WORKER_URL", "").strip().rstrip("/")
           or "https://nour-motion-proxy.fsnoufh40.workers.dev")
    key = os.environ.get("LOGIN_PROXY_KEY", "").strip()
    if key:
        return url, "X-Proxy-Key", key
    key = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if key:
        return url, "X-Bot-Token", key
    with open(os.path.join(BASE, "proxy.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg["url"].rstrip("/"), "X-Proxy-Key", cfg["key"]


def _call(url, key, data=None, ctype="application/json", header="X-Proxy-Key"):
    # curl subprocess: urllib truncates through this VM's egress proxy
    # (same reason bot.py uses curl). Key via config file, never argv.
    with tempfile.NamedTemporaryFile("w", delete=False) as cfg:
        cfg.write(f'header = "{header}: {key}"\n')
        cfg.write(f'header = "Content-Type: {ctype}"\n')
        cfg.write('user-agent = "Mozilla/5.0 (compatible; NourMotionBot/1.0)"\n')
        cfg_path = cfg.name
    os.chmod(cfg_path, 0o600)
    try:
        cmd = ["curl", "-s", "--max-time", "30", "-K", cfg_path]
        if data is not None:
            cmd += ["--data-binary", "@-"]
        cmd.append(url)
        r = subprocess.run(cmd, input=data, capture_output=True,
                           timeout=40)
        if r.returncode != 0:
            raise RuntimeError(f"curl {r.returncode}")
        return r.stdout
    finally:
        os.unlink(cfg_path)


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


def main():
    from playwright.sync_api import sync_playwright
    os.makedirs(PROFILE, exist_ok=True)
    os.chmod(VIDS_HOME, 0o700)
    worker, header, key = _proxy()
    token = secrets.token_urlsafe(24)
    _call(worker + "/login/register", key,
          json.dumps({"token": token}).encode(), header=header)
    print("LOGIN_URL=" + f"{worker}/login?t={token}", flush=True)
    deadline = time.time() + 900
    ok = False
    try:
        with sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(
                PROFILE, executable_path=CHROME, headless=True,
                viewport={"width": W, "height": H},
                proxy=__import__("egress_proxy").browser_proxy(),
                args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            try:
                page.goto("https://vids.new",
                          wait_until="domcontentloaded", timeout=120000)
            except Exception as exc:
                print("goto error:", str(exc)[:150], flush=True)
            while time.time() < deadline:
                try:
                    for a in json.loads(
                            _call(worker + "/login/actions", key, header=header) or b"[]"):
                        try:
                            if a.get("type") == "click":
                                page.mouse.click(float(a["x"]) * W,
                                                 float(a["y"]) * H)
                            elif a.get("type") == "text":
                                page.keyboard.type(str(a.get("text", "")))
                            elif a.get("type") == "key":
                                page.keyboard.press(
                                    str(a.get("key", "Enter")))
                        except Exception:
                            pass
                    _call(worker + "/login/shot", key,
                          page.screenshot(type="jpeg", quality=55),
                          "image/jpeg", header=header)
                except Exception:
                    pass
                if "docs.google.com/videos" in page.url:
                    page.wait_for_timeout(4000)
                    ok = True
                    break
                page.wait_for_timeout(800)
            ctx.close()
    finally:
        try:
            _call(worker + "/login/close", key, b"{}", header=header)
        except Exception:
            pass
    if ok:
        with open(SIGNED_IN, "w") as f:
            f.write(str(int(time.time())))
        print("LOGIN_OK session saved at the bot", flush=True)
        return 0
    print("LOGIN_TIMEOUT no sign-in completed", flush=True)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
