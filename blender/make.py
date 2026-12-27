"""All steps for one or more places: python make.py [-p percent] [--layout] conwy bern ...
--layout only redoes the poster. Prints little: the full logs are in tmp/<place>/log.txt, and tmp/<place>/check.png
shows the map with its darkest spots enlarged, because mistakes nearly always turn black."""
import argparse
import os
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import find_objects, label

HERE = os.path.dirname(os.path.abspath(__file__))
BLENDER = os.environ.get("BLENDER") or shutil.which("blender") or r"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe"
conda = os.path.join(sys.prefix, "Library")  # so that the environment need not be activated
env = {"GDAL_DATA": os.path.join(conda, "share", "gdal"), "PROJ_LIB": os.path.join(conda, "share", "proj"), **os.environ, "PYTHONIOENCODING": "utf8",
       "PATH": os.pathsep.join([sys.prefix, os.path.join(conda, "bin"), os.environ["PATH"]])}


def run(name, log, *command):
    result = subprocess.run(command, cwd=HERE, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf8", errors="replace")
    log.write(result.stdout)
    lines = [line for line in result.stdout.splitlines() if line.startswith(("CHECK", name + ":"))]
    failed = result.returncode or "Traceback" in result.stdout  # Blender returns 0 after an error in a script
    print("\n".join(result.stdout.splitlines()[-12:] if failed else lines))
    if failed:
        sys.exit(f"{name} failed: {' '.join(command)}")


def check(name):
    art = Image.open(os.path.join(HERE, "tmp", name, "map.png")).convert("RGB")
    small = art.resize((art.width // 4, art.height // 4), Image.BOX)
    spots, _ = label(np.asarray(small.convert("L")) < 28)
    sizes = np.bincount(spots.ravel())[1:]
    windows = find_objects(spots)
    print(f"{name}: {(spots > 0).mean():.2%} nearly black")
    art.thumbnail((1000, 1000), Image.LANCZOS)
    sheet = Image.new("RGB", (1000 + 2 * 335, 1005), "white")
    sheet.paste(art, (0, 0))
    big = Image.open(os.path.join(HERE, "tmp", name, "map.png")).convert("RGB")
    for i, k in enumerate(np.argsort(-sizes)[:6]):
        y, x = ((w.start + w.stop) * 2 for w in windows[k])
        at = (1005 + i % 2 * 335, i // 2 * 335)
        sheet.paste(big.crop((x - 165, y - 165, x + 165, y + 165)), at)
        ImageDraw.Draw(sheet).text((at[0] + 5, at[1] + 5), f"{x},{y}", fill="white", stroke_width=2, stroke_fill="black")
    sheet.save(os.path.join(HERE, "tmp", name, "check.png"))


parser = argparse.ArgumentParser()
parser.add_argument("places", nargs="+")
parser.add_argument("-p", "--percent", default="100")
parser.add_argument("--layout", action="store_true")
options = parser.parse_args()
for name in options.places:
    os.makedirs(os.path.join(HERE, "tmp", name), exist_ok=True)
    with open(os.path.join(HERE, "tmp", name, "log.txt"), "w", encoding="utf8") as log:
        if not options.layout:
            run(name, log, sys.executable, "prep_map.py", name)
            run(name, log, BLENDER, "-b", "-P", "render_map.py", "--", os.path.join("tmp", name), options.percent)
            check(name)
        run(name, log, sys.executable, "layout.py", name)
