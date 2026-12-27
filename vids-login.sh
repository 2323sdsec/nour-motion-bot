#!/bin/sh
# One-time sign-in, done by the account owner himself in the browser
# window this opens. No password passes through the bot or chat.
# Session is saved in vids-home/profile for vids_gen.py.
cd "$(dirname "$0")" || exit 1
mkdir -p vids-home/profile && chmod 700 vids-home
exec vendor/gflow-venv/bin/python - <<'PY'
from playwright.sync_api import sync_playwright
import os
base = os.getcwd()
with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(
        os.path.join(base, "vids-home", "profile"),
        executable_path="/opt/hatch/bin/hatch-chromium-sandbox",
        headless=False, viewport={"width": 1600, "height": 1000},
        args=["--no-sandbox", "--disable-dev-shm-usage"])
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://vids.new")
    print("Sign in yourself; waiting for the Vids editor...")
    page.wait_for_url("**docs.google.com/videos/**", timeout=900000)
    page.wait_for_timeout(5000)
    ctx.close()
    print("Signed in. Session saved; the bot can generate in Vids.")
PY
