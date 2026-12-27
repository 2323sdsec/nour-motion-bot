#!/usr/bin/env python3
"""Flow + Google Vids + Gemini pipeline (one account, no limit evasion).

Gemini/OCR already produced the scenario blueprint (brand, scenes,
headlines, durations, panel elements, backgrounds). This module turns it
into per-scene generation prompts the user pastes into Flow or Vids with
their own single Google account, tracks the clips they send back, and
assembles them with ffmpeg at the storyboard timings, adding the Arabic
headlines, SFX and end card in the edit. No sign-in automation, no
account rotation, no bypassing quotas: when a tool's limit is exhausted
the user says so and the bot moves to the other tool or its local engine.
"""
import json
import os
import subprocess
import tempfile

from PIL import Image, ImageDraw

import engine
from engine import make_sfx

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE, "scenarios", "pipeline")

# Official limits, checked 2026-12-27 (subject to change by Google):
# Flow: support.google.com/flow/answer/16526234 — 50 credits/day free,
# Veo 3.1 Lite 720p 4/6/8s = 10 credits for non-Ultra users, peak-hour
# generation may be unavailable without a subscription.
# Vids: support.google.com/docs/answer/15609411 — personal account
# 60 seconds/month of AI video clips + 50 credits/month for other AI
# features, resets 1st of month PT, no rollover.
LIMITS_TEXT = (
    "حدود رسمية (قابلة للتغيير من قوقل):\n"
    "• Flow مجانًا: ٥٠ نقطة يوميًا؛ مقطع Veo 3.1 Lite ‏٧٢٠p (٤/٦/٨ ثوانٍ) "
    "بـ١٠ نقاط، يعني ٥ مقاطع باليوم. وقت الذروة قد يوقف التوليد بلا اشتراك.\n"
    "• Google Vids بحساب شخصي: ٦٠ ثانية مقاطع ذكاء شهريًا + ٥٠ نقطة "
    "لمزايا أخرى، تتجدد أول الشهر.\n"
    "• Gemini: يقرأ الخريطة عندي، ويولّد صورًا وفيديوهات في تطبيقه بحسابك؛ "
    "حد الفيديو اليومي حسب خطتك (Pro غالبًا ٣ باليوم) وقابل للتغيير.\n"
    "حساب واحد، بلا تدوير ولا تجاوز: خلص حد أداة ننتقل لغيرها أو لمحركي المحلي."
)

# Arabic headline keyword -> English subject/motion for the prompt.
_SUBJECTS = [
    ("بوابة", "a golden vault door shaped like a burger bun opening to reveal the product inside, warm light spilling out"),
    ("طبقات", "the product layers assembling one by one in the air and settling into a perfect stack"),
    ("شواء", "the patty grilling over open flames, fire licking the edges, light smoke rising"),
    ("لهب", "open flames dancing around the product on a grill, embers rising"),
    ("صوص", "a glossy sauce ribbon swirling in an elegant spiral around the product"),
    ("طازج", "fresh ingredients orbiting the product and landing around it"),
    ("وجبة", "a complete meal tray sliding in, steam rising from the hot items"),
    ("وجبتك", "a complete meal tray sliding in, steam rising from the hot items"),
    ("يوصل", "a sealed delivery box with a glowing location pin, gentle steam, arriving and settling"),
    ("توصيل", "fast delivery arriving at the doorstep, boxes settling with a check mark"),
    ("قهوة", "coffee pouring in a smooth stream, steam curling up"),
    ("بن", "coffee beans cascading around the cup"),
    ("بيتزا", "a cheese pull stretching as a slice lifts away"),
    ("فرن", "the product emerging from a glowing oven"),
    ("عناية", "care products arranging themselves in a clean row with soft light"),
    ("جمال", "beauty products arranging themselves in a clean row with soft light"),
    ("عطر", "perfume mist swirling around the bottle"),
    ("عود", "incense smoke curling elegantly around the mabkhara"),
    ("بخور", "incense smoke curling elegantly around the mabkhara"),
    ("بوابة", "an airport gate opening with light, ready for departure"),
    ("طائرة", "an airplane window view above the clouds with coffee"),
    ("قطار", "a train gliding along its track toward the viewer"),
    ("بوصلة", "a compass needle spinning and settling with a golden glow"),
    ("اطلب", "the hero product shot with a golden light sweep"),
]


def _subject(headline, caption=""):
    text = f"{headline} {caption}"
    for key, subject in _SUBJECTS:
        if key in text:
            return subject
    return "the exact subject shown in the reference panel, brought to life"


def _durations(scenario):
    scenes = int(scenario.get("scenes") or len(scenario.get("headlines") or []) or 6)
    durs = list(scenario.get("durations") or [])
    if len(durs) < scenes:
        total = float(scenario.get("duration") or scenes * 2)
        durs += [total / scenes] * (scenes - len(durs))
    return scenes, [float(d) for d in durs[:scenes]]


def build_prompts(scenario):
    """Per-scene Flow/Vids prompts from the blueprint. No Arabic text is
    requested inside generation; headlines are added in the edit."""
    scenes, durs = _durations(scenario)
    heads = list(scenario.get("headlines") or [])
    captions = list(scenario.get("scene_captions") or [])
    images = list(scenario.get("scene_images") or [])
    bgs = list(scenario.get("scene_bgs") or [])
    brand = scenario.get("brand") or ""
    out = []
    for i in range(scenes):
        head = heads[i] if i < len(heads) else ""
        caption = captions[i] if i < len(captions) else ""
        bg = bgs[i] if i < len(bgs) and bgs[i] else (scenario.get("bg_color") or "#F6F0E4")
        subject = _subject(head, caption)
        last = i == scenes - 1
        flow = (
            f"Vertical 9:16 product motion ad scene, {max(4, round(durs[i]))} seconds. "
            f"Use the attached reference image as the exact subject and style: {subject}. "
            f"Clean solid background color {bg}, matching the storyboard panel. "
            "Professional After Effects style motion: layered build-up, part-by-part "
            "movement, smooth elastic easing, slow camera push-in with parallax, "
            "a thin golden light trail sweeping around the subject, soft sparkles. "
            "Keep the subject centered with generous negative space at the top. "
            "No text, no letters, no logo, no watermark, no people."
        )
        if last and (scenario.get("price") or scenario.get("cta")):
            flow += (" Final hero shot, calm and premium, subject centered; "
                     "leave clean space below for a price badge and order button "
                     "added later in editing.")
        vids = (
            f"Vertical product ad clip: {subject}. Solid background {bg}. "
            "Smooth professional motion, layered build-up, slow camera push-in, "
            "golden light trail, soft sparkles. No text, no letters, no logo, "
            "no watermark, no people."
        )
        image_prompt = (
            f"Detailed flat-vector style product element image, vertical composition: "
            f"{subject}. Exact subject and style of the attached reference panel, "
            f"clean solid background color {bg}, crisp edges, rich layered detail, "
            "centered with negative space at the top. No text, no letters, "
            "no logo, no watermark, no people.")
        gemini_prompt = (
            f"Generate a vertical 9:16 video, {max(4, round(durs[i]))} seconds, "
            f"from the attached reference image: {subject}. Solid background {bg}. "
            "Professional motion: layered build-up, part-by-part movement, smooth "
            "elastic easing, slow camera push-in, thin golden light trail, soft "
            "sparkles, subject centered with space at the top. "
            "No text, no letters, no logo, no watermark, no people.")
        out.append({
            "scene": i + 1, "headline": head, "duration": durs[i],
            "bg": bg, "brand": brand,
            "reference": images[i] if i < len(images) else "",
            "flow_prompt": flow, "vids_prompt": vids,
            "gemini_prompt": gemini_prompt, "image_prompt": image_prompt,
        })
    return out


# --- per-chat pipeline state: which clips arrived, which tool is done ---
def _state_path(chat_id):
    return os.path.join(STATE_DIR, f"state-{chat_id}.json")


def load_state(chat_id):
    try:
        with open(_state_path(chat_id), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def save_state(chat_id, state):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(_state_path(chat_id), "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)
    return state


def start_state(chat_id, scenario):
    prompts = build_prompts(scenario)
    return save_state(chat_id, {
        "scenario": scenario, "prompts": prompts,
        "clips": {}, "exhausted": [], "tool": "flow",
    })


def next_scene(state):
    scenes = int(state["scenario"].get("scenes") or len(state["prompts"]))
    for i in range(1, scenes + 1):
        if str(i) not in state.get("clips", {}):
            return i
    return None


def prompt_text(state, scene=None, tool=None):
    scene = scene or next_scene(state)
    if scene is None:
        return "كل المقاطع وصلت ✅ قل «ركّب» وأجمّع الفيديو."
    tool = tool or state.get("tool") or "flow"
    p = state["prompts"][scene - 1]
    name = {"flow": "Flow", "vids": "Google Vids",
            "gemini": "Gemini"}.get(tool, "Flow")
    prompt = p.get(f"{tool}_prompt") or p["flow_prompt"]
    ref = ("ارفعه صورة مرجعية في " + name + " مع البرومبت. "
           if p.get("reference") else "")
    return (
        f"مشهد {scene} من {len(state['prompts'])} — «{p['headline']}» "
        f"({p['duration']:.1f} ثوانٍ في الخريطة)\n"
        f"{ref}الصق هذا البرومبت في {name} بحسابك:\n\n{prompt}\n\n"
        "ولّد صورة العنصر أولًا إن احتجتها، ثم فيديو المشهد، وأرسل المقطع "
        "لي هنا وأنتقل للمشهد اللي بعده. برومبت الصورة: قل «صورة». "
        "خلص حدّك؟ قل «خلص فلو»/«خلص فيدز»/«خلص جيميناي» وننتقل لغيره أو لمحركي."
    )


def mark_exhausted(state, tool):
    """Tool limit exhausted: switch Flow<->Vids, else local engine."""
    exhausted = state.setdefault("exhausted", [])
    if tool not in exhausted:
        exhausted.append(tool)
    for other in ("flow", "vids", "gemini"):
        if other not in exhausted:
            state["tool"] = other
            return other
    state["tool"] = "local"
    return "local"


# --- assembly: clips (or local fallback stills) at storyboard timings ---
def _hex_rgb(value, default=(246, 240, 228)):
    try:
        value = str(value).lstrip("#")
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def _overlay_png(scenario, prompt, path):
    """Transparent 1080x1920 overlay: headline at top (storyboard style),
    price badge + CTA button on the final scene."""
    frame = Image.new("RGBA", (engine.W, engine.H), (0, 0, 0, 0))
    bg = _hex_rgb(prompt.get("bg"))
    dark = sum(bg) / 3 < 110
    ink = (255, 193, 37) if dark else (20, 18, 16)
    accent = (255, 193, 37) if dark else (212, 160, 55)
    engine._set_time(1.0)
    engine._headline(frame, prompt.get("headline") or "", 1.0,
                     ink, accent, y=330, size=104, mono=True)
    scenes = int(scenario.get("scenes") or len(scenario.get("headlines") or []))
    if prompt["scene"] == scenes:
        d = ImageDraw.Draw(frame)
        price, cta = scenario.get("price") or "", scenario.get("cta") or ""
        if price:
            cx, cy, r = 872, 1050, 118
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 193, 37, 255))
            engine.draw_mixed(d, (cx, cy), price, 64, (20, 18, 16, 255))
        if cta:
            d.rounded_rectangle([290, 1620, 790, 1760], 70,
                                fill=(255, 193, 37, 255))
            engine.draw_mixed(d, (540, 1690), cta, 72, (20, 18, 16, 255))
    frame.save(path)
    return path


def assemble(scenario, clips, out_path):
    engine.verify_fonts()
    """clips: {scene_number: video path}. Missing scenes fall back to the
    panel element still with a slow zoom (local engine), reported back."""
    prompts = build_prompts(scenario)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="pipeline-")
    inputs, filters, labels = [], [], []
    missing = []
    for p in prompts:
        i, dur = p["scene"], p["duration"]
        clip = clips.get(i) or clips.get(str(i))
        overlay = _overlay_png(scenario, p, os.path.join(tmp, f"ov{i}.png"))
        if clip and os.path.isfile(clip):
            inputs += ["-stream_loop", "-1", "-i", clip]
            base = (f"[{len(labels) * 2}:v]scale=1080:1920:"
                    "force_original_aspect_ratio=increase,crop=1080:1920,"
                    f"fps=30,trim=duration={dur:.3f},setpts=PTS-STARTPTS")
        else:
            missing.append(i)
            ref = p.get("reference") or ""
            ref_path = ref if os.path.isabs(ref) else os.path.join(BASE, ref)
            if ref and os.path.isfile(ref_path):
                inputs += ["-loop", "1", "-i", ref_path]
                frames = max(1, round(dur * 30))
                base = (f"[{len(labels) * 2}:v]scale=900:900:"
                        "force_original_aspect_ratio=decrease,"
                        f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2+160:color={p['bg']},"
                        f"zoompan=z='min(zoom+0.0008,1.08)':d={frames}:"
                        "s=1080x1920:fps=30,"
                        f"trim=duration={dur:.3f},setpts=PTS-STARTPTS")
            else:
                inputs += ["-f", "lavfi", "-i",
                           f"color=c={p['bg']}:s=1080x1920:r=30:d={dur:.3f}"]
                base = f"[{len(labels) * 2}:v]setpts=PTS-STARTPTS"
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", overlay]
        filters.append(f"{base}[b{i}]")
        filters.append(f"[b{i}][{len(labels) * 2 + 1}:v]overlay=0:0,"
                       f"format=yuv420p[v{i}]")
        labels.append(f"[v{i}]")
    total = sum(p["duration"] for p in prompts)
    starts, at = [], 0.0
    for p in prompts:
        starts.append(at)
        at += p["duration"]
    raw_audio = os.path.join(tmp, "sfx.raw")
    make_sfx(raw_audio, total, starts)
    inputs += ["-f", "s16le", "-ar", "44100", "-ac", "2", "-i", raw_audio]
    audio_idx = len(prompts) * 2
    filters.append("".join(labels) +
                   f"concat=n={len(prompts)}:v=1:a=0[vout]")
    cmd = (["ffmpeg", "-y", "-v", "error"] + inputs +
           ["-filter_complex", ";".join(filters),
            "-map", "[vout]", "-map", f"{audio_idx}:a",
            "-t", f"{total:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-crf", "18", "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
            out_path])
    subprocess.run(cmd, check=True)
    return {"out": out_path, "duration": total, "missing": missing,
            "scenes": len(prompts)}


# --- account card: non-secret data only, never passwords/tokens ---
ACCOUNT_TOOLS = ("flow", "vids", "gemini")
ACCOUNT_NOTE = ("لأمانك: ما أحفظ كلمة سر ولا توكن هنا أبدًا؛ المفاتيح تُدخل "
                "فقط عبر صفحة الإدخال الآمنة خارج تيليجرام، وتسجيل الدخول "
                "في مواقع قوقل نفسها.")


def _account_path(chat_id):
    return os.path.join(STATE_DIR, f"account-{chat_id}.json")


def load_account(chat_id):
    try:
        with open(_account_path(chat_id), encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"email": "", "tools": [], "points": {}}


def save_account(chat_id, account):
    # whitelist: only non-secret fields ever reach disk
    clean = {"email": str(account.get("email", ""))[:120],
             "tools": [t for t in account.get("tools", [])
                       if t in ACCOUNT_TOOLS],
             "points": {t: str(account.get("points", {}).get(t, ""))[:40]
                        for t in ACCOUNT_TOOLS
                        if account.get("points", {}).get(t)}}
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(_account_path(chat_id), "w", encoding="utf-8") as fh:
        json.dump(clean, fh, ensure_ascii=False, indent=1)
    return clean


def account_text(account):
    names = {"flow": "Flow", "vids": "Google Vids", "gemini": "Gemini"}
    tools = "، ".join(names[t] for t in account.get("tools", [])) or "لسه ما حددت"
    points = "، ".join(f"{names[t]}: {v}" for t, v in
                        account.get("points", {}).items()) or "غير مسجلة"
    return (f"حسابك:\n• البريد: {account.get('email') or 'لسه ما أضفته'}\n"
            f"• الأدوات المفعلة: {tools}\n• النقاط (يدويًا): {points}\n"
            + ACCOUNT_NOTE + "\n"
            "عدّل كذا: «بريدي name@gmail.com» / «فعّل فلو وفيدز وجيميناي» / "
            "«نقاط فلو ٤٠» / «احذف حسابي».")
