#!/usr/bin/env python3
"""Arabic Telegram motion-graphic bot (clean-room copy of the visible flow).

Menu -> "إنشاء فيديو جديد" -> send description lines -> MP4 back.
Uses only the Python standard library + Pillow + ffmpeg.
Token comes from the TELEGRAM_BOT_TOKEN environment variable (see README).
When that variable is absent (hosted copy on Muse's machine), the token is
applied through the Secure Vault credential surrogate for custom.telegram;
the real token never appears in this file, the environment, or the logs.
"""
import copy
import threading
import json
import os
import re
import subprocess
import sys
import time
import tempfile
import uuid

from engine import PACKS, THEMES, render_scenario, render_video
from ingest import extract_palette, load_scenarios, save_scenario
from map_extract import extract_map
import pipeline
import vids_bridge
import flow_gen
import vids_gen
import dispatch as gh_dispatch
import job_queue
import token_store

# Render front-end mode: chat/polling/dispatch only. Heavy Chromium
# generation + assembly run on GitHub Actions; session in Cloudflare KV.
FRONT_ONLY = os.environ.get("BOT_FRONT_ONLY", "").strip().lower() in ("1", "true", "yes")
from map_extract import _extract_map_ocr

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()

# Optional Telegram proxy (see README "حل البروكسي"): if proxy.json sits
# beside bot.py with {"url": "...", "key": "..."}, every Telegram call goes
# through that Worker with an X-Proxy-Key header and no token is needed
# here at all — the token lives only in the Worker's own secrets.
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_proxy():
    _u = os.environ.get("LOGIN_WORKER_URL", "").strip().rstrip("/")
    _k = os.environ.get("LOGIN_PROXY_KEY", "").strip()
    if _u and _k and os.environ.get("BOT_USE_PROXY", "").strip() in ("1", "true"):
        return {"url": _u, "key": _k}
    try:
        with open(os.path.join(_BASE_DIR, "proxy.json"),
                  encoding="utf-8") as fh:
            cfg = json.load(fh)
        url = str(cfg.get("url", "")).strip().rstrip("/")
        key = str(cfg.get("key", "")).strip()
        if url and key:
            return {"url": url, "key": key}
    except Exception:
        pass
    return None


PROXY = _load_proxy()


# Hosted credential candidates, tried in order until getMe succeeds:
# (credential name, api template, file template). The telegram-bot entry
# holds the value with the "bot" prefix included; the telegram entry holds
# the bare token.
_CANDIDATES = [
    ("custom.telegram-bot", "https://api.telegram.org/{}/{}",
     "https://api.telegram.org/file/{}/{}"),
    ("custom.telegram", "https://api.telegram.org/bot{}/{}",
     "https://api.telegram.org/file/bot{}/{}"),
]
_active = [0]


def _surrogate_url(template, credential):
    sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
    from dynamic_credentials import url_with_surrogate_path_segment
    return url_with_surrogate_path_segment(
        template, credential, allowed_hosts=["api.telegram.org"])


def api_url(method):
    if PROXY:
        return f"{PROXY['url']}/{method}"
    if TOKEN:
        return f"https://api.telegram.org/bot{TOKEN}/{method}"
    credential, template, _ = _CANDIDATES[_active[0]]
    return _surrogate_url(template.format("{}", method), credential)


def file_url(file_path):
    if PROXY:
        return f"{PROXY['url']}/file/{file_path}"
    if TOKEN:
        return f"https://api.telegram.org/file/bot{TOKEN}/{file_path}"
    credential, _, template = _CANDIDATES[_active[0]]
    return _surrogate_url(template.format("{}", file_path), credential)


def _headers(extra=None):
    headers = {"User-Agent": "Mozilla/5.0 (compatible; NourMotionBot/1.0)", "Accept-Encoding": "identity"}
    headers.update(extra or {})
    if PROXY:
        headers["X-Proxy-Key"] = PROXY["key"]
    return headers


def _curl(headers, args, input_bytes=None, max_time=60):
    """Run curl with headers in a 600 temp config file (no secrets on argv).

    urllib hung/truncated against the proxy here; curl (via the environment
    proxy, loaded from proxy-env by the systemd unit) is fast and reliable.
    """
    fd, cfg = tempfile.mkstemp(prefix="bot-curl-", suffix=".cfg")
    try:
        os.chmod(cfg, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for name, value in headers.items():
                esc = str(value).replace("\\", "\\\\").replace('"', '\\"')
                fh.write(f'header = "{name}: {esc}"\n')
        cmd = ["curl", "-sS", "--max-time", str(max_time),
               "-K", cfg] + args
        proc = subprocess.run(cmd, input=input_bytes, capture_output=True,
                              timeout=max_time + 15)
        if proc.returncode != 0:
            raise RuntimeError(
                f"curl exit {proc.returncode}: "
                f"{proc.stderr.decode('utf-8', 'replace').strip()[:200]}")
        return proc.stdout
    finally:
        try:
            os.unlink(cfg)
        except OSError:
            pass

state = {}  # chat_id -> {"stage": pack|color|text, "pack":..., "color":...}
last = {}   # chat_id -> last generated result, so edits build on it
_photo_error_sent = set()  # (chat_id, file_id) already told about a failed photo

MAIN_MENU = {
    "inline_keyboard": [
        [{"text": "🎬 إنشاء فيديو جديد", "callback_data": "new"}],
        [{"text": "🖼️ إضافة سيناريو من صورة", "callback_data": "ingest"}],
        [{"text": "🎬 رفع رفرنس لنسخ التكنيك", "callback_data": "reference"}],
        [{"text": "🌊 Flow — توليد المشاهد", "callback_data": "tool:flow"}],
        [{"text": "✨ Gemini — توليد المشاهد", "callback_data": "tool:gemini"}],
        [{"text": "🎬 Google Vids — توليد المشاهد", "callback_data": "tool:vids"}],
        [{"text": "👤 حسابي — بريدي وحالة الأدوات", "callback_data": "account"}],
        [{"text": "📊 الحالة — شغال؟ كم باقي؟", "callback_data": "status"}],
        [{"text": "🧹 Close all", "callback_data": "closeall"}],
        [{"text": "📂 سيناريوهاتي", "callback_data": "scenarios"}],
        [{"text": "👑 ملفي", "callback_data": "profile"},
         {"text": "📞 الدعم", "callback_data": "support"}],
    ]
}
EDIT_MENU = {"inline_keyboard": [
    [{"text": "✏️ تعديل", "callback_data": "edit"}],
    [{"text": "⬅️ العودة للقائمة الرئيسية", "callback_data": "menu"}]]}
BACK_MENU = {"inline_keyboard": [[{"text": "⬅️ العودة للقائمة الرئيسية", "callback_data": "menu"}]]}
PACK_MENU = {"inline_keyboard":
             [[{"text": "✨ تلقائي من الوصف", "callback_data": "pack:auto"}]] +
             [[{"text": p["label"], "callback_data": f"pack:{name}"}] for name, p in PACKS.items()] +
             [[{"text": "⬅️ رجوع", "callback_data": "menu"}]]}
COLOR_MENU = {"inline_keyboard":
              [[{"text": t["label"], "callback_data": f"color:{name}"}] for name, t in THEMES.items()] +
              [[{"text": "⬅️ رجوع", "callback_data": "menu"}]]}

def scenario_menu():
    rows = [[{"text": f"▶️ {sc['brand']}", "callback_data": f"scenario:{sc['slug']}"}]
            for sc in load_scenarios()]
    return {"inline_keyboard": rows + [[{"text": "⬅️ رجوع", "callback_data": "menu"}]]}


WELCOME = (
    "هلا والله 👋 أنا بوت الموشن، أكلمك هنا كشات وأصنع لك فيديو إعلان "
    "عمودي 1080×1920 بالعربي.\n\n"
    "وش تبغا اليوم؟ تقدر تقول لي مثلًا:\n"
    "• «ابغا فيديو لقهوة الصباح» ثم ترسل سطور المشاهد\n"
    "• ترسل صورة خريطة/ستوري بورد مباشرة وأركّبها على طول، بلا أسئلة — الخريطة كافية\n"
    "• «عندي رفرنس» وترسل الفيديو وأنسخ تكنيكه وإيقاعه وألوانه\n"
    "• «سيناريوهاتي» لعرض المحفوظة، أو «مساعدة»\n"
    "• أزرار Flow وGemini وGoogle Vids تحت: اختر أداة وأولّد مشاهد "
    "خريطتك فيها بحسابك الواحد وأجمعها لك\n"
    "• زر «👤 حسابي» تحت: بريدك وحالة الأدوات وروابط تسجيل الدخول، "
    "وفيه «🔑 إضافة التوكن (مخفي)»\n"
    "• «/closeall» أو زر «🧹 Close all»: يقفل كل المهام السابقة "
    "وينظّف قائمة الانتظار\n\n"
    "الأزرار تحت اختيارية، الكتابة تكفي."
)

HELP_TEXT = (
    "أكيد، أنا معك. تقدر تكلمني كذا:\n"
    "• إنشاء: «ابغا فيديو» ثم اسم المنتج في أول سطر وكل مشهد في سطر بعده.\n"
    "• خريطة: أرسل صورة الستوري بورد مباشرة وأركّبها على طول بلا أسئلة: "
    "أقرأ العلامة والمشاهد والألوان والعناوين من الخريطة نفسها.\n"
    "• رفرنس: قل «رفرنس» وأرسل الفيديو.\n"
    "• تعديل: بعد أي فيديو اكتب مثل «غيّر لون الخلفية إلى أخضر» أو «سرّع الفيديو».\n"
    "• «سيناريوهاتي» للمحفوظة، و«إلغاء» في أي وقت للبدء من جديد.\n"
    "• Flow / Gemini / Google Vids: اختر الزر أو قل «فلو»/«جيميناي»/"
    "«فيدز» مع الخريطة، أحطها في قائمة انتظار الأداة، تُولّد مشاهدها "
    "بحسابك الواحد، وأجمعها بالعناوين العربية والمؤثرات وأرسلها لك. "
    "خلص حد أداة؟ قل «خلص فلو» وأقترح غيرها. بلا كلمة سر عندي.\n"
    "• إقفال السابق: «/closeall» (أو «أقفل السابق»/«نظّف القديم») "
    "يقفل كل مهامك السابقة وينظّف قائمة الانتظار.\n"
    "وش نبدأ فيه؟"
)


def _norm(text):
    text = re.sub(r"[\u064b-\u0652]", "", text or "")
    return (text.translate(str.maketrans("إأآةى٠١٢٣٤٥٦٧٨٩", "اااهي0123456789"))
            .strip().lower())


_PACK_ALIASES = {
    "shawarma": ("شاورما", "مطعم", "لفه", "ساندويتش عربي"),
    "coffee": ("قهوه", "قهوة", "كوفي", "بن", "دله"),
    "pizza": ("بيتزا",),
    "burger": ("برجر", "برغر", "همبرجر"),
    "beauty": ("جمال", "عنايه", "مكياج", "عطر", "عطور", "سيروم", "بشره", "شعر"),
    "oud": ("عود", "بخور", "مبخره", "دهن"),
    "delivery": ("توصيل", "تطبيق", "دليفري", "طلبات", "متجر"),
}


def _pack_list_text():
    return "\n".join(f"{i}. {p['label']}" for i, p in enumerate(PACKS.values(), 1))


def _parse_pack(text):
    t = _norm(text)
    keys = list(PACKS)
    m = re.search(r"\b([1-9])\b", t)
    if m and 1 <= int(m.group(1)) <= len(keys) and len(t) <= 12:
        return keys[int(m.group(1)) - 1]
    if t in PACKS:
        return t
    for key, aliases in _PACK_ALIASES.items():
        if any(_norm(a) in t for a in aliases):
            return key
    return None


def _parse_number(text):
    t = _norm(text)
    m = re.search(r"\d+", t)
    if m:
        return int(m.group())
    words = {"اربعه": 4, "خمسه": 5, "سته": 6, "سبعه": 7, "ثمانيه": 8}
    return next((v for k, v in words.items() if k in t), 0)


def _is_cancel(text):
    return _norm(text) in ("الغاء", "إلغاء", "وقف", "رجوع", "القائمه", "القائمة",
                           "ابدأ من جديد", "ابدا من جديد", "/cancel")


def _is_close_all(text):
    """«/closeall» (also «أقفل السابق» / «نظّف القديم» / "close all")."""
    t = _norm(text).strip()
    t = t.split("@", 1)[0] if t.startswith("/") else t  # /closeall@BotName
    return t in ("/closeall", "closeall", "close all",
                 "اقفل السابق", "اقفل كل السابق", "اقفل السابق كله",
                 "نظف القديم", "نظف السابق", "نظف القائمه",
                 "نظف قائمه الانتظار")


def close_all_chat(chat_id):
    """Close all this chat's previous queued jobs and confirm in chat."""
    state.pop(chat_id, None)
    result = vids_bridge.close_previous_jobs(chat_id)
    closed, skipped = result["closed"], result["skipped"]
    if closed:
        brands = "، ".join(
            f"{j.get('brand') or j.get('job_id')} "
            f"({vids_bridge.TOOL_NAMES.get(j.get('tool'), j.get('tool') or '')})"
            for j in closed)
        text = (f"✅ قفلت كل السابق ونظّفت قائمة الانتظار: "
                f"{len(closed)} مهمة.\n{brands}\n"
                "أُرشفت ملفاتها، ما عاد تُولّد ولا تنتظر. "
                "أرسل خريطة جديدة متى ما بغيت.")
    else:
        text = ("✅ قائمة الانتظار نظيفة أصلًا، ما فيه مهام سابقة عندك. "
                "أرسل خريطة جديدة متى ما بغيت.")
    if skipped:
        text += (f"\nملحوظة: {len(skipped)} مهمة في التجميع الحين، "
                 "تركتها تكمل وترسل فيديوها.")
    send(chat_id, text, MAIN_MENU)
    return result


def _is_skip(text):
    return _norm(text) in ("-", "لا", "تخطي", "بدون", "ما فيه", "مافيه", "لا يوجد", "skip")


def _scenes_menu(prefix):
    return {"inline_keyboard": [
        [{"text": f"{n} مشاهد", "callback_data": f"{prefix}:{n}"} for n in (4, 5, 6)],
        [{"text": f"{n} مشاهد", "callback_data": f"{prefix}:{n}"} for n in (7, 8)]]}


def _pack_menu(prefix):
    return {"inline_keyboard":
            [[{"text": p["label"], "callback_data": f"{prefix}:{n}"}]
             for n, p in PACKS.items()]}


def call(method, payload=None, files=None):
    payload = payload or {}
    if files:
        args = []
        for key, value in payload.items():
            args += ["-F", f"{key}={value}"]
        for key, path in files.items():
            mime = "image/png" if str(path).lower().endswith(".png") else "video/mp4"
            args += ["-F", f"{key}=@{path};type={mime}"]
        args.append(api_url(method))
        headers = _headers()
        input_bytes = None
        max_time = 300
    else:
        args = ["--data-binary", "@-", api_url(method)]
        headers = _headers({"Content-Type": "application/json"})
        input_bytes = json.dumps(payload).encode()
        max_time = 40 if method == "getUpdates" else 60
    last = None
    for attempt in range(5):
        try:
            out = _curl(headers, args, input_bytes=input_bytes,
                        max_time=max_time)
            return json.loads(out)
        except Exception as exc:
            last = exc
            if attempt == 4:
                raise
            time.sleep(2)
    raise last


def send(chat_id, text, menu=None):
    payload = {"chat_id": chat_id, "text": text}
    if menu:
        payload["reply_markup"] = menu
    try:
        return call("sendMessage", payload)
    except Exception as exc:
        print("send error:", str(exc)[:160], flush=True)
        return {}


def handle_callback(cb):
    chat_id = cb["message"]["chat"]["id"]
    data = cb.get("data", "")
    call("answerCallbackQuery", {"callback_query_id": cb["id"]})
    if data == "new":
        state[chat_id] = {"stage": "pack"}
        send(chat_id, "تمام، نسوي فيديو جديد 🎬\nوش حزمة العناصر الأقرب؟ اكتب اسمها أو رقمها، أو قل «تلقائي»:\n"
                      + _pack_list_text(), PACK_MENU)
    elif data.startswith("pack:"):
        state.setdefault(chat_id, {})["pack"] = data.split(":", 1)[1]
        state[chat_id]["stage"] = "color"
        send(chat_id, "حلو. ووش لون الخلفية؟ اكتبه أو اختر: داكن، كريمي، أخضر، بنفسجي، أحمر، بني ذهبي.", COLOR_MENU)
    elif data.startswith("color:"):
        state.setdefault(chat_id, {})["color"] = data.split(":", 1)[1]
        state[chat_id]["stage"] = "text"
        send(chat_id, "آخر شي: أرسل اسم المنتج في أول سطر، وبعده كل مشهد في سطر (حتى ٤ مشاهد).\n\n"
                      "مثال:\nقهوة الصباح\nقهوتك على مزاجك\nمن أجود أنواع البن\nتوصيل سريع لبابك")
    elif data == "ingest":
        state[chat_id] = {"stage": "ingest_image"}
        send(chat_id, "تمام، أرسل صورة الخريطة/الستوري بورد هنا وأركّبها مباشرة، بلا أسئلة.")
    elif data == "scenarios":
        list_scenarios_chat(chat_id)
    elif data.startswith("scenario:"):
        slug = data.split(":", 1)[1]
        sc = next((x for x in load_scenarios() if x["slug"] == slug), None)
        if not sc:
            send(chat_id, "ما لقيت هذا السيناريو. قل «سيناريوهاتي» وأعرض لك المحفوظة.")
            return
        render_saved_scenario(chat_id, sc)
    elif data == "edit":
        if chat_id not in last:
            send(chat_id, "لسه ما عندك فيديو أعدّل عليه. وش نسوي أول؟ فيديو جديد، ولا ترسل خريطة؟")
        else:
            state[chat_id] = {"stage": "edit"}
            send(chat_id, "أكيد، وش التعديل؟ اكتبه لي كذا:\n" + EDIT_EXAMPLES)
    elif data == "reference":
        state[chat_id] = {"stage": "reference_media"}
        send(chat_id, "تمام، أرسل فيديو الرفرنس (أو صورة)، وأحلّل مدته وألوانه وعدد مشاهده وإيقاعه، "
                      "ثم أركّب فيديوك بنفس التكنيك.\nحدّ صريح: أنسخ التكنيك والإيقاع والألوان، "
                      "لا محتوى الرفرنس ولا عناصره حرفيًا.")
    elif data.startswith("ref_scenes:"):
        st = state.setdefault(chat_id, {})
        st["scenes"] = int(data.split(":", 1)[1])
        st["stage"] = "ref_brand"
        send(chat_id, f"تمام، {st['scenes']} مشاهد. وش اسم علامتك؟")
    elif data.startswith("ref_pack:"):
        st = state.setdefault(chat_id, {})
        st["pack"] = data.split(":", 1)[1]
        st["stage"] = "ref_headlines"
        send(chat_id, f"حلو. أرسل عناوين المشاهد بالترتيب، عنوان لكل مشهد في سطر ({st.get('scenes', 6)} عناوين).")
    elif data == "pipeline" or data.startswith("tool:"):
        start_tool(chat_id, data.split(":", 1)[1] if ":" in data else "vids")
    elif data == "status":
        send_status(chat_id)
    elif data == "account":
        state[chat_id] = {"stage": "account"}
        send_account(chat_id)
    elif data == "vids_login":
        start_vids_login(chat_id)
    elif data == "gh_token":
        start_gh_token(chat_id)
    elif data == "gh_token_delete":
        delete_gh_token(chat_id)
    elif data == "closeall":
        close_all_chat(chat_id)
    elif data == "profile":
        send(chat_id, "ملفك: توليد غير محدود، بدون دفع وبدون علامة مائية.\nالحزم: "
                      + "، ".join(p["label"] for p in PACKS.values())
                      + "\nوش تبغا نسوي؟")
    elif data == "support":
        send(chat_id, "أنا معك. أركّب من مكتبة عناصر جاهزة، فإذا منتجك خارج الحزم يحتاج حزمة عناصر جديدة أولًا. "
                      "قل لي وش واجهك وأساعدك، أو اكتب «مساعدة».")
    else:
        state.pop(chat_id, None)
        send(chat_id, WELCOME, MAIN_MENU)


def _download(url, path, timeout=120):
    last = None
    for attempt in range(8):
        try:
            _curl(_headers(), ["-o", path, url], max_time=timeout)
            if os.path.getsize(path) > 0:
                return path
            raise RuntimeError("downloaded file is empty")
        except Exception as exc:
            last = exc
            time.sleep(2)
    raise last


def download_photo(msg, chat_id):
    file_id = msg["photo"][-1]["file_id"]
    info = call("getFile", {"file_id": file_id})["result"]
    url = file_url(info["file_path"])
    os.makedirs("scenarios/inbox", exist_ok=True)
    path = f"scenarios/inbox/{chat_id}-{int(time.time())}.jpg"
    return _download(url, path, timeout=60)


def finalize_ingest(chat_id, st):
    """Render straight from what was extracted from the map — no questions."""
    sc = save_scenario(st["image"], st["brand"], st.get("pack", "coffee"),
                       st.get("code", ""), st.get("site", ""),
                       st.get("headlines", []), scenes=st.get("scenes"),
                       palette=st.get("palette"),
                       durations=st.get("durations"),
                       duration=st.get("duration"), frames=st.get("frames"),
                       scene_elements=st.get("scene_elements"),
                       scene_captions=st.get("scene_captions"),
                       price=st.get("price", ""), cta=st.get("cta", ""),
                       scene_images=st.get("scene_images"),
                       bg_color=st.get("bg_color"),
                       scene_bgs=st.get("scene_bgs"))
    state.pop(chat_id, None)
    last[chat_id] = {"scenario": copy.deepcopy(sc)}
    send(chat_id, "أركّب المشاهد الحين، لحظة.")
    out = f"output/{sc['slug']}-{int(time.time())}.mp4"
    os.makedirs("output", exist_ok=True)
    try:
        result = render_scenario(sc, out)
        send(chat_id, "خلصت، أرسل الفيديو…")
        call("sendVideo", {"chat_id": chat_id,
                           "caption": f"⚡ {sc['brand']} — من خريطتك",
                           "reply_markup": json.dumps(EDIT_MENU)},
             files={"video": out})
        ask_after_video(chat_id)
    except Exception as exc:
        print("render error:", exc, flush=True)
        send(chat_id, "صار خطأ أثناء التركيب. السيناريو محفوظ في «سيناريوهاتي»، تقدر تطلب توليده من جديد.")


# --- Live status indicator: شغال/طافي + كم باقي ---
# One message per job, edited every 15s from the KV job record:
# queued -> countdown to the next */5 cron tick; running -> stage,
# scene progress bar, ETA countdown and heartbeat age (stale
# heartbeat = probably off); done/failed -> final state.
_STAGE_AR = {
    "queued": "في الطابور، أنتظر دور التوليد",
    "dispatched": "أُرسلت للتوليد",
    "claimed": "بدأ التوليد فعليًا",
    "extracting": "أقرأ الخريطة وأجهّز المشاهد",
    "generating": "أولّد المشاهد في Google Vids",
    "assembling": "أجمّع الفيديو بالعناوين والمؤثرات",
    "login": "أفتح متصفح الدخول على Vids",
    "done": "خلصت ✅",
    "failed": "تعثّرت",
}
_STAGE_FRAC = {"queued": 0.05, "dispatched": 0.1, "claimed": 0.15,
               "extracting": 0.25, "login": 0.4, "assembling": 0.9,
               "done": 1.0, "failed": 1.0}


def _mmss(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _bar(frac):
    filled = max(1 if frac > 0 else 0, min(10, round(frac * 10)))
    return "▰" * filled + "▱" * (10 - filled)


def status_text(data, chat_id=None):
    """Render the indicator from a job_queue.job_status() payload."""
    now = (data.get("now") or int(time.time() * 1000)) / 1000.0
    job = data.get("job")
    pending = data.get("pending", 0)
    lines = ["📊 مؤشر الحالة"]
    if not job:
        lines.append("🟢 البوت شغال (ردّي هذا دليله).")
        lines.append(f"الطابور: {pending} مهمة تنتظر.")
        lines.append("ما عندك مهمة جارية — أرسل خريطة وأبدأ، "
                     "وأوريك العدّاد هنا لحظة بلحظة.")
        return "\n".join(lines)
    status = job.get("status", "")
    stage = job.get("stage", status)
    eta = (job.get("eta_at") or 0) / 1000.0
    heartbeat = (job.get("heartbeat_at") or 0) / 1000.0
    started = (job.get("at") or 0) / 1000.0
    progress, total = job.get("progress") or 0, job.get("total") or 0
    if stage == "generating" and total:
        frac = 0.3 + 0.55 * min(1.0, progress / total)
    else:
        frac = _STAGE_FRAC.get(stage, 0.1)
    if status == "queued":
        wait = eta - now
        if wait > 0:
            lines.append("🟡 شغال — مهمتك في الطابور.")
            lines.append(f"⏳ يبدأ التوليد خلال {_mmss(wait)} "
                         "(دورة كل ٥ دقائق).")
        elif now - started > 12 * 60:
            lines.append("🔴 ما بدأ التوليد من زمان — يمكن جدولة "
                         "التوليد واقفة/طافية. أعد إرسال الخريطة، "
                         "وإذا تكرر أخبرني هنا.")
            lines.append(f"⏳ منتظرة من {_mmss(now - started)}.")
        else:
            lines.append("🟠 شغال بس دور التوليد متأخر شوي عن موعده.")
            lines.append(f"⏳ منتظرة من {_mmss(now - started)} — "
                         "عادة يبدأ بأي لحظة.")
    elif status == "running":
        age = now - heartbeat if heartbeat else 9999
        if age <= 150:
            lines.append("🟢 شغال الحين — التوليد ماشي.")
        else:
            lines.append(f"🔴 ما فيه نبض من {_mmss(age)} — يمكن "
                         "التوليد طفى/تعطّل. إذا زاد عن ٥ دقائق "
                         "أعد إرسال الخريطة.")
        lines.append(f"المرحلة: {_STAGE_AR.get(stage, stage)}"
                     + (f" — مشهد {progress}/{total}"
                        if stage == "generating" and total else ""))
        if eta > now:
            lines.append(f"⏳ الباقي تقريبًا {_mmss(eta - now)}.")
        elif age <= 150:
            lines.append("⏳ قرب يخلص — أطول من التقدير شوي.")
    elif status == "done":
        lines.append("✅ خلصت المهمة — الفيديو/النتيجة وصلك هنا فوق.")
    elif status == "failed":
        lines.append("🔴 تعثّرت المهمة"
                     + (f": {job.get('note')}" if job.get("note") else "")
                     + ". أعد إرسال الخريطة.")
    else:
        lines.append(f"الحالة: {status}")
    lines.append(f"{_bar(frac)} {int(frac * 100)}٪")
    if pending:
        lines.append(f"بالطابور بعدك: {pending} مهمة.")
    lines.append("يتحدّث هذا المؤشر كل ١٥ ثانية. أو اكتب «الحالة» "
                 "أي وقت.")
    return "\n".join(lines)


def send_status(chat_id):
    try:
        data = job_queue.job_status(chat_id=chat_id)
    except Exception:
        data = {"job": None, "pending": 0}
    send(chat_id, status_text(data, chat_id),
         {"inline_keyboard": [[
             {"text": "📊 تحديث الحالة", "callback_data": "status"}],
             [{"text": "⬅️ القائمة الرئيسية", "callback_data": "menu"}]]})


def start_status_indicator(chat_id, job_id):
    """Send the indicator message and keep editing it until done."""
    if not job_id:
        return
    try:
        data = job_queue.job_status(job_id=job_id)
    except Exception:
        data = {"job": {"status": "queued", "stage": "queued",
                        "at": int(time.time() * 1000),
                        "eta_at": int(time.time() * 1000) + 300000},
                "pending": 0, "now": int(time.time() * 1000)}
    result = send(chat_id, status_text(data, chat_id))
    msg_id = ((result or {}).get("result") or {}).get("message_id")
    if not msg_id:
        return

    def _watch():
        last_text = None
        deadline = time.time() + 45 * 60
        while time.time() < deadline:
            time.sleep(15)
            try:
                data = job_queue.job_status(job_id=job_id)
            except Exception:
                continue
            text = status_text(data, chat_id)
            if text != last_text:
                last_text = text
                try:
                    call("editMessageText",
                         {"chat_id": chat_id, "message_id": msg_id,
                          "text": text})
                except Exception:
                    pass
            job = data.get("job") or {}
            if job.get("status") in ("done", "failed"):
                return
    threading.Thread(target=_watch, daemon=True).start()



def handle_map_photo(chat_id, msg, vids=False, tool=None):
    """A map image is enough: extract everything and render, zero questions.
    With tool set, the map is queued for Flow/Gemini/Vids generation
    (OCR blueprint locally; generation in Muse's signed-in session for
    that tool; assembly automatic when clips land in the job inbox)."""
    # Direct generation from his account by default (Google Vids);
    # local work is assembly only, never the broken local render.
    tool = tool or "vids"
    if FRONT_ONLY:
        photos = msg.get("photo") or []
        file_id = photos[-1].get("file_id", "") if photos else ""
        if not file_id:
            send(chat_id, "أرسل الخريطة كصورة هنا.")
            return
        last[chat_id] = {"file_id": file_id, "tool": tool}
        state.pop(chat_id, None)
        if tool != "vids":
            send(chat_id, "في وضع الاستضافة المستقلة التوليد الحين عبر "
                          "Google Vids في GitHub Actions. أرسلها لفيدز "
                          "أو قل «فيدز».", tool_menu(tool))
            return
        ok, queued, note, job_id = gh_dispatch.dispatch_or_queue(
            "vids-gen://", chat_id, file_id)
        if ok:
            send(chat_id, "استلمت الخريطة ✅ "
                          + ("حطيتها في طابور التوليد. " if queued else
                             "أرسلتها للتوليد في Google Vids بحسابك. ")
                          + "المؤشر تحت يوريك شغال/طافي وكم باقي، "
                          "ويتحدّث كل ١٥ ثانية.", tool_menu(tool))
            start_status_indicator(chat_id, job_id)
        else:
            send(chat_id, "استلمت الخريطة بس تعثّر بدء التوليد: "
                          f"{note}. أعد إرسالها بعد شوي.")
        return
    try:
        image = download_photo(msg, chat_id)
    except Exception as exc:
        print("photo download error:", exc, flush=True)
        fid = msg["photo"][-1].get("file_unique_id") or msg["photo"][-1].get("file_id")
        if (chat_id, fid) not in _photo_error_sent:
            _photo_error_sent.add((chat_id, fid))
            send(chat_id, "وصلتني الصورة بس تعثّر تنزيلها. أعد إرسالها مرة ثانية.")
        return
    if tool:
        name = vids_bridge.TOOL_NAMES[tool]
        send(chat_id, f"استلمت الخريطة لـ{name} ✅ أقرأها وأحطها في قائمة الانتظار…")
        try:
            info = _extract_map_ocr(image)
        except Exception as exc:
            print("tool ocr error:", exc, flush=True)
            info = {"brand": "علامتي", "pack": "coffee", "scenes": 6,
                    "headlines": [], "code": "", "site": "", "palette": None,
                    "durations": [], "duration": None, "frames": None}
        sc = save_scenario(image, info.get("brand", "علامتي"),
                           info.get("pack", "coffee"), info.get("code", ""),
                           info.get("site", ""), info.get("headlines", []),
                           scenes=info.get("scenes"),
                           palette=info.get("palette"),
                           durations=info.get("durations"),
                           duration=info.get("duration"),
                           frames=info.get("frames"),
                           scene_elements=info.get("scene_elements"),
                           scene_captions=info.get("scene_captions"),
                           price=info.get("price", ""), cta=info.get("cta", ""),
                           scene_images=info.get("scene_images"),
                           bg_color=info.get("bg_color"),
                           scene_bgs=info.get("scene_bgs"))
        state.pop(chat_id, None)
        last[chat_id] = {"scenario": copy.deepcopy(sc)}
        job = vids_bridge.create_job(chat_id, sc, image, tool=tool)
        send(chat_id,
             f"في قائمة انتظار {name} 🎬 {sc.get('brand', '')} — "
             f"{job['scenes']} مشاهد عمودية.\n"
             f"سيُولّد كل مشهد في {name} بحسابك الواحد، ثم أجمعها "
             "بالعناوين العربية والمؤثرات وأرسل الفيديو هنا. "
             "ما تحتاج تسوي شي. خلص حدّها؟ قل «خلص "
             + {"flow": "فلو", "gemini": "جيميناي", "vids": "فيدز"}[tool]
             + "» وأقترح أداة ثانية.", tool_menu(tool))
        _vids_waiting_note(chat_id, tool)
        return
    return

# --- Flow + Vids + Gemini pipeline (one account, honest limits) ---
def _pipeline_scenario(chat_id):
    entry = last.get(chat_id) or {}
    if entry.get("scenario"):
        return copy.deepcopy(entry["scenario"])
    scenarios = load_scenarios()
    return copy.deepcopy(scenarios[-1]) if scenarios else None


def _send_pipeline_prompt(chat_id, pstate):
    scene = pipeline.next_scene(pstate)
    if scene is None:
        assemble_pipeline(chat_id, pstate)
        return
    p = pstate["prompts"][scene - 1]
    ref = p.get("reference") or ""
    ref_path = ref if os.path.isabs(ref) else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), ref)
    if ref and os.path.isfile(ref_path):
        try:
            call("sendPhoto", {"chat_id": chat_id,
                               "caption": f"مرجع مشهد {scene}: «{p['headline']}»"},
                 files={"photo": ref_path})
        except Exception as exc:
            print("pipeline photo error:", exc, flush=True)
    send(chat_id, pipeline.prompt_text(pstate, scene))


TOOL_WORDS = {"flow": "فلو", "gemini": "جيميناي", "vids": "فيدز"}


def tool_menu(exclude=None):
    rows = [[{"text": f"{'🌊' if t == 'flow' else '✨' if t == 'gemini' else '🎬'} "
                       f"{vids_bridge.TOOL_NAMES[t]}",
              "callback_data": f"tool:{t}"}]
            for t in ("flow", "gemini", "vids") if t != exclude]
    rows.append([{"text": "👤 حسابي", "callback_data": "account"}])
    rows.append([{"text": "⬅️ القائمة الرئيسية", "callback_data": "menu"}])
    return {"inline_keyboard": rows}


def start_tool(chat_id, tool="vids"):
    """Queue the last map for Flow/Gemini/Vids, or ask for a map."""
    tool = tool if tool in vids_bridge.TOOL_NAMES else "vids"
    name = vids_bridge.TOOL_NAMES[tool]
    if FRONT_ONLY:
        entry = last.get(chat_id) or {}
        if tool == "vids" and entry.get("file_id"):
            ok, queued, note, job_id = gh_dispatch.dispatch_or_queue(
                "vids-gen://", chat_id, entry["file_id"])
            send(chat_id, ("حطيتها في طابور التوليد ✅ المؤشر تحت "
                           "يوريك كم باقي."
                           if queued else
                           "أرسلتها للتوليد في Google Vids ✅ "
                           "المؤشر تحت يوريك كم باقي.")
                 if ok else f"تعثّر بدء التوليد: {note}")
            if ok:
                start_status_indicator(chat_id, job_id)
            return
        state[chat_id] = {"stage": "tool_map", "tool": tool}
        send(chat_id, f"تمام، {name} 🎬 أرسل صورة الخريطة هنا "
                      "وأبدأ التوليد مباشرة.")
        return
    sc = _pipeline_scenario(chat_id)
    if not sc:
        state[chat_id] = {"stage": "tool_map", "tool": tool}
        send(chat_id, f"تمام، {name} 🎬 أرسل صورة الخريطة هنا "
                      "وأحطها في قائمة الانتظار مباشرة.")
        return
    job = vids_bridge.create_job(chat_id, sc, tool=tool)
    state.pop(chat_id, None)
    send(chat_id,
         f"في قائمة انتظار {name} 🎬 {sc.get('brand', '')} — "
         f"{job['scenes']} مشاهد عمودية.\n"
         f"سيُولّد كل مشهد في {name} بحسابك الواحد، ثم أجمعها "
         "بالعناوين العربية والمؤثرات وأرسل الفيديو هنا. "
         "ما تحتاج تسوي شي. خلص حدّها؟ قل «خلص "
         + TOOL_WORDS[tool] + "» وأقترح أداة ثانية.", tool_menu(tool))


def start_pipeline(chat_id):
    start_tool(chat_id, "vids")


def handle_pipeline_clip(chat_id, msg):
    pstate = pipeline.load_state(chat_id)
    if not pstate:
        start_pipeline(chat_id)
        return
    scene = pipeline.next_scene(pstate)
    if scene is None:
        assemble_pipeline(chat_id, pstate)
        return
    try:
        path = download_media(msg, chat_id)
    except Exception as exc:
        print("pipeline clip error:", exc, flush=True)
        send(chat_id, "تعثّر تنزيل المقطع. أعد إرساله.")
        return
    pstate["clips"][str(scene)] = path
    pipeline.save_state(chat_id, pstate)
    done = len(pstate["clips"])
    send(chat_id, f"وصل مقطع مشهد {scene} ✅ ({done}/{len(pstate['prompts'])})")
    _send_pipeline_prompt(chat_id, pstate)


def assemble_pipeline(chat_id, pstate):
    send(chat_id, "أركّب المقاطع بتوقيتات الخريطة مع العناوين والمؤثرات…")
    out = f"output/pipeline-{chat_id}-{int(time.time())}.mp4"
    os.makedirs("output", exist_ok=True)
    try:
        result = pipeline.assemble(pstate["scenario"], pstate["clips"], out)
    except Exception as exc:
        print("pipeline assemble error:", exc, flush=True)
        send(chat_id, "صار خطأ في التجميع. المقاطع محفوظة، قل «ركّب» للمحاولة من جديد.")
        return
    if result["missing"]:
        send(chat_id, "مشاهد بلا مقطع ركّبتها بمحركي المحلي من عناصر الخريطة: "
                      + "، ".join(str(i) for i in result["missing"]))
    last[chat_id] = {"scenario": copy.deepcopy(pstate["scenario"])}
    call("sendVideo", {"chat_id": chat_id,
                       "caption": f"⚡ {pstate['scenario'].get('brand', '')} — Flow/Vids + تركيب البوت",
                       "reply_markup": json.dumps(EDIT_MENU)},
         files={"video": out})
    ask_after_video(chat_id)


def handle_pipeline_text(chat_id, text):
    """Returns True if handled inside the pipeline stage."""
    pstate = pipeline.load_state(chat_id)
    if not pstate:
        return False
    t = _norm(text)
    if "حدود" in t or "نقاط" in t:
        send(chat_id, pipeline.LIMITS_TEXT)
        return True
    for tool, words in (("flow", ("خلص فلو", "انتهى فلو", "خلصت نقاط فلو")),
                        ("vids", ("خلص فيدز", "انتهى فيدز", "خلصت نقاط فيدز")),
                        ("gemini", ("خلص جيميناي", "انتهى جيميناي", "خلص جيمناي"))):
        if any(w in t for w in words):
            nxt = pipeline.mark_exhausted(pstate, tool)
            pipeline.save_state(chat_id, pstate)
            if nxt == "local":
                send(chat_id, "خلص حد Flow وVids وGemini. أكمّل الباقي بمحركي المحلي "
                              "من عناصر الخريطة، بلا توليد خارجي.")
                assemble_pipeline(chat_id, pstate)
            else:
                name = {"vids": "Google Vids", "gemini": "Gemini"}.get(nxt, "Flow")
                send(chat_id, f"تمام، انتقلنا إلى {name} بحسابك نفسه.")
                _send_pipeline_prompt(chat_id, pstate)
            return True
    if t in ("ركب", "ركّب", "جمع", "جمّع", "خلصت", "تمام ركب"):
        assemble_pipeline(chat_id, pstate)
        return True
    if t in ("صوره", "صورة", "برومبت صوره", "برومبت صورة"):
        scene = pipeline.next_scene(pstate)
        if scene:
            send(chat_id, "برومبت صورة العنصر:\n\n"
                          + pstate["prompts"][scene - 1]["image_prompt"])
        return True
    if "برومبت" in t or t in ("التالي", "المشهد اللي بعده"):
        _send_pipeline_prompt(chat_id, pstate)
        return True
    if _intent(text) in ("create", "map", "reference", "scenarios", "help"):
        state.pop(chat_id, None)
        return False
    send(chat_id, "أنا بانتظار مقطع المشهد الحالي. أرسله هنا، أو قل «برومبت» "
                  "لإعادة البرومبت، «خلص فلو»/«خلص فيدز» عند انتهاء الحد، "
                  "أو «ركّب» للتجميع بما وصل.")
    return True



_vids_login_proc = None


def start_vids_login(chat_id):
    """One-time sign-in at the bot itself, from the iPhone: the bot
    opens its own Chromium on Vids and sends a temporary protected
    link showing that browser. Password is typed into Google's page
    in the bot's browser only — never in Telegram, never logged."""
    global _vids_login_proc
    if FRONT_ONLY:
        ok, queued, note, job_id = gh_dispatch.dispatch_or_queue(
            "vids-login://", chat_id)
        send(chat_id, ("طلب الدخول في الطابور — رابط الدخول يوصلك "
                       "هنا خلال ٥ دقائق كحد أقصى. سجّل مرة واحدة "
                       "في صفحة قوقل، والجلسة تنحفظ مشفّرة."
                       if queued else
                       "أفتح متصفح التوليد على Vids وأرسل لك رابط "
                       "دخول مؤقتًا هنا خلال لحظات… سجّل مرة واحدة "
                       "في صفحة قوقل، والجلسة تنحفظ مشفّرة، وبعدها "
                       "أولّد وحدي.")
             if ok else f"تعثّر بدء الدخول: {note}. حاول بعد شوي.")
        if ok:
            start_status_indicator(chat_id, job_id)
        return
    if vids_gen.auth_ready():
        send(chat_id, "✅ جلسة Vids مسجلة عندي أصلًا، أولّد من حسابك مباشرة.")
        return
    if _vids_login_proc is not None and _vids_login_proc.poll() is None:
        send(chat_id, "صفحة الدخول مفتوحة أصلًا — أكمل من الرابط اللي أرسلته.")
        return
    send(chat_id, "أفتح متصفحي على Vids وأرسل لك رابط دخول مؤقتًا…")
    venv_py = os.path.join(_BASE_DIR, "vendor", "gflow-venv", "bin", "python")
    if not os.path.isfile(venv_py):
        venv_py = sys.executable  # independent host: playwright in main env
    _vids_login_proc = subprocess.Popen(
        [venv_py, os.path.join(_BASE_DIR, "vids_login.py")],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def _watch(proc=_vids_login_proc):
        sent = False
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("LOGIN_URL=") and not sent:
                sent = True
                url = line.split("=", 1)[1]
                send(chat_id,
                     "🔐 سجّل دخولك مرة واحدة من هذا الرابط (متصفحي أنا، "
                     "والجلسة تنحفظ عندي — كلمة السر في صفحة قوقل فقط، "
                     "لا هنا ولا تُحفظ). الرابط يموت بعد الدخول أو ١٥ دقيقة. "
                     "بعدها أولّد المهام المنتظرة وحدي.",
                     {"inline_keyboard": [[
                         {"text": "🔐 دخول Vids عند البوت", "url": url}]]})
            elif line.startswith("LOGIN_OK"):
                send(chat_id, "✅ تم الدخول عندي. أولّد المهام المنتظرة الحين "
                              "وأرسل الفيديو هنا.")
            elif line.startswith("LOGIN_"):
                send(chat_id, "ما اكتمل الدخول. اضغط «🔐 دخول Vids عند "
                              "البوت» في «حسابي» وحاول مرة ثانية.")
        proc.wait()
    threading.Thread(target=_watch, daemon=True).start()


def _vids_waiting_note(chat_id, tool):
    """Honest status instead of silent waiting when no bot session."""
    if FRONT_ONLY:
        return False
    if tool == "vids" and not vids_gen.auth_ready():
        send(chat_id,
             "⚠️ بصراحة: مهمتك في الانتظار لأن جلسة Vids لسه ما تسجّلت "
             "عندي أنا (تسجيلك في متصفحك/سفاري ما يوصلني). سجّل مرة "
             "واحدة عندي وبعدها أولّد وحدي كل مرة.",
             {"inline_keyboard": [[
                 {"text": "🔐 دخول Vids عند البوت",
                  "callback_data": "vids_login"}]]})
        return True
    return False


def _gh_token_owner_ok(chat_id):
    """First chat to save claims the token slot; only it may change it.
    OWNER_CHAT_ID env var, when set, overrides the claim."""
    owner_env = os.environ.get("OWNER_CHAT_ID", "").strip()
    if owner_env:
        return str(chat_id) == owner_env
    owner = token_store.status().get("owner")
    return owner is None or str(owner) == str(chat_id)


def start_gh_token(chat_id):
    """Hidden token entry: paste in chat, message deleted instantly."""
    if not _gh_token_owner_ok(chat_id):
        send(chat_id, "إضافة التوكن لصاحب البوت فقط.")
        return
    state[chat_id] = {"stage": "gh_token"}
    send(chat_id,
         "🔑 الصق التوكن هنا في رسالة واحدة.\n"
         "• أحذف رسالتك فور وصولها، ولا يظهر التوكن ولا يُسجّل.\n"
         "• لو جاء على أسطر متعددة أنظّفه بنفسي.\n"
         "• يتحقق منه عند GitHub ثم ينحفظ مشفّرًا، ويبقى حتى بعد "
         "نوم الاستضافة.\n"
         "أو قل «إلغاء».")


def handle_gh_token_text(chat_id, msg, text):
    """Delete first, then validate + save. Never echo the value."""
    try:
        call("deleteMessage", {"chat_id": chat_id,
                               "message_id": msg["message_id"]})
    except Exception:
        pass
    state.pop(chat_id, None)
    if not _gh_token_owner_ok(chat_id):
        send(chat_id, "حذفت الرسالة. إضافة التوكن لصاحب البوت فقط.")
        return
    token = token_store.clean_token(text)
    if not token:
        send(chat_id, "حذفت الرسالة. ما عرفت التوكن — الصقه كاملًا من "
                      "«حسابي» ← «🔑 إضافة التوكن (مخفي)».")
        return
    ok, code = token_store.verify_with_github(token, gh_dispatch.REPO)
    if not ok:
        send(chat_id, "حذفت الرسالة. GitHub رفض التوكن"
                      + (f" (HTTP {code})" if code else "")
                      + " — تأكد أنه جديد وبصلاحية Actions على "
                        "المستودع، ثم أعد إضافته من «حسابي».")
        return
    try:
        token_store.save(chat_id, token)
    except Exception:
        send(chat_id, "حذفت الرسالة، والتوكن سليم، بس تعذّر حفظه "
                      "مشفّرًا الحين. أعد المحاولة بعد لحظات.")
        return
    send(chat_id, "✅ انحفظ التوكن مخفيًا ومشفّرًا. رسالتك انحذفت، "
                  "وما يحتاج تضيفه في الاستضافة. أرسل الخريطة وأولّد.",
         MAIN_MENU)


def delete_gh_token(chat_id):
    if not _gh_token_owner_ok(chat_id):
        send(chat_id, "حذف التوكن لصاحب البوت فقط.")
        return
    try:
        token_store.delete(chat_id)
        send(chat_id, "🗑 انحذف التوكن المحفوظ. أضف واحدًا جديدًا من "
                      "«حسابي» متى ما بغيت.")
    except Exception:
        send(chat_id, "تعذّر حذف التوكن الحين. حاول بعد لحظات.")


ACCOUNT_MENU = {"inline_keyboard": [
    [{"text": "🔐 دخول Flow", "url": "https://labs.google/fx/tools/flow"},
     {"text": "🔐 دخول Gemini", "url": "https://gemini.google.com"},
     {"text": "🔐 دخول Vids عند البوت", "callback_data": "vids_login"}],
    [{"text": "🔑 إضافة التوكن (مخفي)", "callback_data": "gh_token"},
     {"text": "🗑 حذف التوكن", "callback_data": "gh_token_delete"}],
    [{"text": "🌊 Flow", "callback_data": "tool:flow"},
     {"text": "✨ Gemini", "callback_data": "tool:gemini"},
     {"text": "🎬 Vids", "callback_data": "tool:vids"}],
    [{"text": "⬅️ القائمة الرئيسية", "callback_data": "menu"}]]}


def account_view(chat_id):
    account = pipeline.load_account(chat_id)
    jobs = [j for j in vids_bridge.list_jobs(
        statuses=("queued", "generating", "assembling", "done", "failed"))
        if j.get("chat_id") == chat_id]
    waiting = sum(1 for j in jobs if j["status"] in
                  ("queued", "generating", "assembling"))
    done = sum(1 for j in jobs if j["status"] == "done")
    latest = (f"آخر طلب: {jobs[-1].get('brand', '')} — {jobs[-1]['status']}"
              if jobs else "لا طلبات بعد")
    per_tool = "، ".join(
        f"{vids_bridge.TOOL_NAMES[t]}: "
        f"{sum(1 for j in jobs if j.get('tool', 'vids') == t)}"
        for t in ("flow", "gemini", "vids"))
    return (
        "👤 حسابك هنا في البوت:\n"
        f"• البريد: {account.get('email') or 'لسه ما أضفته — اكتب: بريدي name@gmail.com'}\n"
        "• الأدوات: Flow وGemini وGoogle Vids بحسابك الواحد، بلا تدوير.\n"
        f"• الطلبات: {waiting} في الانتظار/التوليد، {done} اكتمل ({per_tool}). {latest}\n"
        "• عند آخر تحقق: Flow ‏Pro ورصيده ٨ وحدات يتجدد ١١ يناير، "
        "وVids ‏٤٩٧ ثانية — يُعاد التحقق قبل التوليد. Gemini بالمفتاح "
        "المتصل لفهم الخريطة وبجلسته للتوليد.\n\n"
        "كيف يشتغل؟ اختر أداة من الأزرار تحت أو قل «فلو»/«جيميناي»/"
        "«فيدز» مع الخريطة، أحطها في قائمة الانتظار، ويُقاد التوليد من "
        "جلسة الأداة المسجلة بحسابك عندي أنا، ثم أجمع المقاطع "
        "بالعناوين العربية والمؤثرات وأرسلها هنا. خلص حد أداة؟ قل "
        "«خلص فلو» مثلًا وأقترح غيرها.\n"
        f"• جلسة Vids عندي: {'محفوظة مشفّرة للتوليد المستقل — الدخول مرة واحدة من الزر تحت' if FRONT_ONLY else ('مسجلة ✅ أولّد وحدي' if vids_gen.auth_ready() else 'لسه ما تسجّلت — اضغط «🔐 دخول Vids عند البوت» مرة واحدة')}\n"
        f"• توكن GitHub: {'محفوظ مخفيًا ومشفّرًا ✅' if token_store.status()['set'] else 'غير مضبوط — اضغط «🔑 إضافة التوكن (مخفي)» تحت والصقه، أحذف رسالتك فورًا'}\n"
        "بلا كلمة سر داخل تيليجرام أبدًا: الدخول من الزر تحت في صفحة "
        "قوقل داخل متصفحي، والجلسة تنحفظ عندي. عدّل بريدك بكتابة: بريدي name@gmail.com — "
        "أو «احذف حسابي».")


def send_account(chat_id, prefix=""):
    send(chat_id, (prefix + "\n" if prefix else "") + account_view(chat_id),
         ACCOUNT_MENU)


def handle_account_text(chat_id, text):
    """Non-secret account card only; reject anything secret-looking."""
    t = _norm(text)
    account = pipeline.load_account(chat_id)
    if "توكن" in t or "token" in t:
        if any(w in t for w in ("احذف", "حذف")):
            delete_gh_token(chat_id)
        else:
            start_gh_token(chat_id)
        return True
    if re.search(r"(كلمه السر|كلمة السر|password|api[_ -]?key)", t) \
            and not any(w in t for w in ("بريدي", "فعّل", "فعل", "نقاط", "احذف")):
        send(chat_id, pipeline.ACCOUNT_NOTE)
        return True
    if "احذف حسابي" in t:
        pipeline.save_account(chat_id, {})
        state.pop(chat_id, None)
        send(chat_id, "حذفت بيانات حسابك المحفوظة عندي.")
        return True
    m = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    if m:
        account["email"] = m.group(0)
        pipeline.save_account(chat_id, account)
        send_account(chat_id, "حفظت البريد ✅")
        return True
    tool_words = {"flow": ("فلو", "flow"), "vids": ("فيدز", "vids"),
                  "gemini": ("جيميناي", "جيمناي", "gemini")}
    if any(w in t for w in ("فعل", "فعّل", "مفعله", "مفعلة")):
        account["tools"] = [k for k, words in tool_words.items()
                            if any(w in t for w in words)]
        pipeline.save_account(chat_id, account)
        send_account(chat_id, "حفظت الأدوات المفعلة ✅")
        return True
    if "نقاط" in t:
        num = re.search(r"\d+", t)
        tool = next((k for k, words in tool_words.items()
                     if any(w in t for w in words)), None)
        if tool and num:
            account.setdefault("points", {})[tool] = num.group(0)
            pipeline.save_account(chat_id, account)
            send_account(chat_id, "حفظت النقاط ✅")
            return True
        send(chat_id, "اكتبها كذا: «نقاط فيدز ٤٩٧».")
        return True
    if _intent(text) in ("create", "map", "reference", "scenarios", "help") \
            or str(_intent(text)).startswith("tool:"):
        state.pop(chat_id, None)
        return False
    send_account(chat_id)
    return True


def ask_after_video(chat_id):
    state[chat_id] = {"stage": "after_video"}
    send(chat_id, "تبغا تعديل؟ اكتبه لي على طول، مثل: «غيّر لون الخلفية إلى أخضر» "
                  "أو «سرّع الفيديو». وإذا تمام قل «تمام».", EDIT_MENU)


def render_description(chat_id, text, st=None):
    st = st or {}
    state.pop(chat_id, None)
    send(chat_id, "تمام، بدأت أركّب فيديوك…")
    send(chat_id, "أركّب المشاهد الحين، لحظة.")
    out = f"output/{chat_id}-{int(time.time())}.mp4"
    os.makedirs("output", exist_ok=True)
    try:
        pack = st.get("pack")
        pack = None if pack in (None, "auto") else pack
        result = render_video(text, out, pack_name=pack,
                              color=st.get("color", "dark"))
        last[chat_id] = {"prompt": text, "pack": result["pack"],
                         "color": st.get("color", "dark"),
                         "brand": result["brand"], "lines": result["lines"],
                         "cta": "اطلبها الحين", "speed": 1.0}
        send(chat_id, "خلصت، أرسل الفيديو…")
        call("sendVideo",
             {"chat_id": chat_id, "caption": "⚡ تم الإنشاء بواسطة بوت الموشن العربي",
              "reply_markup": json.dumps(EDIT_MENU)},
             files={"video": out})
        ask_after_video(chat_id)
    except Exception as exc:
        print("render error:", exc, flush=True)
        send(chat_id, "صار خطأ أثناء التركيب. جرّب ترسل النص بسطور أقصر، أو قل «مساعدة».")


def render_saved_scenario(chat_id, sc):
    state.pop(chat_id, None)
    last[chat_id] = {"scenario": copy.deepcopy(sc)}
    send(chat_id, f"تمام، بدأت أركّب فيديو {sc['brand']} من السيناريو المحفوظ…")
    send(chat_id, "أركّب المشاهد الحين، لحظة.")
    out = f"output/{sc['slug']}-{int(time.time())}.mp4"
    os.makedirs("output", exist_ok=True)
    try:
        result = render_scenario(sc, out)
        send(chat_id, "خلصت، أرسل الفيديو…")
        call("sendVideo", {"chat_id": chat_id,
                           "caption": f"⚡ {sc['brand']} — من سيناريو محفوظ",
                           "reply_markup": json.dumps(EDIT_MENU)},
             files={"video": out})
        ask_after_video(chat_id)
    except Exception as exc:
        print("render error:", exc, flush=True)
        send(chat_id, "صار خطأ أثناء التركيب. جرّب مرة ثانية.")


def list_scenarios_chat(chat_id):
    scenarios = load_scenarios()
    if not scenarios:
        state.pop(chat_id, None)
        send(chat_id, "لسه ما عندك سيناريوهات محفوظة. أرسل صورة خريطة وأضيفها لك، أو قل «ابغا فيديو».")
        return
    state[chat_id] = {"stage": "chat_scenarios"}
    lines = "\n".join(f"{i}. {sc['brand']} ({sc.get('scenes', len(sc.get('headlines', [])))} مشاهد)"
                      for i, sc in enumerate(scenarios, 1))
    send(chat_id, "هذي سيناريوهاتك المحفوظة:\n" + lines +
         "\nاكتب رقم السيناريو أو اسم علامته وأولّد فيديوه.", scenario_menu())


def _intent(text):
    t = _norm(text)
    if any(w in t for w in ("مساعده", "وش تقدر", "كيف استخدم", "كيف اشتغل", "help")):
        return "help"
    if any(w in t for w in ("سيناريوهاتي", "المحفوظه", "سيناريو محفوظ", "عرض السيناريوهات")):
        return "scenarios"
    if any(w in t for w in ("حسابي", "بيانات حسابي", "اضف حسابي", "أضف حسابي")):
        return "account"
    if any(w in t for w in ("فيدز", "vids", "قوقل فيدز", "جوجل فيدز")):
        return "tool:vids"
    if any(w in t for w in ("جيميناي", "جيمناي", "gemini")):
        return "tool:gemini"
    if any(w in t for w in ("فلو", "flow")):
        return "tool:flow"
    if any(w in t for w in ("رفرنس", "مرجع", "انسخ التكنيك", "نفس التكنيك", "زي هذا الفيديو")):
        return "reference"
    if any(w in t for w in ("خريطه", "ستوري بورد", "ستوريبورد", "صوره سيناريو", "اضف سيناريو", "أضف سيناريو")):
        return "map"
    if any(w in t for w in ("تعديل", "عدل", "غيّر", "غير ", "سرع", "بطئ", "ابطئ")):
        return "edit"
    if any(w in t for w in ("فيديو", "اعلان", "إعلان", "اصنع", "انشئ", "أنشئ", "سوّي", "سوي لي", "ابغا", "أبغا", "ابي ", "أبي")):
        return "create"
    if t in ("سلام", "السلام عليكم", "هلا", "مرحبا", "هاي", "صباح الخير", "مساء الخير"):
        return "greeting"
    if any(w in t for w in ("شكرا", "يعطيك العافيه", "ممتاز", "تمام", "حلو")):
        return "thanks"
    return None


def handle_message(msg):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or msg.get("caption") or "").strip()
    st = state.get(chat_id, {})
    stage = st.get("stage", "")

    # --- media first: a map photo sent directly starts the chat flow ---
    if msg.get("photo") or msg.get("video") or msg.get("document"):
        if stage == "pipeline" and (msg.get("video") or msg.get("document")):
            handle_pipeline_clip(chat_id, msg)
            return
        if stage == "reference_media" or _intent(text) == "reference" or msg.get("video"):
            state[chat_id] = {"stage": "reference_media"}
            handle_reference_media(chat_id, msg, state[chat_id])
            return
        if msg.get("photo"):
            _it = _intent(text)
            handle_map_photo(
                chat_id, msg,
                tool=(st.get("tool") if stage in ("vids_map", "tool_map")
                      else _it.split(":", 1)[1]
                      if str(_it).startswith("tool:") else None))
            return

    if not text:
        send(chat_id, "وصلتني رسالتك. اكتب لي وش تبغا، أو أرسل صورة خريطة، أو قل «مساعدة».")
        return
    # Hidden token: a pasted PAT anywhere is deleted + saved, never echoed.
    if stage == "gh_token" and not _is_cancel(text):
        handle_gh_token_text(chat_id, msg, text)
        return
    if token_store.looks_like_token(text):
        handle_gh_token_text(chat_id, msg, text)
        return
    if text.startswith("/token"):
        start_gh_token(chat_id)
        return
    if text.startswith("/start"):
        state.pop(chat_id, None)
        send(chat_id, WELCOME, MAIN_MENU)
        return
    if text.startswith("/help"):
        send(chat_id, HELP_TEXT, MAIN_MENU)
        return
    if _is_cancel(text):
        state.pop(chat_id, None)
        send(chat_id, "تمام، وقّفنا هنا. وش تبغا نسوي الحين؟ فيديو جديد، خريطة، رفرنس، ولا سيناريوهاتك؟", MAIN_MENU)
        return
    if text.startswith("/status") or _norm(text) in (
            "الحاله", "الحالة", "كم باقي", "شغال", "طافي", "المؤشر"):
        send_status(chat_id)
        return
    if text.startswith("/vidslogin"):
        start_vids_login(chat_id)
        return
    if _is_close_all(text):
        close_all_chat(chat_id)
        return


    # --- ongoing chat stages ---
    if stage == "account":
        if handle_account_text(chat_id, text):
            return
    if stage == "pipeline":
        if handle_pipeline_text(chat_id, text):
            return
    if stage in ("vids_map", "tool_map"):
        _name = vids_bridge.TOOL_NAMES.get(st.get("tool", "vids"), "Google Vids")
        send(chat_id, f"أنا بانتظار صورة الخريطة لـ{_name}، أرسلها هنا. أو قل «إلغاء».")
        return
    if stage == "ingest_image":
        send(chat_id, "أنا بانتظار صورة الخريطة، أرسلها هنا وأركّبها مباشرة. أو قل «إلغاء».")
        return
    if stage == "reference_media":
        send(chat_id, "أرسل فيديو الرفرنس هنا وأحلّله، أو قل «إلغاء».")
        return
    if stage in ("ref_scenes", "ref_brand", "ref_pack", "ref_headlines"):
        handle_reference_text(chat_id, text, st)
        return
    if stage == "edit":
        handle_edit_text(chat_id, text)
        return
    if stage == "after_video":
        intent = _intent(text)
        if _norm(text) in ("تمام", "لا", "لا شكرا", "خلاص", "ممتاز", "حلو", "يعطيك العافيه") or intent == "thanks":
            state.pop(chat_id, None)
            send(chat_id, "تمام، الفيديو جاهز عندك. إذا بغيت شي ثاني أنا هنا: فيديو جديد، خريطة، أو رفرنس.")
            return
        if intent in ("create", "map", "reference", "scenarios", "help"):
            state.pop(chat_id, None)  # fall through to intent routing below
        else:
            handle_edit_text(chat_id, text)
            return
    if stage == "chat_scenarios":
        scenarios = load_scenarios()
        num = _parse_number(text)
        sc = None
        if 1 <= num <= len(scenarios):
            sc = scenarios[num - 1]
        else:
            sc = next((x for x in scenarios if _norm(x["brand"]) in _norm(text)), None)
        if sc:
            render_saved_scenario(chat_id, sc)
        else:
            send(chat_id, "ما عرفت أي سيناريو. اكتب رقمه أو اسم علامته، أو قل «إلغاء».")
        return
    if stage == "pack":
        pack = None if "تلقائي" in text or _norm(text) == "auto" else _parse_pack(text)
        if pack is None and "تلقائي" not in text:
            send(chat_id, "ما عرفت الحزمة. اكتب رقمها أو اسمها، أو قل «تلقائي»:\n" + _pack_list_text(), PACK_MENU)
            return
        st["pack"] = pack or "auto"
        st["stage"] = "color"
        send(chat_id, "حلو. ووش لون الخلفية؟ داكن، كريمي، أخضر، بنفسجي، أحمر، أو بني ذهبي.", COLOR_MENU)
        return
    if stage == "color":
        t = _norm(text)
        color = next((k for k, v in THEMES.items()
                      if k == t or _norm(v["label"].split(" ", 1)[-1]) in t), None)
        if not color:
            send(chat_id, "ما عرفت اللون. اختر: داكن، كريمي، أخضر، بنفسجي، أحمر، بني ذهبي.", COLOR_MENU)
            return
        st["color"] = color
        st["stage"] = "text"
        send(chat_id, "تمام. أرسل اسم المنتج في أول سطر، وبعده كل مشهد في سطر (حتى ٤ مشاهد).")
        return
    if stage in ("text", "chat_create"):
        render_description(chat_id, text, st)
        return

    # --- free-text intents ---
    if chat_id in last and re.match(r"(غيّر|غير|عدّل|سرّع|سرع|بطّئ|بطئ|أضف|اضف|احذف)", text):
        handle_edit_text(chat_id, text)
        return
    _ex = next((t for t, w in TOOL_WORDS.items()
                if f"خلص {w}" in _norm(text) or f"انتهى {w}" in _norm(text)), None)
    if _ex:
        send(chat_id, f"خلص حد {vids_bridge.TOOL_NAMES[_ex]}. "
                      "أقترح تكمل بأداة ثانية بحسابك نفسه، اختر:",
             tool_menu(_ex))
        return
    intent = _intent(text)
    if intent == "greeting":
        send(chat_id, "هلا فيك 👋 وش نسوي اليوم؟ فيديو جديد، ترسل خريطة، رفرنس، ولا أعرض سيناريوهاتك؟", MAIN_MENU)
    elif intent == "help":
        send(chat_id, HELP_TEXT, MAIN_MENU)
    elif intent == "scenarios":
        list_scenarios_chat(chat_id)
    elif intent == "account":
        state[chat_id] = {"stage": "account"}
        send_account(chat_id)
    elif str(intent).startswith("tool:"):
        start_tool(chat_id, intent.split(":", 1)[1])
    elif intent == "reference":
        state[chat_id] = {"stage": "reference_media"}
        send(chat_id, "تمام، أرسل فيديو الرفرنس هنا. أحلّل مدته وألوانه ومشاهده وإيقاعه، "
                      "وأركّب فيديوك بنفس التكنيك — لا أنسخ محتواه ولا عناصره حرفيًا.")
    elif intent == "map":
        state[chat_id] = {"stage": "ingest_image"}
        send(chat_id, "تمام، أرسل صورة الخريطة/الستوري بورد هنا وأركّبها مباشرة، بلا أسئلة.")
    elif intent == "edit":
        if chat_id in last:
            state[chat_id] = {"stage": "edit"}
            send(chat_id, "أكيد، وش التعديل؟ اكتبه لي مثل: «غيّر عنوان المشهد الثاني إلى: اطلب بثواني».")
        else:
            send(chat_id, "لسه ما عندك فيديو أعدّل عليه. نسوي واحد أول؟ قل «ابغا فيديو» أو أرسل خريطة.")
    elif intent == "create":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        pack = _parse_pack(text)
        if len(lines) >= 3 and not any(w in _norm(lines[0]) for w in ("ابغا", "فيديو", "اعلان")):
            render_description(chat_id, text, {"pack": pack})
            return
        state[chat_id] = {"stage": "chat_create", "pack": pack}
        send(chat_id, "تمام، نسوي فيديو 🎬 أرسل اسم المنتج في أول سطر، وبعده كل مشهد في سطر (حتى ٤ مشاهد).\n\n"
                      "مثال:\nقهوة الصباح\nقهوتك على مزاجك\nمن أجود أنواع البن\nتوصيل سريع لبابك")
    elif intent == "thanks":
        send(chat_id, "العفو، حاضر لك. وش تبغا نسوي بعد؟")
    else:
        send(chat_id, "فهمت عليك جزئيًا، بس وضّح لي أكثر: تبغا فيديو جديد، ترسل خريطة، رفرنس، "
                      "تعديل على آخر فيديو، ولا سيناريوهاتك المحفوظة؟ اكتبها بكلماتك وأمشي معك.", MAIN_MENU)


def _vids_watcher():
    """Assemble Vids jobs automatically when their clips arrive."""
    while True:
        try:
            for job in vids_bridge.ready_jobs():
                chat_id = job.get("chat_id")
                vids_bridge.set_status(job["job_id"], "assembling")
                try:
                    result = vids_bridge.assemble_job(job)
                    vids_bridge.set_status(job["job_id"], "done",
                                           output=result["out"],
                                           missing=result["missing"])
                    if chat_id:
                        last[chat_id] = {"scenario": copy.deepcopy(
                            result["scenario"])}
                        _tn = vids_bridge.TOOL_NAMES.get(
                            job.get("tool", "vids"), "Google Vids")
                        send(chat_id, f"خلص توليد {_tn} وجمعتها ✅ أرسل الفيديو…")
                        call("sendVideo",
                             {"chat_id": chat_id,
                              "caption": f"⚡ {job.get('brand', '')} — "
                                         f"{_tn} + تجميع البوت",
                              "reply_markup": json.dumps(EDIT_MENU)},
                             files={"video": result["out"]})
                        ask_after_video(chat_id)
                except Exception as exc:
                    print("tool assemble error:", exc, flush=True)
                    vids_bridge.set_status(job["job_id"], "failed",
                                           error=str(exc)[:200])
                    if chat_id:
                        send(chat_id, "وصلت المقاطع بس تعثّر التجميع. "
                                      "المقاطع محفوظة، أصلحها وأعيد التجميع.")
        except Exception as exc:
            print("tool watcher error:", exc, flush=True)
        time.sleep(5)


def main():
    if not PROXY and not TOKEN and not os.path.isfile(
            "/opt/muse/skills/custom-connector-setup/bin/dynamic_credentials.py"):
        raise SystemExit(
            "خطأ: متغير TELEGRAM_BOT_TOKEN غير مضبوط. "
            "ضعه في إعدادات الاستضافة (Variables) ثم أعد التشغيل.")
    me = None
    while me is None:  # retry until a credential works (e.g. token re-entered)
        for idx in range(1 if PROXY else len(_CANDIDATES)):
            _active[0] = idx
            try:
                me = call("getMe")["result"]
                break
            except Exception as exc:
                label = "proxy" if PROXY else _CANDIDATES[idx][0]
                print(f"getMe error [{label}]:", exc, flush=True)
        if me is None:
            time.sleep(15)
    print(f"البوت شغال: {me.get('first_name')} (@{me.get('username')})", flush=True)
    try:  # show /closeall in Telegram's command menu
        call("setMyCommands", {"commands": [
            {"command": "start", "description": "القائمة الرئيسية"},
            {"command": "closeall",
             "description": "Close all — أقفل كل السابق ونظّف الانتظار"},
            {"command": "status",
             "description": "الحالة — شغال/طافي وكم باقي"},
            {"command": "vidslogin",
             "description": "دخول Vids عند البوت مرة واحدة"},
            {"command": "help", "description": "مساعدة"},
        ]})
    except Exception as exc:
        print("setMyCommands error:", exc, flush=True)
    if FRONT_ONLY:
        print("front-only: generation/assembly watchers OFF "
              "(GitHub Actions dispatches instead)", flush=True)
    else:
        threading.Thread(target=_vids_watcher, daemon=True).start()
        print("vids watcher: on (scenarios/vids-queue)", flush=True)
        flow_gen.set_notify(send)
        vids_gen.set_notify(send)
        flow_gen.start_watcher()
        vids_gen.start_watcher()
    offset = 0
    while True:
        try:
            updates = call("getUpdates", {"offset": offset, "timeout": 10}).get("result", [])
        except Exception as exc:
            print("getUpdates error:", exc, flush=True)
            time.sleep(3)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            try:
                if "callback_query" in update:
                    handle_callback(update["callback_query"])
                elif "message" in update:
                    handle_message(update["message"])
            except Exception as exc:  # one bad update must not kill the bot
                print("update error:", exc, flush=True)



# --- edits after generation: «ابغا يقبل ويعدل اذا طلبت تعديل» ---
EDIT_EXAMPLES = (
    "✏️ اكتب تعديلك بالعربي، مثال:\n"
    "• غيّر عنوان المشهد الثاني إلى: اطلب بثواني\n"
    "• غيّر اسم العلامة إلى: قهوة الصباح\n"
    "• غيّر لون الخلفية إلى أخضر (أو كود مثل #0F4333)\n"
    "• غيّر اللون الرئيسي إلى ذهبي\n"
    "• سرّع الفيديو / بطّئ الفيديو\n"
    "• أضف كود خصم M10 / احذف الكود\n"
    "• أضف موقع montje.com / احذف الموقع\n"
    "كل تعديل يبني على النسخة الأخيرة.")

_ORDINALS = {"الأول": 1, "الاول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4,
             "الخامس": 5, "السادس": 6, "السابع": 7, "الثامن": 8}
_COLORS = {"أخضر": "#147A4D", "اخضر": "#147A4D", "أحمر": "#C0272D",
           "احمر": "#C0272D", "أزرق": "#1D5FA8", "ازرق": "#1D5FA8",
           "بنفسجي": "#6E35A3", "أصفر": "#F7B932", "اصفر": "#F7B932",
           "برتقالي": "#E86A17", "وردي": "#D94F7A", "أسود": "#17181D",
           "اسود": "#17181D", "أبيض": "#F6F6F9", "ابيض": "#F6F6F9",
           "كريمي": "#FAF3E2", "بني": "#4A2E1B", "ذهبي": "#D4A037",
           "سماوي": "#3E9BC4", "رمادي": "#5C6068", "داكن": "#17181D"}


def _find_color(text):
    m = re.search(r"#[0-9A-Fa-f]{6}", text)
    if m:
        return m.group(0).upper()
    for name, hexv in _COLORS.items():
        if name in text:
            return hexv
    return None


def apply_edit(entry, text):
    """Parse a free-text Arabic edit and apply it to the last result.
    Returns a list of applied-change descriptions, [] if not understood.
    Honest limit: rule-based understanding of the documented edit types,
    not general language understanding."""
    done = []
    sc = entry.get("scenario")
    heads = sc["headlines"] if sc else entry["lines"]

    m = re.search(r"(?:عنوان|نص)\s+(?:المشهد\s+)?(الأول|الاول|الثاني|الثالث|"
                  r"الرابع|الخامس|السادس|السابع|الثامن|\d+|[٠-٩]+)"
                  r"\s*(?:إلى|الى|:)\s*(.+)", text)
    if m:
        token = m.group(1).translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
        idx = _ORDINALS.get(token, int(token) if token.isdigit() else 0) - 1
        if 0 <= idx < len(heads):
            heads[idx] = m.group(2).strip(" :：")
            done.append(f"عنوان المشهد {idx + 1} صار: {heads[idx]}")
    m = re.search(r"(?:اسم\s+)?العلامة\s*(?:إلى|الى|:)\s*(.+)", text) or \
        re.search(r"غيّر\s+الاسم\s*(?:إلى|الى|:)\s*(.+)", text)
    if m:
        brand = m.group(1).strip(" :：")
        if sc:
            sc["brand"] = brand
        else:
            entry["brand"] = brand
            entry["prompt"] = "\n".join([brand] + entry["lines"])
        done.append(f"اسم العلامة صار: {brand}")
    if "لون" in text or "الخلفية" in text:
        hexv = _find_color(text)
        if hexv:
            accent = any(w in text for w in ("رئيسي", "مميز", "التمييز"))
            if sc:
                sc["accent_override" if accent else "bg_override"] = hexv
            elif accent:
                entry["accent_override"] = hexv
            else:
                entry["color"] = hexv
            done.append(f"{'اللون الرئيسي' if accent else 'لون الخلفية'} صار {hexv}")
    m = re.search(r"سرعة\s*([0-9.]+)", text)
    if m or any(w in text for w in ("سرّع", "سرع", "أسرع", "اسرع", "تسريع")):
        cur = float((sc or entry).get("speed") or 1.0)
        new = float(m.group(1)) if m else cur * 1.25
        new = max(0.5, min(2.0, new))
        (sc or entry)["speed"] = new
        done.append(f"السرعة صارت {new:.2f}x")
    elif any(w in text for w in ("بطّئ", "بطئ", "أبطأ", "ابطأ", "إبطاء", "ابطاء")):
        cur = float((sc or entry).get("speed") or 1.0)
        new = max(0.5, min(2.0, cur / 1.25))
        (sc or entry)["speed"] = new
        done.append(f"السرعة صارت {new:.2f}x")
    if "احذف الكود" in text or "حذف الكود" in text:
        if sc:
            sc["code"] = ""
        done.append("انحذف كود الخصم")
    else:
        m = re.search(r"كود(?:\s+خصم)?\s*(?:إلى|الى|:)?\s*([A-Za-z0-9][A-Za-z0-9 /%-]*)", text)
        if m and ("أضف" in text or "اضف" in text or "كود خصم" in text):
            code = m.group(1).strip()
            if sc:
                sc["code"] = code
            else:
                entry["cta"] = code
            done.append(f"كود الخصم صار: {code}")
    if "احذف الموقع" in text or "حذف الموقع" in text:
        if sc:
            sc["site"] = ""
        done.append("انحذف الموقع")
    else:
        m = re.search(r"(?:موقع|الموقع)\s*(?:إلى|الى|:)?\s*"
                      r"([A-Za-z0-9.-]+\.[A-Za-z]{2,})", text)
        if m and sc is not None:
            sc["site"] = m.group(1)
            done.append(f"الموقع صار: {m.group(1)}")
    return done


def render_last(chat_id, caption):
    """Render the user's last result (after an edit) and send it with the
    edit button again, so edits keep building on the latest version."""
    entry = last[chat_id]
    send(chat_id, "أركّب المشاهد الحين، لحظة.")
    out = f"output/edit-{chat_id}-{int(time.time())}.mp4"
    os.makedirs("output", exist_ok=True)
    if entry.get("scenario"):
        result = render_scenario(entry["scenario"], out)
    else:
        result = render_video(entry["prompt"], out, pack_name=entry.get("pack"),
                     color=entry.get("color", "dark"), brand=entry.get("brand"),
                     cta=entry.get("cta", "اطلبها الحين"),
                     speed=float(entry.get("speed") or 1.0),
                     accent_override=entry.get("accent_override"))
    send(chat_id, "خلصت، أرسل الفيديو…")
    call("sendVideo", {"chat_id": chat_id, "caption": caption,
                       "reply_markup": json.dumps(EDIT_MENU)},
         files={"video": out})
    ask_after_video(chat_id)
    return out


def handle_edit_text(chat_id, text):
    entry = last.get(chat_id)
    if not entry:
        send(chat_id, "لسه ما عندك فيديو أعدّل عليه. نسوي واحد أول؟ قل «ابغا فيديو» أو أرسل خريطة.")
        state.pop(chat_id, None)
        return
    done = apply_edit(entry, text)
    if not done:
        state[chat_id] = {"stage": "edit"}
        send(chat_id, "ما فهمت هذا التعديل بالضبط. جرّب تكتبه كذا:\n" + EDIT_EXAMPLES)
        return
    state.pop(chat_id, None)
    send(chat_id, "تمام، بدأت أعدّل وأركّب النسخة الجديدة…")
    try:
        render_last(chat_id, "✏️ تم التعديل: " + "، ".join(done))
    except Exception as exc:
        print("edit error:", exc, flush=True)
        send(chat_id, "صار خطأ أثناء التعديل. جرّب تكتب التعديل بصياغة ثانية.")


# --- reference upload: copy the technique, not the content ---
def analyze_reference(path):
    """What can actually be measured: duration, dimensions, palette from
    frames, scene cuts (ffmpeg scene detection), cut rhythm.
    Honest limit: copies technique/rhythm/colours; does not understand
    the reference content or copy its elements literally."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-show_entries",
         "format=duration", "-of", "json", path],
        capture_output=True, text=True, check=True)
    info = json.loads(probe.stdout)
    duration = float(info["format"]["duration"])
    width = info["streams"][0]["width"]
    height = info["streams"][0]["height"]
    # scene cuts; low threshold because morph transitions are gradual,
    # merged so scenes are at least ~1.2s apart
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", path, "-filter:v",
         "select='gt(scene,0.1)',showinfo", "-f", "null", "-"],
        capture_output=True, text=True)
    cuts = []
    for m in re.finditer(r"pts_time:([0-9.]+)", proc.stderr):
        t = float(m.group(1))
        if 0.8 < t < duration - 0.8 and (not cuts or t - cuts[-1] >= 1.2):
            cuts.append(t)
    bounds = [0.0] + cuts + [duration]
    durations = [round(bounds[i + 1] - bounds[i], 2)
                 for i in range(len(bounds) - 1)]
    # palette from frames spread over the video
    montage = path + ".frames.jpg"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", path, "-vf",
         f"fps={8 / max(duration, 1):.4f},scale=320:-1,tile=4x2",
         "-frames:v", "1", montage], check=True)
    palette = extract_palette(montage)
    return {"duration": duration, "width": width, "height": height,
            "cuts": cuts, "durations": durations,
            "scenes_detected": len(durations), "palette": palette}


def fit_durations(durations, scenes):
    """Merge/split detected scene lengths to the confirmed scene count,
    keeping the reference's total duration and rhythm as far as possible."""
    durations = list(durations) or [2.6]
    while len(durations) > scenes:
        i = min(range(len(durations) - 1),
                key=lambda j: durations[j] + durations[j + 1])
        durations[i:i + 2] = [durations[i] + durations[i + 1]]
    while len(durations) < scenes:
        i = max(range(len(durations)), key=lambda j: durations[j])
        half = durations[i] / 2
        durations[i:i + 1] = [half, half]
    total = sum(durations)
    durations = [max(1.4, d) for d in durations]
    scale = total / sum(durations)
    return [round(d * scale, 2) for d in durations]


def download_media(msg, chat_id):
    media = msg.get("video") or msg.get("document") or \
        (msg["photo"][-1] if msg.get("photo") else None)
    info = call("getFile", {"file_id": media["file_id"]})["result"]
    url = file_url(info["file_path"])
    os.makedirs("scenarios/inbox", exist_ok=True)
    ext = os.path.splitext(info["file_path"])[1] or ".mp4"
    path = f"scenarios/inbox/{chat_id}-{int(time.time())}{ext}"
    return _download(url, path)


def handle_reference_media(chat_id, msg, st):
    try:
        path = download_media(msg, chat_id)
        if msg.get("photo") and not msg.get("video"):
            st["analysis"] = {"duration": 0, "width": 0, "height": 0,
                              "cuts": [], "durations": [2.6] * 6,
                              "scenes_detected": 6,
                              "palette": extract_palette(path)}
            send(chat_id, "وصلت، استلمت الصورة واستخرجت ألوانها: "
                          + " ".join(st["analysis"]["palette"])
                          + "\nكم عدد المشاهد؟ اكتب رقم من ٤ إلى ٨.", _scenes_menu("ref_scenes"))
        else:
            send(chat_id, "وصل، استلمت الرفرنس. أحلّله الحين…")
            a = analyze_reference(path)
            st["analysis"] = a
            avg = a["duration"] / max(a["scenes_detected"], 1)
            send(chat_id,
                 f"حلّلته 🎬\n"
                 f"• المدة: {a['duration']:.1f} ثانية، الأبعاد: "
                 f"{a['width']}×{a['height']}\n"
                 f"• المشاهد المكتشفة من القطع: {a['scenes_detected']} "
                 f"(متوسط المشهد {avg:.1f} ثانية)\n"
                 f"• الألوان: {' '.join(a['palette'])}\n"
                 "ملاحظة: الانتقالات الناعمة/المورف قد تخفي بعض المشاهد "
                 "عن الكشف، فأكّد العدد أو عدّله:\n"
                 "أنسخ التكنيك والإيقاع والألوان، لا محتوى الرفرنس ولا "
                 "عناصره حرفيًا.",
                 {"inline_keyboard": [
                     [{"text": f"✅ {n} مشاهد", "callback_data": f"ref_scenes:{n}"}
                      for n in (4, 5, 6)],
                     [{"text": f"{n} مشاهد", "callback_data": f"ref_scenes:{n}"}
                      for n in (7, 8)]]})
        st["stage"] = "ref_scenes"
    except Exception as exc:
        print("reference error:", exc, flush=True)
        send(chat_id, "صار خطأ في تحليل الرفرنس. أعد إرساله أو قل «إلغاء».")


def handle_reference_text(chat_id, text, st):
    if st.get("stage") == "ref_scenes":
        num = _parse_number(text)
        if not 4 <= num <= 8:
            send(chat_id, "كم مشهد؟ اكتب رقم من ٤ إلى ٨.", _scenes_menu("ref_scenes"))
            return
        st["scenes"] = num
        st["stage"] = "ref_brand"
        send(chat_id, f"تمام، {num} مشاهد. وش اسم علامتك؟")
        return
    if st.get("stage") == "ref_brand":
        st["brand"] = text.strip()
        st["stage"] = "ref_pack"
        send(chat_id, f"حلو، {st['brand']}. وش حزمة العناصر الأقرب؟ اكتب اسمها أو رقمها:\n"
                      + _pack_list_text(), _pack_menu("ref_pack"))
        return
    if st.get("stage") == "ref_pack":
        pack = _parse_pack(text)
        if not pack:
            send(chat_id, "ما عرفت الحزمة. اكتب رقمها أو اسمها:\n" + _pack_list_text(),
                 _pack_menu("ref_pack"))
            return
        st["pack"] = pack
        st["stage"] = "ref_headlines"
        send(chat_id, f"تمام، حزمة {PACKS[pack]['label']}. أرسل عناوين المشاهد بالترتيب، "
                      f"عنوان لكل مشهد في سطر ({st.get('scenes', 6)} عناوين).")
        return
    if st.get("stage") == "ref_headlines":
        headlines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        n = st.get("scenes", len(headlines))
        if len(headlines) != n:
            send(chat_id, f"وصلني {len(headlines)} عنوان والمطلوب {n} "
                          "بالترتيب. أعد إرسالها كاملة، كل مشهد في سطر.")
            return
        a = st["analysis"]
        sc = {"slug": f"reference-{int(time.time())}", "brand": st["brand"],
              "pack": st.get("pack", "shawarma"), "scenes": n,
              "template": "generic", "code": "", "site": "",
              "headlines": headlines, "palette": a["palette"],
              "durations": fit_durations(a["durations"], n),
              "added_by": "bot-reference", "added_at": int(time.time())}
        os.makedirs("scenarios", exist_ok=True)
        with open(f"scenarios/{sc['slug']}.json", "w", encoding="utf-8") as fh:
            json.dump(sc, fh, ensure_ascii=False, indent=2)
        state.pop(chat_id, None)
        last[chat_id] = {"scenario": copy.deepcopy(sc)}
        send(chat_id, "تمام، بدأت أركّب بنفس تكنيك الرفرنس وإيقاعه وألوانه…")
        try:
            render_last(chat_id, f"🎬 {sc['brand']} — بتكنيك الرفرنس "
                                 f"({n} مشاهد، {sum(sc['durations']):.1f} ثانية)")
        except Exception as exc:
            print("render error:", exc, flush=True)
        send(chat_id, "صار خطأ أثناء التركيب. جرّب مرة ثانية.")


if __name__ == "__main__":
    main()
