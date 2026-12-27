#!/usr/bin/env python3
"""General Arabic motion-ad engine.

Composites a pre-generated professional element library (assets/*.png,
detailed flat elements cut from chroma sheets) into a vertical 1080x1920
motion ad: dark/cream themes, easing pop/slide, Arabic text added in edit,
synthesized SFX, no music, no voiceover.

Honest limit: elements come from the bundled library packs. A product
outside the packs needs a new element pack generated first; the engine
does not generate new elements live.
"""
import colorsys
import glob
import math
import os
import re
import io
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

BASE = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1080, 1920, 30
INTRO, SCENE, END = 2.0, 2.2, 1.9

PACKS = {
    "shawarma": {"label": "🌯 مطعم / شاورما", "hero": "wrap",
                 "elements": ["spit", "garlic", "wrap", "map"],
                 "grid": ["garlic", "pickles", "fries", "bread"],
                 "accent_el": "flame",
                 "keys": ["شاورما", "لفة", "لفّة", "صاج", "مطعم"]},
    "coffee": {"label": "☕ قهوة", "hero": "coffee_cup",
               "elements": ["beans", "dallah", "croissant", "coffee_cup"],
               "grid": ["beans", "dallah", "croissant", "coffee_cup"],
               "accent_el": "beans",
               "keys": ["قهو", "كوب قهوة", "أنواع البن", "دلة", "كافيه", "مقهى"]},
    "pizza": {"label": "🍕 بيتزا", "hero": "pizza_whole",
              "elements": ["pizza_slice", "oven", "tomato", "cheese"],
              "grid": ["tomato", "cheese", "oven", "pizza_slice"],
              "accent_el": "flame",
              "keys": ["بيتزا", "فرن", "جبن"]},
    "burger": {"label": "🍔 برجر", "hero": "burger",
               "elements": ["burger", "grill_patty", "sauce_bottle",
                            "lettuce_tomato", "meal_tray", "delivery_box"],
               "grid": ["fries", "meal_tray", "grill_patty", "chili"],
               "accent_el": "flame",
               "keys": ["برجر", "برقر", "ساندويتش", "بطاطس", "شواء", "صوص"]},
    "beauty": {"label": "💄 جمال وعناية", "hero": "perfume_lipstick",
               "elements": ["hair_straightener", "perfume_lipstick", "serum", "beauty_bags"],
               "grid": ["hair_straightener", "perfume_lipstick", "serum", "beauty_bags"],
               "accent_el": "botanical",
               "keys": ["عناية", "جمال", "عطر", "مكياج", "سيروم", "مونتجي", "montje"]},
    "oud": {"label": "🪵 عود وبخور", "hero": "mabkhara",
            "elements": ["oud_chips", "oud_oil", "charcoal", "mabkhara"],
            "grid": ["oud_chips", "oud_oil", "oud_gift_box", "oud_bag"],
            "accent_el": "incense_smoke",
            "keys": ["عود", "بخور", "مبخرة", "مجمر", "عطر", "دهن", "أطياب"]},
    "travel": {"label": "✈️ سفر / مطار", "hero": "coffee_cup",
               "elements": ["airport_gate", "boarding_pass", "plane_window",
                            "compass", "train", "airplane"],
               "grid": ["airport_gate", "boarding_pass", "compass", "train"],
               "accent_el": "cloud",
               "keys": ["سفر", "مطار", "بوابة", "طائرة", "رحلة", "بوصلة",
                        "قطار", "بطاقة صعود"]},
    "delivery": {"label": "🛵 توصيل / تطبيق", "hero": "phone_app",
                 "elements": ["scooter", "pin", "bag", "map"],
                 "grid": ["scooter", "pin", "bag", "phone_app"],
                 "accent_el": "pin",
                 "keys": ["توصيل", "تطبيق", "طلب", "يوصل"]},
}

THEMES = {
    "dark": {"label": "🌑 داكن", "bg": (23, 24, 29), "ink": (255, 255, 255),
             "accent": (255, 193, 37), "accent2": (214, 40, 40), "disc": (250, 243, 226)},
    "cream": {"label": "🤍 كريمي", "bg": (250, 243, 226), "ink": (43, 32, 24),
              "accent": (20, 110, 80), "accent2": (214, 40, 40), "disc": (255, 255, 255)},
    "green": {"label": "🟢 أخضر", "bg": (16, 62, 48), "ink": (255, 255, 255),
              "accent": (255, 193, 37), "accent2": (250, 243, 226), "disc": (250, 243, 226)},
    "purple": {"label": "🟣 بنفسجي", "bg": (181, 148, 235), "ink": (255, 255, 255),
               "accent": (110, 53, 163), "accent2": (246, 246, 249), "disc": (246, 246, 249)},
    "red": {"label": "🔴 أحمر", "bg": (128, 22, 26), "ink": (255, 255, 255),
            "accent": (255, 193, 37), "accent2": (255, 120, 60), "disc": (250, 243, 226)},
    "brown": {"label": "🟤 بني ذهبي", "bg": (38, 24, 16), "ink": (255, 255, 255),
              "accent": (212, 160, 55), "accent2": (255, 140, 60), "disc": (250, 243, 226)},
}

ELEMENTS = {}
_cache = {}
_fonts = {}
_T = 0.0  # global motion clock, set by every render loop


def _set_time(t):
    global _T
    _T = t


def _font_has(path, sample):
    """True only if the font really draws `sample` (not tofu boxes):
    its glyph mask must differ from the .notdef box mask."""
    try:
        f = ImageFont.truetype(path, 64)
        mask = f.getmask(sample)
        tofu = f.getmask("\uFFFF")
        return mask.size != tofu.size or bytes(mask) != bytes(tofu)
    except Exception:
        return False


def _find_font(env_var, filename, system_paths, sample):
    # Bundled font first: it ships with the bot (local, Actions, Vids
    # assembly) so Arabic never depends on system fonts. An env/system
    # candidate is used only if it provably draws the script.
    candidates = [os.path.join(BASE, "fonts", filename),
                  os.environ.get(env_var, "")] + system_paths
    for path in candidates:
        if path and os.path.isfile(path) and _font_has(path, sample):
            return path
    return candidates[0]


FONT_AR = _find_font(
    "FONT_AR_PATH", "NotoKufiArabic-ExtraBold.ttf",
    ["/usr/share/fonts/truetype/noto/NotoKufiArabic-ExtraBold.ttf",
     "/usr/share/fonts/noto/NotoKufiArabic-ExtraBold.ttf"], "بوابة")
FONT_LATIN = _find_font(
    "FONT_LATIN_PATH", "DejaVuSans-Bold.ttf",
    ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"], "Gate")


def verify_fonts():
    """Fail loudly instead of shipping tofu: Arabic must draw in the
    bundled Kufi and Latin in DejaVu (Kufi has no Latin glyphs — that
    was the empty-boxes defect on Latin headlines)."""
    ok_ar = _font_has(FONT_AR, "بوابتك جاهزة")
    ok_lat = _font_has(FONT_LATIN, "Pasajero GATE")
    print(f"font check: arabic={FONT_AR} ok={ok_ar} "
          f"latin={FONT_LATIN} ok={ok_lat}", flush=True)
    if not (ok_ar and ok_lat):
        raise RuntimeError("bundled font check failed; refusing tofu render")
    return True


def _is_arabic(text):
    return any("\u0600" <= c <= "\u06ff" for c in str(text))


def text_font(text, size):
    """Script-aware font: Arabic words in Kufi, Latin/digits in DejaVu."""
    return font(size, latin=not _is_arabic(text))


def draw_mixed(draw, xy, text, size, fill, anchor="mm"):
    """Draw one line choosing the font by script (never tofu)."""
    ar = _is_arabic(text)
    draw.text(xy, text, font=text_font(text, size), fill=fill,
              anchor=anchor,
              direction="rtl" if ar else "ltr",
              language="ar" if ar else "en")



VECTORS = {}  # name -> assets-svg/<name>.svg (true vector paths)
_svg_cache = {}


def load_elements():
    if ELEMENTS:
        return
    for p in glob.glob(os.path.join(BASE, "assets", "*.png")):
        ELEMENTS[os.path.splitext(os.path.basename(p))[0]] = Image.open(p).convert("RGBA")
    for p in glob.glob(os.path.join(BASE, "assets-svg", "*.svg")):
        VECTORS[os.path.splitext(os.path.basename(p))[0]] = p


def _render_vector(name, width):
    """Render the element's SVG paths at (just above) the needed width,
    so edges stay hard and clean at any scene size. Falls back to the
    raster cut-out only if the SVG or renderer is unavailable."""
    path = VECTORS.get(name)
    if not path:
        return None
    bucket = max(80, int(math.ceil(width / 80.0) * 80))
    key = (name, bucket)
    img = _svg_cache.get(key)
    if img is None:
        try:
            vendor = os.path.join(BASE, "vendor", "vector")
            if vendor not in sys.path:
                sys.path.insert(0, vendor)
            import cairosvg
            png = cairosvg.svg2png(url=path, output_width=bucket)
            img = Image.open(io.BytesIO(png)).convert("RGBA")
        except Exception as exc:
            print(f"vector render failed for {name}: {exc}", flush=True)
            VECTORS.pop(name, None)
            return None
        _svg_cache[key] = img
    return img


def detect_pack(text):
    """Score packs by keyword hits (counted with repetition), so a product
    named several times beats one long generic word like «توصيل لبابك»."""
    low = text.lower()
    best, best_score = "shawarma", 0.0
    for name, pack in PACKS.items():
        score = sum(low.count(k) * (2 + len(k) / 10.0) for k in pack["keys"])
        if score > best_score:
            best, best_score = name, score
    return best


def clamp(v, a=0.0, b=1.0):
    return max(a, min(b, v))


ANIM_SPEED = 1.25  # layer/panel/iris entrances ~25% faster, same duration


def ease(t):
    return 1 - (1 - clamp(t * ANIM_SPEED)) ** 3


def back(t):
    t = clamp(t * ANIM_SPEED)
    c = 1.70158
    return 1 + (c + 1) * (t - 1) ** 3 + c * (t - 1) ** 2


def settle(t):
    """Calm slide-in easing with a tiny overshoot at the end."""
    return back(clamp(t) * 0.92 + 0.08 * clamp(t)) if t > 0 else 0.0


def slide_offset(p, dx=0, dy=0):
    """Offset remaining while an element slides in and settles."""
    q = 1 - settle(p)
    return int(dx * q), int(dy * q)


def font(size, latin=False):
    key = (size, latin)
    if key not in _fonts:
        path = FONT_LATIN if latin else FONT_AR
        _fonts[key] = ImageFont.truetype(path, max(1, int(size)))
    return _fonts[key]


_STATIC = {"route_map", "storefront", "house_door", "door_box", "botanical",
           "map", "plate_cutlery", "airport_gate", "departure_board",
           "rail_track", "plane_window"}
_VEHICLES = {"scooter", "scooter_white", "beauty_van", "train", "airplane"}
_SPRINGY = {"burger", "pizza_slice", "wrap", "coffee_cup", "check_seal",
            "phone_app", "phone_order", "perfume_lipstick", "serum",
            "mabkhara", "pizza_whole", "sandwich", "croissant"}
_PARTS = {"burger", "pizza_slice", "pizza_whole", "wrap", "sandwich",
          "croissant", "coffee_cup", "dallah", "mabkhara", "fries",
          "cheese", "tomato", "perfume_lipstick", "serum", "oud_chips",
          "oud_oil", "hair_straightener", "spit", "oven", "beans"}


def _phase(name):
    return (sum(ord(c) * (i + 3) for i, c in enumerate(name)) % 628) / 100.0


def _steam(frame, cx, top_y, width, alpha, color=(255, 255, 255)):
    """Rising flat steam puffs, looping with eased fade in/out."""
    d = ImageDraw.Draw(frame)
    for i in range(3):
        cyc = (_T * 0.42 + i / 3.0) % 1.0
        r = width * (0.035 + 0.05 * cyc)
        x = cx + (i - 1) * width * 0.16 + math.sin(cyc * 6.28 + i) * width * 0.05
        y = top_y - cyc * width * 0.36
        a = int(34 * alpha * math.sin(math.pi * cyc))
        if a > 4:
            d.ellipse([x - r, y - r * 1.35, x + r, y + r * 1.35],
                      fill=color + (a,))


def _wheel_spokes(frame, cx, cy, width, flip, alpha):
    """Rotating spokes over the drawn wheels while the vehicle travels."""
    spots = {"scooter_white": [(0.18, 0.82), (0.79, 0.82)],
             "scooter": [(0.18, 0.82), (0.79, 0.82)],
             "beauty_van": [(0.185, 0.86), (0.82, 0.86)]}
    d = ImageDraw.Draw(frame)
    for fx, fy in spots.get(_wheel_spokes.name, []):
        if flip:
            fx = 1 - fx
        x = cx + (fx - 0.5) * width
        y = cy + (fy - 0.5) * width * _wheel_spokes.ratio
        r = width * 0.062
        spin = _T * 9.0 * (-1 if flip else 1)
        for k in range(3):
            a = spin + k * 2.094
            d.line([x, y, x + r * math.cos(a), y + r * math.sin(a)],
                   fill=(235, 235, 235, int(210 * alpha)),
                   width=max(2, int(width * 0.012)))
        d.ellipse([x - 4, y - 4, x + 4, y + 4],
                  fill=(235, 235, 235, int(230 * alpha)))


def _element_fx(frame, name, cx, cy, width, flip, alpha):
    """Inner life per element type: wheels, clock hands, steam."""
    src = ELEMENTS[name]
    height = width * src.height / src.width
    if name in _VEHICLES:
        _wheel_spokes.name = name
        _wheel_spokes.ratio = src.height / src.width
        _wheel_spokes(frame, cx, cy, width, flip, alpha)
    elif name in ("clock_thought", "stopwatch"):
        fx, fy = (0.34, 0.56) if name == "clock_thought" else (0.50, 0.62)
        x, y = cx + (fx - 0.5) * width, cy + (fy - 0.5) * height
        d = ImageDraw.Draw(frame)
        ang = -math.pi / 2 + _T * 2.4  # second hand sweeping
        ln = width * 0.15
        d.line([x, y, x + ln * math.cos(ang), y + ln * math.sin(ang)],
               fill=(214, 40, 40, int(255 * alpha)), width=max(3, int(width * 0.014)))
        d.ellipse([x - 6, y - 6, x + 6, y + 6], fill=(30, 30, 34, int(255 * alpha)))
    elif name in ("mabkhara", "oven"):
        _steam(frame, cx, cy - height / 2 + width * 0.04, width, alpha)


def paste(frame, name, cx, cy, width, angle=0.0, alpha=1.0, flip=False,
          motion=True, t_in=None):
    if name not in ELEMENTS or width < 8 or alpha <= 0.01:
        return
    is_panel = name.startswith("__map_scene")
    if motion and name not in _STATIC and name not in _VEHICLES:
        # continuous life: float + sway + scale breathing, AE-style easing.
        # Panel (storyboard) elements move more: they are the subject and
        # must never sit still after entering.
        ph = _phase(name)
        amp = 1.8 if name in ("flame", "incense_smoke", "hand") else 1.0
        if is_panel:
            amp = 2.6
        cx += 3 * amp * math.sin(_T * 1.5 + ph * 1.7)
        cy += 5 * amp * math.sin(_T * 2.0 + ph)
        if name in _SPRINGY or is_panel:  # settle bounce, never static
            cy -= 8 * amp * math.sin(_T * 2.6 + ph) ** 2
        width *= 1 + 0.012 * amp * math.sin(_T * 1.8 + ph * 2.1)
        angle += 1.1 * amp * math.sin(_T * 1.3 + ph * 1.3)
    step = 32 if name.startswith("__map_scene") else 8
    key = (name, int(width // step * step), int(angle // 2 * 2), flip)
    img = _cache.get(key)
    if img is None:
        src = _render_vector(name, key[1]) or ELEMENTS[name]
        if flip:  # vehicle nose must face its direction of travel
            src = src.transpose(Image.FLIP_LEFT_RIGHT)
        img = src.resize((key[1], max(1, int(src.height * key[1] / src.width))), Image.LANCZOS)
        if key[2]:
            img = img.rotate(key[2], expand=True, resample=Image.BICUBIC)
        _cache[key] = img
    if alpha < 0.999:
        img = img.copy()
        img.putalpha(img.getchannel("A").point(lambda v: int(v * alpha)))
    # Whole element only. Horizontal band slicing scattered panel
    # artwork into cut strips (visible gaps/distortion); motion is
    # float/sway/bounce/camera on the intact element instead.
    frame.alpha_composite(img, (int(cx - img.width / 2),
                                int(cy - img.height / 2)))
    if motion:
        _element_fx(frame, name, cx, cy, width, flip, alpha)


def fit_width(name, max_w, max_h):
    src = ELEMENTS.get(name)
    if not src:
        return max_w
    return min(max_w, max_h * src.width / src.height)


def title(frame, text, theme, y=300, size=96, t_in=0.0):
    """Tilted headline panel (MONTJE reference): the slanted panel slides
    in from the side and settles with a light bounce, then the Arabic
    words appear inside it in RTL reading order. Words are never split
    into characters, so letter joining stays exact."""
    if not text or t_in < 0:
        return
    d = ImageDraw.Draw(frame)
    while size > 44 and d.textlength(text, font=text_font(text, size), direction="rtl" if _is_arabic(text) else "ltr", language="ar" if _is_arabic(text) else "en") > 800:
        size -= 6
    tw = d.textlength(text, font=text_font(text, size), direction="rtl" if _is_arabic(text) else "ltr", language="ar" if _is_arabic(text) else "en")
    bw, bh = int(tw + 130), int(size * 1.55)
    p = settle(t_in / 0.5)
    if p <= 0:
        return
    # panel slides from the right and settles; slight tilt like reference
    cx = W // 2 + int(420 * (1 - p))
    cy = y + int(26 * (1 - p))
    skew = int(bh * 0.16)
    panel = Image.new("RGBA", (bw + skew * 2 + 8, bh + 8), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    fill = theme.get("panel") or theme["accent"]
    pd.polygon([(skew + 4, 4), (bw + skew + 4, 4), (bw + 4, bh + 4),
                (4, bh + 4)], fill=fill + (255,))
    panel = panel.rotate(1.6 * (1 - p) + 0.8, expand=True,
                         resample=Image.BICUBIC)
    frame.alpha_composite(panel, (int(cx - panel.width / 2),
                                  int(cy - panel.height / 2)))
    if t_in < 0.28:
        return
    ink = theme.get("panel_ink") or _ink_on(fill)
    words = text.split()
    widths = [d.textlength(w, font=text_font(w, size),
                           direction="rtl" if _is_arabic(w) else "ltr",
                           language="ar" if _is_arabic(w) else "en")
              for w in words]
    space = d.textlength(" ", font=font(size))
    total = sum(widths) + space * (len(words) - 1)
    x = cx + total / 2
    for i, (w, ww) in enumerate(zip(words, widths)):
        wp = back((t_in - 0.28 - 0.1 * i) / 0.38)
        wcx = x - ww / 2
        x -= ww + space
        if wp <= 0:
            continue
        draw_mixed(d, (wcx, cy - int((1 - wp) * 34)), w,
                   int(size * (0.8 + 0.2 * min(wp, 1.08))),
                   ink + (int(255 * clamp(wp)),))


def disc(frame, cx, cy, r, color):
    r = int(r * (1 + 0.016 * math.sin(_T * 2.2 + cx * 0.01)))  # breathing
    if r > 4:
        ImageDraw.Draw(frame).ellipse([cx - r, cy - r, cx + r, cy + r], fill=color + (255,))


def base_frame(theme, t):
    # Flat vector backdrop: solid hard-edged circles, no blurred glow.
    img = Image.new("RGBA", (W, H), theme["bg"] + (255,))
    shapes = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(shapes)
    d.ellipse([-350, 150, 550, 1050], fill=theme["accent2"] + (44,))
    d.ellipse([600, 1050, 1450, 1900], fill=theme["accent"] + (32,))
    img.alpha_composite(shapes)
    d = ImageDraw.Draw(img)
    for i in range(26):
        x = (i * 173 + 40) % W
        y = (i * 281 + 60 - int(t * 22)) % H
        d.ellipse([x, y, x + 7, y + 7], fill=theme["ink"] + (24,))
    return img


def scene_intro(f, t, pack, theme, brand):
    _grounded(f, pack["hero"], W // 2, 1445,
              fit_width(pack["hero"], 640, 900), t - 0.08, side=0)
    _headline(f, brand, t - 0.8, (255, 255, 255), GOLD, y=1590, size=108)


def scene_content(f, t, pack, theme, line, idx):
    layout = idx % 3
    if layout == 1:  # four elements standing on two shelf bands
        for i, name in enumerate(pack["grid"]):
            shelf_y = 900 if i < 2 else 1400
            cx = 290 if i % 2 == 0 else 790
            p = settle((t - 0.1 - i * 0.18) / 0.5)
            if p > 0:
                d = ImageDraw.Draw(f)
                sw = int(430 * p)
                d.rounded_rectangle([cx - sw // 2, shelf_y - 22,
                                     cx + sw // 2, shelf_y + 22], 22,
                                    fill=theme["accent"] + (255,))
                _grounded(f, name, cx, shelf_y - 16,
                          fit_width(name, 340, 380), t - 0.1 - i * 0.18,
                          side=-1 if cx < W // 2 else 1)
    elif layout == 2:  # hero grounded, accent element beside it
        _grounded(f, pack["accent_el"], 850, 1445,
                  fit_width(pack["accent_el"], 300, 520), t - 0.45, side=1)
        name = pack["elements"][idx % len(pack["elements"])]
        _grounded(f, name, 460, 1445, fit_width(name, 680, 900),
                  t - 0.08, side=-1)
    else:  # big grounded element + hand pointer
        name = pack["elements"][idx % len(pack["elements"])]
        _grounded(f, name, 470, 1445, fit_width(name, 660, 900),
                  t - 0.08, side=-1)
        hp = back((t - 0.45) / 0.4)
        if hp > 0:
            _shadow(f, 845, 1445, 290 * hp, alpha=55)
            paste(f, "hand", 845, 1220 + int(8 * math.sin(t * 4)),
                  290 * hp, angle=6)
    _headline(f, line, t - 0.7, (255, 255, 255), GOLD, y=1590, size=104)


def scene_end(f, t, pack, theme, brand, cta):
    _grounded(f, pack["hero"], W // 2, 1320,
              fit_width(pack["hero"], 560, 780), t - 0.08, side=0)
    _headline(f, brand, t - 0.8, (255, 255, 255), GOLD, y=1460, size=100)
    bp = back((t - 1.25) / 0.45)
    if bp > 0:
        d = ImageDraw.Draw(f)
        bw, bh = int(540 * bp), int(140 * bp)
        d.rounded_rectangle([W // 2 - bw // 2, 1680 - bh // 2, W // 2 + bw // 2, 1680 + bh // 2],
                            max(1, int(70 * bp)), fill=GOLD + (255,))
        if bp > 0.55:
            draw_mixed(d, (W // 2, 1680), cta, 70, (30, 22, 18, 255))


def parse_prompt(prompt, brand=None):
    lines = [p.strip(" .،") for p in re.split(r"[\n؛;]+", prompt) if p.strip()]
    if brand is None and lines:
        brand, lines = lines[0], lines[1:]
    brand = brand or "منتجك"
    lines = (lines or ["جودة تستاهلها"])[:4]
    return brand, lines


def make_sfx(path, duration, scene_starts):
    sr = 44100
    audio = np.zeros(int(duration * sr), dtype=np.float64)
    rng = np.random.default_rng(7)

    def add(at, sig):
        i = int(at * sr)
        j = min(len(audio), i + len(sig))
        if j > i:
            audio[i:j] += sig[:j - i]

    def pop(at, f0=520):
        tt = np.arange(int(0.14 * sr)) / sr
        add(at, 0.55 * np.sin(2 * np.pi * (f0 + 900 * tt) * tt) * np.exp(-tt * 26))

    def whoosh(at):
        n = int(0.35 * sr)
        noise = rng.standard_normal(n)
        sig = np.convolve(noise, np.ones(240) / 240, mode="same")
        env = np.sin(np.pi * np.arange(n) / n) ** 2
        add(at, 0.30 * sig / (np.max(np.abs(sig)) + 1e-9) * env)

    for s in scene_starts:
        pop(s + 0.05)
        if s > 0:
            whoosh(max(0, s - 0.18))
    pop(duration - 1.35, 640)  # CTA
    pcm = (np.clip(audio, -0.95, 0.95) * 32767).astype(np.int16)
    with open(path, "wb") as fh:
        fh.write(np.repeat(pcm[:, None], 2, axis=1).tobytes())


def _apply_speed(out_path, speed):
    """Re-time a rendered file (edit feature: تسريع/إبطاء)."""
    if not speed or abs(speed - 1.0) < 0.01:
        return
    tmp = out_path + ".speed.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", out_path,
                    "-filter:v", f"setpts=PTS/{speed}",
                    "-filter:a", f"atempo={speed}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
                    "-c:a", "aac", "-b:a", "160k",
                    "-movflags", "+faststart", tmp], check=True)
    os.replace(tmp, out_path)


def render_video(prompt, out_path, pack_name=None, color="dark", brand=None,
                 cta="اطلبها الحين", speed=1.0, accent_override=None):
    load_elements()
    brand, lines = parse_prompt(prompt, brand)
    pack_name = pack_name if pack_name in PACKS else detect_pack(prompt + " " + brand)
    pack = PACKS[pack_name]
    theme = dict(THEMES.get(color, THEMES["dark"]))
    if str(color).startswith("#") and _hex_rgb(color):
        theme["bg"] = _hex_rgb(color)
        theme["ink"] = _ink_on(theme["bg"])
    if accent_override and _hex_rgb(accent_override):
        theme["accent"] = _hex_rgb(accent_override)
    duration = INTRO + SCENE * len(lines) + END
    starts = [0.0] + [INTRO + i * SCENE for i in range(len(lines))] + [duration - END]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    raw_audio = out_path + ".sfx.raw"
    make_sfx(raw_audio, duration, starts)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", raw_audio,
           "-t", f"{duration:.3f}", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", out_path]
    def intro_fn(local):
        f = _env_base(theme["bg"], theme["accent2"], theme["accent"],
                      theme["disc"], local, idx=0,
                      decor=_PACK_DECOR.get(pack_name, ()))
        scene_intro(f, local, pack, theme, brand)
        return f

    def content_fn(idx):
        def fn(local):
            f = _env_base(theme["bg"], theme["accent2"], theme["accent"],
                          theme["disc"], INTRO + idx * SCENE + local,
                          idx=idx + 1, decor=_PACK_DECOR.get(pack_name, ()))
            scene_content(f, local, pack, theme, lines[idx], idx)
            return f
        return fn

    def end_fn(local):
        f = base_frame(theme, duration - END + local)
        scene_end(f, local, pack, theme, brand, cta)
        return f

    specs = [(0.0, INTRO, intro_fn)] + \
        [(INTRO + i * SCENE, INTRO + (i + 1) * SCENE, content_fn(i))
         for i in range(len(lines))] + \
        [(duration - END, duration, end_fn)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for n in range(int(duration * FPS)):
            t = n / FPS
            _set_time(t)
            frame = frame_with_morph(
                t, specs, [(W // 2, 960)] * (len(specs) - 1),
                [theme["accent"]] * (len(specs) - 1) )
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close()
        proc.wait()
        if os.path.exists(raw_audio):
            os.remove(raw_audio)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    _apply_speed(out_path, speed)
    return {"path": out_path, "pack": pack_name, "color": color,
            "duration": duration / (speed or 1.0), "brand": brand,
            "lines": lines,
            "vo_lines": lines + [cta],
            "vo_starts": [INTRO + i * SCENE for i in range(len(lines))]
                         + [duration - END],
            "vo_slots": [SCENE] * len(lines) + [END]}


def contact_sheet(video, out_path, times):
    inputs, filt = [], []
    for i, tt in enumerate(times):
        inputs += ["-ss", str(tt), "-i", video]
        filt.append(f"[{i}:v]scale=270:480[v{i}]")
    filt.append("".join(f"[v{i}]" for i in range(len(times))) +
                f"hstack=inputs={len(times)}[out]")
    subprocess.run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex",
                    ";".join(filt), "-map", "[out]", "-frames:v", "1", out_path], check=True)
    return out_path


GOLD = (232, 184, 75)


def _sparkle(d, x, y, r, color, alpha):
    d.polygon([(x, y - r), (x + r * 0.28, y - r * 0.28), (x + r, y),
               (x + r * 0.28, y + r * 0.28), (x, y + r),
               (x - r * 0.28, y + r * 0.28), (x - r, y),
               (x - r * 0.28, y - r * 0.28)], fill=color + (alpha,))


# --- morph transitions between scenes ---
def _ease_inout(t):
    t = clamp(t)
    return t * t * (3 - 2 * t)


def _scaled(frame, scale, focus, fill=None):
    """Scale a full frame around the focus point (camera push/pull)."""
    if abs(scale - 1.0) < 0.002:
        return frame
    w, h = max(2, int(W * scale)), max(2, int(H * scale))
    small = frame.resize((w, h), Image.LANCZOS)
    canvas = Image.new("RGBA", (W, H), fill or (0, 0, 0, 0))
    canvas.alpha_composite(
        small, (int(focus[0] - focus[0] * scale),
                int(focus[1] - focus[1] * scale)))
    return canvas


def morph_composite(cur, nxt, p, focus, accent):
    """Golden light-trail morph: the outgoing scene pulls back and
    darkens while a spiralling gold trail wraps the subject, the ring
    opens and the next scene pushes in from inside it, growing to full
    frame. The element reads as transforming into the next scene; no
    element is handed over or travels across the cut."""
    p = _ease_inout(p)
    edge = cur.getpixel((4, 4))[:3] + (255,)
    cur_t = _scaled(cur, 1 - 0.10 * p, focus, fill=edge)
    dark = Image.new("RGBA", (W, H), (0, 0, 0, int(90 * p)))
    cur_t.alpha_composite(dark)
    nxt_t = _scaled(nxt, 0.80 + 0.20 * p, focus,
                    fill=nxt.getpixel((4, 4))[:3] + (255,))
    mw, mh = W // 4, H // 4
    yy, xx = np.mgrid[0:mh, 0:mw]
    r = 40 + 1380 * p
    dist = np.sqrt((xx * 4 - focus[0]) ** 2 + (yy * 4 - focus[1]) ** 2)
    alpha = np.clip((r - dist) / 24 + 0.5, 0, 1)
    mask = Image.fromarray((alpha * 255).astype(np.uint8)).resize(
        (W, H), Image.BICUBIC)
    out = cur_t
    out.paste(nxt_t, (0, 0), mask)
    glow = math.sin(math.pi * clamp(p))
    if glow > 0.03:
        # glowing ring band on the morph edge
        band = np.clip(1 - np.abs(alpha - 0.5) * 4, 0, 1) * glow
        ring = Image.new("RGBA", (W, H), GOLD + (0,))
        ring.putalpha(Image.fromarray(
            (band * 235).astype(np.uint8)).resize((W, H), Image.BICUBIC))
        out.alpha_composite(ring)
        d = ImageDraw.Draw(out)
        # spiralling golden light trails wrapping into the next scene
        for k in range(3):
            pts = []
            for s in range(41):
                u = s / 40
                ang = p * 6.4 + k * 2.094 - u * 2.6
                rad = r * (0.18 + 0.82 * u)
                pts.append((focus[0] + rad * math.cos(ang),
                            focus[1] + rad * math.sin(ang) * 1.18))
            d.line(pts, fill=GOLD + (int(200 * glow),), width=6,
                   joint="curve")
            hx, hy = pts[-1]  # bright head of each trail
            d.ellipse([hx - 13, hy - 13, hx + 13, hy + 13],
                      fill=(255, 236, 170, int(245 * glow)))
        # sparkles riding the expanding ring
        for i in range(24):
            ang = p * 5.2 + i * math.pi / 12
            x = focus[0] + r * math.cos(ang)
            y = focus[1] + r * math.sin(ang) * 1.18
            if 0 <= x < W and 0 <= y < H:
                _sparkle(d, x, y, 9 + 13 * glow, GOLD,
                         int(230 * glow))
    return out


def frame_with_morph(t, specs, focus_points, accents, dur=0.44):
    """specs: [(start, end, fn(local_t) -> frame)]. Near a boundary the
    outgoing and incoming scenes are both rendered and morph-composited,
    straddling the cut so neither scene jumps."""
    idx = next(i for i, (a, b, _f) in enumerate(specs)
               if a <= t < b or i == len(specs) - 1)
    a, b, fn = specs[idx]
    for j in range(len(specs) - 1):
        boundary = specs[j][1]
        if boundary - dur / 2 <= t < boundary + dur / 2:
            p = (t - (boundary - dur / 2)) / dur
            cur = specs[j][2](t - specs[j][0])
            nxt = specs[j + 1][2](t - specs[j + 1][0] + dur / 2)
            out = morph_composite(cur, nxt, p, focus_points[j], accents[j])
            return out
    return fn(t - a)



# --- palette theming: templates take their colours from the map image ---
def _hex_rgb(c):
    c = str(c).lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) if len(c) == 6 else None


def _lum(rgb):
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255


def _hsv(rgb):
    return colorsys.rgb_to_hsv(*(c / 255 for c in rgb))


def _ink_on(bg):
    return (24, 24, 28) if _lum(bg) > 0.55 else WHITE


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def palette_roles(scenario, fallback):
    """Derive bg/accent/light/deep roles from the extracted palette.

    fallback = (bg, accent, light, deep) used only when the scenario has
    no usable palette.
    """
    cols = [c for c in (_hex_rgb(c) for c in scenario.get("palette") or []) if c]
    if len(cols) < 2:
        bg, accent, light, deep = fallback
        roles = {"bg": bg, "accent": accent, "light": light, "deep": deep,
                 "primary": accent, "ink": _ink_on(bg)}
        return _apply_overrides(scenario, roles)
    vivid = [c for c in cols if _hsv(c)[1] >= 0.25] or cols
    light = max(cols, key=_lum)
    dark_vivid = [c for c in vivid if _lum(c) < 0.32]
    # The sheet's own background (extracted from its border) is the
    # scene background exactly — never an invented dark palette colour.
    sheet_bg = _hex_rgb(scenario.get("bg_color") or "")
    bg = sheet_bg or (max(dark_vivid, key=lambda c: _hsv(c)[1])
                      if dark_vivid else min(cols, key=_lum))
    def hue_dist(c):
        d = abs(_hsv(c)[0] - _hsv(bg)[0])
        return min(d, 1 - d)
    accent_pool = [c for c in vivid if c != bg and _lum(c) > 0.25] or vivid
    accent = max(accent_pool, key=lambda c: hue_dist(c) * 2 + _hsv(c)[1])
    deep_pool = [c for c in vivid if _lum(c) < 0.45]
    deep = max(deep_pool, key=lambda c: _hsv(c)[1]) if deep_pool else _mix(bg, (0, 0, 0), 0.35)
    def deep_hue_dist(c):
        d = abs(_hsv(c)[0] - _hsv(deep)[0])
        return min(d, 1 - d)
    primary_pool = [c for c in vivid if _lum(c) > _lum(deep) + 0.12
                    and deep_hue_dist(c) < 0.09]
    primary = max(primary_pool, key=lambda c: _lum(c) * (0.5 + _hsv(c)[1])) \
        if primary_pool else _mix(deep, light, 0.55)
    if abs(_lum(accent) - _lum(bg)) < 0.16 and hue_dist(accent) < 0.08:
        accent = _mix(primary, light, 0.22)
    return _apply_overrides(scenario, {"bg": bg, "accent": accent,
            "light": light, "deep": deep, "primary": primary,
            "ink": _ink_on(bg)})


def _apply_overrides(scenario, roles):
    """User edits: explicit background / accent colour wins over palette."""
    bg = _hex_rgb(scenario.get("bg_override") or "")
    if bg:
        roles["bg"] = bg
        roles["ink"] = _ink_on(bg)
    accent = _hex_rgb(scenario.get("accent_override") or "")
    if accent:
        roles["accent"] = accent
    return roles


def _is_montje(scenario):
    return "montje" in str(scenario.get("brand", "")).lower() or \
        scenario.get("slug") == "montje"


# --- scene environment: layered backdrop, ground, soft shadow, headline ---
# Every template scene is a full environment built from the map colours:
# gradient layers, a large arch behind the subject, hills and a ground
# surface, parallax dots and related background elements. Elements stand
# on the ground with a soft shadow; nothing sits in a white disc.
_PACK_DECOR = {
    "travel": ["cloud", "airplane", "cloud"],
    "beauty": ["botanical", "botanical", "botanical"],
    "delivery": ["pin", "pin", "pin"],
    "coffee": ["beans", "beans", "beans"],
    "pizza": ["tomato", "cheese", "tomato"],
    "burger": ["fries", "chili", "fries"],
    "shawarma": ["flame", "garlic", "flame"],
    "oud": ["oud_branch", "incense_smoke", "oud_branch"],
}


_grad_cache = {}


def _gradient(top, bottom):
    key = (top, bottom)
    if key in _grad_cache:
        return _grad_cache[key].copy()
    strip = Image.new("RGB", (1, H))
    px = strip.load()
    for y in range(H):
        px[0, y] = _mix(top, bottom, y / (H - 1))
    img = strip.resize((W, H)).convert("RGBA")
    _grad_cache[key] = img
    return img.copy()


def _env_base(bg, deep, accent, light, t, idx=0, decor=(), ground_y=1430,
              clean=False):
    """Reference-level scene environment: dark unified backdrop derived
    from the map colours, central radial glow, faint rotating gold
    sunburst, a rotating golden light orbit around the subject, sparse
    sparkles and a subtle ground surface. Clean central composition
    with intentional whitespace — no busy shapes, no white discs.
    clean=True (storyboard scenes): unified backdrop only, one thin
    gold light orbit, a few sparkles — no sunburst, no scattered arcs,
    no ground ellipse competing with the panel element."""
    if clean:
        base = bg  # storyboard: panel background exactly as on sheet
    else:
        base = _mix(deep, (8, 8, 14), 0.42)
        if _lum(bg) < 0.4:
            base = _mix(bg, (8, 8, 14), 0.30)
    if clean:
        # Static backdrop (gradient + blurred glow) cached: rebuilding
        # it per frame dominated storyboard render time.
        key = ("clean-env", base, accent, light)
        cached = _grad_cache.get(key)
        if cached is not None:
            img = cached.copy()
            cx, cy = W // 2, 930
            d = ImageDraw.Draw(img)
            rx, ry, tilt = 455, 165, math.radians(-10)
            def orbit_pt(ang):
                x, y = rx * math.cos(ang), ry * math.sin(ang)
                return (cx + x * math.cos(tilt) - y * math.sin(tilt),
                        cy + 330 + x * math.sin(tilt)
                        + y * math.cos(tilt))
            pts = [orbit_pt(a / 90 * math.pi) for a in range(181)]
            d.line(pts, fill=_mix(GOLD, (80, 45, 0), 0.35 if _lum(base) > 0.5 else 0) + (140,), width=3, joint="curve")
            head_ang = t * 2.27 + idx * 1.22
            for k in range(9):
                x, y = orbit_pt(head_ang - k * 0.09)
                r = 10 - k
                if r > 0:
                    d.ellipse([x - r, y - r, x + r, y + r],
                              fill=GOLD + (int(235 * (1 - k / 9)),))
            for i in range(12):
                x = (i * 197 + 60 + int(t * 9)) % W
                y = (i * 293 + 70 - int(t * 13)) % 1350
                tw = 0.5 + 0.5 * math.sin(t * 2.4 + i * 1.9)
                if i % 4 == 0:
                    _sparkle(d, x, y, 9 + 7 * tw,
                             _mix(GOLD, (80, 45, 0),
                                  0.35 if _lum(base) > 0.5 else 0),
                             int(90 + 130 * tw))
                else:
                    r = 3 + (i % 3)
                    d.ellipse([x, y, x + r, y + r],
                              fill=((90, 70, 40) if _lum(base) > 0.5 else WHITE) + (int(36 + 60 * tw),))
            return img
    img = _gradient(base, _mix(base, deep, 0.10) if clean
                    else _mix(base, (0, 0, 0), 0.45))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = W // 2, 930
    # central radial glow (concentric soft discs, blurred so no disc
    # edge reads as a scattered arc behind the subject)
    for r, a in ([] if clean
                 else [(620, 26), (480, 34), (340, 44)]):
        d.ellipse([cx - r, cy - r, cx + r, cy + r],
                  fill=_mix(accent, light, 0.35) + (a,))
    if not clean:
        # faint gold sunburst rotating slowly behind the subject
        for i in range(24):
            ang = t * 0.12 + i * math.pi / 12
            r0, r1 = 300, 560 if i % 2 == 0 else 470
            d.line([cx + r0 * math.cos(ang), cy + r0 * math.sin(ang),
                    cx + r1 * math.cos(ang), cy + r1 * math.sin(ang)],
                   fill=GOLD + (30,), width=7)
        # ground surface: one subtle ellipse + gold rim arc
        d.ellipse([cx - 540, ground_y - 54, cx + 540, ground_y + 116],
                  fill=_mix(base, light, 0.13) + (255,))
        d.arc([cx - 540, ground_y - 54, cx + 540, ground_y + 116],
              10, 170, fill=GOLD + (150,), width=8)
    if clean:
        # True radial falloff (quarter res, upscaled): blurred discs
        # left a visible rectangular halo edge behind the subject.
        qw, qh = W // 4, H // 4
        yy, xx = np.mgrid[0:qh, 0:qw]
        dist2 = ((xx * 4 - cx) / 560.0) ** 2 + ((yy * 4 - cy) / 560.0) ** 2
        glow = np.exp(-dist2 * 1.6)
        arr = np.asarray(img).astype(np.float32)
        tint = np.array(_mix(accent, light, 0.35), dtype=np.float32)
        g = np.asarray(Image.fromarray(
            (glow * 255).astype(np.uint8)).resize((W, H), Image.BILINEAR),
            dtype=np.float32) / 255.0
        arr[..., :3] += (tint - arr[..., :3]) * (g * 0.10)[..., None]
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGBA")
        _grad_cache[("clean-env", base, accent, light)] = img.copy()
    else:
        img.alpha_composite(layer)
    # rotating golden light orbit (dashed tilted ellipse + travelling
    # light dot with a fading trail) around the subject; clean mode
    # draws one thin continuous line instead of dashes
    d = ImageDraw.Draw(img)
    rx, ry, tilt = 455, 165, math.radians(-10)
    def orbit_pt(ang):
        x, y = rx * math.cos(ang), ry * math.sin(ang)
        return (cx + x * math.cos(tilt) - y * math.sin(tilt),
                cy + 330 + x * math.sin(tilt) + y * math.cos(tilt))
    if clean:
        pts = [orbit_pt(a / 90 * math.pi) for a in range(181)]
        d.line(pts, fill=_mix(GOLD, (80, 45, 0), 0.35 if _lum(base) > 0.5 else 0) + (140,), width=3, joint="curve")
    else:
        rot = t * 0.96
        for i in range(36):
            a0 = rot + i * math.pi / 18
            pts = [orbit_pt(a0 + k * 0.032) for k in range(4)]
            d.line(pts, fill=GOLD + (150,), width=7, joint="curve")
    head_ang = t * 2.27 + idx * 1.22
    for k in range(9):  # trail behind the light head
        x, y = orbit_pt(head_ang - k * 0.09)
        r = (10 - k) if clean else 15 - k * 1.4
        if r > 0:
            d.ellipse([x - r, y - r, x + r, y + r],
                      fill=GOLD + (int(235 * (1 - k / 9)),))
    # sparse sparkles/stars, gentle twinkle + parallax drift
    for i in range(12 if clean else 26):
        x = (i * 197 + 60 + int(t * 9)) % W
        y = (i * 293 + 70 - int(t * 13)) % 1350
        tw = 0.5 + 0.5 * math.sin(t * 2.4 + i * 1.9)
        if i % 4 == 0:
            _sparkle(d, x, y, 9 + 7 * tw, GOLD, int(90 + 130 * tw))
        else:
            r = 3 + (i % 3)
            d.ellipse([x, y, x + r, y + r], fill=((90, 70, 40) if _lum(base) > 0.5 else WHITE) + (int(36 + 60 * tw),))
    # related background elements, very faint in the corners
    spots = [(120, 620, 190), (960, 560, 170)]
    for i, name in enumerate(decor[:2]):
        if name in ELEMENTS:
            x, y, wdt = spots[i]
            paste(img, name, x + int(14 * math.sin(t * 0.6 + i * 2)),
                  y + int(10 * math.cos(t * 0.5 + i)), wdt,
                  alpha=0.13, motion=False)
    return img


_shadow_cache = {}


def _shadow(frame, cx, ground_y, width, alpha=95):
    """Soft ground shadow under an element standing on the surface."""
    if width < 20:
        return
    bucket = int(width // 40 * 40)
    key = (bucket, alpha // 16)
    sh = _shadow_cache.get(key)
    if sh is None:
        w, h = int(bucket * 0.95) + 80, int(bucket * 0.16) + 80
        sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(sh).ellipse([40, h // 2 - bucket * 0.045,
                                    w - 40, h // 2 + bucket * 0.075],
                                   fill=(0, 0, 0, alpha))
        sh = sh.filter(ImageFilter.GaussianBlur(16))
        _shadow_cache[key] = sh
    frame.alpha_composite(sh, (int(cx - sh.width / 2),
                               int(ground_y - sh.height / 2)))


def _el_h(name, width):
    src = ELEMENTS.get(name)
    return width * src.height / src.width if src else width


def _grounded(frame, name, cx, ground_y, width, t_in, side=1, alpha=1.0,
              flip=False, motion=True):
    """Element standing on the ground line: slides in, settles, shadow."""
    if name not in ELEMENTS or t_in < 0:
        return
    p = settle(t_in / 0.6)
    # panel elements assemble part by part (see paste), so the whole
    # block only drifts a little instead of sliding in as one piece
    slide = 150 if name.startswith("__map_scene") else 460
    dx = int(side * slide * (1 - p))
    dy = int(-36 * (1 - p))
    bob = 0.82 + 0.18 * math.sin(_T * 2.0 + _phase(name))
    _shadow(frame, cx + dx, ground_y,
            width * (0.55 + 0.45 * p) * (2 - bob) * 0.92,
            alpha=int(95 * clamp(p) * bob))
    paste(frame, name, cx + dx, ground_y - _el_h(name, width) / 2 + dy,
          width, alpha=alpha, flip=flip, motion=motion, t_in=t_in)


def _headline(frame, text, t_in, ink=(255, 255, 255), accent=GOLD, y=1590, size=108,
              xoff=0, mono=False):
    """Large headline integrated into the composition: bold contrasting
    text at the top, accent kicker bar and underline sweep, words pop
    in RTL reading order. No detached white panel."""
    if not text or t_in < 0:
        return
    d = ImageDraw.Draw(frame)
    while size > 46 and d.textlength(text, font=text_font(text, size),
                                     direction="rtl" if _is_arabic(text) else "ltr",
                                     language="ar" if _is_arabic(text) else "en") > 900:
        size -= 6
    tw = d.textlength(text, font=text_font(text, size), direction="rtl" if _is_arabic(text) else "ltr", language="ar" if _is_arabic(text) else "en")
    words = text.split()
    widths = [d.textlength(w, font=text_font(w, size),
                           direction="rtl" if _is_arabic(w) else "ltr",
                           language="ar" if _is_arabic(w) else "en")
              for w in words]
    space = d.textlength(" ", font=font(size))
    x = W // 2 + xoff + (sum(widths) + space * (len(words) - 1)) / 2
    for i, (w, ww) in enumerate(zip(words, widths)):
        wp = back((t_in - 0.12 - 0.11 * i) / 0.4)
        wcx = x - ww / 2
        x -= ww + space
        if wp <= 0:
            continue
        fnt_size = int(size * (0.82 + 0.18 * min(wp, 1.08)))
        # kinetic entry, then a gentle per-word float: never frozen
        wy = y - int((1 - wp) * 42) + int(
            3.5 * math.sin(_T * 2.2 + i * 0.9) * clamp(wp))
        draw_mixed(d, (wcx + 4, wy + 5), w, fnt_size,
                   (0, 0, 0, int(70 * clamp(wp))))
        word_ink = accent if (not mono and i == len(words) - 1 and len(words) > 1) else ink
        draw_mixed(d, (wcx, wy), w, fnt_size,
                   word_ink + (int(255 * clamp(wp)),))
    up = ease((t_in - 0.35) / 0.55)
    if up > 0:  # underline sweep under the headline (word widths sum:
        # textlength of the full RTL string under-measures here)
        uw = int((sum(widths) + space * (len(words) - 1)) * 0.92 * up
                 * (1 + 0.015 * math.sin(_T * 2.6)))
        d.rounded_rectangle([W // 2 + xoff - uw // 2, y + size // 2 + 22,
                             W // 2 + xoff + uw // 2, y + size // 2 + 40],
                            7, fill=accent + (255,))


# --- 6-scene beauty/care store scenario (from a storyboard map) ---
# Timings per map: 0-5, 5-11, 11-17, 17-20, 20-23, 23-31.36 (941 frames).
STORE_SCENES = [(0.0, 5.0), (5.0, 11.0), (11.0, 17.0),
                (17.0, 20.0), (20.0, 23.0), (23.0, 941 / 30)]
LIGHT = (246, 246, 249)
LAV = (181, 148, 235)
DEEP = (110, 53, 163)
WHITE = (255, 255, 255)


def _store_base(bg, t, ink, roles=None, idx=0):
    roles = roles or {"deep": DEEP, "accent": LAV, "light": LIGHT}
    return _env_base(bg, roles["deep"], roles["accent"], roles["light"],
                     t, idx=idx, decor=_PACK_DECOR["beauty"])


def _ribbon(frame, text, t_in, y=330, fill=DEEP, ink=WHITE, outline=None, size=82):
    """Tilted text panel like the MONTJE reference: slides in from the
    side, settles with a light bounce, then words appear inside it."""
    if not text or t_in < 0:
        return
    d = ImageDraw.Draw(frame)
    while size > 36 and d.textlength(text, font=text_font(text, size), direction="rtl" if _is_arabic(text) else "ltr", language="ar" if _is_arabic(text) else "en") > 760:
        size -= 6
    tw = d.textlength(text, font=text_font(text, size), direction="rtl" if _is_arabic(text) else "ltr", language="ar" if _is_arabic(text) else "en")
    bw, bh = int(tw + size * 1.5), int(size * 1.6)
    p = settle(t_in / 0.5)
    if p <= 0:
        return
    cx = W // 2 + int(440 * (1 - p))
    cy = y + int(24 * (1 - p))
    skew = int(bh * 0.18)
    panel = Image.new("RGBA", (bw + skew * 2 + 10, bh + 10), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.polygon([(skew + 5, 5), (bw + skew + 5, 5), (bw + 5, bh + 5),
                (5, bh + 5)], fill=fill + (255,),
               outline=(outline or ink) + (255,), width=4)
    panel = panel.rotate(1.8 * (1 - p) + 0.9, expand=True,
                         resample=Image.BICUBIC)
    frame.alpha_composite(panel, (int(cx - panel.width / 2),
                                  int(cy - panel.height / 2)))
    if t_in < 0.3:
        return
    words = text.split()
    widths = [d.textlength(w, font=text_font(w, size),
                           direction="rtl" if _is_arabic(w) else "ltr",
                           language="ar" if _is_arabic(w) else "en")
              for w in words]
    space = d.textlength(" ", font=font(size))
    x = cx + (sum(widths) + space * (len(words) - 1)) / 2
    for i, (w, ww) in enumerate(zip(words, widths)):
        wp = back((t_in - 0.3 - 0.1 * i) / 0.38)
        wcx = x - ww / 2
        x -= ww + space
        if wp > 0:
            draw_mixed(d, (wcx, cy - int((1 - wp) * 36)), w,
                       int(size * (0.8 + 0.2 * min(wp, 1.08))),
                       ink + (int(255 * clamp(wp)),))


def _latin(frame, text, cx, cy, size, color, latin=True):
    ImageDraw.Draw(frame).text((cx, cy), text, font=font(size, latin=latin),
                               fill=color + (255,), anchor="mm")


_white_cache = {}


def paste_white(frame, name, cx, cy, width):
    if name not in ELEMENTS or width < 8:
        return
    key = (name, int(width // 4 * 4))
    img = _white_cache.get(key)
    if img is None:
        src = _render_vector(name, key[1]) or ELEMENTS[name]
        img = src.resize((key[1], max(1, int(src.height * key[1] / src.width))), Image.LANCZOS)
        white = Image.new("RGBA", img.size, (255, 255, 255, 0))
        white.putalpha(img.getchannel("A"))
        img = white
        _white_cache[key] = img
    frame.alpha_composite(img, (int(cx - img.width / 2), int(cy - img.height / 2)))


def _store_scene(idx, t, sc):
    """t = seconds inside scene. Colours come from the map palette;
    the MONTJE mark appears only for the MONTJE scenario itself."""
    brand = sc.get("brand", "")
    heads = sc.get("headlines") or []
    head = heads[idx] if idx < len(heads) else ""
    roles = palette_roles(sc, (DEEP, LAV, LIGHT, DEEP))
    light, primary, deep = roles["light"], roles["primary"], roles["deep"]
    montje = _is_montje(sc)
    hero = PACKS.get(sc.get("pack", "beauty"), PACKS["beauty"])["hero"]

    def ribbon(f, text, t_in, y=330):
        _headline(f, text, t_in, WHITE, GOLD, y=1590, size=104)

    if idx == 0:
        # layered build: base, hero slides up, bubble pops, panel last
        f = _store_base(light, t, deep, roles, idx)
        _grounded(f, "beauty_woman", 470, 1445, fit_width("beauty_woman", 700, 920),
                  t - 0.08, side=-1)
        qp = back((t - 0.7) / 0.45)
        if qp > 0:
            _shadow(f, 835, 1010, 300 * qp, alpha=55)
            paste(f, "question_bubble", 835, 820, 330 * qp)
        ribbon(f, head, t - 0.95)
        return f
    if idx == 1:
        f = _store_base(primary, t, WHITE, roles, idx)
        p = back(t / 0.7)
        d = ImageDraw.Draw(f)  # deep arch backdrop, grows with the reveal
        aw, atop = int(640 * p), 760
        if aw > 20:
            d.pieslice([W // 2 - aw // 2, atop - aw // 2,
                        W // 2 + aw // 2, atop + aw // 2], 180, 360,
                       fill=deep + (255,))
            d.rectangle([W // 2 - aw // 2, atop, W // 2 + aw // 2, 1445],
                        fill=deep + (255,))
        if montje:
            paste_white(f, "montje_mark", W // 2, 800, 350 * p)
        else:
            paste(f, hero, W // 2, 800, fit_width(hero, 400, 400) * p)
        if p > 0.5:
            _latin(f, brand, W // 2, 1080, 96, WHITE)
        _grounded(f, "beauty_bags", 820, 1445,
                  fit_width("beauty_bags", 400, 560), t - 1.1, side=1)
        ribbon(f, head, t - 1.55)
        return f
    if idx == 2:
        # category shelves stagger in: element standing on a coloured
        # shelf band, label beside it — no white discs
        f = _store_base(light, t, deep, roles, idx)
        labels = ["أجهزة الشعر", "مكياج وعطور", "مستلزمات العناية"]
        for i, name in enumerate(["hair_straightener", "perfume_lipstick", "serum"]):
            shelf_y = 770 + i * 300
            p = settle((t - 0.3 - i * 0.7) / 0.55)
            if p <= 0:
                continue
            d = ImageDraw.Draw(f)
            side = 1 if i % 2 == 0 else -1
            sw = int(900 * p)
            x0 = 90 if side > 0 else W - 90 - sw
            d.rounded_rectangle([x0, shelf_y - 26, x0 + sw, shelf_y + 26], 26,
                                fill=(primary if i % 2 == 0 else deep) + (255,))
            ex = 300 if side > 0 else W - 300
            _grounded(f, name, ex, shelf_y - 20,
                      fit_width(name, 330, 300), t - 0.3 - i * 0.7, side=side)
            lp = back((t - 0.55 - i * 0.7) / 0.45)
            if lp > 0:
                lx = 690 if side > 0 else W - 690
                d.text((lx, shelf_y - 95), labels[i], font=font(64),
                       fill=WHITE + (int(255 * clamp(lp)),), anchor="mm",
                       direction="rtl", language="ar")
        ribbon(f, head, t - 2.5)
        return f
    if idx == 3:
        f = _store_base(primary, t, WHITE, roles, idx)
        p = settle(t / 0.6)
        _grounded(f, "hand_phone", 450, 1445,
                  fit_width("hand_phone", 680, 920), t - 0.08, side=-1)
        if p > 0.55:  # brand on the blank phone screen
            _latin(f, brand, 572, 950, 54, deep)
            if montje:
                paste(f, "montje_mark", 572, 840, 130)
        _grounded(f, "stopwatch", 850, 1445,
                  fit_width("stopwatch", 320, 520), t - 0.6, side=1)
        ribbon(f, head, t - 0.95)
        return f
    if idx == 4:
        f = _store_base(light, t, deep, roles, idx)
        _dx, dy = slide_offset(t / 0.55, dx=260)
        house_w = 640
        house_h = house_w * ELEMENTS["house_door"].height / ELEMENTS["house_door"].width
        paste(f, "house_door", 730 + _dx, 1445 - house_h / 2, house_w)
        # flat road band; the van's wheels stay on its top edge (y=1640)
        d = ImageDraw.Draw(f)
        d.rectangle([0, 1445, W, 1525], fill=deep + (255,))
        for i in range(9):
            x = 40 + i * 130 - int(t * 220) % 130
            d.rounded_rectangle([x, 1478, x + 66, 1492], 7, fill=GOLD + (255,))
        vp = ease(t / 1.5)  # DRIVE MATCH: van drives in, nose right
        vx = -440 + 850 * vp
        van_h = 780 * ELEMENTS["beauty_van"].height / ELEMENTS["beauty_van"].width
        paste(f, "beauty_van", vx, 1445 - van_h / 2 + int(2 * math.sin(t * 14)), 780)
        # proof of delivery: parcels set down at the house door after arrival
        for i, (bx, bw) in enumerate([(800, 190), (940, 150)]):
            bp = settle((t - 1.35 - i * 0.18) / 0.45)
            if bp > 0:
                bh = bw * ELEMENTS["parcel_box"].height / ELEMENTS["parcel_box"].width
                paste(f, "parcel_box", bx, 1445 - bh / 2 - int(150 * (1 - bp)), bw,
                      motion=False)
        cp = back((t - 1.95) / 0.4)
        if cp > 0:
            paste(f, "check_seal", 975, 1210, 140 * cp)
        ribbon(f, head, t - 0.8)
        return f
    # scene 6: CTA hold, brand as text unless this is MONTJE itself
    f = _store_base(primary, t, WHITE, roles, idx)
    p = back(t / 0.6)
    if montje:
        _shadow(f, W // 2, 1010, 420 * p, alpha=60)
        paste_white(f, "montje_mark", W // 2, 760, 400 * p)
    else:
        _grounded(f, hero, W // 2, 1120, fit_width(hero, 460, 560) * p,
                  0.6, side=0)
    if p > 0.5:
        _latin(f, brand, W // 2, 1200, 118, WHITE)
    cp = back((t - 1.5) / 0.5)
    if cp > 0 and sc.get("code"):
        d = ImageDraw.Draw(f)
        tw = d.textlength(sc["code"], font=font(72, latin=True))
        bw, bh = int((tw + 130) * cp), int(150 * cp)
        d.rounded_rectangle([W // 2 - bw // 2, 1330 - bh // 2, W // 2 + bw // 2, 1330 + bh // 2],
                            bh // 2, fill=deep + (255,))
        if cp > 0.6:
            _latin(f, sc["code"], W // 2, 1330, 72, WHITE)
    ribbon(f, head, t - 1.0)
    if t > 2.2 and sc.get("site"):
        d = ImageDraw.Draw(f)
        d.rounded_rectangle([W // 2 - 280, 1700, W // 2 + 280, 1820], 60, fill=deep + (255,))
        _latin(f, sc["site"], W // 2, 1760, 64, WHITE)
    return f


def make_store_sfx(path, duration):
    sr = 44100
    audio = np.zeros(int(duration * sr) + sr, dtype=np.float64)
    rng = np.random.default_rng(11)

    def add(at, sig):
        i = int(at * sr); j = min(len(audio), i + len(sig))
        if j > i:
            audio[i:j] += sig[:j - i]

    def pop(at, f0=520):
        tt = np.arange(int(0.14 * sr)) / sr
        add(at, 0.55 * np.sin(2 * np.pi * (f0 + 900 * tt) * tt) * np.exp(-tt * 26))

    def sweep(at, dur=0.4, vol=0.3):
        n = int(dur * sr)
        noise = rng.standard_normal(n)
        sig = np.convolve(noise, np.ones(240) / 240, mode="same")
        env = np.sin(np.pi * np.arange(n) / n) ** 2
        add(at, vol * sig / (np.max(np.abs(sig)) + 1e-9) * env)

    def tone(at, freq, dur=0.5, vol=0.35):
        tt = np.arange(int(dur * sr)) / sr
        add(at, vol * np.sin(2 * np.pi * freq * tt) * np.exp(-tt * 6))

    pop(0.3)                 # POP
    pop(1.0, 700)            # question bubble
    sweep(4.5, 0.55, 0.38)   # IRIS WIPE
    pop(5.15, 440)
    for i in range(3):       # SWIPE x3 / stagger
        sweep(11.3 + i * 0.8, 0.3, 0.26)
        pop(11.45 + i * 0.8, 600 + i * 120)
    pop(17.15, 900)          # CLICK
    tone(17.15, 1800, 0.08, 0.2)
    sweep(20.0, 1.4, 0.4)    # VROOM
    tt = np.arange(int(1.4 * sr)) / sr
    add(20.0, 0.22 * np.sin(2 * np.pi * (70 + 90 * tt) * tt) * np.sin(np.pi * tt / 1.4) ** 2)
    for i, fr in enumerate([1046, 1318, 1568]):  # CHIME
        tone(23.4 + i * 0.16, fr, 0.8, 0.3)
    pop(24.6, 640)
    pcm = (np.clip(audio, -0.95, 0.95) * 32767).astype(np.int16)
    with open(path, "wb") as fh:
        fh.write(np.repeat(pcm[:, None], 2, axis=1).tobytes())


def render_store_scenario(scenario, out_path):
    """Render the 6-scene store scenario; brand/code/site/headlines are data,
    so the bot can re-run it for another brand."""
    load_elements()
    frames = 941
    duration = frames / FPS
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    raw_audio = out_path + ".sfx.raw"
    make_store_sfx(raw_audio, duration)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", raw_audio,
           "-frames:v", str(frames), "-t", f"{duration:.3f}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", out_path]
    roles = palette_roles(scenario, (DEEP, LAV, LIGHT, DEEP))
    specs = [(a, b, (lambda i: lambda local: _store_scene(i, local, scenario))(i))
             for i, (a, b) in enumerate(STORE_SCENES)]
    # morph focus per boundary: woman -> logo disc -> categories ->
    # phone -> van road -> CTA logo
    focus = [(W // 2, 1050), (W // 2, 820), (W // 2, 1100),
             (W // 2, 1080), (440, 1400)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for n in range(frames):
            t = n / FPS
            _set_time(t)
            frame = frame_with_morph(t, specs, focus,
                                     [roles["primary"]] * 5 )
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close(); proc.wait()
        if os.path.exists(raw_audio):
            os.remove(raw_audio)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    heads = list(scenario.get("headlines") or [])
    return {"path": out_path, "duration": duration, "frames": frames,
            "brand": scenario.get("brand"),
            "vo_lines": heads,
            "vo_starts": [a for a, _ in STORE_SCENES][:len(heads)],
            "vo_slots": [b - a for a, b in STORE_SCENES][:len(heads)]}


# --- 7-scene food-delivery storyboard scenario (from a storyboard map) ---
# S1 hunger/time, S2 app launch, S3 order selection, S4 route tracking,
# S5 transit dispatch, S6 delivery arrival, S7 hero outro.
DELIVERY_SCENES = [(0.0, 2.6), (2.6, 5.2), (5.2, 7.8), (7.8, 10.4),
                   (10.4, 13.0), (13.0, 15.6), (15.6, 19.0)]
DGREEN = (15, 67, 51)      # extracted from the map: #0F4333
DGREEN2 = (8, 46, 35)
DYELLOW = (255, 184, 0)
DCREAM = (210, 216, 205)   # extracted: #D2D8CD
DTHEME = {"bg": DGREEN, "ink": WHITE, "accent": DYELLOW,
          "accent2": DGREEN2, "disc": WHITE}


def _delivery_base(t, roles, idx=0):
    return _env_base(roles["bg"], roles["deep"], roles["accent"],
                     roles["light"], t, idx=idx,
                     decor=_PACK_DECOR["delivery"])


def _delivery_scene(idx, t, sc):
    heads = sc.get("headlines") or []
    head = heads[idx] if idx < len(heads) else ""
    roles = palette_roles(sc, (DGREEN, DYELLOW, DCREAM, DGREEN))
    accent = roles["accent"]
    theme = {"bg": roles["bg"], "ink": roles["ink"], "accent": accent,
             "accent2": roles["deep"], "disc": roles["light"]}
    f = _delivery_base(t, roles, idx)
    d = ImageDraw.Draw(f)
    if idx == 0:  # hunger & time: plate on the surface, clock beside it
        _grounded(f, "plate_cutlery", 430, 1445,
                  fit_width("plate_cutlery", 680, 620), t - 0.08, side=-1)
        _grounded(f, "clock_thought", 845, 1445,
                  fit_width("clock_thought", 430, 820), t - 0.5, side=1)
    elif idx == 1:  # app launch
        p = back(t / 0.55)
        for i in range(2):  # expanding motion rings
            rp = clamp((t - 0.3 - i * 0.45) / 1.1)
            if 0 < rp < 1:
                r = 260 + int(300 * rp)
                d.ellipse([W // 2 - r, 1050 - r, W // 2 + r, 1050 + r],
                          outline=accent + (int(150 * (1 - rp)),), width=10)
        _grounded(f, "phone_order", W // 2, 1445,
                  fit_width("phone_order", 640, 980), t - 0.15, side=0)
    elif idx == 2:  # order selection
        _grounded(f, "phone_app", W // 2, 1445,
                  fit_width("phone_app", 500, 980), t - 0.08, side=0)
        for i, (name, cx, wdt) in enumerate([
                ("burger", 225, 320), ("coffee_cup", 865, 230),
                ("bag", 850, 300)]):
            _grounded(f, name, cx, 1445, fit_width(name, wdt, 560),
                      t - 0.5 - i * 0.3, side=-1 if cx < W // 2 else 1)
    elif idx == 3:  # route tracking
        p = back(t / 0.55)
        _shadow(f, W // 2, 1445, 880 * p)
        paste(f, "route_map", W // 2, 1010, 920 * p)
        sp = ease((t - 0.5) / 1.7)  # scooter travels the dashed route itself
        if sp > 0:
            # dashed-route polyline inside the route_map element, as
            # fractions of its box (store bottom-left -> house top-right)
            pts = [(0.17, 0.83), (0.33, 0.71), (0.47, 0.57),
                   (0.60, 0.45), (0.71, 0.33)]
            mw = 920
            mh = mw * ELEMENTS["route_map"].height / ELEMENTS["route_map"].width
            x0, y0 = W // 2 - mw / 2, 1010 - mh / 2
            seg = min(int(sp * (len(pts) - 1)), len(pts) - 2)
            lt = sp * (len(pts) - 1) - seg
            fx = pts[seg][0] + (pts[seg + 1][0] - pts[seg][0]) * lt
            fy = pts[seg][1] + (pts[seg + 1][1] - pts[seg][1]) * lt
            sw = 280 - 60 * sp  # smaller as it recedes up the map
            sh = sw * ELEMENTS["scooter_white"].height / ELEMENTS["scooter_white"].width
            # wheels on the route line, nose flipped to face travel (right/up)
            paste(f, "scooter_white", x0 + fx * mw, y0 + fy * mh - sh / 2 + 8,
                  sw, flip=True)
    elif idx == 4:  # transit dispatch: one flat ground line, y=1460
        ground = 1445
        store_w = 680 * back(t / 0.5)
        store_h = store_w * ELEMENTS["storefront"].height / ELEMENTS["storefront"].width
        paste(f, "storefront", 760, ground - store_h / 2, store_w)
        d.rectangle([0, ground, W, ground + 90], fill=roles["deep"] + (255,))
        for i in range(9):  # dashed road markings on the ground band
            x = 40 + i * 120 - int(t * 160) % 120
            d.rounded_rectangle([x, ground + 38, x + 64, ground + 54], 8,
                                fill=accent + (255,))
        vp = ease(t / 1.6)
        scoot_w = 640
        scoot_h = scoot_w * ELEMENTS["scooter_white"].height / ELEMENTS["scooter_white"].width
        # wheels exactly on the ground line, nose flipped to face travel
        paste(f, "scooter_white", -360 + int(690 * vp),
              ground - scoot_h / 2 + int(3 * math.sin(t * 16)), scoot_w,
              flip=True)
    elif idx == 5:  # delivery arrival
        _grounded(f, "door_box", 560, 1445,
                  fit_width("door_box", 760, 980), t - 0.08, side=-1)
        # proof of delivery: parcels set down at the door threshold
        for i, (bx, bw) in enumerate([(350, 240), (575, 190)]):
            bp = settle((t - 0.9 - i * 0.18) / 0.45)
            if bp > 0:
                bh = bw * ELEMENTS["parcel_box"].height / ELEMENTS["parcel_box"].width
                paste(f, "parcel_box", bx, 1445 - bh / 2 - int(160 * (1 - bp)), bw,
                      motion=False)
        cp = back((t - 1.45) / 0.45)
        if cp > 0:
            paste(f, "check_seal", 880, 600, 260 * cp)
    else:  # hero outro: closing headline + brand as text
        p = back(t / 0.6)
        _shadow(f, W // 2, 1120, 500 * p, alpha=60)
        paste(f, "check_seal", W // 2, 820 + int(10 * math.sin(t * 2.5)), 540 * p)
        if p > 0.5 and sc.get("brand"):
            _headline(f, sc["brand"], t - 0.5, WHITE, GOLD, y=1140, size=84)
        for i, label in enumerate(["App Store", "Google Play"]):
            bp = back((t - 1.15 - i * 0.4) / 0.5)
            if bp > 0:
                cy = 1290 + i * 165
                bw, bh = int(560 * bp), int(132 * bp)
                d.rounded_rectangle([W // 2 - bw // 2, cy - bh // 2,
                                     W // 2 + bw // 2, cy + bh // 2],
                                    max(1, int(36 * bp)), fill=(18, 18, 20, 255),
                                    outline=accent + (255,), width=4)
                if bp > 0.6:
                    _latin(f, label, W // 2, cy, 62, WHITE)
    _headline(f, head, t - 0.75, WHITE, GOLD, y=1590, size=104)
    return f


def make_delivery_sfx(path, duration):
    sr = 44100
    audio = np.zeros(int(duration * sr) + sr, dtype=np.float64)
    rng = np.random.default_rng(23)

    def add(at, sig):
        i = int(at * sr); j = min(len(audio), i + len(sig))
        if j > i:
            audio[i:j] += sig[:j - i]

    def pop(at, f0=520):
        tt = np.arange(int(0.14 * sr)) / sr
        add(at, 0.55 * np.sin(2 * np.pi * (f0 + 900 * tt) * tt) * np.exp(-tt * 26))

    def sweep(at, dur=0.4, vol=0.3):
        n = int(dur * sr)
        noise = rng.standard_normal(n)
        sig = np.convolve(noise, np.ones(240) / 240, mode="same")
        env = np.sin(np.pi * np.arange(n) / n) ** 2
        add(at, vol * sig / (np.max(np.abs(sig)) + 1e-9) * env)

    def tone(at, freq, dur=0.5, vol=0.35):
        tt = np.arange(int(dur * sr)) / sr
        add(at, vol * np.sin(2 * np.pi * freq * tt) * np.exp(-tt * 6))

    for a, _b in DELIVERY_SCENES:
        pop(a + 0.08)
        if a > 0:
            sweep(a - 0.16, 0.32, 0.26)
    pop(0.65, 700)            # clock/thought bubble
    pop(1.15, 880)            # tick
    tone(2.75, 1568, 0.18, 0.25)   # app launch ding
    for i in range(3):        # order picks
        pop(5.75 + i * 0.35, 600 + i * 140)
    sweep(10.4, 1.5, 0.38)    # vroom
    tt = np.arange(int(1.5 * sr)) / sr
    add(10.4, 0.2 * np.sin(2 * np.pi * (70 + 90 * tt) * tt) * np.sin(np.pi * tt / 1.5) ** 2)
    tone(13.8, 1318, 0.5, 0.3)     # doorbell-ish arrival
    tone(14.05, 1046, 0.6, 0.3)
    for i, fr in enumerate([1046, 1318, 1568]):  # outro chime
        tone(15.9 + i * 0.16, fr, 0.8, 0.3)
    pcm = (np.clip(audio, -0.95, 0.95) * 32767).astype(np.int16)
    with open(path, "wb") as fh:
        fh.write(np.repeat(pcm[:, None], 2, axis=1).tobytes())


def render_delivery_scenario(scenario, out_path):
    """Render the 7-scene food-delivery storyboard scenario."""
    load_elements()
    duration = DELIVERY_SCENES[-1][1]
    frames = int(duration * FPS)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    raw_audio = out_path + ".sfx.raw"
    make_delivery_sfx(raw_audio, duration)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", raw_audio,
           "-frames:v", str(frames), "-t", f"{duration:.3f}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", out_path]
    roles = palette_roles(scenario, (DGREEN, DYELLOW, DCREAM, DGREEN))
    specs = [(a, b, (lambda i: lambda local: _delivery_scene(i, local, scenario))(i))
             for i, (a, b) in enumerate(DELIVERY_SCENES)]
    # morph focus per boundary: clock -> phone -> bag ->
    # route pin -> scooter -> door check -> seal
    focus = [(W // 2, 700), (W // 2, 1050), (840, 1340), (760, 760),
             (300, 1250), (850, 640)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for n in range(frames):
            t = n / FPS
            _set_time(t)
            frame = frame_with_morph(t, specs, focus,
                                     [roles["accent"]] * 6 )
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close(); proc.wait()
        if os.path.exists(raw_audio):
            os.remove(raw_audio)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    heads = list(scenario.get("headlines") or [])
    return {"path": out_path, "duration": duration, "frames": frames,
            "brand": scenario.get("brand"),
            "vo_lines": heads,
            "vo_starts": [a for a, _ in DELIVERY_SCENES][:len(heads)],
            "vo_slots": [b - a for a, b in DELIVERY_SCENES][:len(heads)]}



# --- composed map scene: one large main element matched to the map's
# scene caption + one smaller support, headline in a panel. No grid,
# no random pack elements, layout changes every scene. ---
_HEADLINE_ELEMENTS = [
    (("قرمشة",), ("burger", "fries")),
    (("طبقات", "برقر"), ("burger", "cheese")),
    (("شواء", "لهب"), ("grill_patty", "flame")),
    (("صوص",), ("sauce_bottle", "burger")),
    (("طازج", "خضار"), ("lettuce_tomato", "tomato")),
    (("وجبة", "وجبتك", "متكاملة"), ("meal_tray", "drink_cup")),
    (("يوصلك",), ("delivery_box", "pin")),
    (("بوابة", "انطلاق", "مطار"), ("airport_gate", "departure_board")),
    (("بطاق", "صعود", "تذكرة"), ("boarding_pass", "passport")),
    (("سحاب", "نافذة", "طائرة"), ("plane_window", "coffee_cup")),
    (("بوصلة",), ("compass", "map")),
    (("سكة", "قطار"), ("train", "rail_track")),
    (("رحلة", "إقلاع"), ("airplane", "cloud")),
    (("بابك", "يوصل", "توصيل"), ("beauty_van", "house_door")),
    (("تتبّع", "طريق"), ("route_map", "pin")),
    (("تطبيق", "اطلب", "اختر"), ("phone_app", "hand_phone")),
    (("جمال", "عناية", "عطر"), ("perfume_lipstick", "serum")),
    (("فرن", "بيتزا", "جبن", "شدّة"), ("pizza_whole", "pizza_slice")),
    (("برجر",), ("burger", "fries")),
    (("شاورما", "لفّة", "صاج"), ("wrap", "flame")),
    (("عود", "بخور"), ("mabkhara", "incense_smoke")),
    (("قهو", "بن", "مزاج"), ("coffee_cup", "beans")),
]


def _register_scene_images(scenario):
    """Panel-storyboard scenes use the map's own cut-out elements,
    registered under private names. No ready-made library element
    appears in such a video."""
    names = []
    for i, rel in enumerate(scenario.get("scene_images") or []):
        path = rel if os.path.isabs(rel) else os.path.join(BASE, rel)
        if not os.path.isfile(path):
            names.append(None)
            continue
        name = f"__map_scene_{i + 1}"
        ELEMENTS[name] = Image.open(path).convert("RGBA")
        VECTORS.pop(name, None)
        names.append(name)
    return names


def _scene_pair(scenario, pack, idx, head):
    """(main, support) for scene idx: the map-matched pair saved at
    ingest, else matched from the Arabic headline, else the nearest
    element from the same pack (logged) — never random other-pack art."""
    scene_names = scenario.get("_scene_image_names") or []
    if idx < len(scene_names) and scene_names[idx] in ELEMENTS:
        return scene_names[idx], None
    pairs = scenario.get("scene_elements") or []
    if idx < len(pairs) and isinstance(pairs[idx], dict) \
            and pairs[idx].get("main") in ELEMENTS:
        main = pairs[idx]["main"]
        support = pairs[idx].get("support")
        return main, support if support in ELEMENTS else None
    for keys, els in _HEADLINE_ELEMENTS:
        if any(k in (head or "") for k in keys) and els[0] in ELEMENTS:
            return els[0], els[1] if els[1] in ELEMENTS else None
    pool = [e for e in pack["elements"] if e in ELEMENTS] or [pack["hero"]]
    main = pool[idx % len(pool)]
    support = next((e for e in pool if e != main), None)
    print(f"scene {idx + 1}: no matched element; using nearest "
          f"pack element {main}", flush=True)
    return main, support


_backdrop_cache = {}


def _panel_backdrop(frame, name, cx, cy, width, t_in):
    """Faint blurred enlargement of the panel element behind itself:
    fills the frame with the scene's own colours/depth so the sharp
    element can stay at a size its resolution supports."""
    if name not in ELEMENTS or t_in < 0:
        return
    key = (name, int(width // 20 * 20))
    img = _backdrop_cache.get(key)
    if img is None:
        src = ELEMENTS[name]
        w = int(key[1] * 1.55)
        img = src.resize((w, max(1, int(src.height * w / src.width))),
                         Image.LANCZOS).filter(
                             ImageFilter.GaussianBlur(55))
        # radial feather so the blurred copy never shows a rectangle
        mask = Image.new("L", img.size, 0)
        ImageDraw.Draw(mask).ellipse(
            [img.width * 0.08, img.height * 0.08,
             img.width * 0.92, img.height * 0.92], fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(60))
        alpha = img.getchannel("A")
        img.putalpha(Image.composite(
            alpha.point(lambda v: int(v * 0.20)),
            Image.new("L", img.size, 0), mask))
        _backdrop_cache[key] = img
    p = clamp(settle(t_in / 0.6))
    if p <= 0:
        return
    frame.alpha_composite(img, (int(cx - img.width / 2),
                                int(cy - img.height / 2)))


def _camera(t, dur, idx):
    """Slow push-in + pan across the scene: (zoom, pan_x, rise, prog).
    Layers apply fractions of the pan (backdrop least, subject most,
    headline in between) so the frame has parallax depth."""
    prog = _ease_inout(clamp(t / max(dur, 0.1)))
    return (1 + 0.07 * prog, (30 if idx % 2 == 0 else -30) * prog,
            -20 * prog, prog)


def _composed_scene(f, t, theme, head, idx, main, support, dur=2.0):
    """Full-environment composition: large main element standing on the
    ground surface, support beside it on the same ground line (never in
    a white disc), headline integrated at the top. Layout alternates so
    no two consecutive scenes share a distribution."""
    layout = idx % 4
    ground_y = 1445
    # (main cx, main max w, main max h, support cx, support w, enter side)
    spots = {
        0: (460, 700, 900, 855, 340, -1),
        1: (620, 700, 900, 230, 340, 1),
        2: (W // 2, 700, 920, 875, 320, -1),
        3: (445, 680, 880, 850, 360, 1),
    }
    mcx, mw, mh, scx, sw, side = spots[layout]
    if not support or support == main:
        mcx, mw, mh = W // 2, 880, 980
    main_w = fit_width(main, mw, mh)
    if main.startswith("__map_scene"):
        # Storyboard element centred, sized so the panel's own
        # resolution does not read as a soft cut-out (panel art is
        # ~300-450px; 900px wide exposed it). A heavily blurred,
        # faint copy behind fills the frame with depth instead.
        # Camera pushes in and pans; backdrop/headline move at other
        # rates for parallax.
        zoom, pan, rise, prog = _camera(t, dur, idx)
        main_w = fit_width(main, 860, 1020) * zoom
        ground_y = min(1560, 1080 + _el_h(main, main_w) / 2) + rise
        _panel_backdrop(f, main, W // 2 - pan * 0.45, 1080 - rise * 0.4,
                        main_w * (1 + 0.03 * prog), t - 0.08)
        _grounded(f, main, W // 2 + pan, ground_y, main_w, t - 0.08,
                  side=-1)
        # headline at the top of the panel, as on the storyboard;
        # ink follows the panel background (black on cream)
        ink = theme.get("ink") or WHITE
        accent = GOLD if _lum(ink) > 0.5 else _mix(GOLD, (80, 45, 0), 0.4)
        _headline(f, head, t - 0.35, ink, accent, y=330 + 8 * prog,
                  size=118, xoff=int(pan * 0.25), mono=True)
        return
    if support and support != main:
        sup_w = fit_width(support, sw, 560)
        # support first (slightly behind), same ground line, own shadow
        _grounded(f, support, scx, ground_y, sup_w, t - 0.42, side=-side)
    _grounded(f, main, mcx, ground_y, main_w, t - 0.08, side=side)
    _headline(f, head, t - 0.55, WHITE, GOLD, y=1590, size=110)


# --- generic scenario template: any pack, 4-8 scenes from a map ---
def _generic_closing(f, t, pack, theme, sc, head, dur=2.0):
    idx = int(sc.get("scenes") or 6) - 1
    main, support = _scene_pair(sc, pack, idx, head)
    ground_y = 1320
    panel = main.startswith("__map_scene")
    if panel:
        zoom, pan, rise, prog = _camera(t, dur, idx)
        main_w = fit_width(main, 780, 900) * zoom
        ground_y = min(1500, 1020 + _el_h(main, main_w) / 2) + rise
        _panel_backdrop(f, main, W // 2 - pan * 0.45, 1020 - rise * 0.4,
                        main_w * (1 + 0.03 * prog), t - 0.08)
        _grounded(f, main, W // 2 + pan, ground_y, main_w, t - 0.08,
                  side=-1)
        if _lum(theme["bg"]) < 0.25:
            # black/gold closing panel: gold frame as on the sheet,
            # drawn in with the scene
            fp = ease(t / 0.7)
            d0 = ImageDraw.Draw(f)
            m, ln = 54, int(300 * fp)
            for (x0, y0, sx, sy) in [(m, m, 1, 1), (W - m, m, -1, 1),
                                     (m, H - m, 1, -1),
                                     (W - m, H - m, -1, -1)]:
                d0.line([x0, y0, x0 + sx * ln, y0],
                        fill=GOLD + (255,), width=5)
                d0.line([x0, y0, x0, y0 + sy * ln],
                        fill=GOLD + (255,), width=5)
                d0.line([x0 + sx * 26, y0 + sy * 26,
                         x0 + sx * (26 + ln * 0.55), y0 + sy * 26],
                        fill=GOLD + (180,), width=3)
                d0.line([x0 + sx * 26, y0 + sy * 26,
                         x0 + sx * 26, y0 + sy * (26 + ln * 0.55)],
                        fill=GOLD + (180,), width=3)
    elif support and support != main:
        _grounded(f, support, 855, ground_y,
                  fit_width(support, 300, 520), t - 0.5, side=1)
        _grounded(f, main, 470, ground_y, fit_width(main, 620, 800),
                  t - 0.08, side=-1)
    else:
        _grounded(f, main, W // 2, ground_y, fit_width(main, 820, 900),
                  t - 0.08, side=-1)
    if panel:
        ink = theme.get("ink") or WHITE
        accent = GOLD if _lum(ink) > 0.5 else _mix(GOLD, (80, 45, 0), 0.4)
        # closing headline at the top (gold on the black panel)
        _headline(f, head, t - 0.35, GOLD if _lum(theme["bg"]) < 0.25
                  else ink, accent, y=330, size=124)
    else:
        _headline(f, head, t - 0.5, WHITE, GOLD, y=1590, size=110)
    d = ImageDraw.Draw(f)
    y = 1430
    if sc.get("brand") and sc["brand"] != head and t > 0.8:
        # brand as text, never another mark; skipped when the closing
        # headline already is the brand (Arabic storyboard end panel)
        brand = sc["brand"]
        bp = back((t - 0.8) / 0.45)
        if bp > 0:
            if any("\u0600" <= c <= "\u06ff" for c in brand):
                _headline(f, brand, t - 0.8, WHITE, GOLD, y=y, size=88)
            else:
                size = 92
                while size > 44 and d.textlength(
                        brand, font=font(size, latin=True)) > 880:
                    size -= 6
                _latin(f, brand, W // 2, y, int(size * min(bp, 1.05)),
                       WHITE)
            y += 170
    if sc.get("code"):
        cp = back((t - 1.25) / 0.45)
        if cp > 0:
            tw = d.textlength(sc["code"], font=font(64, latin=True))
            bw, bh = int((tw + 130) * cp), int(140 * cp)
            d.rounded_rectangle([W // 2 - bw // 2, y - bh // 2,
                                 W // 2 + bw // 2, y + bh // 2], bh // 2,
                                fill=theme["accent"] + (255,))
            if cp > 0.6:
                _latin(f, sc["code"], W // 2, y, 64, _ink_on(theme["accent"]))
            y += 185
    if sc.get("price") and not sc.get("scene_images"):
        cp = back((t - 1.0) / 0.45)
        if cp > 0:
            bw, bh = int(430 * cp), int(140 * cp)
            d.rounded_rectangle([W // 2 - bw // 2, y - bh // 2,
                                 W // 2 + bw // 2, y + bh // 2], bh // 2,
                                fill=GOLD + (255,))
            if cp > 0.6:
                # Kufi font has no '.' glyph in this context (tofu);
                # display the same price as ريال, stored value unchanged.
                draw_mixed(d, (W // 2, y),
                           sc["price"].replace("ر.س", "ريال"), 72,
                           (30, 20, 5, 255))
            y += 185
    cta_text = sc.get("cta") or (head if "اطلب" in (head or "") else "")
    if cta_text and not sc.get("site"):
        y = 1760
        # Storyboard CTA takes the map's gold identity, never a stray
        # palette colour (lettuce green) picked from the artwork.
        cta_fill = GOLD if sc.get("scene_images") else theme["accent"]
        bp = back((t - 0.75) / 0.45)
        if bp > 0:
            bw, bh = int(520 * bp), int(142 * bp)
            d.rounded_rectangle([W // 2 - bw // 2, y - bh // 2,
                                 W // 2 + bw // 2, y + bh // 2],
                                max(1, int(71 * bp)),
                                fill=cta_fill + (255,))
            if bp > 0.55:
                draw_mixed(d, (W // 2, y), cta_text, 70,
                           _ink_on(cta_fill) + (255,))
    if sc.get("site") and t > 2.0:
        d.rounded_rectangle([W // 2 - 290, y - 62, W // 2 + 290, y + 62], 62,
                            fill=theme["accent2"] + (255,))
        _latin(f, sc["site"], W // 2, y, 60, _ink_on(theme["accent2"]))


def render_generic_scenario(scenario, out_path):
    verify_fonts()
    """Compose the chosen pack's elements over the map's scene count.

    Headline i is shown on scene i, in input order; the last scene is the
    closing scene with the brand name as text. Colours come from the
    palette extracted from the map image.
    """
    load_elements()
    scenario = dict(scenario)
    scenario["_scene_image_names"] = _register_scene_images(scenario)
    pack = PACKS.get(scenario.get("pack"), PACKS["shawarma"])
    heads = list(scenario.get("headlines") or [])
    scenes = int(scenario.get("scenes") or len(heads) or 4)
    scenes = max(4, min(8, scenes))
    heads = (heads + [""] * scenes)[:scenes]
    roles = palette_roles(scenario, (THEMES["dark"]["bg"], THEMES["dark"]["accent"],
                                     THEMES["dark"]["disc"], THEMES["dark"]["accent2"]))
    theme = {"bg": roles["bg"], "ink": roles["ink"], "accent": roles["accent"],
             "accent2": roles["deep"], "disc": roles["light"],
             "panel": roles["accent"], "panel_ink": _ink_on(roles["accent"])}
    durations = scenario.get("durations") or []
    if len(durations) == scenes and all(d > 0.6 for d in durations):
        durations = [float(d) for d in durations]
    else:
        durations = [2.6] * (scenes - 1) + [3.4]
    duration = sum(durations)
    frames = int(duration * FPS)
    starts = [sum(durations[:i]) for i in range(scenes)]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    raw_audio = out_path + ".sfx.raw"
    make_sfx(raw_audio, duration, starts)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
           "-f", "s16le", "-ar", "44100", "-ac", "2", "-i", raw_audio,
           "-frames:v", str(frames), "-t", f"{duration:.3f}",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
           "-af", "loudnorm=I=-16:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", out_path]
    scene_bgs = scenario.get("scene_bgs") or []

    def scene_theme(idx):
        """Panel i's own background; ink follows it."""
        bg = _hex_rgb(scene_bgs[idx]) if idx < len(scene_bgs) else None
        if not bg:
            return roles["bg"], theme
        th = dict(theme, bg=bg, ink=_ink_on(bg))
        return bg, th

    def content_fn(idx):
        main, support = _scene_pair(scenario, pack, idx, heads[idx])
        print(f"scene {idx + 1}: main={main} support={support}", flush=True)
        bg_i, theme_i = scene_theme(idx)
        def fn(local):
            f = _env_base(bg_i, roles["deep"], roles["accent"],
                          roles["light"], starts[idx] + local, idx=idx,
                          decor=() if scenario.get("scene_images") else
                          _PACK_DECOR.get(scenario.get("pack"), ()),
                          clean=bool(scenario.get("scene_images")))
            _composed_scene(f, local, theme_i, heads[idx], idx, main,
                            support, dur=durations[idx])
            return f
        return fn

    def closing_fn(local):
        bg_i, theme_i = scene_theme(scenes - 1)
        f = _env_base(bg_i, roles["deep"], roles["accent"],
                      roles["light"], starts[scenes - 1] + local,
                      idx=scenes - 1,
                      decor=() if scenario.get("scene_images") else
                          _PACK_DECOR.get(scenario.get("pack"), ()),
                      clean=bool(scenario.get("scene_images")))
        _generic_closing(f, local, pack, theme_i, scenario,
                         heads[scenes - 1], dur=durations[scenes - 1])
        return f

    specs = [(starts[i], starts[i] + durations[i], content_fn(i))
             for i in range(scenes - 1)] + \
        [(starts[scenes - 1], duration, closing_fn)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for n in range(frames):
            t = n / FPS
            _set_time(t)
            frame = frame_with_morph(
                t, specs, [(W // 2, 960)] * (scenes - 1),
                [theme["accent"]] * (scenes - 1) )
            proc.stdin.write(frame.convert("RGB").tobytes())
    finally:
        proc.stdin.close(); proc.wait()
        if os.path.exists(raw_audio):
            os.remove(raw_audio)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed")
    return {"path": out_path, "duration": duration, "frames": frames,
            "brand": scenario.get("brand"), "template": "generic",
            "scenes": scenes, "vo_lines": heads,
            "vo_starts": starts, "vo_slots": durations}


def render_scenario(scenario, out_path):
    """Dispatch on the scenario template saved by ingest.

    Older scenarios without a template fall back to pack + headline count,
    never silently to the store template.
    """
    verify_fonts()
    template = scenario.get("template")
    if not template:
        scenes = int(scenario.get("scenes") or len(scenario.get("headlines") or []))
        if scenario.get("pack") == "delivery" and scenes == 7:
            template = "delivery7"
        elif scenario.get("pack") == "beauty" and scenes == 6:
            template = "store6"
        else:
            template = "generic"
    if template == "delivery7":
        result = render_delivery_scenario(scenario, out_path)
    elif template == "store6":
        result = render_store_scenario(scenario, out_path)
    else:
        result = render_generic_scenario(scenario, out_path)
    speed = float(scenario.get("speed") or 1.0)
    if abs(speed - 1.0) >= 0.01:
        _apply_speed(out_path, speed)
        result["duration"] = result["duration"] / speed
    return result
