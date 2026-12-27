#!/usr/bin/env python3
"""Extract everything from a storyboard/map image — no questions asked.

Local OCR (RapidOCR from vendor/, tesseract CLI fallback; free,
no keys, nothing uploaded)
reads the map's own text: brand from the title, scene count from
SCENE 01../S1..S6 markers, duration/frames, discount code, site, and
the printed palette hex codes. The element pack is inferred from the
map's keywords, and Arabic headlines are composed per scene from the
scene captions by keyword rules, falling back to pack headlines.

Honest limit: OCR can misread small/stylised text, and the bot still
composites from its element library — it does not generate new
elements live. When OCR finds nothing, sensible defaults are used so
the render still starts without interrogating the user.
"""
import io
import os
import re
import shutil
import subprocess
import sys

from PIL import Image, ImageOps

from ingest import extract_background, extract_palette

# ---------------------------------------------------------------- OCR --

def _ocr_variants(image_path):
    """Yield preprocessed PNG bytes variants for tesseract."""
    img = Image.open(image_path).convert("RGB")
    w, h = img.size
    scale = 2 if max(w, h) < 2200 else 1
    big = img.resize((w * scale, h * scale), Image.LANCZOS)
    gray = ImageOps.autocontrast(big.convert("L"))
    variants = [big, gray, ImageOps.invert(gray)]
    # Title band (top ~16%) on its own reads far better.
    top = big.crop((0, 0, big.width, int(big.height * 0.16)))
    top_gray = ImageOps.autocontrast(top.convert("L"))
    variants += [top, top_gray, ImageOps.invert(top_gray)]
    for v in variants:
        buf = io.BytesIO()
        v.save(buf, "PNG")
        yield buf.getvalue()


_rapid = None
_rapid_ar = None


def _rapid_engine(arabic=False):
    global _rapid, _rapid_ar
    vendor = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
    if vendor not in sys.path:
        sys.path.append(vendor)  # appended: system numpy/Pillow still win
    from rapidocr_onnxruntime import RapidOCR
    if arabic:
        if _rapid_ar is None:
            bundled = os.path.join(os.path.dirname(
                os.path.abspath(__file__)), "models")
            models = bundled if os.path.isdir(bundled) else os.path.join(
                vendor, "rapidocr_onnxruntime", "models")
            _rapid_ar = RapidOCR(
                rec_model_path=os.path.join(
                    models, "arabic_PP-OCRv4_rec_infer.onnx"),
                rec_keys_path=os.path.join(models, "arabic_dict.txt"))
        return _rapid_ar
    if _rapid is None:
        _rapid = RapidOCR()
    return _rapid


def _ocr_lines(image, arabic=False):
    """[(y, x, text, conf)] from RapidOCR; image is a path or PNG bytes.
    Arabic maps need the Arabic PP-OCRv4 recogniser (vendored, local,
    Apache-2.0 via PaddleOCR/RapidOCR) — the default Chinese/English
    recogniser garbles Arabic headlines into Latin nonsense."""
    engine = _rapid_engine(arabic)
    result, _elapse = engine(image)
    lines = []
    for box, txt, conf in (result or []):
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        lines.append((min(ys), min(xs), txt.strip(), float(conf)))
    lines.sort()
    return lines


def _rapid_ocr(image_path):
    """RapidOCR (vendored, local) — reads map text far better than tesseract."""
    lines = _ocr_lines(image_path)
    _rapid.last_lines = [(y, x, t) for y, x, t, _c in lines]
    return "\n".join(txt for _y, _x, txt, _c in lines)


def ocr_text(image_path):
    """All OCR text from the map, or '' when no local OCR is available."""
    try:
        text = _rapid_ocr(image_path)
        if text.strip():
            return text
    except Exception as exc:  # OCR must never block the render
        print("rapidocr error:", exc, flush=True)
    exe = shutil.which("tesseract")
    if not exe:
        return ""
    texts = []
    for i, png in enumerate(_ocr_variants(image_path)):
        psm = "11" if i < 3 else "6"
        try:
            proc = subprocess.run(
                [exe, "stdin", "stdout", "--psm", psm, "-l", "eng"],
                input=png, capture_output=True, timeout=60)
            text = proc.stdout.decode("utf-8", "replace").strip()
            if text:
                texts.append(text)
        except Exception as exc:
            print("ocr error:", exc, flush=True)
    seen, lines = set(), []
    for text in texts:
        for ln in text.splitlines():
            ln = ln.strip()
            key = re.sub(r"\W+", "", ln.lower())
            if ln and key and key not in seen:
                seen.add(key)
                lines.append(ln)
    return "\n".join(lines)


def _squash(text):
    """Lowercase alphanumeric only — OCR often collapses spaces entirely."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


# ------------------------------------------------- Arabic storyboard --
# A normal Arabic storyboard (numbered panels, Arabic headline per
# panel, timings like 01 | 00:00-00:01.8) is followed exactly: same
# scenes, same headlines, same timings, same elements. Nothing is
# invented or changed; only a headline OCR truly cannot read falls
# back to a generic headline from the same pack (logged).

_AR = re.compile(r"[؀-ۿ]")
_AR_INDIC = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def _arabic_chars(s):
    return len(_AR.findall(s or ""))


def _clean_arabic(s):
    s = re.sub(r"\s+", " ", (s or "")).strip(" .|•·-")
    s = s.replace("يوميآ", "يوميًا").replace("يوميأ", "يوميًا")
    for glued in ("السري", "المتكاملة", "القرمشة", "اللهب"):
        s = re.sub(r"(?<=[؀-ۿ])" + glued, " " + glued, s)
    return s


def _panel_markers(lines):
    """Scene markers with timings: '01 | 00:00-00:01.8' -> panel cells."""
    marks = {}
    for y, x, txt, _c in lines:
        t = txt.replace("O", "0").replace("o", "0")
        # '0100:00-00:01.8' is scene 01, 00:00-00:01.8 (glued by OCR)
        m = re.match(r"\D{0,3}0?([1-9]\d?)(?:\D{1,3}|(?=\d{2}[:.]))"
                     r"(\d{1,2})[:.](\d{2}(?:\.\d+)?)\s*[-–]\s*"
                     r"(\d{1,2})[:.](\d{2}(?:\.\d+)?)", t)
        if not m:
            continue
        n = int(m.group(1))
        start = int(m.group(2)) * 60 + float(m.group(3))
        end = int(m.group(4)) * 60 + float(m.group(5))
        if 1 <= n <= 12 and 0 <= start < end <= 120:
            marks.setdefault(n, {"n": n, "x": x, "y": y,
                                 "start": start, "end": end})
    return [marks[n] for n in sorted(marks)]


def _panel_cells(marks, width, height):
    xs = sorted({round(m["x"]) for m in marks})
    ys = sorted({round(m["y"]) for m in marks})
    # Cluster marker origins into columns/rows (jitter < 60px).
    def cluster(vals):
        out = []
        for v in vals:
            if not out or v - out[-1][-1] > 60:
                out.append([v])
            else:
                out[-1].append(v)
        return [sum(g) / len(g) for g in out]
    cols, rows = cluster(xs), cluster(ys)
    cells = []
    for m in marks:
        cx = min(cols, key=lambda c: abs(c - m["x"]))
        cy = min(rows, key=lambda r: abs(r - m["y"]))
        x0 = max(0, int(cx) - 12)
        x1 = int(cols[cols.index(cx) + 1]) - 12 \
            if cols.index(cx) + 1 < len(cols) else width
        y0 = max(0, int(cy) - 6)
        y1 = int(rows[rows.index(cy) + 1]) - 6 \
            if rows.index(cy) + 1 < len(rows) else height
        cells.append(dict(m, box=(x0, y0, x1, y1)))
    return cells


def _crop_png(img, box, scale=2, gray=False):
    crop = img.crop(box)
    crop = crop.resize((crop.width * scale, crop.height * scale),
                       Image.LANCZOS)
    if gray:
        crop = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
    buf = io.BytesIO()
    crop.save(buf, "PNG")
    return buf.getvalue()


def _panel_arabic(img, cell):
    """Arabic lines of one panel's headline band (top) and CTA band
    (bottom), OCR'd cropped and enlarged — far more accurate than
    whole-sheet OCR, and the panel artwork cannot confuse it."""
    x0, y0, x1, y1 = cell["box"]
    h = y1 - y0
    bands = [(x0, int(y0 + h * 0.06), x1, int(y0 + h * 0.40)),
             (x0, int(y0 + h * 0.78), x1, y1)]
    seen = {}
    for band_i, box in enumerate(bands):
        for gray in (False, True):
            try:
                lines = _ocr_lines(_crop_png(img, box, 2, gray),
                                   arabic=True)
            except Exception as exc:
                print("arabic panel ocr error:", exc, flush=True)
                continue
            for y, x, txt, conf in lines:
                txt = _clean_arabic(txt)
                if _arabic_chars(txt) < 2:
                    continue
                key = re.sub(r"\s+", "", txt)
                rec = {"y": (box[1] - y0) + y / 2, "x": x / 2,
                       "text": txt, "conf": conf, "h": h,
                       "band": band_i}
                if key not in seen or conf > seen[key]["conf"]:
                    seen[key] = rec
    return sorted(seen.values(), key=lambda r: (r["y"], r["x"]))


def _price_from_panel(img, cell):
    """Price badge ('٢٩ ر.س'): vote over crop variants; Arabic-Indic
    digits are kept as printed. '' when no ر.س badge is readable."""
    x0, y0, x1, y1 = cell["box"]
    w, h = x1 - x0, y1 - y0
    votes = {}
    saw_currency = False
    for fx0, fy0, fx1, fy1 in ((0.55, 0.25, 1.0, 0.85),
                               (0.62, 0.32, 0.99, 0.78)):
        box = (int(x0 + w * fx0), int(y0 + h * fy0),
               int(x0 + w * fx1), int(y0 + h * fy1))
        for gray in (False, True):
            for inv in (False, True):
                crop = img.crop(box)
                crop = crop.resize((crop.width * 3, crop.height * 3),
                                   Image.LANCZOS)
                if gray:
                    crop = ImageOps.autocontrast(
                        crop.convert("L")).convert("RGB")
                if inv:
                    crop = ImageOps.invert(crop)
                buf = io.BytesIO()
                crop.save(buf, "PNG")
                try:
                    lines = _ocr_lines(buf.getvalue(), arabic=True)
                except Exception:
                    continue
                for _y, _x, txt, conf in lines:
                    if "ر.س" in txt or "ر س" in txt:
                        saw_currency = True
                    for digits in re.findall(r"[٠-٩0-9]{1,4}", txt):
                        if len(digits) >= 2:
                            votes[digits] = votes.get(digits, 0) + conf
    if not saw_currency or not votes:
        return ""
    best = max(votes, key=lambda d: (votes[d], len(d)))
    return f"{best} ر.س"


def _extract_panel_element(img, cell, last=False):
    """The panel's own element, cut out of the storyboard itself:
    crop below the headline, flood-remove the panel background from
    the borders, drop the panel frame lines. No ready-made library
    element is ever substituted for a panel storyboard scene.
    Falls back to the panel crop itself if keying fails."""
    import numpy as np
    x0, y0, x1, y1 = cell["box"]
    w, h = x1 - x0, y1 - y0
    if last:
        box = (int(x0 + w * 0.08), int(y0 + h * 0.20),
               int(x0 + w * 0.88), int(y0 + h * 0.80))
    else:
        box = (int(x0 + w * 0.05), int(y0 + h * 0.30),
               int(x0 + w * 0.95), int(y0 + h * 0.96))
    crop = img.crop(box)
    try:
        from scipy import ndimage
        from PIL import ImageEnhance, ImageFilter
        a = np.asarray(crop).astype(np.float32)
        border = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]])
        bg = np.median(border, axis=0)
        dist = np.sqrt(((a - bg) ** 2).sum(axis=2))
        mx, mn = a.max(axis=2), a.min(axis=2)
        sat = (mx - mn) / np.maximum(mx, 1.0)
        # Panel background AND its soft drop shadow / light base under
        # the element: near the panel colour, or light and near-neutral
        # (the cream panel's shadow is grey-white, far in RGB distance
        # but desaturated — a plain distance threshold kept it as a
        # white blob under the element).
        candidate = (dist < 55) | ((sat < 0.17) & (mn > 145)
                                   & (dist < 135)) \
            | ((sat < 0.09) & (mn > 115))
        lab, _n = ndimage.label(candidate)
        bl = set(np.unique(np.concatenate(
            [lab[0], lab[-1], lab[:, 0], lab[:, -1]]))) - {0}
        bgmask = np.isin(lab, list(bl))
        alpha = np.where(bgmask, 0.0,
                         np.clip((dist - 30) / 45, 0, 1) * 255)
        # Light near-neutral pixels at the silhouette EDGE are panel
        # halo, not element: fade only those within 3px of the removed
        # background — interior highlights (bun, badge, cup) stay.
        edge_dist = ndimage.distance_transform_edt(~bgmask)
        halo = (sat < 0.14) & (mn > 165) & (edge_dist <= 3)
        alpha = np.where(halo & ~bgmask, alpha * 0.25, alpha)
        solid = alpha > 40
        lab2, n2 = ndimage.label(solid)
        if n2 > 1:
            sizes = ndimage.sum_labels(solid, lab2, range(1, n2 + 1))
            keep = np.zeros(n2 + 1, bool)
            if last:
                keep[int(np.argmax(sizes)) + 1] = True
            else:
                for i, s in enumerate(sizes, 1):
                    ys, xs = np.where(lab2 == i)
                    bw = xs.max() - xs.min() + 1
                    bh = ys.max() - ys.min() + 1
                    touches = (xs.min() == 0 or ys.min() == 0
                               or xs.max() == solid.shape[1] - 1
                               or ys.max() == solid.shape[0] - 1)
                    frame = touches and (bw > 0.85 * solid.shape[1]
                                         or bh > 0.85 * solid.shape[0]) \
                        and s < 0.04 * solid.size
                    # flat, wide, light-neutral remnant = panel shadow
                    shadow = bh < 0.11 * bw and bw > 0.35 * solid.shape[1] \
                        and sat[lab2 == i].mean() < 0.20 \
                        and mn[lab2 == i].mean() > 135
                    keep[i] = not frame and not shadow and s >= 60
            alpha = np.where(keep[lab2], alpha, 0.0)
        # Fill interior alpha holes (dark pinholes eaten out of the
        # element, e.g. sesame/cheese spots keyed as background):
        # transparent regions not connected to the border are inside
        # the element — restore them and inpaint their colour.
        holes = alpha < 200
        lab3, n3 = ndimage.label(holes)
        border_lab = set(np.unique(np.concatenate(
            [lab3[0], lab3[-1], lab3[:, 0], lab3[:, -1]]))) - {0}
        # small holes only: a large enclosed area (sauce loop) is real
        # transparency, not a pinhole
        hsizes = ndimage.sum_labels(holes, lab3, range(1, n3 + 1)) \
            if n3 else []
        small_lab = {i + 1 for i, s in enumerate(hsizes) if s <= 400}
        interior = holes & np.isin(lab3, list(small_lab - border_lab))
        if interior.any():
            alpha = np.where(interior, 255.0, alpha)
            try:
                import sys as _sys
                _vend = os.path.join(os.path.dirname(
                    os.path.abspath(__file__)), "vendor")
                if _vend not in _sys.path:
                    _sys.path.insert(0, _vend)
                import cv2 as _cv2
                a = _cv2.inpaint(
                    a.astype(np.uint8),
                    interior.astype(np.uint8) * 255, 10,
                    _cv2.INPAINT_TELEA).astype(np.float32)
            except Exception:
                pass
        # Shrink the matte by ~1px to eat the light fringe, then feather.
        alpha = ndimage.grey_erosion(alpha, size=(3, 3))
        alpha = ndimage.gaussian_filter(alpha, 0.8)
        alpha = np.clip((alpha - 62) / 0.76, 0, 255)
        # Decontaminate semi-transparent edge pixels: unblend the panel
        # colour so no cream halo rides on the cut edge.
        af = (alpha / 255.0)[..., None]
        unblend = np.clip((a - (1 - af) * bg) / np.maximum(af, 0.03),
                          0, 255)
        edge = (edge_dist <= 4)[..., None] & (af > 0.03) & (af < 0.97)
        if interior.any():  # never unblend restored interior pixels:
            # that turned light sesame/cheese spots into black holes
            edge &= ~ndimage.binary_dilation(interior, iterations=4)[..., None]
        rgb = np.where(edge, unblend, a)
        rgb = np.where((alpha < 12)[..., None], 0, rgb)
        out = Image.fromarray(
            np.dstack([rgb, alpha]).astype(np.uint8), "RGBA")
        bbox = out.getchannel("A").point(
            lambda v: 255 if v > 12 else 0).getbbox()
        if bbox and bbox[2] - bbox[0] > 40 and bbox[3] - bbox[1] > 40:
            out = out.crop(bbox)
            # Detail-enhance at panel size (fast) before upscaling:
            # local OpenCV filter, no generation.
            try:
                import sys as _sys
                _vend = os.path.join(os.path.dirname(
                    os.path.abspath(__file__)), "vendor")
                if _vend not in _sys.path:
                    _sys.path.insert(0, _vend)
                import cv2 as _cv2
                _arr = np.asarray(out)
                _bgr = _cv2.cvtColor(_arr[:, :, :3],
                                     _cv2.COLOR_RGB2BGR)
                _bgr = _cv2.detailEnhance(_bgr, sigma_s=10,
                                          sigma_r=0.16)
                _rgb = _cv2.cvtColor(_bgr, _cv2.COLOR_BGR2RGB)
                out = Image.fromarray(np.dstack(
                    [_rgb, _arr[:, :, 3]]).astype(np.uint8), "RGBA")
            except Exception:
                pass
            # Panel elements are ~300-450px; upscale + sharpen locally
            # (no generation) so the cut-out holds up at scene size.
            scale = 2.5
            big = out.resize((int(out.width * scale),
                              int(out.height * scale)), Image.LANCZOS)
            rgb_big = ImageEnhance.Color(
                ImageEnhance.Contrast(big.convert("RGB")).enhance(1.04)
            ).enhance(1.06).filter(
                ImageFilter.UnsharpMask(radius=2.2, percent=95,
                                        threshold=2))
            rgb_big.putalpha(big.getchannel("A"))
            return rgb_big
    except Exception as exc:
        import traceback; traceback.print_exc()
        print("panel element extract error:", exc, flush=True)
    return crop.convert("RGBA")  # panel itself, visually, as fallback


def _panel_bg(img, cell):
    """Each panel's own background colour (dominant border colour of
    the panel box): scene i renders on panel i's background exactly —
    cream panels stay cream, a black closing panel stays black."""
    x0, y0, x1, y1 = cell["box"]
    # cell box includes the timing label above the panel; sample well
    # inside the panel frame itself (a black closing panel must not
    # read as the cream sheet around it)
    ix = int((x1 - x0) * 0.06); iy = int((y1 - y0) * 0.16)
    crop = img.crop((x0 + ix, y0 + iy, x1 - ix,
                     y1 - int((y1 - y0) * 0.03)))
    crop.thumbnail((240, 240))
    # dominant colour of the panel interior (background fills most of
    # a panel; border sampling reads the sheet around a dark panel)
    px = crop.load(); buckets = {}
    for y in range(crop.height):
        for x in range(crop.width):
            r, g, b = px[x, y]
            buckets.setdefault((r//16, g//16, b//16), []).append((r, g, b))
    vals = max(buckets.values(), key=len)
    import statistics as _st
    med = tuple(int(_st.median([c[i] for c in vals])) for i in range(3))
    return "#%02X%02X%02X" % med


def _save_panel_elements(img, cells):
    """Cut every panel's element from the map and save it beside the
    scenarios; returns paths relative to the bot directory."""
    import time as _time
    base = os.path.dirname(os.path.abspath(__file__))
    rel_dir = os.path.join("scenarios", "elements",
                           f"map-{int(_time.time())}")
    os.makedirs(os.path.join(base, rel_dir), exist_ok=True)
    paths = []
    for i, cell in enumerate(cells):
        el = _extract_panel_element(img, cell, last=i == len(cells) - 1)
        rel = os.path.join(rel_dir, f"scene{i + 1}.png")
        el.save(os.path.join(base, rel))
        paths.append(rel)
    return paths


def _arabic_storyboard(image_path, latin_lines):
    """Exact extraction for an Arabic numbered-panel storyboard, or
    None when the map is not one (English maps keep the old path)."""
    marks = _panel_markers(latin_lines)
    if len(marks) < 4 or [m["n"] for m in marks] != \
            list(range(1, len(marks) + 1)):
        return None
    img = Image.open(image_path).convert("RGB")
    cells = _panel_cells(marks, img.width, img.height)
    headlines, brand, cta = [], "", ""
    for i, cell in enumerate(cells):
        lines = _panel_arabic(img, cell)
        top = [r for r in lines if r.get("band", 0) == 0
               and "اطلب" not in r["text"] and "ر.س" not in r["text"]]
        head = max(top, key=lambda r: (_arabic_chars(r["text"]),
                                       r["conf"]))["text"] if top else ""
        headlines.append(head)
        if i == len(cells) - 1:
            brand = head
            cta_line = next((r["text"] for r in lines
                             if "اطلب" in r["text"]), "")
            cta = re.sub(r"اطلب\s+(التن|الن|الان|آلان)$", "اطلب الآن",
                         cta_line)
    read = sum(1 for h in headlines if h)
    if read < max(3, len(cells) // 2):
        return None  # not an Arabic storyboard; do not invent from it
    price = _price_from_panel(img, cells[-1])
    durations = [round(c["end"] - c["start"], 2) for c in cells]
    # Descriptive (English) maps: headlines must be Arabic for the ad.
    # Gemini sometimes returns Latin panel text ("GATE 17", brand name);
    # compose Arabic headlines from the scene captions instead. Arabic
    # storyboard headlines are kept exactly as read.
    if not any(any("\u0600" <= c <= "\u06ff" for c in h) for h in headlines):
        headlines = _headlines_from(" ".join(
            f"S{i + 1} {c}" for i, c in enumerate(captions)), pack,
            len(scenes)) if captions else headlines
        # pack may be coffee for a travel map; caption rules already ran
        if any("gate" in c.lower() or "boarding" in c.lower()
               for c in captions) and pack == "coffee":
            pack = "travel"
    scene_images = _save_panel_elements(img, cells)
    return {"headlines": headlines, "brand": brand, "cta": cta,
            "price": price, "scenes": len(cells),
            "scene_images": scene_images,
            "scene_bgs": [_panel_bg(img, c) for c in cells],
            "durations": durations, "duration": cells[-1]["end"]}


# ------------------------------------------------------------- parsing --

_STOP_TITLE = ("MASTER MOTION", "SCENARIO MAP", "CONCEPT MAP", "MOTION MAP",
               "STORYBOARD", "BOARDING PASS", "MASTER", "MAP")


def _brand_from(text):
    """Brand from the title: 'PASAJERO17.-BOARDING...' -> 'PASAJERO 17'."""
    for ln in text.splitlines():
        up = ln.upper().strip(" .|•·-—–")
        if len(up) < 3 or not re.search(r"[A-Z]{3,}", up):
            continue
        squashed = _squash(up)
        if any(w in squashed for w in ("flatvector", "vertical", "scenes",
                                        "fps", "sfx", "speedgraph", "camera",
                                        "overlap", "storyboard", "hunger",
                                        "applaunch", "orderselection",
                                        "routetracking", "dispatch",
                                        "arrival", "herooutro", "mechanical",
                                        "ticketreveal", "windowzoom",
                                        "compassrotation", "tracktransit",
                                        "herolock")):
            continue
        head = re.split(r"\s*[—–]\s*|\s+-\s+|\.-|-", up)[0].strip(" .|•·")
        head = re.sub(r"(MASTERMOTION|SCENARIOMAP|CONCEPTMAP|MOTIONMAP|"
                      r"STORYBOARD|MAP).*$", "", head).strip(" .|•·-")
        head = re.sub(r"([A-Z])(\d+)$", r"\1 \2", head)  # PASAJERO17 -> +space
        words = head.split()
        if 1 <= len(words) <= 4 and re.fullmatch(r"[A-Z0-9][A-Z0-9 .&'-]*", head):
            if head not in _STOP_TITLE and not head.startswith("SCENE"):
                return head.title() if head.isupper() and len(head) > 6 else head
    return ""


def _scenes_from(text):
    nums = [int(n) for n in re.findall(r"SCENE\s*0?(\d{1,2})", text, re.I)]
    nums += [int(n) for n in re.findall(r"\bS(\d{1,2})\s*[|•·(]", text)]
    m = re.search(r"(\d{1,2})\s*SCENES?", text, re.I)
    if m:
        nums.append(int(m.group(1)))
    scenes = max(nums) if nums else 6
    return max(4, min(8, scenes))


def _durations_from(text, scenes):
    """Per-scene durations from 'S1 • 0-2s' / 'S1 (0-60f)' timeline text."""
    spans = {}
    for n, a, b in re.findall(r"\bS(\d{1,2})[^0-9\n]{0,4}"
                              r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*s",
                              text, re.I):
        spans.setdefault(int(n), float(b) - float(a))
    if len(spans) < scenes:
        for n, a, b in re.findall(r"\bS(\d{1,2})\s*\(\s*(\d+)\s*[-–]\s*(\d+)\s*f\s*\)",
                                  text, re.I):
            spans.setdefault(int(n), (int(b) - int(a)) / 30.0)
    if len(spans) >= scenes:
        durs = [round(spans[i], 2) for i in range(1, scenes + 1)]
        if all(0.6 < d < 12 for d in durs):
            return durs
    return []


def _code_site_from(text):
    code = ""
    m = re.search(r"CODE\s*[:\-]?\s*([A-Za-z0-9]{2,12})"
                  r"(?:\s*/\s*(\d{1,3}\s*%\s*OFF))?", text, re.I)
    if m:
        code = f"CODE: {m.group(1).upper()}"
        if m.group(2):
            code += " / " + re.sub(r"(\d)%\s*OFF", r"\1% OFF", m.group(2).upper())
    site = ""
    for cand in re.findall(r"\b([A-Za-z0-9-]+\.(?:com|sa|net|store|shop|app|io))\b",
                           text, re.I):
        if cand.lower() not in ("workers.dev",):
            site = cand.lower()
            break
    return code, site


_PACK_KEYWORDS = {
    "travel": ("gate", "boarding", "airport", "flight", "plane", "compass",
               "train", "passport", "suitcase", "departure", "travel"),
    "coffee": ("coffee", "cafe", "espresso", "latte", "cup", "beans",
               "dallah"),
    "beauty": ("beauty", "care", "perfume", "lipstick", "serum", "makeup",
               "hair", "skin", "store bags", "woman"),
    "delivery": ("delivery", "deliver", "scooter", "rider", "route",
                 "tracking", "doorstep", "dispatch", "app launch"),
    "pizza": ("pizza", "oven", "cheese", "slice"),
    "burger": ("burger", "fries", "sandwich"),
    "shawarma": ("shawarma", "wrap", "spit", "restaurant", "grill"),
    "oud": ("oud", "bukhoor", "incense", "mabkhara", "agarwood"),
}


_PACK_KEYWORDS_AR = {
    "burger": ("برقر", "برجر", "شواء", "صوص", "قرمشة", "طبقات", "بطاطس",
               "وجبتك", "لحم"),
    "coffee": ("قهوة", "قهوتي", "بن", "دلة", "كوب قهوة", "اسبريسو"),
    "beauty": ("عناية", "جمال", "عطر", "مكياج", "سيروم", "شعر"),
    "delivery": ("توصيل", "يوصلك", "طلبك", "التطبيق", "دباب"),
    "pizza": ("بيتزا", "فرن", "جبن", "عجينة"),
    "shawarma": ("شاورما", "لفة", "لفّة", "صاج", "ثومية"),
    "oud": ("عود", "بخور", "مبخرة", "دهن", "طيب"),
    "travel": ("مطار", "طائرة", "بوصلة", "قطار", "رحلة", "بطاقة صعود"),
}


def _pack_from(text, brand=""):
    t = _squash(text + " " + brand)
    scores = {pack: sum(t.count(_squash(k)) for k in keys)
              for pack, keys in _PACK_KEYWORDS.items()}
    ar_text = text + " " + brand
    for pack, keys in _PACK_KEYWORDS_AR.items():
        scores[pack] = scores.get(pack, 0) + \
            2 * sum(ar_text.count(k) for k in keys)
    # A delivery map mentions the app and the scooter repeatedly; a coffee
    # map may mention one cup. Weight distinctive words higher.
    # A travel-themed map for a coffee brand (airport gate, boarding
    # pass, plane window, train) is a travel pack: its scenes must show
    # travel elements, not random coffee elements.
    travel_hits = sum(1 for k in _PACK_KEYWORDS["travel"]
                      if _squash(k) in t)
    if travel_hits >= 3:
        return "travel"
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "coffee"


# ------------------------------------------------------------ headlines --

# Scene-caption keyword -> short Arabic headline (Saudi colloquial).
_SCENE_RULES = [
    (("query", "question", "woman", "chair", "looking at phone"),
     "محتارة وش تختارين؟"),
    (("countdown", "stopwatch"), "اطلبي بثواني"),
    (("van delivery", "van", "doorstep"), "يوصلك لبابك"),
    (("gate", "departure", "mechanical flip", "flap"), "بوابتك جاهزة للانطلاق"),
    (("boarding pass", "ticket reveal", "ticket tear", "ticket"), "بطاقتك جاهزة"),
    (("window", "cloud", "sky", "flight"), "قهوتك فوق السحاب"),
    (("compass", "rotation", "rotate"), "بوصلة مزاجك"),
    (("board now", "stamp lock"), "اصعد الحين"),
    (("hero", "cta", "final", "outro"), "اطلب الحين"),
    (("route", "tracking", "track your"), "تتبّع طلبك لحظة بلحظة"),
    (("dispatch", "on its way", "scooter"), "طلبك في الطريق"),
    (("track", "transit", "train", "rail"), "على السكة لعندك"),
    (("hunger", "hungry", "empty plate", "clock"), "جوعان والوقت يمشي؟"),
    (("app launch", "launch", "open the app", "phone"), "افتح التطبيق"),
    (("menu", "selection", "choose", "order selection"), "اختر طلبك"),
    (("arrival", "delivered", "check"), "وصل طلبك"),
    (("logo reveal", "brand reveal", "iris", "bags"), "يجمع لك كل العناية"),
    (("categor", "straightener", "perfume", "serum", "highlights"),
     "كل احتياجات جمالك"),
    (("seconds", "fast order"), "اطلبي بثواني"),
    (("boxes",), "يوصلك لبابك"),
    (("discount", "offer", "code", "off"), "خصمك جاهز"),
    (("oven", "baked", "fresh out"), "من الفرن لقلبك"),
    (("cheese", "stretch", "pull"), "شوف هالشدّة"),
    (("steam", "hot", "pour"), "ساخنة على مزاجك"),
    (("beans", "roast", "origin"), "من أجود أنواع البن"),
    (("spit", "grill", "flame", "fire"), "على الصاج مباشرة"),
    (("wrap", "roll"), "لفّة ما تنسى"),
    (("smoke", "incense", "bukhoor", "oud"), "بخور يملأ المكان"),
    (("gift", "box", "unbox"), "هدية تليق فيك"),
]

_PACK_HEADLINES = {
    "coffee": ["قهوتك على مزاجك", "من أجود أنواع البن", "تُحضّر بعناية",
               "نكهة تليق فيك", "توصل لبابك", "اطلبها الحين",
               "قهوة تستاهلها", "مزاجك يبدأ هنا"],
    "beauty": ["محتارة وش تختارين؟", "يجمع لك العناية", "كل احتياجات جمالك",
               "اطلبي بثواني", "يوصلك لبابك", "خصمك جاهز",
               "عناية تليق فيك", "اطلبي الحين"],
    "delivery": ["جوعان والوقت يمشي؟", "افتح التطبيق", "اختر طلبك",
                 "تتبّع طلبك لحظة بلحظة", "طلبك في الطريق", "وصل طلبك",
                 "حمّل التطبيق الآن", "اطلب بثواني"],
    "pizza": ["جوعان؟", "عجينة طازجة", "جبن يشد", "من الفرن لقلبك",
              "توصل ساخنة", "اطلبها الحين", "وحدة والثانية علينا", "بيتزا تليق فيك"],
    "burger": ["جوعان؟", "لحم طازج", "جبن ذايب", "بطاطس مقرمشة",
               "يوصل لبابك", "اطلبه الحين", "برجر يستاهل", "طعم ما ينتسى"],
    "shawarma": ["على الصاج مباشرة", "لفّة ما تنسى", "ثومية على أصولها",
                 "مخلل وبطاطس", "توصل لبابك", "اطلبها الحين",
                 "شاورما تستاهلها", "طعم أصيل"],
    "travel": ["بوابتك جاهزة للانطلاق", "بطاقتك جاهزة", "قهوتك فوق السحاب",
               "بوصلة مزاجك", "على السكة لعندك", "اطلب الحين",
               "رحلتك تبدأ هنا", "جاهز للإقلاع؟"],
    "oud": ["عود أصيل", "بخور يملأ المكان", "دهن فاخر", "هدية تليق فيك",
            "يوصل لبابك", "اطلبه الحين", "طيب يدوم", "فخامة عربية"],
}


def _scene_captions(text, scenes):
    """Caption text per scene number, from 'S1 ...' / 'SCENE 01 ...' lines."""
    caps = {}
    for ln in text.splitlines():
        m = re.match(r"\s*(?:SCENE\s*0?|S)(\d{1,2})\b[|•·:\s]*(.*)", ln, re.I)
        if m and 1 <= int(m.group(1)) <= scenes:
            caps.setdefault(int(m.group(1)), []).append(m.group(2))
    return {n: " ".join(parts) for n, parts in caps.items()}


def _ordered_captions(text, scenes=6):
    """Scene captions in scene order.

    OCR reading order is column-wise, so use box coordinates when
    available: caption lines share one horizontal band under the panels;
    pick the band with the most caption-like lines and sort it by x.
    """
    def caption_like(squashed):
        if len(squashed) < 7:
            return False
        if any(w in squashed for w in ("sfx", "overlap", "speedgraph",
                                        "cameranull", "easing", "hold",
                                        "flatvector", "conceptmap",
                                        "scenariomap", "storyboard",
                                        "boardingpass", "gate", "code", "transition")):
            return False
        if re.fullmatch(r"s\d+.*", squashed) or re.fullmatch(r"scene\d+", squashed):
            return False
        return any(_squash(k) in squashed
                   for keys, _a in _SCENE_RULES for k in keys)

    lines = getattr(_rapid, "last_lines", None) if _rapid else None
    if lines:
        cands = [(y, x, _squash(txt)) for y, x, txt in lines
                 if caption_like(_squash(txt))]
        bands = []
        for y, x, cap in sorted(cands):
            if bands and abs(y - bands[-1][0][0]) <= 28:
                bands[-1].append((y, x, cap))
            else:
                bands.append([(y, x, cap)])
        if bands:
            best = max(bands, key=lambda b: (min(len(b), scenes), len(b)))
            if len(best) >= max(3, scenes - 2):
                return [cap for _y, _x, cap in sorted(best, key=lambda c: c[1])]
    return [_squash(ln) for ln in text.splitlines()
            if caption_like(_squash(ln))]


def _scene_caps_list(text, scenes):
    """Squashed caption text per scene, in scene order (may be '')."""
    caps = _scene_captions(text, scenes)
    ordered = _ordered_captions(text, scenes)
    out = []
    for i in range(1, scenes + 1):
        cap_i = _squash(caps.get(i, ""))
        if len(ordered) >= scenes - 1 and i - 1 < len(ordered):
            cap = ordered[i - 1]
        elif cap_i and any(_squash(k) in cap_i
                           for keys, _a in _SCENE_RULES for k in keys):
            cap = cap_i
        elif i - 1 < len(ordered):
            cap = ordered[i - 1]
        else:
            cap = ""
        out.append(cap)
    return out


def _headlines_from(text, pack, scenes):
    caps = _scene_caps_list(text, scenes)
    fallback = _PACK_HEADLINES.get(pack, _PACK_HEADLINES["coffee"])
    heads, used = [], set()
    for i in range(scenes):
        cap = caps[i] or _squash(text)
        head = ""
        for keys, arabic in _SCENE_RULES:
            if any(_squash(k) in cap for k in keys) and arabic not in used:
                head = arabic
                break
        if not head:
            head = next((h for h in fallback if h not in used),
                        fallback[i % len(fallback)])
        used.add(head)
        heads.append(head)
    return heads


# Scene-caption keyword -> (main element, supporting element). Specific
# travel scenes first: a gate scene must show a gate, never coffee beans.
_ELEMENT_RULES = [
    (("gate", "airport", "departure", "mechanical", "flap", "terminal"),
     ("airport_gate", "departure_board")),
    (("boardingpass", "ticket", "stamp", "boardnow"),
     ("boarding_pass", "passport")),
    (("window", "cloud", "sky", "abovetheclouds"),
     ("plane_window", "coffee_cup")),
    (("compass", "rotation", "rotate", "direction"),
     ("compass", "map")),
    (("train", "rail", "tracktransit", "station"),
     ("train", "rail_track")),
    (("plane", "flight", "fly", "takeoff"),
     ("airplane", "cloud")),
    (("passport", "visa"), ("passport", "boarding_pass")),
    (("suitcase", "luggage", "baggage"), ("suitcase", "passport")),
    (("tower", "control"), ("control_tower", "airplane")),
    (("bags", "brandreveal", "logoreveal"), ("beauty_bags", "perfume_lipstick")),
    (("van", "doorstep", "boxes"), ("beauty_van", "house_door")),
    (("scooter", "rider", "dispatch"), ("scooter", "route_map")),
    (("route", "tracking"), ("route_map", "pin")),
    (("arrival", "delivered", "door"), ("house_door", "parcel_box")),
    (("phone", "app", "menu", "selection", "query", "question"),
     ("phone_app", "hand_phone")),
    (("straightener", "hair"), ("hair_straightener", "perfume_lipstick")),
    (("perfume", "lipstick", "serum", "categor", "beauty", "care"),
     ("perfume_lipstick", "serum")),
    (("oven", "baked"), ("oven", "pizza_slice")),
    (("cheese", "stretch", "pizza"), ("pizza_whole", "pizza_slice")),
    (("burger", "fries"), ("burger", "fries")),
    (("spit", "grill", "shawarma", "wrap"), ("wrap", "flame")),
    (("incense", "bukhoor", "mabkhara", "smoke", "oud"),
     ("mabkhara", "incense_smoke")),
    (("coffee", "cup", "espresso", "latte", "beans", "steam", "pour"),
     ("coffee_cup", "beans")),
    (("gift", "unbox"), ("oud_gift_box", "check_seal")),
    (("countdown", "stopwatch", "seconds"), ("stopwatch", "hand_phone")),
    (("hunger", "hungry", "clock", "plate"), ("clock_thought", "plate_cutlery")),
]

# Arabic headline -> (main, support). Checked before the English
# caption rules so «بوابة القرمشة» is a burger, never an airport gate.
_AR_ELEMENT_RULES = [
    (("قرمشة", "بوابة"), ("burger", "fries")),
    (("طبقات", "برقر", "برجر"), ("burger", "cheese")),
    (("شواء", "لهب", "مشوي", "فحم"), ("grill_patty", "flame")),
    (("صوص",), ("sauce_bottle", "burger")),
    (("طازج", "خضار", "طماطم", "خس"), ("lettuce_tomato", "tomato")),
    (("وجبة", "وجبتك", "متكاملة"), ("meal_tray", "drink_cup")),
    (("يوصلك", "توصيل", "حار"), ("delivery_box", "pin")),
    (("بيتزا", "فرن"), ("pizza_whole", "oven")),
    (("جبن", "شد"), ("pizza_slice", "cheese")),
    (("قهو", "بن", "دلة"), ("coffee_cup", "beans")),
    (("شاورما", "لف"), ("wrap", "flame")),
    (("عود", "بخور", "مبخرة"), ("mabkhara", "incense_smoke")),
    (("عناية", "جمال", "عطر", "سيروم"), ("perfume_lipstick", "serum")),
    (("مطار", "انطلاق"), ("airport_gate", "departure_board")),
    (("بطاقة", "صعود"), ("boarding_pass", "passport")),
    (("بوصلة",), ("compass", "map")),
    (("قطار", "سكة"), ("train", "rail_track")),
    (("تطبيق", "اطلب", "اختر"), ("phone_app", "hand_phone")),
]

_PACK_ELEMENTS = {
    "travel": ["airport_gate", "boarding_pass", "plane_window", "compass",
               "train", "airplane", "suitcase", "passport"],
    "coffee": ["coffee_cup", "dallah", "beans", "croissant"],
    "beauty": ["perfume_lipstick", "serum", "hair_straightener", "beauty_bags"],
    "delivery": ["phone_app", "scooter", "route_map", "house_door"],
    "pizza": ["pizza_whole", "pizza_slice", "oven", "cheese"],
    "burger": ["burger", "grill_patty", "sauce_bottle", "lettuce_tomato",
               "meal_tray", "delivery_box", "fries", "drink_cup"],
    "shawarma": ["wrap", "spit", "garlic", "bread"],
    "oud": ["mabkhara", "oud_chips", "oud_oil", "oud_gift_box"],
}
_PACK_HERO = {p: els[0] for p, els in _PACK_ELEMENTS.items()}
_PACK_HERO.update({"coffee": "coffee_cup", "travel": "coffee_cup"})


def _elements_from(text, pack, scenes, headlines):
    """Main+support element per scene, matched to the map's own scene
    captions. No match -> nearest element from the same pack (logged),
    never a random element from another pack."""
    caps = _scene_caps_list(text, scenes)
    pool = _PACK_ELEMENTS.get(pack, _PACK_ELEMENTS["coffee"])
    out, used_main = [], []
    for i in range(scenes):
        cap = caps[i]
        pair = None
        head = headlines[i] if i < len(headlines) else ""
        if i == scenes - 1 and (any(k in cap for k in
                                    ("hero", "cta", "final", "outro", "order"))
                                or "اطلب" in head):
            pair = (_PACK_HERO.get(pack, pool[0]),
                    "fries" if pack == "burger" else "check_seal")
        if pair is None and not cap:
            # Arabic storyboard: no English caption, match the Arabic
            # headline itself. English maps keep caption matching, so
            # generated Arabic headlines cannot hijack their elements.
            for keys, els in _AR_ELEMENT_RULES:
                if any(k in head for k in keys):
                    pair = els
                    break
        if pair is None:
            for keys, els in _ELEMENT_RULES:
                if any(k in cap for k in keys):
                    pair = els
                    break
        if pair is None:
            main = next((e for e in pool if e not in used_main),
                        pool[i % len(pool)])
            support = next((e for e in pool if e != main), main)
            pair = (main, support)
            print(f"scene {i + 1}: no element match in caption "
                  f"{cap[:60]!r}; using nearest {pack} element {main}",
                  flush=True)
        used_main.append(pair[0])
        out.append({"main": pair[0], "support": pair[1]})
    return out, caps


# ---------------------------------------------------------------- main --

def _extract_map_ocr(image_path):
    """Local OCR extraction (fallback when Gemini is unavailable)."""
    text = ocr_text(image_path)
    latin_lines = [(y, x, t, 1.0)
                   for y, x, t in getattr(_rapid, "last_lines", [])] \
        if _rapid else []
    ar_board = None
    try:
        ar_board = _arabic_storyboard(image_path, latin_lines)
    except Exception as exc:  # Arabic path must never block the render
        print("arabic storyboard extract error:", exc, flush=True)
    brand = _brand_from(text)
    scenes = _scenes_from(text)
    pack = _pack_from(text, brand)
    code, site = _code_site_from(text)
    durations = _durations_from(text, scenes)
    price = cta = ""
    scene_images = []
    scene_bgs = []
    if ar_board:
        # The map only, as it is: its scenes, headlines, timings,
        # brand, price and CTA — no invention, no changes.
        scenes = ar_board["scenes"]
        durations = ar_board["durations"]
        brand = ar_board["brand"] or brand
        price, cta = ar_board["price"], ar_board["cta"]
        scene_images = ar_board.get("scene_images", [])
        scene_bgs = ar_board.get("scene_bgs", [])
        pack = _pack_from(" ".join(ar_board["headlines"]) + " " + text,
                          brand)
    total = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:SEC|SECONDS?)", text, re.I)
    if m:
        total = float(m.group(1))
    frames = None
    m = re.search(r"(\d{2,4})\s*FRAMES?", text, re.I)
    if m:
        frames = int(m.group(1))
        if total is None:
            total = round(frames / 30.0, 2)
    if not durations and total and 6 <= total <= 60:
        # Closing scene holds longer, like the maps themselves.
        base = (total - 1.0) / scenes
        durations = [round(base, 2)] * (scenes - 1) + [round(base + 1.0, 2)]
    # Printed palette hex codes first (exact brand colours), then the
    # image-extracted palette fills the rest.
    printed = []
    for hx in re.findall(r"#([0-9A-Fa-f]{6})\b", text):
        hx = "#" + hx.upper()
        if hx not in printed:
            printed.append(hx)
    palette = printed + [c for c in extract_palette(image_path)
                         if c not in printed]
    if ar_board:
        fallback = _PACK_HEADLINES.get(pack, _PACK_HEADLINES["coffee"])
        headlines = []
        for i, head in enumerate(ar_board["headlines"]):
            if not head:
                head = fallback[i % len(fallback)]
                print(f"scene {i + 1}: Arabic headline unreadable; "
                      f"using generic {pack} headline {head!r}",
                      flush=True)
            headlines.append(head)
        if ar_board["duration"]:
            total = ar_board["duration"]
    else:
        headlines = _headlines_from(text, pack, scenes)
    scene_elements, scene_captions = _elements_from(text, pack, scenes,
                                                    headlines)
    pack_brand = {"travel": "رحلتي", "coffee": "قهوتي", "beauty": "متجر العناية",
                  "delivery": "تطبيق التوصيل", "pizza": "بيتزتي",
                  "burger": "برجري", "shawarma": "شاورمتي", "oud": "عودي"}
    return {
        "brand": brand or pack_brand.get(pack, "علامتي"),
        "pack": pack,
        "scenes": scenes,
        "headlines": headlines,
        "scene_elements": scene_elements,
        "scene_captions": scene_captions,
        "code": code,
        "site": site,
        "price": price,
        "cta": cta,
        "scene_images": scene_images,
        "scene_bgs": scene_bgs,
        "durations": durations,
        "duration": total,
        "frames": frames,
        "palette": palette[:7],
        "bg_color": extract_background(image_path),
        "ocr_text": text,
        "ocr_ok": bool(text.strip()),
    }


def _gemini_board(image_path):
    """Gemini vision extraction; panel elements cut from the map itself.

    Returns the same dict shape as _extract_map_ocr, or None so the
    caller falls back to local OCR (quota, network, bad JSON).
    """
    try:
        from gemini_map import understand_map
        info, model = understand_map(image_path)
    except Exception as exc:
        print("gemini map error:", type(exc).__name__, flush=True)
        return None
    if not info:
        print("gemini map unavailable:", model, flush=True)
        return None
    scenes = info.get("scenes") or []
    if len(scenes) < 2:
        return None
    img = Image.open(image_path).convert("RGB")
    cells, headlines, durations, captions = [], [], [], []
    for sc in scenes:
        box = sc.get("panel_box") or []
        if len(box) != 4:
            return None
        x0, y0, x1, y1 = (int(box[0] / 1000 * img.width),
                          int(box[1] / 1000 * img.height),
                          int(box[2] / 1000 * img.width),
                          int(box[3] / 1000 * img.height))
        if x1 - x0 < 40 or y1 - y0 < 40:
            return None
        # Reject implausible panel geometry (tall strips spanning the
        # sheet): cutting those produced sliced, scattered elements.
        # The local OCR storyboard path handles such maps correctly.
        if not 0.45 <= (x1 - x0) / (y1 - y0) <= 2.2:
            print("gemini board rejected: panel aspect",
                  round((x1 - x0) / (y1 - y0), 2), flush=True)
            return None
        cells.append({"box": (max(0, x0), max(0, y0),
                              min(img.width, x1), min(img.height, y1))})
        headlines.append((sc.get("headline") or "").strip())
        captions.append((sc.get("element") or "").strip())
        start, end = sc.get("start"), sc.get("end")
        durations.append(round(float(end) - float(start), 2)
                         if isinstance(start, (int, float))
                         and isinstance(end, (int, float))
                         and end > start else 0)
    if not any(headlines):
        return None
    total = sum(durations) or None
    if not all(durations):
        durations = []
    pack = info.get("pack") or "other"
    if pack not in ("burger", "coffee", "pizza", "shawarma",
                    "delivery", "beauty", "travel", "oud"):
        pack = _pack_from(" ".join(headlines + captions),
                          info.get("brand", ""))
    palette = [c.upper() for c in (info.get("colors") or [])
               if re.fullmatch(r"#[0-9A-Fa-f]{6}", c or "")]
    for c in extract_palette(image_path):
        if c not in palette:
            palette.append(c)
    # Descriptive (English) maps: headlines must be Arabic for the ad.
    # Gemini sometimes returns Latin panel text ("GATE 17", brand name);
    # compose Arabic headlines from the scene captions instead. Arabic
    # storyboard headlines are kept exactly as read.
    if not any(any("\u0600" <= c <= "\u06ff" for c in h) for h in headlines):
        headlines = _headlines_from(" ".join(
            f"S{i + 1} {c}" for i, c in enumerate(captions)), pack,
            len(scenes)) if captions else headlines
        # pack may be coffee for a travel map; caption rules already ran
        if any("gate" in c.lower() or "boarding" in c.lower()
               for c in captions) and pack == "coffee":
            pack = "travel"
    scene_images = _save_panel_elements(img, cells)
    scene_elements, _caps = _elements_from(
        " ".join(captions), pack, len(scenes), headlines)
    return {
        "brand": (info.get("brand") or "").strip() or "علامتي",
        "pack": pack,
        "scenes": len(scenes),
        "headlines": headlines,
        "scene_elements": scene_elements,
        "scene_captions": captions,
        "code": (info.get("code") or "").strip(),
        "site": (info.get("site") or "").strip(),
        "price": (info.get("price") or "").strip(),
        "cta": (info.get("cta") or "").strip(),
        "scene_images": scene_images,
        "scene_bgs": [_panel_bg(img, c) for c in cells],
        "durations": durations,
        "duration": total,
        "frames": None,
        "palette": palette[:7],
        "bg_color": extract_background(image_path),
        "ocr_text": "",
        "ocr_ok": True,
        "source": f"gemini:{info.get('_model', model)}",
    }


def extract_map(image_path):
    """Gemini understands the map; local OCR is the fallback."""
    board = None
    try:
        board = _gemini_board(image_path)
    except Exception as exc:  # never block the render
        print("gemini board error:", type(exc).__name__, flush=True)
    if board:
        return board
    info = _extract_map_ocr(image_path)
    info["source"] = "ocr"
    return info
