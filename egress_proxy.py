"""Local CONNECT forwarder so the bot's Chromium can reach the web.

This VM's egress proxy requires auth that Chromium's proxy handling
fails here (ERR_PROXY_CONNECTION_FAILED), while curl works. Chromium
talks to this unauthenticated localhost proxy; it tunnels CONNECT
through the egress proxy with the env credentials. Credentials are
read from the environment at runtime, never written or logged.
"""
import base64
import os
import select
import socket
import threading
from urllib.parse import unquote, urlparse

_port = None
_lock = threading.Lock()


def _upstream():
    raw = os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY")
    if not raw:
        return None
    u = urlparse(raw)
    auth = ""
    if u.username:
        cred = f"{unquote(u.username)}:{unquote(u.password or '')}"
        auth = "Proxy-Authorization: Basic " + base64.b64encode(
            cred.encode()).decode() + "\r\n"
    return u.hostname, u.port, auth


def _pipe(a, b):
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 120)
            if not r:
                break
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except Exception:
        pass
    finally:
        for s in (a, b):
            try:
                s.close()
            except Exception:
                pass


def _handle(client, upstream):
    host, port, auth = upstream
    try:
        req = b""
        while b"\r\n\r\n" not in req and len(req) < 65536:
            chunk = client.recv(4096)
            if not chunk:
                return
            req += chunk
        first = req.split(b"\r\n")[0].decode(errors="ignore")
        parts = first.split(" ")
        if len(parts) < 2 or parts[0] != "CONNECT":
            client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            return
        target = parts[1]
        up = socket.create_connection((host, port), timeout=30)
        up.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
                   f"{auth}\r\n".encode())
        resp = b""
        while b"\r\n\r\n" not in resp and len(resp) < 65536:
            chunk = up.recv(4096)
            if not chunk:
                break
            resp += chunk
        if b" 200" not in resp.split(b"\r\n")[0]:
            client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            up.close()
            return
        client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        _pipe(client, up)
    except Exception:
        try:
            client.close()
        except Exception:
            pass


def browser_proxy():
    """Playwright proxy dict via the local forwarder, or None."""
    global _port
    upstream = _upstream()
    if not upstream:
        return None
    with _lock:
        if _port is None:
            srv = socket.socket()
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(64)
            _port = srv.getsockname()[1]

            def serve():
                while True:
                    try:
                        client, _ = srv.accept()
                    except Exception:
                        return
                    threading.Thread(target=_handle,
                                     args=(client, upstream),
                                     daemon=True).start()
            threading.Thread(target=serve, daemon=True).start()
    return {"server": f"http://127.0.0.1:{_port}"}
