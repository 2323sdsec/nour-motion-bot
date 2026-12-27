#!/usr/bin/env python3
"""Cut generated chroma sprite sheets (assets-raw/) into transparent PNGs (assets/)."""
import glob
import os

import numpy as np
from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
SHEETS = {
    "039bc164": ["coffee_cup", "beans", "dallah", "croissant"],
    "7a61029f": ["pizza_whole", "oven", "tomato", "cheese"],
    "94a1d3a2": ["phone_app", "scooter", "pin", "bag"],
    "b9c9b417": ["beauty_woman", "beauty_bags", "hair_straightener", "perfume_lipstick"],
    "9021aa6f": ["serum", "hand_phone", "stopwatch", "beauty_van"],
    "4523643e": ["house_door", "montje_mark", "question_bubble", "botanical"],
    "bc4c043b": ["mabkhara", "oud_chips", "oud_oil", "incense_smoke"],
    "fb125c23": ["oud_gift_box", "oud_branch", "charcoal", "oud_bag"],
}
# Magenta-chroma sheets (green elements): name -> fractional crop box.
MAGENTA_SHEETS = {
    "91ad07da": {
        "plate_cutlery": (0.0, 0.0, 0.50, 0.50),
        "clock_thought": (0.50, 0.0, 1.0, 0.50),
        "route_map": (0.0, 0.44, 0.50, 1.0),
        "scooter_white": (0.49, 0.50, 1.0, 1.0),
    },
    "d8e44d9c": {
        "door_box": (0.0, 0.0, 0.50, 0.50),
        "check_seal": (0.50, 0.0, 1.0, 0.50),
        "phone_order": (0.0, 0.50, 0.50, 1.0),
        "storefront": (0.50, 0.50, 1.0, 1.0),
    },
}


def cut_magenta(crop):
    a = np.asarray(crop).astype(np.int16)
    # magenta-ness: red+blue high, green low
    mag = np.minimum(a[..., 0], a[..., 2]) - a[..., 1]
    alpha = (np.clip((110 - mag) / 80.0, 0, 1) * 255).astype(np.uint8)
    rgb = np.asarray(crop).copy().astype(np.int16)
    spill = alpha < 250
    cap = rgb[..., 1] + 30
    rgb[..., 0] = np.where(spill, np.minimum(rgb[..., 0], cap), rgb[..., 0])
    rgb[..., 2] = np.where(spill, np.minimum(rgb[..., 2], cap), rgb[..., 2])
    return Image.fromarray(
        np.dstack([rgb.clip(0, 255).astype(np.uint8), alpha]), "RGBA")


def main():
    os.makedirs(os.path.join(BASE, "assets"), exist_ok=True)
    for path in glob.glob(os.path.join(BASE, "assets-raw", "*.webp")):
        img = Image.open(path).convert("RGB")
        w, h = img.size
        magenta = next((v for k, v in MAGENTA_SHEETS.items() if k in path), None)
        if magenta:
            jobs = [(name, img.crop((int(x0 * w), int(y0 * h),
                                     int(x1 * w), int(y1 * h))), True)
                    for name, (x0, y0, x1, y1) in magenta.items()]
        else:
            names = next((v for k, v in SHEETS.items() if k in path), None)
            if not names:
                continue
            jobs = [(name, img.crop((x0, y0, x0 + w // 2, y0 + h // 2)), False)
                    for name, (x0, y0) in zip(
                        names, [(0, 0), (w // 2, 0), (0, h // 2), (w // 2, h // 2)])]
        for name, crop, is_magenta in jobs:
            if is_magenta:
                out = cut_magenta(crop)
            else:
                a = np.asarray(crop).astype(np.int16)
                greenness = a[..., 1] - np.maximum(a[..., 0], a[..., 2])
                alpha = (np.clip((90 - greenness) / 70.0, 0, 1) * 255).astype(np.uint8)
                rgb = np.asarray(crop).copy()
                spill = alpha < 250
                rgb[..., 1] = np.where(spill, np.minimum(rgb[..., 1],
                                       np.maximum(rgb[..., 0], rgb[..., 2]) + 25), rgb[..., 1])
                out = Image.fromarray(np.dstack([rgb, alpha]), "RGBA")
            bbox = out.getchannel("A").point(lambda v: 255 if v > 12 else 0).getbbox()
            if bbox:
                pad = 6
                out = out.crop((max(bbox[0] - pad, 0), max(bbox[1] - pad, 0),
                                min(bbox[2] + pad, out.width), min(bbox[3] + pad, out.height)))
            out.save(os.path.join(BASE, "assets", name + ".png"))
            print("cut", name, out.size)


if __name__ == "__main__":
    main()
