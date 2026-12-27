// Arabic motion bot — Telegram proxy (Cloudflare Worker).
//
// The bot calls this Worker instead of api.telegram.org directly:
//   POST https://<worker>/getMe            -> https://api.telegram.org/bot<BOT_TOKEN>/getMe
//   POST https://<worker>/sendVideo        -> https://api.telegram.org/bot<BOT_TOKEN>/sendVideo
//   GET  https://<worker>/file/<file_path> -> https://api.telegram.org/file/bot<BOT_TOKEN>/<file_path>
//
// Secrets (set by the owner in Cloudflare: Settings -> Variables):
//   BOT_TOKEN  the raw BotFather token (digits, ":", letters) — never in code
//   PROXY_KEY  shared key; every request must send it as X-Proxy-Key
//
// The token is never logged or returned. Requests without the key get 403.

function keyMatches(given, expected) {
  if (!given || !expected || given.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < given.length; i++) {
    diff |= given.charCodeAt(i) ^ expected.charCodeAt(i);
  }
  return diff === 0;
}


// --- Vids sign-in relay (one-time, at the bot) ---
// The bot's own Chromium shows Google's sign-in page; this Worker only
// relays its screenshot and the owner's taps/typing for 15 minutes.
// Session token is registered by the bot (proxy-key auth); page routes
// require it. Passwords pass through to Google's page in the bot's
// browser only and are never logged or stored here (actions cache is
// cleared on every poll and on close).
async function cacheGet(env, name) {
  return await env.LOGIN_KV.get(name);
}
async function cachePut(env, name, body, type) {
  await env.LOGIN_KV.put(name, body, { expirationTtl: 1200 });
}
const LOGIN_PAGE = `<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>دخول Vids عند البوت</title>
<body style="font-family:sans-serif;margin:8px;background:#111;color:#eee">
<p>سجّل دخولك في صفحة قوقل تحت — هذا متصفح البوت نفسه، والجلسة تنحفظ
عنده. كلمة السر في صفحة قوقل فقط، لا تُحفظ ولا تُسجّل. الرابط مؤقت.</p>
<img id="s" style="width:100%;border:2px solid #555">
<div style="display:flex;gap:6px;margin-top:8px">
<input id="t" type="password" placeholder="اكتب هنا ثم إرسال"
 style="flex:1;font-size:18px;padding:10px">
<button onclick="send()" style="font-size:18px">إرسال</button>
<button onclick="key('Enter')" style="font-size:18px">⏎</button>
<button onclick="key('Backspace')" style="font-size:18px">⌫</button>
<button onclick="key('Tab')" style="font-size:18px">⇥</button></div>
<label><input type="checkbox" onchange="document.getElementById('t').type=this.checked?'text':'password'"> إظهار</label>
<script>
const T=new URLSearchParams(location.search).get('t');
const img=document.getElementById('s');
setInterval(()=>{img.src='/login/shot?t='+T+'&n='+Date.now()},1000);
img.onclick=e=>{const r=img.getBoundingClientRect();
 fetch('/login/act?t='+T,{method:'POST',body:JSON.stringify(
 {type:'click',x:(e.clientX-r.left)/r.width,y:(e.clientY-r.top)/r.height})})};
function send(){const i=document.getElementById('t');
 fetch('/login/act?t='+T,{method:'POST',body:JSON.stringify({type:'text',text:i.value})});i.value=''}
function key(k){fetch('/login/act?t='+T,{method:'POST',body:JSON.stringify({type:'key',key:k})})}
document.getElementById('t').addEventListener('keydown',e=>{if(e.key==='Enter')send()});
</script></body></html>`;

async function loginRelay(request, env, url) {
  const path = url.pathname;
  const botAuth = keyMatches(request.headers.get("X-Proxy-Key"), env.PROXY_KEY);
  if (path === "/login/register" && botAuth) {
    const { token } = await request.json();
    await cachePut(env, "token", token, "text/plain");
    await cachePut(env, "actions", "[]", "application/json");
    return new Response("ok");
  }
  if (path === "/login/shot" && request.method === "POST" && botAuth) {
    await cachePut(env, "shot", await request.arrayBuffer(), "image/jpeg");
    return new Response("ok");
  }
  if (path === "/login/actions" && botAuth) {
    const actions = (await cacheGet(env, "actions")) || "[]";
    await cachePut(env, "actions", "[]", "application/json");
    return new Response(actions, { headers: { "Content-Type": "application/json" } });
  }
  if (path === "/login/close" && botAuth) {
    for (const n of ["token", "shot", "actions"])
      await env.LOGIN_KV.delete(n);
    return new Response("ok");
  }
  const token = await cacheGet(env, "token");
  if (!token || !keyMatches(url.searchParams.get("t"), token))
    return new Response("Forbidden", { status: 403 });
  if (path === "/login")
    return new Response(LOGIN_PAGE, { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
  if (path === "/login/shot") {
    const shot = await env.LOGIN_KV.get("shot", "arrayBuffer");
    return shot ? new Response(shot, { headers: { "Content-Type": "image/jpeg", "Cache-Control": "no-store" } })
                : new Response("", { status: 404 });
  }
  if (path === "/login/act" && request.method === "POST") {
    const list = JSON.parse((await cacheGet(env, "actions")) || "[]");
    list.push(await request.json());
    await cachePut(env, "actions", JSON.stringify(list), "application/json");
    return new Response("ok");
  }
  return new Response("Not found", { status: 404 });
}


// --- Encrypted session state (KV) + Render keep-alive ---
// /state/session/<n|count>: Fernet-encrypted Vids/Flow session chunks
// from GitHub Actions runners (X-Proxy-Key auth, same as login relay).
// Nothing plaintext is stored; STATE_KEY lives only in Actions secrets.
async function handleState(request, env, url) {
  if (!keyMatches(request.headers.get("X-Proxy-Key"), env.PROXY_KEY)) {
    return new Response("Forbidden", { status: 403 });
  }
  const key = url.pathname.slice("/state/".length);
  if (!/^session\/(\d+|count)$/.test(key)) {
    return new Response("bad key", { status: 400 });
  }
  if (request.method === "PUT") {
    await env.LOGIN_KV.put("state:" + key, await request.arrayBuffer());
    return new Response("ok");
  }
  if (request.method === "GET") {
    const value = await env.LOGIN_KV.get("state:" + key, "arrayBuffer");
    return value ? new Response(value)
                 : new Response("", { status: 404 });
  }
  return new Response("method", { status: 405 });
}

export default {
  async fetch(request, env) {
    const _u = new URL(request.url);
    if (_u.pathname.startsWith("/login")) return loginRelay(request, env, _u);
    if (_u.pathname.startsWith("/state/")) return handleState(request, env, _u);
    if (!keyMatches(request.headers.get("X-Proxy-Key"), env.PROXY_KEY)) {
      return new Response("Forbidden", { status: 403 });
    }
    if (!env.BOT_TOKEN) {
      return new Response("BOT_TOKEN is not set", { status: 500 });
    }

    const url = new URL(request.url);
    const path = url.pathname;
    const upstream = path.startsWith("/file/")
      ? `https://api.telegram.org/file/bot${env.BOT_TOKEN}/${path.slice("/file/".length)}`
      : `https://api.telegram.org/bot${env.BOT_TOKEN}${path}`;

    const headers = new Headers(request.headers);
    headers.delete("X-Proxy-Key");
    headers.delete("Host");
    for (const name of [...headers.keys()]) {
      if (name.startsWith("cf-")) headers.delete(name);
    }

    const init = { method: request.method, headers, redirect: "follow" };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = request.body;
      init.duplex = "half";
    }
    const resp = await fetch(upstream + url.search, init);
    const body = await resp.arrayBuffer();
    return new Response(body, {
      status: resp.status,
      headers: {
        "Content-Type": resp.headers.get("Content-Type") || "application/json",
      },
    });
  },
  // Cron "*/10 * * * *": keep Render free front-end awake
  // (15-min idle spin-down). No-op until RENDER_URL var is set.
  async scheduled(event, env, ctx) {
    if (env.RENDER_URL) {
      ctx.waitUntil(fetch(env.RENDER_URL.replace(/\/$/, "") + "/health")
        .catch(() => {}));
    }
  },
};
