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

function authed(request, env) {
  return keyMatches(request.headers.get("X-Bot-Token"), env.BOT_TOKEN)
    || keyMatches(request.headers.get("X-Proxy-Key"), env.PROXY_KEY);
}

async function loginRelay(request, env, url) {
  const path = url.pathname;
  const botAuth = authed(request, env);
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
  if (!authed(request, env)) {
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

// --- Hidden GitHub dispatch token (added by owner inside Telegram) ---
// The bot deletes the owner's token message immediately and PUTs the
// value here. Stored in KV AES-GCM-encrypted with a key derived from
// BOT_TOKEN; only a caller presenting the bot token (the bot itself on
// Render) or the proxy key can read/replace it. First chat to save
// claims ownership; only that chat may replace/delete afterwards.
// The token is never logged or echoed.
async function ghTokenKey(env) {
  const digest = await crypto.subtle.digest(
    "SHA-256", new TextEncoder().encode(env.BOT_TOKEN || ""));
  return crypto.subtle.importKey("raw", digest, "AES-GCM", false,
                                 ["encrypt", "decrypt"]);
}
function b64(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s);
}
function unb64(text) {
  return Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
}
async function handleGhToken(request, env, url) {
  const authed = keyMatches(request.headers.get("X-Bot-Token"), env.BOT_TOKEN)
    || keyMatches(request.headers.get("X-Proxy-Key"), env.PROXY_KEY);
  if (!authed) return new Response("Forbidden", { status: 403 });
  const raw = await env.LOGIN_KV.get("gh-token");
  const saved = raw ? JSON.parse(raw) : null;
  const json = (obj, status = 200) => new Response(JSON.stringify(obj),
    { status, headers: { "Content-Type": "application/json",
                         "Cache-Control": "no-store" } });
  if (url.pathname === "/gh-token/status") {
    return json({ set: !!saved, owner: saved ? saved.owner : null });
  }
  if (request.method === "GET") {
    if (!saved) return json({ set: false, owner: null, token: "" });
    const plain = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: unb64(saved.iv) },
      await ghTokenKey(env), unb64(saved.ct));
    return json({ set: true, owner: saved.owner,
                  token: new TextDecoder().decode(plain) });
  }
  if (request.method === "PUT" || request.method === "POST") {
    const { owner, token, action } = await request.json();
    if (action === "delete") {
      if (saved && String(saved.owner) !== String(owner))
        return json({ ok: false, error: "owner mismatch" }, 403);
      await env.LOGIN_KV.delete("gh-token");
      return json({ ok: true });
    }
    if (!owner || !token) return json({ ok: false }, 400);
    if (saved && String(saved.owner) !== String(owner))
      return json({ ok: false, error: "owner mismatch" }, 403);
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const ct = await crypto.subtle.encrypt(
      { name: "AES-GCM", iv }, await ghTokenKey(env),
      new TextEncoder().encode(String(token)));
    await env.LOGIN_KV.put("gh-token", JSON.stringify(
      { owner: String(owner), iv: b64(iv), ct: b64(ct) }));
    return json({ ok: true });
  }
  if (request.method === "DELETE") {
    const { owner } = await request.json().catch(() => ({}));
    if (saved && String(saved.owner) !== String(owner))
      return json({ ok: false, error: "owner mismatch" }, 403);
    await env.LOGIN_KV.delete("gh-token");
    return json({ ok: true });
  }
  return new Response("method", { status: 405 });
}

// --- Job queue + live status indicator ---
// Render front-end pushes jobs here; the scheduled GitHub Actions run
// (cron */5) claims the oldest job and executes it. Every job also gets
// a status record (job:<id>) the bot polls to render a live indicator:
// queued with countdown to the next cron tick, running with stage,
// progress and heartbeat (stale heartbeat = probably off), done/failed.
// Auth: bot token or proxy key. Records hold only mode/chat/file_id.
function nextCronAt(now) {
  const step = 5 * 60 * 1000;
  return Math.floor(now / step) * step + step;
}
async function handleQueue(request, env, url) {
  if (!authed(request, env))
    return new Response("Forbidden", { status: 403 });
  const json = (obj, status = 200) => new Response(JSON.stringify(obj),
    { status, headers: { "Content-Type": "application/json",
                         "Cache-Control": "no-store" } });
  const now = Date.now();
  const saveJob = async (job) => {
    job.updated_at = Date.now();
    await env.LOGIN_KV.put("job:" + job.id, JSON.stringify(job),
                           { expirationTtl: 604800 });
    if (job.chat_id)
      await env.LOGIN_KV.put("lastjob:" + job.chat_id, job.id,
                             { expirationTtl: 604800 });
  };
  if ((url.pathname === "/queue/push" || url.pathname === "/queue/track")
      && request.method === "POST") {
    const { mode, chat_id, file_id, id } = await request.json();
    if (!mode || !chat_id) return json({ ok: false }, 400);
    const queued = url.pathname === "/queue/push";
    const job = {
      id: String(id || (now.toString(36)
            + Math.random().toString(36).slice(2, 10))),
      mode: String(mode), chat_id: String(chat_id),
      file_id: String(file_id || ""), at: now,
      status: queued ? "queued" : "running",
      stage: queued ? "queued" : "dispatched",
      progress: 0, total: 0, note: "",
      eta_at: queued ? nextCronAt(now) : now + 8 * 60 * 1000,
      heartbeat_at: queued ? 0 : now,
    };
    await saveJob(job);
    if (queued) {
      const key = "queue:" + String(now).padStart(14, "0") + ":" + job.id;
      await env.LOGIN_KV.put(key, JSON.stringify(job),
                             { expirationTtl: 604800 });
    }
    return json({ ok: true, queued, id: job.id, eta_at: job.eta_at,
                  now, next_cron_at: nextCronAt(now) });
  }
  if (url.pathname === "/queue/claim" && request.method === "POST") {
    const listed = await env.LOGIN_KV.list({ prefix: "queue:", limit: 5 });
    for (const { name } of listed.keys) {
      const raw = await env.LOGIN_KV.get(name);
      await env.LOGIN_KV.delete(name);
      if (!raw) continue;
      const job = JSON.parse(raw);
      if (!job.id) job.id = name.split(":").pop();
      job.status = "running"; job.stage = "claimed";
      job.heartbeat_at = now; job.claimed_at = now;
      job.eta_at = now + 8 * 60 * 1000;
      await saveJob(job);
      return json({ empty: false, job, now });
    }
    return json({ empty: true, now, next_cron_at: nextCronAt(now) });
  }
  if (url.pathname === "/queue/update" && request.method === "POST") {
    const body = await request.json();
    if (!body.id) return json({ ok: false }, 400);
    const raw = await env.LOGIN_KV.get("job:" + body.id);
    const job = raw ? JSON.parse(raw)
      : { id: String(body.id), chat_id: String(body.chat_id || ""),
          mode: "", at: now };
    for (const k of ["status", "stage", "note"])
      if (body[k] !== undefined) job[k] = String(body[k]).slice(0, 200);
    for (const k of ["progress", "total"])
      if (body[k] !== undefined) job[k] = Number(body[k]) || 0;
    if (body.eta_seconds !== undefined)
      job.eta_at = now + Math.max(0, Number(body.eta_seconds) || 0) * 1000;
    job.heartbeat_at = now;
    await saveJob(job);
    return json({ ok: true, now });
  }
  if (url.pathname === "/queue/job") {
    let id = url.searchParams.get("id") || "";
    const chat = url.searchParams.get("chat_id") || "";
    if (!id && chat) id = (await env.LOGIN_KV.get("lastjob:" + chat)) || "";
    const listed = await env.LOGIN_KV.list({ prefix: "queue:", limit: 100 });
    if (!id) return json({ job: null, pending: listed.keys.length,
                           now, next_cron_at: nextCronAt(now) });
    const raw = await env.LOGIN_KV.get("job:" + id);
    return json({ job: raw ? JSON.parse(raw) : null,
                  pending: listed.keys.length,
                  now, next_cron_at: nextCronAt(now) });
  }
  if (url.pathname === "/queue/status") {
    const listed = await env.LOGIN_KV.list({ prefix: "queue:", limit: 100 });
    return json({ pending: listed.keys.length, now,
                  next_cron_at: nextCronAt(now) });
  }
  return new Response("method", { status: 405 });
}

export default {
  async fetch(request, env) {
    const _u = new URL(request.url);
    if (_u.pathname.startsWith("/login")) return loginRelay(request, env, _u);
    if (_u.pathname.startsWith("/state/")) return handleState(request, env, _u);
    if (_u.pathname.startsWith("/gh-token")) return handleGhToken(request, env, _u);
    if (_u.pathname.startsWith("/queue/")) return handleQueue(request, env, _u);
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
  // (15-min idle spin-down), and wake GitHub Actions when jobs are
  // queued. GitHub's own */5 schedule is unreliable (most ticks are
  // delayed or dropped under load), so this Worker -- whose cron is
  // exact -- dispatches an empty run that claims the queue, using the
  // owner's hidden PAT from KV. Needs Actions:write (workflow
  // dispatch) or Contents:write (repository dispatch) on that PAT;
  // without either, GitHub 403s and the queue simply waits.
  async scheduled(event, env, ctx) {
    if (env.RENDER_URL) {
      ctx.waitUntil(fetch(env.RENDER_URL.replace(/\/$/, "") + "/health")
        .catch(() => {}));
    }
    ctx.waitUntil((async () => {
      try {
        const listed = await env.LOGIN_KV.list({ prefix: "queue:", limit: 1 });
        if (!listed.keys.length) return;
        const raw = await env.LOGIN_KV.get("gh-token");
        if (!raw) return;
        const saved = JSON.parse(raw);
        const plain = await crypto.subtle.decrypt(
          { name: "AES-GCM", iv: unb64(saved.iv) },
          await ghTokenKey(env), unb64(saved.ct));
        const token = new TextDecoder().decode(plain);
        const headers = { "Authorization": "Bearer " + token,
          "Accept": "application/vnd.github+json",
          "Content-Type": "application/json",
          "User-Agent": "NourMotionBot" };
        const repo = env.GH_REPO || "2323sdsec/nour-motion-bot";
        let resp = await fetch(
          `https://api.github.com/repos/${repo}/actions/workflows/render.yml/dispatches`,
          { method: "POST", headers, body: JSON.stringify(
            { ref: "main", inputs: { file_id: "", chat_id: "", map_url: "" } }) });
        if (resp.status === 403) {
          resp = await fetch(
            `https://api.github.com/repos/${repo}/dispatches`,
            { method: "POST", headers, body: JSON.stringify(
              { event_type: "render-map", client_payload: {} }) });
        }
      } catch (e) { /* queue waits for the next tick */ }
    })());
  },
};
