#!/usr/bin/env python3
"""Scenario self-ingest: the bot adds a storyboard/map image itself.

Flow: receive image -> save it -> extract everything from the map itself
(map_extract: local OCR for brand/scenes/duration/code/site, palette from
the image) -> save scenarios/<slug>.json and register it for reuse.
No questions are asked; the map is enough.

Honest limit: OCR can misread small/stylised text, and the bot composites
from the bundled element library. It does NOT generate new elements live;
new elements must be generated and added to the library first.
"""
import colorsys
import json
import os
import re
import shutil
import statistics
import time

from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
SCEN_DIR = os.path.join(BASE, "scenarios")
IMG_DIR = os.path.join(SCEN_DIR, "images")


def extract_palette(image_path, colors=7):
    """Dominant colours plus vivid accents of an image, as hex strings.

    Quantize alone loses small but defining accents (a map's yellow badge
    on a green sheet), so saturated pixels are also bucketed by hue and
    the strongest accent hues are appended.
    """
    img = Image.open(image_path).convert("RGB")
    img.thumbnail((640, 640))
    q = img.quantize(colors=16, method=Image.MEDIANCUT)
    pal = q.getpalette()[: 16 * 3]
    counts = sorted(q.getcolors(), reverse=True)
    out = []

    def add(rgb):
        r, g, b = rgb
        if any(abs(r - int(c[1:3], 16)) + abs(g - int(c[3:5], 16)) +
               abs(b - int(c[5:7], 16)) < 60 for c in out):
            return
        out.append(f"#{r:02X}{g:02X}{b:02X}")

    for _count, idx in counts:
        r, g, b = pal[idx * 3: idx * 3 + 3]
        if max(r, g, b) < 45:  # skip the dark sheet background of a map
            continue
        add((r, g, b))
        if len(out) >= colors - 2:
            break
    buckets = {}
    for rgb in img.getdata():
        h, sat, val = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))
        if sat > 0.5 and val > 0.4:
            buckets.setdefault(int(h * 12) % 12, []).append(rgb)
    for _hue, vals in sorted(buckets.items(), key=lambda kv: -len(kv[1])):
        if len(vals) < 40:
            continue
        bright = sorted(vals, key=sum, reverse=True)[:max(20, len(vals) // 4)]
        add(tuple(int(statistics.median([c[i] for c in bright])) for i in range(3)))
        if len(out) >= colors:
            break
    return out


def extract_background(image_path):
    """The storyboard sheet's own background colour: dominant colour of
    the image border frame. Scene backgrounds must match the sheet,
    never an invented darkened palette colour."""
    img = Image.open(image_path).convert("RGB")
    img.thumbnail((480, 480))
    w, h = img.size
    m = max(2, int(min(w, h) * 0.03))
    px = img.load()
    buckets = {}
    for y in range(h):
        for x in range(w):
            if x < m or x >= w - m or y < m or y >= h - m:
                r, g, b = px[x, y]
                key = (r // 16, g // 16, b // 16)
                buckets.setdefault(key, []).append((r, g, b))
    vals = max(buckets.values(), key=len)
    med = tuple(int(statistics.median([c[i] for c in vals]))
                for i in range(3))
    return "#%02X%02X%02X" % med


def choose_template(pack, scenes):
    """Template from the chosen pack + the map's scene count."""
    scenes = int(scenes or 0)
    if pack == "delivery" and scenes == 7:
        return "delivery7"
    if pack == "beauty" and scenes == 6:
        return "store6"
    return "generic"


def slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or f"scenario-{int(time.time())}"


def save_scenario(image_path, brand, pack, code="", site="",
                  headlines=None, template=None, slug=None, scenes=None,
                  palette=None, durations=None, duration=None, frames=None,
                  scene_elements=None, scene_captions=None, price='', cta='', scene_images=None,
                  bg_color=None, scene_bgs=None):
    """Save the source image + scenario JSON; returns the scenario dict."""
    os.makedirs(IMG_DIR, exist_ok=True)
    slug = slugify(slug) if slug else slugify(brand)
    ext = os.path.splitext(image_path)[1].lower() or ".jpg"
    saved_img = os.path.join(IMG_DIR, slug + ext)
    if os.path.abspath(image_path) != os.path.abspath(saved_img):
        shutil.copyfile(image_path, saved_img)
    headlines = list(headlines or [])  # order preserved: headline i = scene i
    scenes = int(scenes or len(headlines) or 6)
    scenario = {
        "slug": slug,
        "brand": brand,
        "pack": pack,
        "scenes": scenes,
        "template": template or choose_template(pack, scenes),
        "code": code,
        "site": site,
        "price": price,
        "cta": cta,
        "scene_images": scene_images or [],
        "headlines": headlines,
        "scene_elements": scene_elements or [],
        "scene_captions": scene_captions or [],
        "palette": palette or extract_palette(saved_img),
        "bg_color": bg_color or extract_background(saved_img),
        "scene_bgs": scene_bgs or [],
        "durations": durations or [],
        "duration": duration,
        "frames": frames,
        "source_image": os.path.relpath(saved_img, BASE),
        "added_by": "bot-ingest",
        "added_at": int(time.time()),
    }
    path = os.path.join(SCEN_DIR, slug + ".json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh, ensure_ascii=False, indent=2)
    scenario["path"] = path
    return scenario


def load_scenarios():
    out = []
    if os.path.isdir(SCEN_DIR):
        for name in sorted(os.listdir(SCEN_DIR)):
            if name.endswith(".json"):
                with open(os.path.join(SCEN_DIR, name), encoding="utf-8") as fh:
                    out.append(json.load(fh))
    return out


def load_scenario(slug):
    with open(os.path.join(SCEN_DIR, slug + ".json"), encoding="utf-8") as fh:
        return json.load(fh)


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Add a scenario from a storyboard image")
    ap.add_argument("image")
    ap.add_argument("--brand", required=True)
    ap.add_argument("--pack", default="beauty")
    ap.add_argument("--code", default="")
    ap.add_argument("--site", default="")
    ap.add_argument("--headlines", default="", help="scene headlines, | separated")
    ap.add_argument("--template", default=None)
    ap.add_argument("--scenes", type=int, default=None)
    ap.add_argument("--slug", default=None)
    args = ap.parse_args()
    sc = save_scenario(args.image, args.brand, args.pack, args.code, args.site,
                       [h.strip() for h in args.headlines.split("|") if h.strip()],
                       template=args.template, slug=args.slug, scenes=args.scenes)
    print(json.dumps(sc, ensure_ascii=False, indent=2))
