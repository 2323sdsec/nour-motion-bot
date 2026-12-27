#!/usr/bin/env python3
"""Cut the flat-vector chroma sprite sheets (assets-flat-raw/) into assets/.

Every element is a solid-fill 2D flat vector illustration (front or side
view, one consistent flat perspective): no gradients, gloss, realistic
shadows or 3D rendering. Sheets use magenta chroma where elements contain
green, green chroma elsewhere. Re-running replaces assets/*.png with the
same names, so templates keep working unchanged.
"""
import glob
import os

import numpy as np
from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))

# sheet id fragment -> (grid, chroma, [names row-major; None = skip cell])
SHEETS = {
    "e6bf8cde": (4, "magenta", [
        "plate_cutlery", "clock_thought", "phone_order", "route_map",
        "scooter_white", "door_box", "check_seal", "storefront",
        "burger", "fries", "sandwich", "chili",
        "pizza_whole", "pizza_slice", "oven", "tomato",
    ]),
    "4caa3875": (4, "green", [
        "wrap", "spit", "slices", "garlic",
        "bread", "knife", "shawarma_logo", "coffee_cup",
        "beans", "dallah", "croissant", "cheese",
        None, "hand", "bag", None,  # flame/pin come from the 3x3 sheet
    ]),
    "4572c3b7": (4, "green", [
        "beauty_woman", "beauty_bags", "beauty_van", "hair_straightener",
        "perfume_lipstick", "serum", "hand_phone", "stopwatch",
        "house_door", "question_bubble", "mabkhara", "oud_chips",
        "oud_oil", "incense_smoke", "oud_gift_box", "oud_bag",
    ]),
    "720fb67d": ((4, 3), "magenta", [
        "airport_gate", "departure_board", "boarding_pass", "plane_window",
        "airplane", "compass", "train", "rail_track",
        "suitcase", "passport", "cloud", "control_tower",
    ]),
    "3ba8f8ef": ((3, 2), "magenta", [
        "grill_patty", "sauce_bottle", "lettuce_tomato",
        "meal_tray", "drink_cup", "delivery_box",
    ]),
    "1fd4f0cd": (3, "magenta", [
        "oud_branch", "charcoal", "map",
        "pin", "phone_app", "scooter",
        "pickles", "flame", "botanical",
    ]),
}


def key_out(crop, chroma):
    a = np.asarray(crop).astype(np.int16)
    rgb = np.asarray(crop).copy().astype(np.int16)
    if chroma == "magenta":
        keyness = np.minimum(a[..., 0], a[..., 2]) - a[..., 1]
        alpha = (np.clip((110 - keyness) / 80.0, 0, 1) * 255).astype(np.uint8)
        spill = alpha < 250
        cap = rgb[..., 1] + 30
        rgb[..., 0] = np.where(spill, np.minimum(rgb[..., 0], cap), rgb[..., 0])
        rgb[..., 2] = np.where(spill, np.minimum(rgb[..., 2], cap), rgb[..., 2])
    else:
        keyness = a[..., 1] - np.maximum(a[..., 0], a[..., 2])
        alpha = (np.clip((90 - keyness) / 70.0, 0, 1) * 255).astype(np.uint8)
        spill = alpha < 250
        rgb[..., 1] = np.where(
            spill,
            np.minimum(rgb[..., 1], np.maximum(rgb[..., 0], rgb[..., 2]) + 25),
            rgb[..., 1])
    return Image.fromarray(
        np.dstack([rgb.clip(0, 255).astype(np.uint8), alpha]), "RGBA")


def main():
    os.makedirs(os.path.join(BASE, "assets"), exist_ok=True)
    done = []
    for path in sorted(glob.glob(os.path.join(BASE, "assets-flat-raw", "*.webp"))):
        entry = next((v for k, v in SHEETS.items() if k in path), None)
        if not entry:
            continue
        grid, chroma, names = entry
        cols, rows = grid if isinstance(grid, tuple) else (grid, grid)
        img = Image.open(path).convert("RGB")
        w, h = img.size
        cw, ch = w // cols, h // rows
        for i, name in enumerate(names):
            if not name:
                continue
            x0, y0 = (i % cols) * cw, (i // cols) * ch
            out = key_out(img.crop((x0, y0, x0 + cw, y0 + ch)), chroma)
            if "720fb67d" in path:
                # Wide elements (plane/train) bleed a few px into the
                # neighbouring cell; keep only the largest component.
                from scipy import ndimage
                arr = np.asarray(out).copy()
                lab, n = ndimage.label(arr[..., 3] > 12)
                if n > 1:
                    sizes = ndimage.sum_labels(arr[..., 3] > 12, lab,
                                               range(1, n + 1))
                    keep = int(np.argmax(sizes)) + 1
                    arr[lab != keep, 3] = 0
                    out = Image.fromarray(arr, "RGBA")
            bbox = out.getchannel("A").point(
                lambda v: 255 if v > 12 else 0).getbbox()
            if bbox:
                pad = 6
                out = out.crop((max(bbox[0] - pad, 0), max(bbox[1] - pad, 0),
                                min(bbox[2] + pad, out.width),
                                min(bbox[3] + pad, out.height)))
            out.save(os.path.join(BASE, "assets", name + ".png"))
            done.append(name)
            print("cut", name, out.size)
    print(f"{len(done)} flat elements written")


if __name__ == "__main__":
    main()
