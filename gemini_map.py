"""Gemini vision understanding of a motion map / storyboard.

On Railway the key comes from the GEMINI_API_KEY environment variable
(set by the owner in Railway Variables, never in files). On Muse's
machine it lives in the Secure Vault (custom.gemini) as a surrogate.
Image generation is never used: Gemini only reads the map.
"""
import base64
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
try:
    from dynamic_credentials import add_surrogate_to_request
except Exception:  # pragma: no cover - local OCR fallback covers this
    add_surrogate_to_request = None

HOST = "generativelanguage.googleapis.com"
# Free-tier Flash-Lite first (highest daily quota), then Flash.
MODELS = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite",
          "gemini-2.5-flash"]

PROMPT = """You read a motion-ad map / storyboard image exactly as it is.
Return ONLY strict JSON, no markdown, with this shape:
{"brand": "brand name exactly as written or empty",
 "pack": "one of burger, coffee, pizza, shawarma, delivery, beauty, travel, oud, other",
 "code": "discount code exactly or empty",
 "site": "website exactly or empty",
 "price": "price exactly as written e.g. ٢٩ ر.س or empty",
 "cta": "call-to-action text exactly or empty",
 "colors": ["#RRGGBB dominant brand colours, up to 5"],
 "scenes": [{"headline": "scene headline exactly as written, Arabic stays Arabic",
             "start": 0.0, "end": 1.8,
             "element": "short English description of the panel's main visual element",
             "panel_box": [x0, y0, x1, y1]}]}
Rules: scenes in their numbered/reading order; start/end in seconds from
the map timings (null when absent); panel_box is the scene panel rectangle
normalized to 0-1000 of image width/height; never invent text that is not
in the image; empty string when absent."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RuntimeError("redirect refused on authenticated request")


def _call(model, image_path):
    mime = "image/png" if image_path.lower().endswith(".png") \
        else "image/jpeg"
    with open(image_path, "rb") as fh:
        data = base64.b64encode(fh.read()).decode()
    body = {
        "contents": [{"parts": [
            {"text": PROMPT},
            {"inline_data": {"mime_type": mime, "data": data}},
        ]}],
        "generationConfig": {"responseMimeType": "application/json",
                             "temperature": 0},
    }
    headers = {"Content-Type": "application/json"}
    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        headers["x-goog-api-key"] = env_key
    req = urllib.request.Request(
        f"https://{HOST}/v1beta/models/{model}:generateContent",
        data=json.dumps(body).encode(), headers=headers)
    if not env_key:
        add_surrogate_to_request(req, "custom.gemini",
                                 allowed_hosts=[HOST])
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(req, timeout=90) as resp:
        payload = json.loads(resp.read())
    text = payload["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(text), payload.get("usageMetadata", {})


def understand_map(image_path):
    """Return (info_dict, model) or (None, error_string)."""
    if not os.environ.get("GEMINI_API_KEY", "").strip() \
            and add_surrogate_to_request is None:
        return None, "no GEMINI_API_KEY and no credential helper"
    last = ""
    for model in MODELS:
        try:
            info, usage = _call(model, image_path)
            scenes = info.get("scenes") or []
            if not scenes:
                last = f"{model}: no scenes"
                continue
            info["_model"] = model
            info["_usage"] = usage
            return info, model
        except urllib.error.HTTPError as exc:
            last = f"{model}: HTTP {exc.code}"
            if exc.code not in (429, 404, 400, 503):
                break
        except Exception as exc:  # network, JSON, quota payloads
            last = f"{model}: {type(exc).__name__}"
    return None, last
