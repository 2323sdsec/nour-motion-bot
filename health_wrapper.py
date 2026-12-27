#!/usr/bin/env python3
"""Render front-end wrapper: serve /health on $PORT, run bot.py, restart it
if it exits. The Cloudflare Worker cron pings /health every 10 minutes so
the free service never reaches Render's 15-minute idle spin-down
(750 free instance-hours/month covers one service running 24/7)."""
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer


class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok" if self.path.startswith("/health") else b"nour-motion-bot"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def run_bot():
    while True:
        proc = subprocess.run([sys.executable, "bot.py"])
        print(f"bot.py exited {proc.returncode}; restarting in 5s", flush=True)
        time.sleep(5)


if __name__ == "__main__":
    threading.Thread(target=run_bot, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    print(f"health on :{port}", flush=True)
    HTTPServer(("0.0.0.0", port), Health).serve_forever()
