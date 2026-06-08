#!/usr/bin/env python3
"""Cover compositor for the video-hosting-draft skill.

Pure Pillow, no network. Given a template image + a normalized *cover spec* +
the text to place, it renders a finished cover (thumbnail) PNG.

The spec is intentionally small and forgiving. The designers' own rules (a
README / spec.json / rules.md inside the template package) get *translated* by
Claude into this normalized shape during the draft skill; here we just apply it
with sane fallbacks so even an almost-empty spec yields a clean, legible cover.

Normalized spec (all keys optional):
{
  "title": {
     "box": [x, y, w, h],        # text box in px; default = lower-left safe band
     "box_rel": [0,0.62,1,0.38], # OR relative to canvas (0..1); used if "box" absent
     "font": "/path/to.ttf" | "Arial Bold",
     "size": 72, "min_size": 34, "max_size": 110, "autofit": true,
     "color": "#FFFFFF", "align": "left", "valign": "bottom",
     "line_spacing": 1.08, "uppercase": false, "max_lines": 3,
     "padding": [40,32,40,32],   # l,t,r,b inside the box
     "shadow": {"color":"#000000","offset":[0,3],"opacity":0.55},
     "scrim":  {"color":"#000000","opacity":0.42,"box_rel":[0,0.5,1,0.5],"gradient":true}
  },
  "eyebrow": { ...same shape, drawn above title... }   # optional kicker line
}
"""
from __future__ import annotations
import os, sys, json

from PIL import Image, ImageDraw, ImageFont, ImageFilter

# ---- font resolution -------------------------------------------------------
_FONT_DIRS = [
    "/System/Library/Fonts", "/System/Library/Fonts/Supplemental",
    "/Library/Fonts", os.path.expanduser("~/Library/Fonts"),
]
_FONT_ALIASES = {
    "arial bold": "Arial Bold.ttf", "arial black": "Arial Black.ttf",
    "arial": "Arial.ttf", "helvetica": "HelveticaNeue.ttc",
    "impact": "Impact.ttf", "georgia bold": "Georgia Bold.ttf",
}
_DEFAULT_FONTS = [
    "Arial Bold.ttf", "Arial Black.ttf", "HelveticaNeue.ttc", "Arial.ttf",
]


def _find_font_file(name_or_path):
    if not name_or_path:
        return None
    if os.path.isfile(name_or_path):
        return name_or_path
    cand = _FONT_ALIASES.get(name_or_path.strip().lower(), name_or_path)
    names = [cand, cand + ".ttf"] if not cand.lower().endswith((".ttf", ".ttc", ".otf")) else [cand]
    for d in _FONT_DIRS:
        for n in names:
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    return None


def _default_font_file():
    for n in _DEFAULT_FONTS:
        p = _find_font_file(n)
        if p:
            return p
    return None


def _load_font(spec_font, size, index=0):
    path = _find_font_file(spec_font) or _default_font_file()
    try:
        return ImageFont.truetype(path, size, index=int(index or 0))
    except Exception:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            return ImageFont.load_default()


# ---- helpers ---------------------------------------------------------------
def _hex(c, default=(255, 255, 255)):
    if isinstance(c, (list, tuple)):
        return tuple(c)[:3]
    if not isinstance(c, str):
        return default
    c = c.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def _resolve_box(block, W, H):
    if "box" in block and block["box"]:
        x, y, w, h = block["box"]
        return int(x), int(y), int(w), int(h)
    rx, ry, rw, rh = block.get("box_rel", [0.0, 0.60, 1.0, 0.40])
    return int(rx * W), int(ry * H), int(rw * W), int(rh * H)


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _fit(draw, text, spec_font, box_w, box_h, max_lines, line_spacing,
         min_size, max_size, autofit, font_index=0):
    """Return (font, lines, total_h, line_height) at the largest size that fits.

    Walks sizes max_size -> min_size in steps of 2 (the SPEC contract), keeping the
    first size whose word-wrapped text fits the zone width and <= max_lines.
    """
    best = None
    sizes = range(max_size, min_size - 1, -2) if autofit else [spec_size_clamp(max_size, min_size, max_size)]
    for size in sizes:
        font = _load_font(spec_font, size, font_index)
        lines = _wrap(draw, text, font, box_w)
        asc, desc = font.getmetrics()
        lh = int((asc + desc) * line_spacing)
        total_h = lh * len(lines)
        widest = max((draw.textlength(l, font=font) for l in lines), default=0)
        if len(lines) <= max_lines and total_h <= box_h and widest <= box_w:
            best = (font, lines, total_h, lh)
            break
    if best is None:  # nothing fit; force smallest and hard-truncate lines
        font = _load_font(spec_font, min_size, font_index)
        lines = _wrap(draw, text, font, box_w)[:max_lines]
        asc, desc = font.getmetrics()
        lh = int((asc + desc) * line_spacing)
        best = (font, lines, lh * len(lines), lh)
    return best


def spec_size_clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _draw_scrim(base, block, W, H):
    sc = block.get("scrim")
    if not sc:
        return
    x, y, w, h = _resolve_box({"box": sc.get("box"), "box_rel": sc.get("box_rel", [0, 0.5, 1, 0.5])}, W, H)
    color = _hex(sc.get("color", "#000000"), (0, 0, 0))
    opacity = float(sc.get("opacity", 0.42))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    if sc.get("gradient", True):
        # vertical gradient: transparent at top of band -> opaque at bottom
        steps = max(1, h)
        for i in range(steps):
            a = int(255 * opacity * (i / steps))
            ld.line([(x, y + i), (x + w, y + i)], fill=color + (a,))
    else:
        ld.rectangle([x, y, x + w, y + h], fill=color + (int(255 * opacity),))
    base.alpha_composite(layer)


def _draw_block(base, block, text, W, H, default_rel):
    if not text:
        return _resolve_box({"box_rel": default_rel}, W, H)[1]  # return y for stacking
    text = str(text)
    if block.get("uppercase"):
        text = text.upper()
    bx, by, bw, bh = _resolve_box({"box": block.get("box"), "box_rel": block.get("box_rel", default_rel)}, W, H)
    pad = block.get("padding", [40, 24, 40, 24])
    pl, pt, pr, pb = (pad + [0, 0, 0, 0])[:4]
    inner_w, inner_h = bw - pl - pr, bh - pt - pb

    draw = ImageDraw.Draw(base)
    font, lines, total_h, lh = _fit(
        draw, text, block.get("font"), inner_w, inner_h,
        int(block.get("max_lines", 3)), float(block.get("line_spacing", 1.08)),
        int(block.get("min_size", 34)), int(block.get("max_size", 110)),
        bool(block.get("autofit", True)), int(block.get("font_index", 0)),
    )

    valign = block.get("valign", "bottom")
    if valign == "top":
        y = by + pt
    elif valign == "middle":
        y = by + pt + max(0, (inner_h - total_h) // 2)
    else:
        y = by + bh - pb - total_h

    align = block.get("align", "left")
    color = _hex(block.get("color", "#FFFFFF"))
    shadow = block.get("shadow")

    for line in lines:
        lw = draw.textlength(line, font=font)
        if align == "center":
            x = bx + pl + max(0, (inner_w - lw) // 2)
        elif align == "right":
            x = bx + bw - pr - lw
        else:
            x = bx + pl
        if shadow:
            sc = _hex(shadow.get("color", "#000000"), (0, 0, 0))
            ox, oy = shadow.get("offset", [0, 3])
            sa = int(255 * float(shadow.get("opacity", 0.55)))
            sh = Image.new("RGBA", base.size, (0, 0, 0, 0))
            ImageDraw.Draw(sh).text((x + ox, y + oy), line, font=font, fill=sc + (sa,))
            if shadow.get("blur"):
                sh = sh.filter(ImageFilter.GaussianBlur(float(shadow["blur"])))
            base.alpha_composite(sh)
            draw = ImageDraw.Draw(base)
        draw.text((x, y), line, font=font, fill=color + (255,))
        y += lh
    return by  # top of this block (for eyebrow stacking)


# ---- title validation (the SPEC "contract") --------------------------------
import re as _re

_EMOJI = _re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF←-⇿⌀-⏿]")
# category -> regexes of forbidden *leading* words (pill / brand duplication)
_FORBIDDEN_START = {
    "case": [_re.compile(r"^\s*кейс\b", _re.I), _re.compile(r"^\s*datapeople\b", _re.I)],
    "educational": [_re.compile(r"^\s*(обучени|урок)\w*", _re.I), _re.compile(r"^\s*datapeople\b", _re.I)],
}
_SERIES = _re.compile(r"(?:кейс|урок|видео|серия|эпизод|выпуск)\s*[№#]?\s*\d+", _re.I)


def validate_title(title, category=None, min_len=12, max_len=55):
    """Return (ok: bool, reason: str|None). Implements the SPEC overlay contract:
    length 12..55, no trailing !/?/. /…, no emoji, no ALL-CAPS token >3 letters
    (abbreviations like LLM/API/B2B allowed), no category pill/brand duplication,
    no series numbers. Callers should regenerate on failure, never truncate."""
    if title is None:
        return False, "empty title"
    t = str(title).strip()
    n = len(t)
    if n < min_len:
        return False, f"too short ({n} chars; min {min_len})"
    if n > max_len:
        return False, f"too long ({n} chars; hard max {max_len}) — rewrite shorter"
    if t[-1] in "!?.…":
        return False, f"must not end with '{t[-1]}'"
    if _EMOJI.search(t):
        return False, "no emoji allowed"
    if t[:1] in "«\"'" or t[-1:] in "»\"'":
        return False, "no wrapping quotes"
    for tok in _re.findall(r"[^\W\d_]+", t, _re.UNICODE):
        if len(tok) > 3 and tok == tok.upper() and tok != tok.lower():
            return False, f"ALL-CAPS token '{tok}' (>3 letters) not allowed — use Sentence case"
    if _SERIES.search(t):
        return False, "series numbers (e.g. 'Кейс 27', 'Урок 3') not allowed in title"
    for rx in _FORBIDDEN_START.get(category, []):
        if rx.search(t):
            return False, f"must not start with the pill/brand word (category '{category}')"
    return True, None


def render_cover(template_path, out_path, title, spec=None, eyebrow=None):
    """Composite `title` (and optional `eyebrow`) onto the template, save PNG."""
    spec = spec or {}
    base = Image.open(template_path).convert("RGBA")
    W, H = base.size

    _draw_scrim(base, spec.get("title", {}), W, H)

    if eyebrow and spec.get("eyebrow") is not None:
        _draw_block(base, spec.get("eyebrow", {}), eyebrow, W, H, default_rel=[0, 0.50, 1, 0.12])

    _draw_block(base, spec.get("title", {}), title, W, H, default_rel=[0, 0.60, 1, 0.40])

    base.convert("RGB").save(out_path, "PNG")
    return out_path


# ---- CLI: render one cover (used for offline testing) ----------------------
def _main(argv):
    import argparse
    ap = argparse.ArgumentParser(description="Render one cover (test helper).")
    ap.add_argument("--template", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--eyebrow", default=None)
    ap.add_argument("--spec", default=None, help="path to JSON spec or inline JSON")
    a = ap.parse_args(argv)
    spec = {}
    if a.spec:
        spec = json.loads(open(a.spec).read()) if os.path.isfile(a.spec) else json.loads(a.spec)
    p = render_cover(a.template, a.out, a.title, spec=spec, eyebrow=a.eyebrow)
    print(p)


if __name__ == "__main__":
    _main(sys.argv[1:])
