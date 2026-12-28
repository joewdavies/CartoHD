"""Frame map.png with a title, scale bar and credits: python layout.py conwy  ->  tmp/conwy/poster.png,
and copies and close-ups small enough for Bluesky and X in tmp/social."""
import io
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pyproj import Transformer

from places import BUILDINGS_CREDIT, OSM_CREDIT, PLACES, SOURCES

HERE = os.path.dirname(os.path.abspath(__file__))
INK, SOFT, PAPER = "#3a332b", "#7a6f60", "#fbf8ef"
AUTHORS, TAG = "map by Joseph Davies and CartoHD by Julien Gaffuri", "@joewdavies"

name = sys.argv[1]
place = PLACES[name]
source = SOURCES[place["source"]]
xmin, ymin, xmax, ymax = place["bounds"]
folder = os.path.join(HERE, "tmp", name)
art = Image.open(os.path.join(folder, "map.png")).convert("RGB")
w, h = art.size
u = w / 100  # layout unit: 1% of the map width
px_per_m = w / (xmax - xmin)


def handwriting(size, weight=500):
    f = ImageFont.truetype(os.path.join(HERE, "fonts", "Caveat.ttf"), round(size * u))
    f.set_variation_by_axes([weight])
    return f


def pen_stroke(a, b, seed):
    """A line from a to b as a pen would draw it: a slight bow and wobble, thinning towards the end."""
    a, b = np.array(a, float), np.array(b, float)
    length = np.hypot(*(b - a))
    along = (b - a) / length
    t = np.linspace(0, 1, int(length))
    rng = np.random.default_rng(seed)
    wobble = sum(rng.uniform(-1, 1) * np.sin(np.pi * k * t) / k for k in range(1, 6)) * (0.1 * u + 0.004 * length)
    radius = 0.13 * u * (1 - 0.35 * t + 0.12 * np.sin(9 * t + rng.uniform(0, 6)))
    points = a + np.outer(t, b - a) + np.outer(wobble, (-along[1], along[0]))
    # drawn 4 times larger and shrunk, so the edges are smooth
    pad = u
    x0, y0 = np.floor(points.min(0) - pad).astype(int)
    x1, y1 = np.ceil(points.max(0) + pad).astype(int)
    mask = Image.new("L", ((x1 - x0) * 4, (y1 - y0) * 4))
    pen = ImageDraw.Draw(mask)
    for (px, py), rad in zip((points - (x0, y0)) * 4, radius * 4):
        pen.ellipse((px - rad, py - rad, px + rad, py + rad), fill=255)
    page.paste(INK, (int(x0), int(y0)), mask.resize((x1 - x0, y1 - y0), Image.LANCZOS))


margin, band = round(4 * u), round(15 * u)
page = Image.new("RGB", (w + 2 * margin, h + margin + band), PAPER)
# a soft shadow on the paper, away from the sun of the map
shadow = Image.new("L", page.size)
offset = margin + 0.4 * u
ImageDraw.Draw(shadow).rectangle((offset, offset, offset + w, offset + h), fill=75)
page.paste(INK, mask=shadow.filter(ImageFilter.GaussianBlur(0.9 * u)))
page.paste(art, (margin, margin))
draw = ImageDraw.Draw(page)
draw.rectangle((margin, margin, margin + w - 1, margin + h - 1), outline="#b5a992", width=max(1, round(0.06 * u)))

# title
base = margin + h + 7.2 * u
draw.text((margin, base), place["title"], font=handwriting(8.6, 700), fill=INK, anchor="ls")
if "seal" in place:  # a red stamp like on a Japanese print, read from the top right
    side, x = 6.2 * u, margin + draw.textlength(place["title"], font=handwriting(8.6, 700)) + 2.2 * u
    y = base - 6 * u
    draw.rounded_rectangle((x, y, x + side, y + side), radius=0.7 * u, fill="#c8372d")
    kanji = ImageFont.truetype("YuGothB.ttc", round(side * 0.42))  # comes with Windows
    for k, sign in enumerate(place["seal"]):
        draw.text((x + side * (0.72 if k < 2 else 0.28), y + side * (0.28 if k % 2 == 0 else 0.72)), sign, font=kanji, fill=PAPER, anchor="mm")
lon, lat = Transformer.from_crs(source["crs"], 4326, always_xy=True).transform((xmin + xmax) / 2, (ymin + ymax) / 2)
draw.text((margin + 0.2 * u, base + 4 * u), f"{place['subtitle']}   ·   {lat:.3f}° N  {abs(lon):.3f}° {'W' if lon < 0 else 'E'}",
          font=handwriting(2.3), fill=SOFT, anchor="ls")

# hand-drawn scale bar: two ticks joined by a line, exactly 100, 200 or 500 m between the ticks
right, line = margin + w - 0.4 * u, margin + h + 5.2 * u
bar = 100 if xmax - xmin < 500 else 200 if xmax - xmin < 2000 else 500
left = right - bar * px_per_m
pen_stroke((left, line - 1.1 * u), (left, line + 1.0 * u), seed=1)
pen_stroke((right, line - 1.0 * u), (right, line + 1.1 * u), seed=2)
pen_stroke((left, line), (right, line), seed=3)
draw.text(((left + right) / 2, line - 0.8 * u), f"{bar} m", font=handwriting(3, 600), fill=INK, anchor="ms")

# credits
right = margin + w
draw.text((right, base + 1.7 * u), AUTHORS, font=handwriting(2.1), fill=INK, anchor="rs")
draw.text((right, base + 3.7 * u), f"{source['credit']} {OSM_CREDIT}", font=handwriting(1.12), fill=SOFT, anchor="rs")
note = f"Heights × {place.get('look', {}).get('exaggeration', 1.3):g}. Invented: tree shapes{', surf' if 'surf' in place else ''}{', ferry' if 'moored' in place else ''}{', blossom' if 'blossom' in place else ''}{', autumn colours' if 'autumn' in place else ''}{', stone pattern' if 'ramparts' in place else ''}{(', petals' if 'petals' in place else '') + (', boats' if 'rowboats' in place else '') + (', deer, visitors' if 'deer' in place else '')}{(', clouds' if 'clouds' in place or 'cloud_sea' in place else '') + (', birds' if 'herons' in place else '')}{', castle details' if 'keep' in place else ''}{(', tree positions, roofs' if 'modelled' in source else '') + (', gate' if 'torii' in place else '') + (', pagoda' if 'pagodas' in place else '')}."
draw.text((right, base + 4.8 * u), f"{BUILDINGS_CREDIT} {note}" if "cogs" in source and "modelled" not in source else note,
          font=handwriting(1.12), fill=SOFT, anchor="rs")

# place names: on top of an area, or beside a point with a short line to it, always at the same angle
for text, east, north, size, *side in place.get("labels", []):
    size = max(size, 2.7)  # to be read on a phone
    at, anchor = np.array((margin + east * px_per_m, margin + h - north * px_per_m)), "mm"
    if side:
        right, down = 1 if "e" in side[0] else -1, 1 if "s" in side[0] else -1
        elbow = at + np.array((right, down)) * 1.1 * u
        for ink, grow in ((INK, 0.07 * u), ("#fffdf6", 0)):
            draw.line((*at, *elbow), fill=ink, width=round(0.14 * u + 2 * grow))
            dot = 0.24 * u + grow
            draw.ellipse((*(at - dot), *(at + dot)), fill=ink)
        at, anchor = elbow + (right * 0.35 * u, down * 0.35 * u), "lm" if right > 0 else "rm"
    draw.text(tuple(at), text, font=handwriting(size, 700), fill="#fffdf6", stroke_width=round(0.17 * u), stroke_fill=INK, anchor=anchor)


def tag(picture, x, y, size):
    """The author's tag, ending at x, y."""
    overlay = Image.new("RGBA", picture.size)
    pen = ImageDraw.Draw(overlay)
    shadow = size / 37
    pen.text((x + shadow, y + shadow), TAG, font=handwriting(size / u, 600), fill=(40, 35, 30, 110), anchor="rs")
    pen.text((x, y), TAG, font=handwriting(size / u, 600), fill=(232, 232, 232, 225), anchor="rs")
    picture.paste(overlay, mask=overlay)


def save_small(picture, file, limit):
    """The best JPEG below a number of bytes."""
    for quality in range(95, 20, -1):
        data = io.BytesIO()
        picture.save(data, "JPEG", quality=quality, optimize=True, progressive=True)
        if data.tell() < limit:
            break
    with open(os.path.join(social, f"{name}_{file}.jpg"), "wb") as f:
        f.write(data.getvalue())


tag(page, margin + w - 1.3 * u, margin + h - 1.5 * u, 2.6 * u)
page.save(os.path.join(folder, "poster.png"))

if px_per_m < place.get("px", 4):
    sys.exit(print("preview: post images not replaced"))
social = os.path.join(HERE, "tmp", "social")
os.makedirs(social, exist_ok=True)
for site, longest, limit in (("bluesky", 2000, 980_000), ("x", 4096, 4_900_000)):
    k = longest / max(page.size)
    save_small(page.resize((round(page.width * k), round(page.height * k)), Image.LANCZOS), site, limit)
SIDE = 1600
for i, (what, (east, north)) in enumerate(place.get("closeups", {}).items(), 1):
    x = min(max(round(east * px_per_m) - SIDE // 2, 0), w - SIDE)
    y = min(max(round(h - north * px_per_m) - SIDE // 2, 0), h - SIDE)
    detail = art.crop((x, y, x + SIDE, y + SIDE))
    nearer = os.path.join(folder, f"closeup_{what}.png")  # rendered separately
    if os.path.exists(nearer):
        detail = Image.open(nearer).convert("RGB").resize((SIDE, SIDE), Image.LANCZOS)
    tag(detail, SIDE - 40, SIDE - 40, 72)
    save_small(detail, f"closeup{i}_{what}", 980_000)
print("saved the poster and post images of", name)
