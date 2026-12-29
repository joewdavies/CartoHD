"""CartoHD cartography from open LiDAR, written for Blender as height.tif (metres, float),
colour.png (flat map colours, no shading), water.png and objects.npz (trees, cars and building models).
Run as: python prep_map.py conwy, or make.py for all steps. See readme.md.
"""
import glob
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

import geopandas
import numpy as np
import rasterio
import requests
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize, shapes
from rasterio.fill import fillnodata
from rasterio.merge import merge
from rasterio.transform import from_origin
from rasterio.warp import reproject
from rasterio.windows import from_bounds
from scipy.ndimage import (binary_closing, binary_dilation, binary_fill_holes, binary_opening, binary_propagation, correlate, distance_transform_edt, find_objects, gaussian_filter, grey_opening, label,
                           maximum_filter, median_filter, minimum_filter, uniform_filter, zoom)
from scipy.cluster.vq import kmeans2
from scipy.signal import fftconvolve
from scipy.spatial import cKDTree
from shapely import STRtree, contains_xy, points
from shapely import distance as shapely_distance
from scipy.interpolate import LinearNDInterpolator
from shapely.geometry import LineString, MultiPoint, Polygon, box, shape, Point
from shapely.affinity import translate
from shapely.ops import polygonize, unary_union
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cartoHD import sequential_buffer_tiff, smooth

from places import PLACES, SOURCES

# old releases are deleted after some weeks: take the newest from https://docs.overturemaps.org/release-calendar
OVERTURE = "https://overturemaps-extras-us-west-2.s3.amazonaws.com/tiles/2026-12-16.0/buildings.pmtiles"
PX = 4  # output pixels per metre, or px in PLACES

COLOURS = {
    "ground": "#f3efc9", "town": "#f1eadb", "field": "#e4e8b0", "grass": "#bfdc8c", "wood": "#a9cc78",
    "pitch": "#4f9a56", "court": "#d39b78", "play": "#ecd3a0", "parking": "#e3dfd8", "yard": "#ddd6c8", "rock": "#cfc5b4",
    "sand": "#ead9ae", "water": "#8fc1d6",
    "casing": "#a5977f", "primary": "#f6b758", "secondary": "#fbdc82", "minor": "#ffffff",
    "pedestrian": "#f3dccb", "path": "#c9ac7c", "rail": "#8d8781", "deck": "#d8d2c6",
    "contour": "#c08a4a", "vegetation": "#8dbb55", "hedge": "#5f8f3c", "building": "#ee7440", "stone": "#e3a857",
    "pontoon": "#b9ab94",
}
HULLS = ("#ffffff", "#2f5d8c", "#ffffff", "#c8443c", "#ffffff", "#2c8c8a", "#f2c14e", "#ffffff", "#1f3a5f")
# OSM land cover: colour of the ground for each tag. Large areas are painted first, so small ones stay visible.
LAND = {
    "landuse": {
        "residential": "town", "commercial": "town", "retail": "town", "industrial": "town", "religious": "town",
        "construction": "yard", "brownfield": "yard", "railway": "yard", "farmyard": "yard",
        "meadow": "field", "farmland": "field", "allotments": "field", "orchard": "field", "vineyard": "field",
        "grass": "grass", "village_green": "grass", "recreation_ground": "grass", "cemetery": "grass",
        "flowerbed": "grass", "garden": "grass", "forest": "wood"},
    "leisure": {"park": "grass", "garden": "grass", "golf_course": "grass", "playground": "play", "track": "court"},
    "natural": {"wood": "wood", "scrub": "wood", "grassland": "field", "heath": "field", "grass": "grass",
                "bare_rock": "rock", "scree": "rock", "shingle": "rock", "sand": "sand", "beach": "sand"},
    "amenity": {"parking": "parking", "grave_yard": "grass"},
}
HARD_SPORTS = ("tennis", "basketball", "skateboard", "padel", "multi", "netball", "boules")


def land_colour(t):
    if t.get("leisure") == "pitch":
        grass = t.get("surface") in ("grass", "artificial_turf") or (
            "surface" not in t and not t.get("sport", "").startswith(HARD_SPORTS))
        return "pitch" if grass else "court"
    return next((LAND[k][t[k]] for k in ("natural", "leisure", "landuse", "amenity") if t.get(k) in LAND[k]), None)


# OSM highway: (colour, width in metres), drawn in this order so the main roads end up on top
ROADS = {
    "track": ("minor", 3), "service": ("minor", 3.5), "pedestrian": ("pedestrian", 5),
    "living_street": ("minor", 5), "residential": ("minor", 5.5), "unclassified": ("minor", 5.5),
    "tertiary": ("secondary", 7), "secondary": ("secondary", 7.5),
    "primary_link": ("primary", 6), "primary": ("primary", 8.5),
    "tertiary_link": ("secondary", 5), "secondary_link": ("secondary", 5.5), "trunk_link": ("primary", 6), "trunk": ("primary", 9),
    "motorway_link": ("primary", 6), "motorway": ("primary", 10),
}
CASING = 0.6  # metres of outline each side of a road


def grid(bounds, cell):
    return (round((bounds[3] - bounds[1]) / cell), round((bounds[2] - bounds[0]) / cell)), from_origin(bounds[0], bounds[3], cell, cell)


def write(path, a, bounds, cell, nodata=None):
    with rasterio.open(path, "w", driver="GTiff", height=a.shape[0], width=a.shape[1], count=1, dtype=a.dtype,
                       nodata=nodata, transform=grid(bounds, cell)[1]) as dst:
        dst.write(a, 1)


def read(path):
    with rasterio.open(path) as src:
        return src.read(1)


def merged(tiles, bounds):
    """The wanted window of several files, as one file in memory."""
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        z, tf = merge([("/vsizip/" if ".zip/" in t else "") + "/vsicurl/" + t for t in tiles], bounds=bounds, nodata=-9999)
    file = rasterio.MemoryFile()
    with file.open(driver="GTiff", height=z.shape[1], width=z.shape[2], count=1, dtype=z.dtype, transform=tf) as dst:
        dst.write(z)
    return file


def read_xyz(url, folder, bounds, cell):
    """Heights from a zip of text files with one x y z per line."""
    archive = os.path.join(folder, url.split("/TXT/")[0].split("/")[-1] + "_" + url.split("/")[-1])
    if not os.path.exists(archive):
        print("downloading", url)
        with requests.get(url, stream=True, timeout=60) as r, open(archive + ".part", "wb") as f:
            r.raise_for_status()
            shutil.copyfileobj(r.raw, f)
        os.replace(archive + ".part", archive)
    rows, cols = grid(bounds, cell)[0]
    z = np.full((rows, cols), -9999, "float32")
    with zipfile.ZipFile(archive) as files:
        for member in files.namelist():
            if not member.endswith(".txt"):
                continue
            with files.open(member) as f:
                x, y = map(float, f.readline().split()[:2])  # the south-west corner of 1000 x 750 m
            if x > bounds[2] or x < bounds[0] - 1000 or y > bounds[3] or y < bounds[1] - 751:
                continue
            with files.open(member) as f:
                points = np.fromstring(f.read(), sep=" ").reshape(-1, 3)
            i, j = ((bounds[3] - points[:, 1]) // cell).astype(int), ((points[:, 0] - bounds[0]) // cell).astype(int)
            ok = (i >= 0) & (i < rows) & (j >= 0) & (j < cols)
            z[i[ok], j[ok]] = points[ok, 2]
    if (z == -9999).mean() > 0.1:
        sys.exit("the LiDAR does not fully cover these bounds, choose another area")
    z = np.where(z == -9999, fillnodata(z, z != -9999, max_search_distance=200), z)  # no echo from the moats
    return z


def tokyo_sheet(x, y):
    """Number of the Japanese map sheet of 400 x 300 m around a point."""
    down, right = 300000 - y, x + 160000
    row, col = int(down // 300), int(right // 400)
    return chr(65 + row // 100) + chr(65 + col // 100), f"{row // 10 % 10}{col // 10 % 10}", f"{row % 10}{col % 10}"


def read_tokyo(url, out, bounds, cell, zone):
    """Writes the terrain from its grids and the surface from the raw points: the highest echo in each cell."""
    paths = [os.path.join(out, n) for n in ("dsm.tif", "dtm.tif")]
    if all(map(os.path.exists, paths)):
        return
    folder = os.path.join(out, "input")
    os.makedirs(folder, exist_ok=True)
    x0, y0, x1, y1 = bounds
    sheets = sorted({tokyo_sheet(x, y) for x in [*range(x0, x1, 100), x1 - 1] for y in [*range(y0, y1, 100), y1 - 1]})

    def fetch(job):
        kind, (letters, big, small) = job
        name = f"{zone}{letters}{big}{small}"
        path = os.path.join(folder, f"{kind.split('/')[-1]}_{name}.zip")
        if not os.path.exists(path):
            print("downloading", kind, name, flush=True)
            with requests.get(f"{url[kind]}/{kind}/{zone}/{letters}/{big}/{name}.zip", stream=True, timeout=60) as r, open(path + ".part", "wb") as f:
                r.raise_for_status()  # the sheets of the inner palace are not published
                shutil.copyfileobj(r.raw, f)
            os.replace(path + ".part", path)
        return kind, path
    with ThreadPoolExecutor(4) as pool:
        files = list(pool.map(fetch, [(kind, s) for kind in ("Grid/TIFF", "Original/LAS") for s in sheets]))
    rows, cols = grid(bounds, cell)[0]
    terrain, clouds = np.full((rows, cols), -9999, "float32"), []
    for kind, path in files:
        with zipfile.ZipFile(path) as z:
            inside = next(n for n in z.namelist() if n.lower().endswith((".tif", ".las")))
            if kind == "Grid/TIFF":
                with rasterio.MemoryFile(z.read(inside)) as memory, memory.open() as sheet:
                    h, step = sheet.read(1), round(cell / sheet.res[0])
                    h = h[step // 2::step, step // 2::step]
                    r, c = round((y1 - sheet.bounds.top) / cell), round((sheet.bounds.left - x0) / cell)
                    i, j = max(0, -r), max(0, -c)
                    part = h[i:rows - r, j:cols - c]
                    terrain[r + i:r + i + part.shape[0], c + j:c + j + part.shape[1]] = np.where(part == sheet.nodata, -9999, part)
            else:
                clouds.append(path[:-4] + ".las")
                if not os.path.exists(clouds[-1]):
                    with z.open(inside) as a, open(clouds[-1] + ".part", "wb") as b:
                        shutil.copyfileobj(a, b)
                    os.replace(clouds[-1] + ".part", clouds[-1])
    pipeline = [{"type": "readers.las", "filename": f.replace("\\", "/"), "nosrs": True} for f in clouds] + [
        {"type": "filters.merge"}, {"type": "filters.crop", "bounds": f"([{x0},{x1}],[{y0},{y1}])"},
        {"type": "writers.gdal", "filename": paths[0].replace("\\", "/") + ".part", "where": "Classification != 7", "output_type": "max", "resolution": cell,
         "origin_x": x0, "origin_y": y0, "width": cols, "height": rows, "nodata": -9999, "data_type": "float32"}]
    with open(os.path.join(out, "pipeline.json"), "w") as f:
        json.dump(pipeline, f, indent=1)
    subprocess.run(["pdal", "pipeline", os.path.join(out, "pipeline.json")], check=True)
    surface = read(paths[0] + ".part")
    for path, z in zip(paths, (surface, terrain)):
        print(os.path.basename(path), f"empty: {(z == -9999).mean():.1%}")
        z = np.where(z == -9999, fillnodata(z, z != -9999, max_search_distance=200), z)
        write(path, z, bounds, cell, nodata=-9999)
    os.remove(paths[0] + ".part")


def roof_height(g, x, y, slope, hipped=False):
    """Height above the eaves of a pitched roof: with gables on a rectangle, else hipped."""
    frame = g.minimum_rotated_rectangle
    if g.area > 0.85 * frame.area and not hipped:
        a, b, c = (np.array(p) for p in frame.exterior.coords[:3])
        if np.linalg.norm(b - a) < np.linalg.norm(c - b):
            a, b, c = b, c, a + c - b
        along = (b - a) / np.linalg.norm(b - a)
        off = np.abs((x - a[0]) * along[1] - (y - a[1]) * along[0])
        width = np.linalg.norm(c - b)
        return slope * np.clip(np.minimum(off, width - off), 0, None)
    return slope * shapely_distance(points(x, y), g.exterior)


def model_surface(out, bounds, cell, crs, platforms=(), halls=()):
    """For places without an open surface model: the 1 m terrain of Japan's mapping agency, estimated canopy heights,
    and roofs modelled on the outlines in OSM. The sea has no terrain and is put at -1 m."""
    paths = [os.path.join(out, n + ".tif") for n in ("dsm", "dtm", "canopy")]
    if all(map(os.path.exists, paths)):
        return
    half = 20037508.342789244
    size = 2 * half / 2 ** 17  # of a tile
    w, s, e, n = Transformer.from_crs(crs, 3857, always_xy=True).transform_bounds(*bounds)
    cols, rows = range(int((w + half) // size), int((e + half) // size) + 1), range(int((half - n) // size), int((half - s) // size) + 1)

    def fetch(tile):
        r = requests.get("https://cyberjapandata.gsi.go.jp/xyz/dem1a_png/17/{}/{}.png".format(*tile), timeout=60)
        if r.status_code == 404:  # open sea
            return np.full((256, 256), np.nan, "float32")
        r.raise_for_status()
        with Image.open(io.BytesIO(r.content)) as im:
            red, green, blue = np.moveaxis(np.asarray(im.convert("RGB")).astype(int), 2, 0)
        v = red * 65536 + green * 256 + blue
        return np.where(v == 2 ** 23, np.nan, np.where(v > 2 ** 23, v - 2 ** 24, v) * 0.01).astype("float32")
    with ThreadPoolExecutor(4) as pool:
        tiles = list(pool.map(fetch, [(c, r) for r in rows for c in cols]))
    mosaic = np.block([tiles[i:i + len(cols)] for i in range(0, len(tiles), len(cols))])
    shape_, tf = grid(bounds, cell)
    terrain, canopy = np.full(shape_, np.nan, "float32"), np.zeros(shape_, "float32")
    reproject(mosaic, terrain, src_transform=from_origin(cols[0] * size - half, half - rows[0] * size, size / 256, size / 256), src_crs=3857,
              dst_transform=tf, dst_crs=crs, src_nodata=np.nan, dst_nodata=np.nan, resampling=Resampling.bilinear)
    sea = np.isnan(terrain)
    lab, _ = label(sea)
    ponds = sea & (np.bincount(lab.ravel()) < 5000 / cell ** 2)[lab]
    terrain = fillnodata(np.where(sea, -9999, terrain).astype("float32"), ~sea, max_search_distance=200)
    sea &= ~ponds
    assert sea.mean() < 0.9, "no terrain here"
    terrain[sea] = -1
    x, y = Transformer.from_crs(crs, 4326, always_xy=True).transform((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2)
    i, j = int((x + 180) / 360 * 512), int((1 - np.arcsinh(np.tan(np.radians(y))) / np.pi) / 2 * 512)
    quad = "".join(str((i >> k & 1) + 2 * (j >> k & 1)) for k in range(8, -1, -1))  # shortcut: one tile of about 60 km, merge if a map crosses two
    with rasterio.open(f"/vsicurl/https://dataforgood-fb-data.s3.amazonaws.com/forests/v1/alsgedi_global_v6_float/chm/{quad}.tif") as src:
        reproject(rasterio.band(src, 1), canopy, dst_transform=tf, dst_crs=crs, resampling=Resampling.bilinear)
    osm = read_osm(bounds, out, crs)
    woods = rasterize([g for t, g in osm if (t.get("natural") == "wood" or t.get("landuse") == "forest") and g.area], out_shape=shape_, transform=tf) > 0
    canopy[woods] = np.maximum(canopy, 6)[woods]  # the estimate misses trees in the shade of a slope
    # the estimate is blurred: divide it into crowns about 7 m wide
    rng = np.random.default_rng(3)
    gx, gy = np.meshgrid(np.arange(bounds[0], bounds[2], 6.5), np.arange(bounds[1], bounds[3], 6.5))
    tops = np.c_[gx.ravel(), gy.ravel()] + rng.uniform(-2.6, 2.6, (gx.size, 2))
    r, c = np.indices(shape_)
    px, py = bounds[0] + (c + 0.5) * cell, bounds[3] - (r + 0.5) * cell
    far, which = cKDTree(tops).query(np.c_[px.ravel(), py.ravel()])
    canopy *= ((1 - 0.5 * (far / 4.6) ** 2) * rng.uniform(0.8, 1.15, len(tops))[which]).reshape(shape_).clip(0.3)
    canopy[sea] = 0
    surface = terrain + canopy
    for t, g in osm:
        if t.get("bridge", "no") != "no" and g.geom_type == "LineString":
            ends = [terrain[min(shape_[0] - 1, max(0, int((bounds[3] - b) / cell))), min(shape_[1] - 1, max(0, int((a - bounds[0]) / cell)))]
                    for a, b in (g.coords[0], g.coords[-1])]
            on = contains_xy(g.buffer(ROADS.get(t.get("highway"), (None, 3))[1] / 2 + CASING), px, py)
            surface[on] = np.maximum(terrain[on], max(ends))
        if "building" not in t or t["building"] == "pagoda" or not g.area or g.geom_type != "Polygon":
            continue
        x0, y0, x1, y1 = g.bounds
        at = (slice(max(0, int((bounds[3] - y1) / cell)), max(0, int((bounds[3] - y0) / cell) + 1)), slice(max(0, int((x0 - bounds[0]) / cell)), max(0, int((x1 - bounds[0]) / cell) + 1)))
        inside, eave = contains_xy(g, px[at], py[at]), contains_xy(g.buffer(0.5), px[at], py[at])  # a rim, for clean edges
        if not inside.any():
            continue
        shrine = is_shrine(t)
        floor = max(np.median(terrain[at][inside]), 2.2)  # on stilts over the sea
        storeys = float(t.get("building:levels", 1 if shrine or g.area < 40 else 2))
        eaves = floor + (3 + g.area / 400 if shrine else 2.9 * storeys)
        flat = storeys > 3 or t["building"] in ("hotel", "university", "school")
        if any(g.contains(Point(bounds[0] + east, bounds[1] + north)) for east, north, *_ in (*platforms, *halls)):
            continue
        roof = eaves + (0 if flat else roof_height(g, px[at], py[at], 0.62 if shrine else 0.48, t.get("roof:shape") in ("hipped", "pyramidal")))
        surface[at] = np.where(inside, roof, np.where(eave, np.maximum(surface[at], eaves), surface[at]))
    for east, north, level in platforms:
        g = next(g for t, g in osm if "building" in t and g.area and g.contains(Point(bounds[0] + east, bounds[1] + north)))
        inside = contains_xy(g, px, py)
        surface[inside] = level + np.where(contains_xy(g.buffer(-0.5), px, py), 0, 1.1)[inside]  # with a railing
    for path, z in zip(paths, (surface, terrain, canopy)):
        write(path, z.astype("float32"), bounds, cell, nodata=-9999)


def is_shrine(t):
    return t.get("building") in ("shrine", "gatehouse") or (t.get("building") == "roof" and t.get("layer") == "2")


def read_cog(url, path, bounds, cell, tile):
    if not os.path.exists(path) and "/TXT/" in url:
        write(path, read_xyz(url, os.path.dirname(path), bounds, cell), bounds, cell, nodata=-9999)
    if not os.path.exists(path):
        if isinstance(url, list):
            url = merged(url, bounds)
        elif "/wcs?" in url:
            r = requests.get(url, params={"subset": [f"E({bounds[0]},{bounds[2]})", f"N({bounds[1]},{bounds[3]})"]}, timeout=120)
            r.raise_for_status()
            url = rasterio.MemoryFile(r.content)
        elif "/wms-r/" in url or "pdok" in url:
            rows, cols = grid(bounds, cell)[0]
            r = requests.get(url, params={"BBOX": ",".join(map(str, bounds)), "WIDTH": cols, "HEIGHT": rows}, timeout=120)
            r.raise_for_status()
            url = rasterio.MemoryFile(r.content)
        elif "{}" in url or "/stac/" in url:
            if "/stac/" in url:
                tiles = swiss_tiles(url, bounds, "_0.5_2056_5728.tif").values()
            else:
                unit = 1 if tile < 1000 else 1000  # smaller tiles are named in metres
                tiles = [url.format(x * tile // unit, y * tile // unit) for x in range(bounds[0] // tile, (bounds[2] - 1) // tile + 1)
                         for y in range(bounds[1] // tile, (bounds[3] - 1) // tile + 1)]
            url = merged(tiles, bounds)
        else:
            url = "/vsicurl/" + url
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"), rasterio.open(url) as src:
            z = src.read(1, window=from_bounds(*bounds, src.transform)).astype("float32")
        gaps = z > 1e30  # Dutch: water in both models, buildings in the terrain
        z[gaps] = 0
        if z.shape != grid(bounds, cell)[0] or (z < -1000).any():
            sys.exit("the LiDAR does not fully cover these bounds, choose another area")
        z[gaps] = -9999
        write(path, z, bounds, cell, nodata=-9999)
    return read(path)


def fill_gaps(dsm, dtm):
    """Dutch models: no height for water, nor for the ground under buildings. The land is flat, so all water is at the lowest level."""
    assert (dtm != -9999).any(), "no terrain here"
    dtm = dtm.copy()
    dtm[binary_opening(dsm == -9999, np.ones((9, 9)))] = np.percentile(dtm[dtm != -9999], 1)
    dtm = fillnodata(dtm, dtm != -9999, max_search_distance=400)
    return np.maximum(np.where(dsm == -9999, dtm, dsm), dtm), dtm


def swiss_tiles(stac, bounds, ending, crs=2056):
    """Address of the newest file for each 1 km tile."""
    w, s, e, n = Transformer.from_crs(crs, 4326, always_xy=True).transform_bounds(*bounds)
    r = requests.get(stac, params={"bbox": f"{w},{s},{e},{n}", "limit": 100}, timeout=60)
    r.raise_for_status()
    tiles = {}
    for item in sorted(r.json()["features"], key=lambda f: f["id"]):  # the id has the year: the newest wins
        km = item["id"].split("_")[-1]
        x, y = (int(v) * 1000 for v in km.split("-"))
        if x < bounds[2] and x + 1000 > bounds[0] and y < bounds[3] and y + 1000 > bounds[1]:
            tiles[km] = next(a["href"] for a in item["assets"].values() if a["href"].endswith(ending))
    return tiles


def download_swiss(stac, folder, bounds, crs):
    tiles = swiss_tiles(stac, bounds, ".las.zip", crs)
    for km, url in tiles.items():
        if os.path.exists(os.path.join(folder, km + ".las")):
            continue
        print("downloading", url)
        archive = os.path.join(folder, km + ".zip")
        with requests.get(url, stream=True, timeout=60) as r, open(archive, "wb") as f:
            r.raise_for_status()
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
        with zipfile.ZipFile(archive) as z:
            las = next(n for n in z.namelist() if n.lower().endswith(".las"))
            with z.open(las) as src, open(os.path.join(folder, km + ".part"), "wb") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
        os.replace(os.path.join(folder, km + ".part"), os.path.join(folder, km + ".las"))
        os.remove(archive)


def download_ept(url, folder, bounds, crs):
    """The points inside the bounds, from a point cloud that is served in parts."""
    path = os.path.join(folder, "points.las").replace("\\", "/")
    if os.path.exists(path):
        return
    print("downloading", url)
    x0, y0, x1, y1 = Transformer.from_crs(crs, 3857, always_xy=True).transform_bounds(*bounds)
    pipeline = [{"type": "readers.ept", "filename": url, "bounds": f"([{x0},{x1}],[{y0},{y1}])", "requests": 8},
                {"type": "filters.reprojection", "in_srs": "EPSG:3857", "out_srs": f"EPSG:{crs}"},
                {"type": "filters.crop", "bounds": f"([{bounds[0]},{bounds[2]}],[{bounds[1]},{bounds[3]}])"},
                {"type": "writers.las", "filename": path + ".part.las", "minor_version": 4, "dataformat_id": 6}]
    with open(os.path.join(folder, "download.json"), "w") as f:
        json.dump(pipeline, f, indent=1)
    subprocess.run(["pdal", "pipeline", os.path.join(folder, "download.json")], check=True)
    os.replace(path + ".part.las", path)


def read_points(source, out, bounds):
    """DSM, DTM, tree tops and building mask from classified points, same class logic as cartoHD.py."""
    cell = source["cell"]
    layers = {"dsm": ("max", "Classification != 7 && Classification != 18 && Classification < 60"),
              "dtm": ("min", "Classification == 2 || Classification == 9"),
              "trees": ("max", "Classification >= 3 && Classification <= 5"),
              "building": ("max", "Classification == 6")}
    paths = {k: os.path.join(out, k + ".tif") for k in layers}
    if not all(map(os.path.exists, paths.values())):
        folder = os.path.join(out, "input")
        os.makedirs(folder, exist_ok=True)
        if "stac" in source:
            download_swiss(source["stac"], folder, bounds, source["crs"])
        if "ept" in source:
            download_ept(source["ept"], folder, bounds, source["crs"])
        files = [f.replace("\\", "/") for f in glob.glob(os.path.join(folder, "*.la[sz]"))]
        if not files:
            sys.exit(f"put the LiDAR tiles in {folder} first")
        shape_, _ = grid(bounds, cell)
        pipeline = [{"type": "readers.las", "filename": f} for f in files]
        pipeline += [{"type": "filters.merge"},
                     {"type": "filters.crop", "bounds": f"([{bounds[0]},{bounds[2]}],[{bounds[1]},{bounds[3]}])"}]
        pipeline += [{"type": "writers.gdal", "filename": paths[k].replace("\\", "/"), "where": where, "output_type": stat,
                      "resolution": cell, "origin_x": bounds[0], "origin_y": bounds[1], "width": shape_[1],
                      "height": shape_[0], "nodata": -9999, "data_type": "float32"} for k, (stat, where) in layers.items()]
        with open(os.path.join(out, "pipeline.json"), "w") as f:
            json.dump(pipeline, f, indent=1)
        subprocess.run(["pdal", "pipeline", os.path.join(out, "pipeline.json")], check=True)
    dsm, dtm, trees, building = (read(paths[k]) for k in layers)
    if (dsm == -9999).mean() > (0.8 if "ept" in source else 0.2):
        sys.exit("the LiDAR tiles do not cover these bounds")
    if "ept" in source:  # no echo at all over open water
        sea = binary_opening(dsm == -9999, np.ones((9, 9)))
        dtm[sea] = np.percentile(dtm[dtm != -9999], 1)
    dtm = fillnodata(dtm, dtm != -9999, max_search_distance=400)
    dtm = np.where(dtm == -9999, dtm[dtm != -9999].min(), dtm)
    dsm = np.where(dsm == -9999, fillnodata(dsm, dsm != -9999, max_search_distance=20), dsm)
    dsm = np.where(dsm == -9999, dtm, dsm)
    return np.maximum(dsm, dtm), dtm, trees != -9999, building != -9999


def remove_cranes(dsm, dtm, trees, building, cell):
    """Take construction cranes out: thin, tall, and mostly not above a building, unlike spires and turrets."""
    below = grey_opening(dsm, round(6 / cell) + 1)
    thin = dsm - below > 8
    lab, n = label(binary_dilation(thin & ~trees, iterations=round(2 / cell)))
    seen = np.where(thin & ~trees, lab, 0).ravel()
    area = np.bincount(seen, minlength=n + 1) * cell ** 2
    roof = np.bincount(seen, weights=building.ravel(), minlength=n + 1) * cell ** 2 / np.maximum(area, 1e-6)
    top = np.zeros(n + 1)
    np.maximum.at(top, seen, (dsm - dtm).ravel())
    crane = (area > 25) & (roof < 0.9) & (top > 15)
    crane[0] = False
    assert crane.any(), "no cranes found"
    gone = binary_dilation(binary_propagation(crane[lab] & thin, mask=thin), iterations=2) & (dsm - below > 2)
    print(crane.sum(), "crane arms removed")
    bare = gone & (below - dtm < 2)  # nothing under the arm
    return np.where(gone, below, dsm), trees & ~bare, building & ~bare


def read_osm(bounds, out, crs):
    """OSM features as (tags, geometry in the given CRS)."""
    path = os.path.join(out, "osm_landcover.json")
    if not os.path.exists(path):
        w, s, e, n = Transformer.from_crs(crs, 4326, always_xy=True).transform_bounds(*bounds)
        extent = f"({s},{w},{n},{e})"
        keys = ["building", "highway", "railway", "man_made", "historic", "natural", "barrier", "leisure", "landuse", "amenity", "waterway"]
        query = "[out:json][timeout:50];(" + "".join(f'way["{k}"]{extent};relation["{k}"]{extent};' for k in keys) + ");out geom;"
        r = requests.post("https://overpass-api.de/api/interpreter", data={"data": query}, timeout=90,
                          headers={"User-Agent": "lidar-map-script/1.0"})
        r.raise_for_status()
        with open(path, "w", encoding="utf8") as f:
            json.dump(r.json(), f)
    with open(path, encoding="utf8") as f:
        elements = json.load(f)["elements"]

    project = Transformer.from_crs(4326, crs, always_xy=True).transform

    def line(points):
        return LineString([project(p["lon"], p["lat"]) for p in points])

    features = []
    for e in elements:
        tags = e["tags"]
        if e["type"] == "way":
            if len(e["geometry"]) < 2:
                continue
            g = line(e["geometry"])
            is_area = g.is_ring and (tags.get("area") == "yes" or "building" in tags or (
                not {"highway", "railway"} & tags.keys() and tags.get("barrier") in (None, "city_wall")))
            features.append((tags, Polygon(g).buffer(0) if is_area else g))
        elif tags.get("type") == "multipolygon":
            rings = {role: unary_union(list(polygonize(unary_union(
                [line(m["geometry"]) for m in e["members"] if m.get("role") == role and len(m.get("geometry", [])) > 1]))))
                for role in ("outer", "inner")}
            features.append((tags, rings["outer"].difference(rings["inner"])))
    return features


def covered(geoms):
    """Function giving the area of a shape covered by geoms, looking only at those nearby."""
    tree = STRtree(geoms)
    return lambda g: g.intersection(unary_union([geoms[i] for i in tree.query(g)])).area


def read_other_buildings(bounds, out, crs):
    """Outlines from Overture that are not in OSM, mostly found by Microsoft on aerial images."""
    path = os.path.join(out, "other_buildings.gpkg")
    if not os.path.exists(path):
        area = Transformer.from_crs(crs, 3857, always_xy=True).transform_bounds(*bounds)
        found = geopandas.read_file("/vsicurl/" + OVERTURE, layer="building", bbox=area)
        found = found[found["@geometry_source"] != "OpenStreetMap"][["geometry"]].to_crs(crs)
        found.to_file(path)
    return [g.buffer(0) for g in geopandas.read_file(path).geometry]


def find_roofs(dsm, height, where, transform):
    """Houses missing from every map: flat planes in the LiDAR, where tree crowns are rough. For 1 m data."""
    y, x = np.mgrid[-1:2, -1:2] / 6
    z = dsm.astype("float64") - dsm.mean()
    sx, sy = correlate(z, x), correlate(z, y)
    # distance to the best plane through each 3x3 window, then the best window that holds each pixel
    residual = np.sqrt(np.maximum(uniform_filter(z ** 2, 3) - uniform_filter(z, 3) ** 2 - (sx ** 2 + sy ** 2) * 2 / 3, 0))
    tall = where & (height > 2.5) & (height < 16)
    roof = binary_opening((minimum_filter(residual, 3) < 0.12) & (np.hypot(sx, sy) < 1.6) & tall, np.ones((3, 3)))
    roof = binary_opening(binary_closing(roof, np.ones((3, 3))) & tall, np.ones((4, 4))).astype("uint8")
    found = []
    for g, _ in shapes(roof, roof == 1, transform=transform):
        g = shape(g)
        if g.area >= 40:
            box_ = g.minimum_rotated_rectangle
            found.append((box_ if g.area > 0.65 * box_.area else g.simplify(1.2)).buffer(0.5, join_style="mitre"))
    return found


def is_rough(dsm, n):
    """Tree crowns, unlike roofs. n: pixels per metre."""
    return uniform_filter(np.abs(dsm - uniform_filter(dsm, 2 * n + 1)), 4 * n + 1) > 0.25


def fill_pits(dsm, inside, size):
    """Raise the narrow holes just inside the roof edges, where the laser hit the wall: they look like black teeth."""
    high = np.where(inside, dsm, 1e4)
    roof = np.minimum(minimum_filter(maximum_filter(high, size), size), maximum_filter(np.where(inside, dsm, -1e4), size))
    return np.where(inside & (roof - dsm > 1), roof, dsm).astype(dsm.dtype)


def fill_roofs(dsm, dtm, buildings, out_shape, transform):
    """Where glass or a deep light well gave no echo from a roof, take the lowest roofs of the building."""
    ids = rasterize([(g, i + 1) for i, g in enumerate(buildings)], out_shape=out_shape, transform=transform, dtype="int32")
    dsm = dsm.copy()
    for i, at in enumerate(find_objects(ids)):
        if at is None:
            continue
        inside, z, up = ids[at] == i + 1, dsm[at], dsm[at] - dtm[at]
        roof = inside & (up > 3)
        if roof.sum() > 0.4 * inside.sum():
            level = np.percentile(z[roof], 10)
            z[inside & (up <= 3)] = level
    return dsm


def find_hedges(dsm, dtm):
    """Field boundaries: long narrow ridges in the surface, even if the LiDAR counts a low bank as ground. For 1 m data."""
    pad = 20
    z = np.pad(np.minimum(dsm, dtm + 1.2).astype(float), pad, mode="reflect", reflect_type="odd")
    z -= gaussian_filter(z, 15)
    y, x = np.mgrid[-14:15, -14:15]
    ridge = np.full(z.shape, -9.0)
    for a in np.radians(np.arange(0, 180, 7.5)):
        along, across = x * np.cos(a) + y * np.sin(a), y * np.cos(a) - x * np.sin(a)

        def mean(where):
            return fftconvolve(z, (where / where.sum())[::-1, ::-1], mode="same")
        whole, middle, sides = np.abs(along) <= 12, np.abs(across) <= 0.8, (np.abs(across) >= 2) & (np.abs(across) <= 3.5)
        top = mean(whole & middle)
        rise = [top - mean(whole & sides & (across > 0)), top - mean(whole & sides & (across < 0))]  # not a step
        rise += [mean(end & middle) - mean(end & sides) for end in (whole & (along > 4), whole & (along < -4))]  # not a bump
        ridge = np.maximum(ridge, np.min(rise, axis=0))
    ridge = ridge[pad:-pad, pad:-pad]
    lines = binary_propagation(ridge > 0.12, mask=ridge > 0.055, structure=np.ones((3, 3)))
    lines &= uniform_filter(lines.astype(float), 25) < 0.3  # bracken and rough ground: ridges everywhere
    lines &= ~((np.hypot(*np.gradient(gaussian_filter(dtm, 5))) > 0.35) & (ridge < 0.2))  # terraces and sheep tracks
    lab, _ = label(lines | (dsm - dtm > 1.5), np.ones((3, 3)))  # with the trees that stand in them
    long = [False] + [np.hypot(r.stop - r.start, c.stop - c.start) >= 45 for r, c in find_objects(lab)]
    return np.array(long)[lab] & lines


def upsample(a, f):
    """Bilinear, keeping pixel areas aligned."""
    return zoom(a.astype("float32"), f, order=1, mode="nearest", grid_mode=True)


def flat_top(z, valid, f):
    """Give every pixel the height of the nearest valid one, so walls can be cut cleanly at a footprint."""
    i, j = distance_transform_edt(~valid, return_distances=False, return_indices=True)
    return upsample(z[i, j], f)


def boat_parts(middle, axis, length, width, mast, hull_colour):
    """A boat seen from above, as (shape, colour, height above the water), in drawing order. First the hull."""
    side = np.array([-axis[1], axis[0]])
    outline = np.array([(-0.5, -0.36), (-0.5, 0.36), (-0.35, 0.45), (-0.15, 0.5), (0.05, 0.48), (0.22, 0.39), (0.37, 0.23),
                        (0.47, 0.07), (0.5, 0), (0.47, -0.07), (0.37, -0.23), (0.22, -0.39), (0.05, -0.48), (-0.15, -0.5),
                        (-0.35, -0.45)])
    hull = Polygon(middle + outline[:, :1] * length * axis + outline[:, 1:] * width * side)

    def block(start, end, breadth):  # along the boat, from -0.5 at the stern to 0.5 at the bow
        return rectangle(middle + axis * length * (start + end) / 2, axis, length * (end - start), width * breadth)
    parts = [(hull, hull_colour, 0.9)]
    if length < 6:  # open dinghy
        return parts + [(hull.buffer(-0.25), "#b99a72", 0.5), (block(-0.12, 0.0, 0.8), "#e9dcc3", 0.8)]
    parts += [(hull.buffer(-0.18), "#f6f3ec", 1.0), (block(-0.44, -0.2, 0.62), "#c2a27a", 0.7)]  # deck, cockpit
    parts += [(block(-0.18, 0.2, 0.6), "#46525c", 1.5), (block(-0.16, 0.12, 0.48), "#ffffff", 1.7)]  # windows, cabin roof
    if mast:
        parts.append((block(-0.38, 0.1, 0.12), "#34557d", 2.2))  # sail cover on the boom
    return parts


def rectangle(middle, axis, length, width):
    side = np.array([-axis[1], axis[0]])
    return Polygon([middle + i * length / 2 * axis + j * width / 2 * side for i, j in ((-1, -1), (-1, 1), (1, 1), (1, -1))])


def pack(area, height, where, bounds, cell, length, width, low, high, favoured=None):
    """Fit vehicle-sized rectangles, best match first, to what stands between low and high m tall: (middle, axis) of each.
    Works for rows parked so close that the LiDAR merges them."""
    k = round(2 * cell)  # work at 0.5 m
    x0, y0, x1, y1 = area.bounds
    c0, c1 = (int(np.clip((x - bounds[0]) / cell + d, 0, height.shape[1])) for x, d in ((x0, -6), (x1, 6)))
    r0, r1 = (int(np.clip((bounds[3] - y) / cell + d, 0, height.shape[0])) for y, d in ((y1, -6), (y0, 6)))
    h = height[r0:r1, c0:c1]
    inside = (h > low) & (h < high) & where[r0:r1, c0:c1]
    v = np.kron(inside, np.ones((k, k))) if k > 1 else inside.astype(float)
    yy, xx = np.mgrid[:v.shape[0], :v.shape[1]]
    v[~contains_xy(area.buffer(1), bounds[0] + c0 * cell + (xx + 0.5) / 2, bounds[3] - r0 * cell - (yy + 0.5) / 2)] = 0
    axes = [np.array([np.cos(a), np.sin(a)]) for a in np.radians(np.arange(0, 180, 10))]
    r = int(length) + 1
    ky, kx = np.mgrid[-r:r + 1, -r:r + 1] / 2
    kernels = []
    for ax in axes:
        m = (np.abs(kx * ax[0] - ky * ax[1]) <= length / 2) & (np.abs(kx * ax[1] + ky * ax[0]) <= width / 2)
        kernels.append(m[::-1, ::-1] / m.sum())
    found, chosen = [], []

    def place_one(i, row, col):
        dx, dy = (xx - col) / 2, (row - yy) / 2
        ax = axes[i]
        chosen.append(i % 9)
        v[(np.abs(dx * ax[0] + dy * ax[1]) <= length / 2 + 0.2) & (np.abs(dy * ax[0] - dx * ax[1]) <= width / 2 + 0.2)] = -1
        found.append((np.array([bounds[0] + c0 * cell + (col + 0.5) / 2, bounds[3] - r0 * cell - (row + 0.5) / 2]), ax))

    while (v > 0).sum() > length * width:
        score = np.stack([fftconvolve(v, m, mode="same") * (1.12 if j % 9 == favoured else 1) for j, m in enumerate(kernels)])
        if score.max() < 0.62:
            break
        while score.max() >= 0.62:  # all that are too far apart to overlap, before matching again
            i, row, col = np.unravel_index(score.argmax(), score.shape)
            place_one(i, row, col)
            score[:, max(0, row - 3 * r):row + 3 * r, max(0, col - 3 * r):col + 3 * r] = 0
    if favoured is None and len(found) > 3:  # again, preferring the most common direction and its right angle
        return pack(area, height, where, bounds, cell, length, width, low, high, np.bincount(chosen).argmax())
    return found


def find_boats(height, where, bounds, cell):
    """Boat-sized objects as (middle, axis, length, width, has a mast), measured on the LiDAR."""
    low = np.minimum(height, 3)  # masts
    # the opening removes everything narrower than 7 m, what is left is wide: ramps between sparse echoes on water
    core = where & (low - grey_opening(low, round(7 / cell)) > 0.8)
    lab, count = label(binary_opening(core, np.ones((2, 2))))
    boats = []
    for i in range(1, count + 1):
        rows, cols = np.nonzero(lab == i)
        if len(rows) * cell ** 2 < 6:
            continue
        xy = np.c_[bounds[0] + (cols + 0.5) * cell, bounds[3] - (rows + 0.5) * cell]
        axis = np.linalg.eigh(np.cov((xy - xy.mean(0)).T))[1][:, 1]
        axis = axis * (1 if axis[1] > 0 else -1)  # the LiDAR cannot tell bow from stern: all point north
        side = np.array([-axis[1], axis[0]])
        along, across = xy @ axis, xy @ side
        length = min(np.ptp(along) + cell, 20)
        if length < 4:
            continue
        width = np.clip(np.ptp(across) + cell, length * 0.28, length * 0.38)
        middle = axis * (along.max() + along.min()) / 2 + side * (across.max() + across.min()) / 2
        # walls and quay edges are thin lines, not filled shapes
        if len(rows) * cell ** 2 > 0.4 * length * width:
            boats.append((middle, axis, length, width, height[lab == i].max() > 6))
    return boats


def find_pontoon(line, height, bounds, cell):
    """Floating pontoons swing with the tide: move each end of the OSM line to where the LiDAR sees a 0.6 m high strip."""
    steps = np.linspace(0, 1, 60)[:, None]
    a, b = np.array(line.coords[0]), np.array(line.coords[-1])
    moves = [np.array((x, y)) for x in range(-10, 11, 2) for y in range(-10, 11, 2)]

    def misfit(p, q):
        xy = p + (q - p) * steps
        cols = np.clip(((xy[:, 0] - bounds[0]) / cell).astype(int), 0, height.shape[1] - 1)
        rows = np.clip(((bounds[3] - xy[:, 1]) / cell).astype(int), 0, height.shape[0] - 1)
        return np.minimum(np.abs(height[rows, cols] - 0.6), 0.6).mean()
    score, _, p, q = min((misfit(a + m, b + k) + 0.004 * np.hypot(*(m - k)), i, a + m, b + k)
                         for i, (m, k) in enumerate((m, k) for m in moves for k in moves))
    return LineString([p, q]).buffer(1.1, cap_style="flat") if score < 0.35 else None


def climb(h):
    """For each pixel, the number of the summit it reaches by always going up the steepest way."""
    index = np.arange(h.size).reshape(h.shape)
    best, to = np.zeros(h.shape, "float32"), index.copy()
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            here = (slice(max(0, -di), h.shape[0] - max(0, di)), slice(max(0, -dj), h.shape[1] - max(0, dj)))
            there = (slice(max(0, di), h.shape[0] + min(0, di)), slice(max(0, dj), h.shape[1] + min(0, dj)))
            slope = (h[there] - h[here]) / max(1, np.hypot(di, dj))
            up = slope > best[here]
            best[here][up] = slope[up]
            to[here][up] = index[there][up]
    to = to.ravel()
    while True:  # jump twice as far each time
        further = to[to]
        if (further == to).all():
            return to.reshape(h.shape)
        to = further


def plant(tree, summits, canopy, ground, rng):
    """Trees and bushes for Blender as rows of x, y (metres from the bottom left), ground, height, radius and tree number."""
    rows_, cols_ = tree.shape
    number = np.arange(len(summits))
    at = np.c_[np.divmod(summits, cols_)]
    radius = np.sqrt(np.bincount(tree[tree >= 0], minlength=len(summits)) / np.pi) / PX
    # crowns wider than 14 m are mostly several trees that the LiDAR blurs together
    windows = find_objects(tree + 1)
    big = np.flatnonzero(radius > 7)
    for k in big:
        inside = np.argwhere(tree[windows[k]] == k).astype(float)
        count = max(2, round((radius[k] / 5) ** 2))
        centres = kmeans2(inside, inside[rng.choice(len(inside), count, replace=False)], minit="matrix")[0]
        at = np.r_[at, np.round(centres + [w.start for w in windows[k]]).astype(int)]
        radius = np.r_[radius, np.full(count, radius[k] / np.sqrt(count))]
        number = np.r_[number, np.full(count, k)]
    keep = ~np.isin(np.arange(len(at)), big) & (canopy[at[:, 0], at[:, 1]] > 1.5) & (radius > 0.7)
    at, radius, number = at[keep], radius[keep], number[keep]
    # bushes where no crown reaches
    free = tree >= 0
    if len(at):
        circles = ((Point(j, i).buffer(r * PX), 1) for (i, j), r in zip(at, radius))
        free &= rasterize(circles, out_shape=tree.shape) == 0
    step = 1.8 * PX
    spots = np.stack(np.meshgrid(np.arange(0, rows_, step), np.arange(0, cols_, step), indexing="ij"), -1).reshape(-1, 2)
    spots = (spots + rng.uniform(0, step, spots.shape)).astype(int)
    spots = spots[(spots < tree.shape).all(1)]
    spots = spots[free[spots[:, 0], spots[:, 1]]]
    heights = np.r_[canopy[at[:, 0], at[:, 1]], np.clip(canopy[spots[:, 0], spots[:, 1]], 0.8, 4)]
    at, number = np.r_[at, spots], np.r_[number, tree[spots[:, 0], spots[:, 1]]]
    radius = np.r_[radius, rng.uniform(0.9, 1.5, len(spots))]
    return np.c_[at[:, 1] / PX, (rows_ - at[:, 0]) / PX, ground[at[:, 0], at[:, 1]], heights, radius, number]


def masonry(mask, rng, size=1.3):
    """Fitted stones: for each pixel of the mask how light its stone is, how far it sticks out (m), and whether it is a joint."""
    rows, cols = mask.shape
    step = size * PX
    seeds = np.stack(np.meshgrid(np.arange(0, rows, step), np.arange(0, cols, step), indexing="ij"), -1).reshape(-1, 2)
    seeds = seeds + rng.uniform(0, step, seeds.shape)
    away, stone = cKDTree(seeds).query(np.argwhere(mask), k=2)
    return rng.uniform(0.86, 1.08, len(seeds))[stone[:, 0]], rng.uniform(0, 0.3, len(seeds))[stone[:, 0]], away[:, 1] - away[:, 0] < 0.16 * PX


def block_at(middle, along, length, width):
    """A rectangle around middle, its length in the direction along."""
    a, s = np.asarray(along) * length / 2, np.array((-along[1], along[0])) * width / 2
    return Polygon([np.asarray(middle) + v for v in (a + s, a - s, -a - s, s - a)])


def read_models(url, folder, bounds):
    """Roof and wall triangles of swissBUILDINGS3D in metres from the bottom left, and the outline of the roofs."""
    from osgeo import ogr
    ogr.UseExceptions()
    path = os.path.join(folder, "input", os.path.basename(url))
    if not os.path.exists(path):
        r = requests.get(url, timeout=600)
        r.raise_for_status()
        with open(path, "wb") as f:
            f.write(r.content)
    data = ogr.Open(path)
    parts = []
    for name in ("Roof_solid", "Wall"):
        layer = data.GetLayerByName(name)
        layer.SetSpatialFilterRect(*bounds)
        features = list(layer)  # their shapes are only valid as long as they live
        shapes_ = [feature.GetGeometryRef() for feature in features]
        parts.append(np.array([g.GetGeometryRef(i).GetGeometryRef(0).GetPoints()[:3] for g in shapes_ for i in range(g.GetGeometryCount())]))
    roofs, walls = parts
    outline = unary_union([t for t in map(Polygon, roofs[:, :, :2]) if t.area > 0.01])
    corner = (bounds[0], bounds[1], 0)
    return roofs - corner, walls - corner, outline


def flow_ripples(water, banks, rng):
    """Streaks along the banks, about -1 to 1: noise averaged along the direction of the nearest banks."""
    # bank direction, on a 1 m grid. Doubled angles, so that opposite directions add up instead of cancelling
    gy, gx = np.gradient(gaussian_filter(banks[::PX, ::PX].astype("float32"), 3))
    # the wide filter gives open water one direction, far from any bank
    cos2, sin2 = (gaussian_filter(a, 20) + gaussian_filter(a, 150) for a in (gx * gx - gy * gy, 2 * gx * gy))
    angle = np.arctan2(sin2, cos2) / 2 + np.pi / 2
    noise = gaussian_filter(rng.standard_normal(water.shape).astype("float32"), 0.35 * PX)
    start = np.argwhere(water).astype("float32")
    total = np.zeros(len(start), "float32")
    for way in (1, -1):
        at, last = start.copy(), None
        for k in range(14):
            i, j = (np.clip(at[:, a], 0, water.shape[a] - 1).astype(int) for a in (0, 1))
            total += noise[i, j] * np.exp(-(k / 8) ** 2)
            a = angle[i // PX, j // PX]
            step = np.stack([np.sin(a), np.cos(a)], 1).astype("float32")
            step *= way if last is None else np.where((step * last).sum(1) < 0, -1, 1)[:, None]
            at += step * 0.4 * PX
            last = step
    return np.clip(total / (2 * total.std()), -1, 1)


def main():
    name = sys.argv[1]
    place = PLACES[name]
    source, bounds = SOURCES[place["source"]], place["bounds"]
    global PX
    PX = place.get("px", PX)
    water_level, high_tide = place.get("water"), place.get("high_tide")
    cell = source["cell"]
    n = round(1 / cell)  # LiDAR pixels per metre
    f = round(PX * cell)  # output pixels per LiDAR pixel
    out = os.path.join(HERE, "tmp", name)
    os.makedirs(out, exist_ok=True)
    classified = "cogs" not in source and "ept" not in source
    if "cogs" not in source:
        dsm, dtm, trees, building = read_points(source, out, bounds)
        if place.get("cranes"):
            dsm, trees, building = remove_cranes(dsm, dtm, trees, building, cell)
    else:
        if "modelled" in source:
            model_surface(out, bounds, cell, source["crs"], place.get("platforms", []), place.get("halls", []))
        if "tokyo" in source:
            read_tokyo(source["tokyo"], out, bounds, cell, f"{source['crs'] - 6668:02}")
        dsm, dtm = (read_cog(source["cogs"][k], os.path.join(out, k + ".tif"), bounds, cell, source.get("tile", 1000)) for k in ("dsm", "dtm"))
        if (dsm == -9999).any() or (dtm == -9999).any():
            dsm, dtm = fill_gaps(dsm, dtm)
    osm = [(t, g) for t, g in read_osm(bounds, out, source["crs"])
           if t.get("building") != "no" and t.get("location") != "underground" and t.get("parking") != "underground"]
    for x, y, east, north in place.get("moved", []):
        osm = [(t, translate(g, east, north) if "building" in t and g.area and g.distance(Point(x, y)) < 0.5 else g) for t, g in osm]
    dtm = dtm.copy()
    for t, g in osm:  # a gate stands on the road, not on the rampart around it
        gate = rasterize([g], out_shape=dtm.shape, transform=grid(bounds, cell)[1]).astype(bool) if t.get("historic") == "city_gate" and g.area else None
        if gate is not None and gate.any():
            dtm[gate] = np.minimum(dtm[gate], np.percentile(dtm[binary_dilation(gate, iterations=round(2 / cell))], 5))
    models_3d = [Point(bounds[0] + x, bounds[1] + y).buffer(r) for r, key in ((9, "torii"), (3, "pagodas"), (3, "halls")) for x, y, *_ in place.get(key, [])]
    osm = [(t, g) for t, g in osm if not ("building" in t and any(map(g.intersects, models_3d)))]
    coarse_shape, coarse_tf = grid(bounds, cell)
    fine_shape, fine_tf = grid(bounds, 1 / PX)

    def burn(geoms, coarse=False):
        geoms = [g for g in geoms if not g.is_empty]
        if not geoms:
            return np.zeros(coarse_shape if coarse else fine_shape, bool)
        return rasterize(geoms, out_shape=coarse_shape if coarse else fine_shape,
                         transform=coarse_tf if coarse else fine_tf).astype(bool)

    def stamp(g, fine=1):
        """Window and mask of one small shape: much faster than burning it on the whole map.
        With fine > 1, the share of each pixel it covers, for smooth edges."""
        x0, y0, x1, y1 = g.bounds
        rows = slice(max(0, int((bounds[3] - y1) * PX) - 1), max(0, int((bounds[3] - y0) * PX) + 2))
        cols = slice(max(0, int((x0 - bounds[0]) * PX) - 1), max(0, int((x1 - bounds[0]) * PX) + 2))
        shape_ = np.empty(fine_shape, "bool")[rows, cols].shape
        if not min(shape_) or g.is_empty:
            return (rows, cols), np.zeros(shape_, bool)
        window = from_origin(bounds[0] + cols.start / PX, bounds[3] - rows.start / PX, 1 / PX / fine, 1 / PX / fine)
        m = rasterize([g], out_shape=(shape_[0] * fine, shape_[1] * fine), transform=window)
        if fine == 1:
            return (rows, cols), m.astype(bool)
        return (rows, cols), m.reshape(shape_[0], fine, shape_[1], fine).mean((1, 3))

    if "modelled" not in source:
        # a model replaces what the LiDAR saw of a pagoda, and nothing hides the stairs of a sight
        gone = [Point(bounds[0] + x, bounds[1] + y).buffer(9.5 * size) for x, y, _, _, size, _ in place.get("pagodas", [])]
        stairs = [g.buffer(2) for t, g in osm if place.get("stairs") and t.get("highway") == "steps" and "name" in t]
        assert stairs or not place.get("stairs"), "no stairs with a name found"
        dsm = np.where(burn(gone + stairs, coarse=True), dtm, dsm)

    def is_fort(t):  # stone all over. In Europe these tags are also on forts with tiled buildings
        return "ept" in source and (t.get("historic") == "fort" or t.get("castle_type") == "fortress")

    def is_stone(t):
        return (t.get("building") == "castle" or t.get("wall") == "castle_wall" or t.get("barrier") == "wall" or t.get("barrier") == "city_wall"
                or (t.get("historic") == "city_gate" and not place.get("tiled_gates")) or is_fort(t) or t.get("tower:type") == "defensive")

    ramparts = covered([g for t, g in osm if t.get("barrier") == "city_wall" and g.area])
    osm = [({**t, "building": "castle"} if "building" in t and g.area and ("defensive_works" in t or "historic" in t and ramparts(g) > g.area / 2) else t, g)
           for t, g in osm]  # pieces of the ramparts mapped as buildings
    # widened a little: many walls are barely 1 LiDAR pixel thick
    stone = [g.buffer(0.4) for t, g in osm if is_stone(t) and g.area]
    buildings = [g for t, g in osm if "building" in t and t.get("man_made") != "bridge" and not is_stone(t) and g.area and t.get("historic") != "ship"
                 and t["building"] != "construction"]
    # building sites and trains, which would become odd roofs and hedges
    sites = burn([g for t, g in osm if "construction" in (t.get("building"), t.get("landuse")) and g.area], coarse=True)
    trains = burn([g.buffer(2.5) for t, g in osm if t.get("railway") in ("rail", "narrow_gauge") and not g.area
                   and t.get("bridge", "no") == "no"], coarse=True) & (dsm - dtm < 6)
    clear = (sites | trains) & ~burn(buildings + stone, coarse=True)
    dsm = np.where(clear, dtm, dsm)
    for b in place.get("terraces", []):  # the ground model runs under them: take the lowest surface close by instead
        area = unary_union([g for g in buildings + stone if g.intersects(box(*b))]).buffer(12).buffer(-8).intersection(box(*b))
        level = minimum_filter(dsm, 2 * round(2.5 / cell) + 1)
        dtm = np.where(burn([area], coarse=True), np.maximum(dtm, level), dtm)
    if "ept" in source:  # birds, poles and masts: single spikes with very long shadows
        below = grey_opening(dsm, 2 * n + 1)
        lab, _ = label((dsm - below > 1.5) & ~burn([g.buffer(2) for g in buildings + stone], coarse=True), np.ones((3, 3)))
        dsm = np.where((lab > 0) & (np.bincount(lab.ravel()) <= 3 * n * n)[lab], below, dsm)
        ships = burn([box(*b) for b in place.get("ships", [])], coarse=True) & ~burn([g for t, g in osm if t.get("man_made") == "pier" and g.area], coarse=True)
        dsm, dtm = (np.where(ships, water_level - 0.5 if water_level else 0, a) for a in (dsm, dtm))
        # echoes from glass towers and cranes
        dsm = np.where((dsm - dtm > 35) & ~burn([g.buffer(2) for g in buildings + stone], coarse=True), dtm, dsm)
        dsm = fill_roofs(dsm, dtm, buildings, coarse_shape, coarse_tf)
        for x, y, base in place.get("tapered", []):
            tower = next(g for g in buildings if g.contains(Point(x, y)))
            inside = burn([tower], coarse=True)
            i, j = np.nonzero(inside & (dsm > np.percentile(dsm[inside], 60)))
            top = MultiPoint(np.c_[bounds[0] + (j + 0.5) * cell, bounds[3] - (i + 0.5) * cell]).convex_hull.simplify(4)
            foot = tower.simplify(2)
            corners = [(*c, base) for c in foot.exterior.coords[:-1]] + [(*c, np.percentile(dsm[i, j], 5)) for c in top.exterior.coords[:-1]]
            corners = np.array(corners)
            i, j = np.nonzero(inside)
            facets = LinearNDInterpolator(corners[:, :2], corners[:, 2], fill_value=base)
            dsm[i, j] = np.maximum(dsm[i, j], facets(bounds[0] + (j + 0.5) * cell, bounds[3] - (i + 0.5) * cell))
    ruined = [g.buffer(3.5) for t, g in osm if t.get("barrier") == "wall" and (t.get("historic") == "ruins" or t.get("ruins") == "yes")]
    if classified:
        # clean and vectorise the building points, like cartoHD.py
        raw, clean = os.path.join(out, "building_raw.tif"), os.path.join(out, "building_clean.tif")
        write(raw, building.astype("uint8"), bounds, cell, nodata=0)
        sequential_buffer_tiff(raw, clean, [n, -2 * n, n])
        mask = read(clean)
        outlines = [shape(g).simplify(0.7).buffer(0) for g, _ in shapes(mask, mask == 1, transform=coarse_tf)]
        buildings = [g.difference(unary_union([c for c in stone if c.intersects(g)])) for g in outlines if g.area > 8]
    else:
        mapped = covered(buildings + stone + ruined)
        extra = [] if "modelled" in source else [g for g in read_other_buildings(bounds, out, source["crs"]) if mapped(g) < 0.1 * g.area
                 and not sites[burn([g], coarse=True)].any()]
        streets = covered([g.buffer(ROADS[t["highway"]][1] / 2) for t, g in osm
                               if t.get("highway") in ROADS and not g.area and t.get("tunnel", "no") == "no"])

        def off_road(g):
            return streets(g) < 0.2 * g.area
        extra = list(filter(off_road, extra))
        buildings += extra
        if n == 1:
            tried = burn([g.buffer(1.5) for g in buildings] + [g.buffer(5) for g in stone + ruined]
                         + [g for t, g in osm if g.area and (land_colour(t) in ("wood", "grass", "pitch", "court") or t.get("natural") == "water"
                                                       or t.get("man_made") == "bridge")]
                         + [g.buffer(4) for t, g in osm if t.get("bridge", "no") != "no"]
                         + [Polygon(o).buffer(3) for o in place.get("boatyards", [])], coarse=True)
            roofs = find_roofs(dsm, dsm - dtm, ~tried & (dtm > (high_tide or -99)), coarse_tf)
            roofs = list(filter(off_road, roofs))
            if "ground" in place:  # in open country, a flat spot far from any building is a hedge or a bank
                near = unary_union(buildings).buffer(30)
                roofs = [g for g in roofs if g.intersects(near)]
            buildings += roofs
            print(len(extra), "buildings from Overture,", len(roofs), "from the LiDAR")
    decks = [g for t, g in osm if t.get("man_made") == "bridge" and g.area]
    if "ept" in source:
        decks += [g for t, g in osm if (t.get("man_made") == "pier" and "building" not in t or t.get("historic") == "ship") and g.area]
    decks += [g.buffer((ROADS.get(t.get("highway"), (None, 3))[1] / 2 + CASING), cap_style="flat") for t, g in osm
              if t.get("bridge", "no") != "no" and not g.area]
    # OSM also maps parts of bridges and castles as plain buildings: colour them like what they belong to
    castles = unary_union([g for t, g in osm if t.get("historic") == "castle" and not is_fort(t) and 0 < g.area < 2e5  # larger: a fortified town
                           and t.get("building", "castle") == "castle"])
    on_castle, on_deck, on_either = covered([castles]), covered(decks[:]), covered(decks + [castles])
    marked = [Point(p) for p in place.get("stone", [])]
    # the walls and towers of a castle are stone, the buildings inside have tiled roofs. Small ones are turrets, thin ones walls
    halls = [g for g in buildings if g.area > 60 and not g.buffer(-3).is_empty and on_castle(g) > g.area / 2 and not any(map(g.contains, marked))]
    stone += [g for g in buildings if on_castle(g) > g.area / 2 and g not in halls]
    shops = [g for t, g in osm if t.get("building") in ("retail", "house", "apartments") and g.area and on_deck(g) > g.area / 2]  # Ponte Vecchio
    decks += [g for g in buildings if on_deck(g) > g.area / 2 and g not in shops]
    buildings = [g for g in buildings if on_either(g) <= g.area / 2 or g in shops + halls]
    old_bridges = unary_union([g.buffer(8) for t, g in osm if t.get("historic") == "bridge"])
    ruins = [g for t, g in osm if (t.get("historic") == "ruins" and "building" in t or t.get("building") == "ruins") and g.area]
    buildings = [g for g in buildings if g in ruins or not g.buffer(-0.8).is_empty]  # no garden walls
    monuments = [g for g in buildings if any(map(g.contains, marked))]
    stone_built = ruins + monuments + [g for g in buildings if g.intersects(old_bridges) and g not in shops]  # red roofs would be wrong
    # wide old fortifications that are mostly grass: not built up
    if place.get("ramparts"):  # some mapped huts are gone or newer than the LiDAR
        buildings = [g for g in buildings if ((dsm - dtm)[burn([g], coarse=True)] > 1.5).mean() > 0.7]
    woods, bumpy = covered([g for t, g in osm if land_colour(t) == "wood" and g.area]), is_rough(dsm, n)
    buildings = [g for g in buildings if woods(g) < g.area / 2 or bumpy[burn([g], coarse=True)].mean() < 0.8]  # hidden by the trees
    stone = [g for g in stone if g.buffer(-4).is_empty or ((dsm - dtm)[burn([g], coarse=True)] > 2.5).mean() > 0.4]
    land = sorted(((land_colour(t), g) for t, g in osm if g.area and "building" not in t and land_colour(t)),
                  key=lambda c: (c[0] in ("pitch", "court"), -c[1].area))
    land += [(kind, Polygon(o)) for kind, o in place.get("areas", [])]
    pitches = [g for c, g in land if c in ("pitch", "court")]
    lakes = [g for t, g in osm if (t.get("natural") == "water" or t.get("leisure") == "swimming_pool") and g.area]
    lakes += [Polygon(g.coords) for t, g in osm  # ponds that are also tagged as the wall or fence around them
              if t.get("natural") == "water" and g.geom_type == "LineString" and g.is_ring]
    lakes += [g.buffer({"stream": 2}.get(t["waterway"], 4)) for t, g in osm  # typical widths, OSM rarely has them
              if t.get("waterway") in ("river", "canal", "stream") and t.get("tunnel", "no") == "no" and not g.area]
    on_ground = [(t, g) for t, g in osm if t.get("tunnel", "no") in ("no", "building_passage")]
    # squares are areas already, everything else is a centre line
    roads = [(colour, [g if g.area else g.buffer(width / 2) for t, g in on_ground if t.get("highway") == kind])
             for kind, (colour, width) in ROADS.items()]
    all_roads = [g for _, geoms in roads for g in geoms]
    paths = [g.buffer(1.3 if place.get("stairs") and t.get("highway") == "steps" and "name" in t else 0.5) for t, g in on_ground if not g.area and t.get("highway") in ("footway", "path", "steps", "cycleway")]
    rails = [g.buffer(0.8) for t, g in on_ground if t.get("railway") in ("rail", "narrow_gauge")]

    # without point classes: tall + not built = vegetation. Then CartoHD's noise filter
    height = dsm - dtm
    tidal = np.zeros(coarse_shape, bool)
    if water_level is not None:
        if "ept" in source:  # waves and boats that look like islands
            lab, _ = label(dtm >= water_level)
            tiny = (np.bincount(lab.ravel()) < place.get("islands", 0) * n * n)[lab] & (lab > 0)
            dtm = np.where(tiny, water_level - 0.5, dtm)
        lab, _ = label(dtm < high_tide)
        parts = np.bincount(lab[dtm < water_level])
        parts[0] = 0
        # the frame may cut the sea into several parts
        tidal = np.isin(lab, np.flatnonzero(parts > (0.03 if "ept" in source else 0.999) * parts.max()))
    if classified:
        green = trees & (height > 1)
    else:
        # smooth tall surfaces are ramps, unmapped roofs or boats, not trees
        rough = is_rough(dsm, n)
        free = (height > 1.5) & ~burn([g.buffer(3.5) for g in stone] + [g.buffer(1.5) for g in buildings + decks] + ruined, coarse=True)
        green = free & rough
        green |= free & binary_fill_holes(green)  # smooth treetops
        green |= free & (height > 5) & burn([g for t, g in osm if t.get("leisure") in ("park", "garden") and g.area], coarse=True)
        # no clearing around small buildings under trees
        for g in buildings:
            if g.area >= 150:
                continue
            x0, y0, x1, y1 = g.buffer(5).bounds  # only the pixels around it
            rows = slice(max(0, int((bounds[3] - y1) / cell)), max(0, int((bounds[3] - y0) / cell)))
            cols = slice(max(0, int((x0 - bounds[0]) / cell)), max(0, int((x1 - bounds[0]) / cell)))
            part = green[rows, cols]
            if not part.size:
                continue
            window = from_origin(bounds[0] + cols.start * cell, bounds[3] - rows.start * cell, cell, cell)
            ring, near, itself = (rasterize([a], out_shape=part.shape, transform=window).astype(bool)
                                  for a in (g.buffer(4).difference(g.buffer(1.5)), g.buffer(2), g))
            if part[ring].any() and part[ring].mean() > 0.5:
                part |= near & ~itself & (height[rows, cols] > 1.5)
        green &= ~tidal | ((dtm > high_tide - 1) & (height > 4) if tidal.any() and "ept" not in source else False)  # trees over the shore
    if "modelled" in source:
        green = (read(os.path.join(out, "canopy.tif")) > 2) & ~burn([g.buffer(1) for g in buildings + stone + decks], coarse=True)
    boats, pontoons, cars = [], [], []
    basins = burn([Polygon(o) for _, o in place.get("basins", [])], coarse=True)
    solid = burn([g.buffer(1) for g in stone + buildings + decks], coarse=True)
    piers = [(t, g) for t, g in osm if t.get("man_made") in ("pier", "breakwater")]
    if place.get("boats"):
        fixed = burn([g.buffer(2) for t, g in piers if t.get("floating") != "yes" and not g.area]
                     + [g.buffer(3) for g in stone + buildings] + [g.buffer(12) for g in decks]
                     + [g.buffer(2) for t, g in osm if t.get("highway") in ROADS and not g.area], coarse=True)
        fixed |= burn([box(*b) for b in place.get("not_boats", [])], coarse=True)
        boats = find_boats(height, (tidal | basins) & (dtm < high_tide) & ~fixed & ~green, bounds, cell)
        for outline in place.get("boatyards", []):
            boats += [(m, a, 8.5, 2.9, False) for m, a in pack(Polygon(outline), height, ~solid, bounds, cell, 8.5, 2.9, 1.2, 9)]
            green &= ~burn([Polygon(outline).buffer(2)], coarse=True)
        pontoons = [find_pontoon(g, height, bounds, cell) for t, g in piers if t.get("floating") == "yes" and not g.area]
        pontoons = [g for g in pontoons if g]
        assert boats, "no boats found"
    boats = [boat_parts(*b, HULLS[i % len(HULLS)]) for i, b in enumerate(boats)]
    if place.get("cars"):
        parks = [g for t, g in osm if t.get("amenity") == "parking" and "building" not in t and g.area]
        m_parks = burn(parks, coarse=True)
        green &= ~m_parks | (height > 3)  # vans
        dry = ~((tidal | basins) & (dtm < 3.5 if basins.any() else tidal))
        for g in parks:
            cars += pack(g, height, dry & ~solid & ~green, bounds, cell, 4.4, 1.9, 0.7, 3)
        assert cars, "no cars found"
    print(len(boats), "boats,", len(pontoons), "pontoons,", len(cars), "cars")
    forts = burn([g for t, g in osm if is_fort(t) and g.area], coarse=True) & (height > 1.5)
    green &= ~forts
    green &= ~burn(pitches, coarse=True)  # goalposts and floodlight rigs, not trees
    raw, clean = os.path.join(out, "vegetation_raw.tif"), os.path.join(out, "vegetation.tif")
    write(raw, green.astype("uint8"), bounds, cell, nodata=0)
    sequential_buffer_tiff(raw, clean, [-n, n])
    # rounded crowns instead of the square pixels of the LiDAR
    vegetation = gaussian_filter(upsample(read(clean) == 1, f), 0.7 * PX) > 0.45
    m_hedge = np.zeros(fine_shape, bool)
    if "ground" in place:  # open country, where hedges, banks and fences divide the land
        yards = [g.buffer(3) for t, g in osm if t.get("landuse") in ("farmyard", "residential") and g.area]
        clear = burn([g.buffer(4) for g in stone + buildings + decks] + all_roads + yards)
        clear |= burn([box(*b) for b in place.get("not_hedges", [])])
        m_hedge = (gaussian_filter(upsample(find_hedges(dsm, dtm), f), 0.5 * PX) > 0.35) & ~clear
        m_hedge &= distance_transform_edt(~vegetation) > PX  # then without the spurs that stick out of the trees
        lab, _ = label(m_hedge, np.ones((3, 3)))
        long = [False] + [np.hypot(r.stop - r.start, c.stop - c.start) >= 9 * PX for r, c in find_objects(lab)]
        m_hedge = np.array(long)[lab]
        lab, _ = label(height > 0.25, np.ones((3, 3)))  # lone bumps in the fields: tussocks, animals or noise
        small = (np.bincount(lab.ravel()) <= 6)[lab] & (lab > 0) & ~burn(yards, coarse=True)
        dsm = np.where(binary_dilation(small) & (height < 1.5), dtm, dsm)

    m_building = burn(buildings)
    stages = [g for t, g in piers if 0 < g.area < 500]  # small landing stages float: the LiDAR caught them moving
    # bridges are wider than their OSM line: add what lies beside it at the same height, with a clean edge
    m_deck, deck, top = burn(decks), burn(decks, coarse=True), dsm
    if (deck & (height > 2)).any():
        i, j = distance_transform_edt(~(deck & (height > 2)), return_distances=False, return_indices=True)
        beside = burn([g.buffer(6) for g in decks if g not in stages], coarse=True) & (height > 2) & (np.abs(dsm - dsm[i, j]) < 1.5)
        deck |= beside & ~green & ~burn([g.buffer(1) for g in buildings + stone], coarse=True)
        lab, _ = label(~deck)
        holes = (np.bincount(lab.ravel()) * cell**2 < 80)[lab] & ~deck  # lorries that stood on the bridge
        deck |= holes & (height > 2) & ~green & ~burn([g.buffer(1) for g in buildings + stone], coarse=True)
        m_deck |= (gaussian_filter(upsample(deck, f), PX) > 0.5) & ~vegetation & ~m_building
        top = median_filter(dsm[i, j], 2 * round(2 / cell) + 1)  # without cars, lamps and railings
    # OSM outlines can be 2 or 3 m off. Walls and castles follow the LiDAR, or its walls would stand beside the outline
    walls = burn([g.buffer(3.5) for g in stone], coarse=True) & (height > 2.5) | forts
    m_stone = burn(stone) | ((upsample(walls, f) > 0.5) & ~vegetation & ~m_building & ~m_deck)

    # height: LiDAR surface, with walls cut vertically at the footprints
    if cell <= 0.5:  # single cells where the laser slipped through a roof or a bush
        dsm = fill_pits(dsm, np.ones(dsm.shape, bool), 3)
    dsm = fill_pits(dsm, burn([g.buffer(cell) for g in stone + buildings], coarse=True), 2 * n + 1)
    z = upsample(dsm, f)
    ground = upsample(dtm, f)
    skirt = burn([g.buffer(1.5) for g in stone + buildings])
    skirt |= burn([g.buffer(3.5) for g in stone + buildings]) & (upsample(height, f) > 1)  # what sticks out of the outlines
    skirt |= (distance_transform_edt(~m_deck) < 4 * PX) & (upsample(height, f) > 1) & ~m_building & ~m_stone
    skirt &= ~vegetation & ~m_deck
    z[skirt] = ground[skirt]
    # treetop pixels that the noise filter took off the edge of the trees
    fringe = (distance_transform_edt(~vegetation) < 3 * PX) & ~vegetation & ~m_building & ~m_stone & ~m_deck & (upsample(height, f) > 0.7)
    # lower towards the trees: cutting it off at some distance would leave a round step
    z[fringe] = np.minimum(z, ground + 0.7 + (distance_transform_edt(~vegetation) / PX) ** 1.5)[fringe]
    m_roads = burn(all_roads)
    parked = m_roads & ~vegetation & ~m_deck & (upsample(height, f) < 3)  # clear cars and signs off the roads
    # and level across: on slopes their edges would look torn
    share = np.maximum(gaussian_filter(parked.astype("float32"), 1.5 * PX), 1e-3)
    z[parked] = (gaussian_filter(np.where(parked, ground, 0), 1.5 * PX) / share)[parked]
    m_pitch = burn(pitches)
    z[m_pitch] = ground[m_pitch]
    z[m_deck] = flat_top(top, deck & (height > 2), f)[m_deck]
    low = m_deck & (upsample(distance_transform_edt(~(deck & (height > 2))) * cell, f) > 6)  # little bridges, far from any high one
    z[low] = ground[low] + 0.6
    for g in stages:
        at, inside = stamp(g)
        z[at][inside] = np.median(z[at][inside]) if inside.any() else 0
    for mask, geoms in ((m_building, buildings), (m_stone, stone)):
        z[mask] = flat_top(dsm, (burn(geoms, coarse=True) & (height > 2)) | (walls if geoms is stone else False), f)[mask]
    if place.get("walls") or ruined:
        above = upsample(height, f)
        lines = []
        if place.get("walls"):  # city walls mapped as lines, except where trees hide them
            kinds = ("city_wall", "wall") if place["walls"] == "all" else ("city_wall",)
            lines = [g.buffer(3 if place["walls"] not in (True, "all") else 1.5) for t, g in osm if t.get("barrier") in kinds and not g.area]
            assert lines, "no city walls found"
        m_wall = (above > 0.7) & ((burn(lines) & (above < (place["walls"] if place.get("walls") not in (None, True, "all") else 6))) | burn(ruined)) & ~m_building & ~m_deck & ~m_roads
        z[m_wall] = (ground + above)[m_wall]
        vegetation &= ~m_wall
        m_stone |= m_wall
    z_tidal = upsample(tidal, f) > 0.5
    water = np.zeros(fine_shape, bool)
    if water_level is not None:
        water = z_tidal & (ground < water_level) & ~m_deck
        if "modelled" in source:  # the shrine stands in the sea
            water &= ~m_building
        z[water] = water_level
    lakes = burn(lakes) & ~z_tidal
    for level, outline in place.get("basins", []):
        inside = burn([Polygon(outline)])
        if water_level is not None and level < high_tide:  # a river: rise gently from the sea, without a step
            level = water_level + (level - water_level) * np.minimum(distance_transform_edt(~(water & ~inside)) / PX / 15, 1)
        lakes |= inside & (ground < level)
    lakes &= ~m_deck & ~m_building & ~water
    if lakes.any():
        # LiDAR gets few echoes from water and leaves bumps: smooth it along the river
        weight = gaussian_filter(lakes.astype("float32"), 20 * PX, truncate=2)
        z[lakes] = (gaussian_filter(np.where(lakes, ground, 0), 20 * PX, truncate=2) / np.maximum(weight, 1e-6))[lakes]
        water |= lakes
    vegetation &= ~water
    if boats:
        hulls = [parts[0][0] for parts in boats]
        # the terrain model has bumps under what floats, which would be drawn as sandbanks
        if water_level is not None:
            afloat = unary_union([g.buffer(6) for g in pontoons + hulls]).buffer(25).buffer(-25)
            sea = burn([afloat]) & z_tidal & (ground < water_level + 1.2) & ~m_deck & ~water
            water |= sea
            z[sea] = water_level
        vegetation &= ~burn(hulls)
        floor = np.where(water, z, ground)
        around = burn([h.buffer(5) for h in hulls]) & (z_tidal | water) & ~m_deck & ~m_stone & ~m_building & ~vegetation
        z[around] = floor[around]
        m_pontoon = burn(pontoons) | (burn([g for t, g in piers if g.area]) & lakes)
        z[m_pontoon] = floor[m_pontoon] + 0.5
        for parts in boats:
            at, m = stamp(parts[0][0])
            level = np.median(floor[at][m]) if m.any() else 0
            for g, _, h in parts:
                at, m = stamp(g)
                z[at][m] = level + h
    if cars:
        cleared = burn(parks) & ~vegetation & ~m_building & ~m_stone & ~m_deck & (upsample(height, f) < 3)
        z[cleared] = ground[cleared]

    rng = np.random.default_rng(1)
    if place.get("ramparts"):  # the walls of a ruined castle, from the terrain model: trees hide them in the surface
        site = burn([g.buffer(6) for t, g in osm if t.get("castle_type") and g.area])
        gy, gx = np.gradient(gaussian_filter(ground, 0.15 * PX), 1 / PX)
        lab, _ = label(site & (np.hypot(gx, gy) > 1.15) & (ground > place["ramparts"]))
        big = np.bincount(lab.ravel()) > 25 * PX ** 2
        big[0] = False
        from_wall = distance_transform_edt(~big[lab]) / PX
        ramparts = (from_wall < 0.9) & ~m_building
        vegetation &= from_wall > 2.5
        clear = site & ~vegetation & ~m_building  # tufts and signs
        z[clear] = ground[clear]
        stone_light, stone_out, joints = masonry(ramparts, rng)
        z[ramparts] += np.where(joints, -0.15, stone_out)
    if "modelled" in source:  # lumps of the estimated canopy that are too low or small to be trees
        bare = ~(vegetation | m_building | m_deck | m_stone | water)
        z[bare] = ground[bare]
    # single trees: the treetops of the smoothed canopy, and what slopes up to them
    crowns = vegetation & ~m_building & ~m_stone & ~m_deck
    canopy = np.where(crowns, np.maximum(gaussian_filter(z, 0.4 * PX) - ground, 0), 0)
    summits, numbers = np.unique(climb(gaussian_filter(canopy, 0.9 * PX))[vegetation], return_inverse=True)
    tree = np.full(fine_shape, -1, "int32")
    tree[vegetation] = numbers
    n_trees = len(summits)
    print(n_trees, "trees")

    # the trees themselves are models: below them only a soft, dark understorey without holes
    trees_out = plant(tree, summits, canopy, ground, rng)
    if place.get("ramparts"):  # crowns end where the walls begin
        room = from_wall[np.clip(fine_shape[0] - 1 - (trees_out[:, 1] * PX).astype(int), 0, None), np.clip((trees_out[:, 0] * PX).astype(int), 0, fine_shape[1] - 1)] - 0.8
        trees_out[:, 4] = np.minimum(trees_out[:, 4], room)
        trees_out = trees_out[trees_out[:, 4] > 0.8]
    share = np.maximum(gaussian_filter(crowns.astype("float32"), 1.5 * PX), 1e-3)
    under = 0.6 * gaussian_filter(np.where(crowns, canopy, 0), 1.5 * PX) / share * np.minimum(share * 1.3, 1)
    z[crowns] = (ground + under)[crowns]

    surface, roofs, walls = upsample(dsm, f), np.empty((0, 3, 3)), np.empty((0, 3, 3))
    m_solid = np.zeros(fine_shape, bool)
    if place.get("models"):
        roofs, walls, outline = read_models(place["models"], out, bounds)
        m_solid = burn([outline]) & ~m_deck
        # what the models lack: thin rims are only outlines that differ, wider parts keep their LiDAR roof
        rest = m_building & ~m_deck & ~m_solid
        wide = rest & (distance_transform_edt(~(distance_transform_edt(rest) > 1.2 * PX)) < 1.8 * PX)
        off = m_solid | (rest & ~wide)
        z[off] = ground[off]
        m_building = (m_building & ~off) | m_solid
        # dormers and chimneys: the LiDAR just below the model, so that only what is higher pokes through
        inner = distance_transform_edt(m_solid) > 0.9 * PX
        z[inner] = np.maximum(surface[inner] - 0.45, ground[inner])
    # small courtyards and slits between houses would be black wells: never deeper than 4 m below the roofs around them
    lab, _ = label(~m_building)
    small = (np.bincount(lab.ravel()) < 250 * PX ** 2)[lab]
    slits = distance_transform_edt(distance_transform_edt(~m_building) < 2.5 * PX) > 2.5 * PX
    lab, _ = label(~m_building & ~slits)  # also the courtyards that a slit joins to the street
    small |= (np.bincount(lab.ravel()) < 250 * PX ** 2)[lab] & (lab > 0)
    wells = (small | slits) & ~(m_building | m_roads | m_deck | m_stone | water | vegetation)
    near = np.maximum(gaussian_filter(m_building.astype("float32"), 3 * PX), 1e-3)
    level = gaussian_filter(np.where(m_building, surface, 0), 3 * PX) / near
    z[wells] = np.maximum(ground, np.minimum(np.maximum(surface, level - 4), level))[wells]
    own = m_building & ~m_solid  # the same for narrow shafts inside an outline
    closed = minimum_filter(maximum_filter(z, 6 * PX + 1), 6 * PX + 1)
    z[own] = np.maximum(z, closed - 4)[own]
    if place.get("models"):
        m_building |= wells & (upsample(height, f) > 2.5)
        wells &= ~m_building
    holes, count = label(m_building & ~m_solid & (surface > ground + 3) & (z < ground + 1.5))
    for k in np.flatnonzero(np.bincount(holes.ravel())[1:] > 4 * PX ** 2):
        rows, cols = find_objects(holes)[k]
        print(f"CHECK: hole in a roof at {cols.start / PX:.0f}, {(fine_shape[0] - rows.start) / PX:.0f}")

    if "ground" in place:  # streams under trees would be black: lift them almost to the treetops
        z[water] += gaussian_filter(canopy, 3 * PX)[water]
    m_hedge &= ~water & ~vegetation & ~m_building & ~m_stone & ~m_deck
    z[m_hedge] = (ground + np.maximum(upsample(height, f), 0.5))[m_hedge]  # at least 0.5 m, to cast a little shadow

    sheep_parts = []
    if place.get("sheep"):
        room = distance_transform_edt(~(vegetation | m_hedge | water | m_roads | m_building | m_stone | m_deck)) / PX
        for count, outline in place["sheep"]:
            field, flock = Polygon(outline), []
            x0, y0, x1, y1 = field.bounds
            centres = [c for c in rng.uniform((x0, y0), (x1, y1), (200, 2)) if field.buffer(-15).contains(Point(c))][:3]
            for _ in range(20000):
                if len(flock) == count:
                    break
                at = centres[rng.integers(3)] + rng.normal(0, 16, 2) if rng.random() < 0.75 else rng.uniform((x0, y0), (x1, y1))
                if field.contains(Point(at)) and room[int((bounds[3] - at[1]) * PX), int((at[0] - bounds[0]) * PX)] > 5 and all(
                        np.hypot(*(at - other)) > 4.5 for other in flock):
                    flock.append(at)
            assert len(flock) == count, "no room for the sheep"
            for at in flock:
                angle = rng.normal(0.6, 0.9)  # most of them face the same way
                axis = np.array([np.cos(angle), np.sin(angle)])
                body = unary_union([Point(at + d * axis).buffer(1.05) for d in (-0.8, 0, 0.8)])
                sheep_parts.append((body, Point(at + 2.1 * axis).buffer(0.6)))
        for i, h in ((1, 1.0), (0, 1.7)):
            m = burn([parts[i] for parts in sheep_parts])
            z[m] = ground[m] + h

    # water: a faint ripple along the banks, away from the boats
    open_water = water.copy()
    if boats:
        open_water &= ~burn(pontoons + [parts[0][0] for parts in boats])
    if open_water.any():
        z[open_water] += 0.1 * flow_ripples(open_water, water | m_deck, rng)

    # contours: constant line width, from CartoHD's smoothed DTM; every fifth is bolder
    write(os.path.join(out, "dtm_filled.tif"), dtm, bounds, cell, nodata=-9999)
    smooth(os.path.join(out, "dtm_filled.tif"), os.path.join(out, "dtm_smoothed.tif"), 2 * n)
    with rasterio.open(os.path.join(out, "dtm_smoothed.tif")) as src:
        zs = src.read(1, out_shape=fine_shape, resampling=Resampling.cubic_spline)
    gy, gx = np.gradient(zs, 1 / PX)
    slope = np.maximum(np.hypot(gx, gy), 0.02)
    step, pen = place.get("contours", 1), 4 / PX
    contour = ((np.abs(zs - step * np.round(zs / step)) / slope < 0.2 * pen) & (slope < step / pen)) | (
        np.abs(zs - 5 * step * np.round(zs / 5 / step)) / slope < 0.45 * pen)
    contour &= ~m_hedge & ~z_tidal & ~m_pitch & (slope < 3 * step / pen)  # cliffs would turn solid brown

    colour = np.empty((*fine_shape, 3), "uint8")
    COLOURS.update(place.get("colours", {}))

    def paint(mask, name):
        colour[mask] = [int(COLOURS[name][i:i + 2], 16) for i in (1, 3, 5)]

    paint(np.ones(fine_shape, bool), place.get("ground", "ground"))
    for kind, g in land:
        at, inside = stamp(g)
        colour[at][inside] = [int(COLOURS[kind][i:i + 2], 16) for i in (1, 3, 5)]
    if place.get("ramparts"):
        contour &= ~site
    if "steep" in place:  # ramparts and cliffs
        paint(gaussian_filter((slope > 1).astype("float32"), 0.5 * PX) > 0.5, place["steep"])
    paint(contour, "contour")
    paint(z_tidal, "sand")
    paint(water, "water")
    if water.any():  # deeper blue away from the shore, for looks: the depth is not measured
        off_shore = 1 - np.exp(-distance_transform_edt(water | m_deck) / PX / 18)  # bridges are no shore
        colour[water] = (colour[water] * (1 - off_shore[water, None] * (0.30, 0.17, 0.09))).astype("uint8")

    if place.get("surf"):  # broken lines of foam along the rocks, invented
        off_shore = distance_transform_edt(water | m_deck) / PX
        foam_rng = np.random.default_rng(5)

        def noise(metres):
            a = gaussian_filter(foam_rng.standard_normal(fine_shape).astype("float32"), metres * PX)
            return a / a.std()
        breakers = 0.4 + np.clip(1.1 * noise(2.5) + 0.5 * noise(0.5) + 0.5, 0, 3)
        second = (np.abs(off_shore - 4.2 - 0.9 * noise(3)) < 0.35 + 0.2 * noise(0.5)) & (noise(4) > 0.2)
        for foam, strength in ((off_shore < breakers, 0.85), (second, 0.45)):
            foam = gaussian_filter((foam & water).astype("float32"), 0.12 * PX)[water, None] * strength
            colour[water] = (colour[water] * (1 - foam) + 255 * foam).astype("uint8")

    if place.get("petals"):  # fallen blossom that drifts on the water in rafts, thickest along the banks, invented
        petal_rng = np.random.default_rng(7)
        flecks = [gaussian_filter(petal_rng.standard_normal(fine_shape).astype("float32"), s * PX) for s in (5, 0.8, 0.14)]
        rafts, swirls, single = (a / a.std() for a in flecks)
        near = 1.5 * np.exp(-distance_transform_edt(water) / PX / 7)
        shown = np.clip((rafts + 0.7 * swirls + 0.6 * single + near - 1.75) * 1.5, 0, 0.85)[water, None]
        colour[water] = (colour[water] * (1 - shown) + np.array((252, 208, 220)) * shown).astype("uint8")

    m_paths, m_rails, m_casing = burn(paths), burn(rails), burn([g.buffer(CASING) for g in all_roads])
    m_paths &= ~z_tidal & ~burn(stages)  # routes over the sand
    m_kinds = [(burn(geoms), kind) for kind, geoms in roads]

    def paint_transport(where):
        paint(m_paths & where, "path")
        paint(m_casing & where, "casing")
        for mask, kind in m_kinds:
            paint(mask & where, kind)
        paint(m_rails & where, "rail")

    paint_transport(~water)
    paint(m_hedge, "hedge")
    paint(vegetation, "vegetation")
    # each tree its own green: lighter or darker, warmer or cooler
    light, warm = rng.uniform(-0.17, 0.17, n_trees), rng.uniform(-0.12, 0.12, n_trees)
    def rgb(name):
        return np.array([int(COLOURS[name][i:i + 2], 16) for i in (1, 3, 5)])
    leaves = rgb("vegetation") * np.stack([1 + light + warm, 1 + light, 1 + light - warm], 1)
    colour[vegetation] = np.clip(colour[vegetation] * (0.72, 0.82, 0.72), 0, 255).astype("uint8")  # dark below the trees
    if "blossom" in place:  # cherry trees: a share of the small trees in parks, invented
        park = burn([g for t, g in osm if (t.get("leisure") in ("park", "garden") or t.get("castle_type") or t.get("landuse") == "religious") and g.area]).ravel()[summits]
        pink = park & (canopy.ravel()[summits] < place.get("blossom_height", 16 if place.get("ramparts") else 9)) & (rng.random(n_trees) < place["blossom"])
        if place.get("blossom_bank"):  # most of the trees that lean over the water: distance (m)
            pink |= (distance_transform_edt(~water).ravel()[summits] < place["blossom_bank"] * PX) & (rng.random(n_trees) < 0.85)
        leaves[pink] = rgb("blossom") * (1 + 0.6 * light[pink, None])
    if "autumn" in place:  # groups of maples and oaks between the evergreens, invented
        patch = gaussian_filter(rng.standard_normal(fine_shape).astype("float32"), 9 * PX).ravel()[summits]
        order = np.argsort(np.argsort(patch / patch.std() + rng.normal(0, 0.8, n_trees))) / n_trees / place["autumn"]
        for k, value in enumerate(("#d23a2a", "#e8622c", "#f0922f", "#f5bd3c", "#c9b23f")):
            some = (order >= k / 5) & (order < (k + 1) / 5)
            leaves[some] = np.array([int(value[j:j + 2], 16) for j in (1, 3, 5)]) * (1 + 0.6 * light[some, None])
        colour[vegetation] = np.clip(leaves[tree[vegetation]] * 0.55, 0, 255).astype("uint8")
    paint(m_deck, "deck")
    paint_transport(m_deck)  # again, for what runs over the bridges
    paint(wells, "yard")
    paint(m_building, "building")
    paint(m_building & burn(stone_built), "stone")
    if "shrine" in COLOURS:  # roofs of cypress bark, and vermilion verandas on stilts around them
        shrines = [g for t, g in osm if is_shrine(t) and g.area]
        paint(m_building & burn(shrines), "shrine")
        stage = burn([g for t, g in osm if t.get("man_made") == "pier" and t.get("area") == "yes"])
        veranda = burn([g.buffer(1.3, join_style="mitre") for g in shrines]) & water & ~m_building
        paint(veranda, "veranda")
        paint(stage & ~m_building, "stage")
        z[(veranda | stage) & ~m_building] = 2.2
        water &= ~(veranda | stage)
        for east, north, _ in place.get("platforms", []):  # planks along the longer side
            g = next(g for g in buildings if g.contains(Point(bounds[0] + east, bounds[1] + north)))
            m = burn([g])
            i, j = np.nonzero(m)
            a, b, c = (np.array(p) for p in g.minimum_rotated_rectangle.exterior.coords[:3])
            across = (c - b if np.linalg.norm(b - a) > np.linalg.norm(c - b) else b - a)
            across /= np.linalg.norm(across)
            plank = ((bounds[0] + j / PX) * across[0] + (bounds[3] - i / PX) * across[1]) / 0.7
            shade = np.random.default_rng(5).uniform(0.88, 1.08, 1000)[np.floor(plank).astype(int) % 1000] * np.where(plank % 1 < 0.14, 0.7, 1)
            colour[m] = np.clip(np.array(rgb("stage")) * shade[:, None], 0, 255).astype("uint8")
    if "modelled" in source:  # rows of tiles down the slope, or layers of bark across it
        for g in buildings:
            at, m = stamp(g)
            if min(m.shape) < 2 or any(g.contains(Point(bounds[0] + p[0], bounds[1] + p[1])) for p in place.get("platforms", [])):
                continue
            a, b = (np.array(p) for p in g.minimum_rotated_rectangle.exterior.coords[:2])
            a = (b - a) / np.linalg.norm(b - a)
            south, east = np.gradient(z[at] * PX)
            i, j = np.indices(m.shape)
            along, across = (j * a[0] - i * a[1]) / PX, (j * a[1] + i * a[0]) / PX
            falls_along = np.abs(east * a[0] - south * a[1]) > np.abs(east * a[1] + south * a[0])
            bark = "shrine" in COLOURS and any(g.equals(s) for s in shrines)
            groove = m & m_building[at] & (np.hypot(south, east) > 0.2) & (np.where(falls_along != bark, across, along) % 0.95 < 0.3)
            z[at][groove] -= 0.03 if bark else 0.09
            colour[at][groove] = (colour[at][groove] * (0.93 if bark else 0.88)).astype("uint8")
    paint(m_stone, "stone")
    if "keep" in COLOURS:
        paint(m_stone & burn([g.buffer(1) for t, g in osm if t.get("building") == "castle"]), "keep")

    if place.get("ramparts"):
        paint(ramparts, "rampart")
        colour[ramparts] = np.clip(colour[ramparts] * (np.where(joints, 0.7, stone_light)[:, None]), 0, 255).astype("uint8")

    def paint_hex(g, value):
        at, cover = stamp(g, 5)
        rgb = np.array([int(value[j:j + 2], 16) for j in (1, 3, 5)])
        colour[at] = np.round(colour[at] + cover[..., None] * (rgb - colour[at].astype(float)))

    for x, y, base, angle in place.get("keep", []):  # a model stands here instead of the LiDAR
        a = np.array((np.cos(angle), np.sin(angle)))
        site = burn([block_at((x + bounds[0], y + bounds[1]), a, 38.5, 30.5)])
        z[site] = base
        paint(site, "stone")
    if boats:
        paint(m_pontoon, "pontoon")
    for parts in boats:
        for g, value, _ in parts:
            paint_hex(g, value)
    for i, (body, head) in enumerate(sheep_parts):
        paint_hex(head, "#3b342e")
        paint_hex(body, "#4a413a" if i == 7 else "#fffdf6")  # one black sheep
    assert np.isfinite(z).all() and z.min() >= min(dsm.min(), dtm.min()) - 1 and z.max() <= dsm.max() + 1, f"bad heights: {z.min()} to {z.max()}, LiDAR {dsm.min()} to {dsm.max()}"
    assert m_building.any() and vegetation.any(), "no buildings or no vegetation found"
    with open(os.path.join(out, "px.txt"), "w") as f:  # for render_map.py
        f.write(str(PX))
    with open(os.path.join(out, "look.json"), "w") as f:
        json.dump(place.get("look", {}), f)
    with rasterio.open(os.path.join(out, "height.tif"), "w", driver="GTiff", height=fine_shape[0], width=fine_shape[1],
                       count=1, dtype="float32", crs=source["crs"], transform=fine_tf) as dst:
        dst.write(z.astype("float32"), 1)
    Image.fromarray(colour).save(os.path.join(out, "colour.png"))
    Image.fromarray(open_water.astype("uint8") * 255).save(os.path.join(out, "water.png"))
    cars = [(x, y, ground[int((fine_shape[0] / PX - y) * PX), int(x * PX)], np.arctan2(a[1], a[0])) for (x, y), a in ((m - bounds[:2], a) for m, a in cars)]
    ferries = [(x - bounds[0], y - bounds[1], water_level, np.radians(90 - bearing), length, width) for x, y, bearing, length, width in place.get("moored", [])]
    if "cloud_sea" in place:  # the top of the clouds in the valley, invented: lowest along the ground above the second height
        level, summit = place["cloud_sea"]
        sea = ground[::PX, ::PX]  # 1 m cells
        away = np.clip((distance_transform_edt(sea < summit) - 12) / 90, 0, 1)
        rows, cols = np.mgrid[:sea.shape[0], :sea.shape[1]]
        puffs = np.zeros(sea.shape)
        for size, count, share in ((26, 260, 1), (11, 1500, 0.55), (5, 6000, 0.35)):
            bumps = np.zeros(sea.shape)
            for i, j, r in zip(rng.uniform(0, sea.shape[0], count), rng.uniform(0, sea.shape[1], count), size * rng.uniform(0.6, 1.3, count)):
                at = np.s_[max(0, int(i - r)):int(i + r) + 2, max(0, int(j - r)):int(j + r) + 2]
                bumps[at] = np.maximum(bumps[at], np.sqrt(np.maximum(r * r - (rows[at] - i) ** 2 - (cols[at] - j) ** 2, 0)))
            puffs += share * bumps
        sea = level + 26 * away ** 1.5 + puffs * (0.35 + 0.65 * away) - 16
    else:
        sea = np.zeros((0, 0))

    def scatter(groups, room, gap):
        """Invented things at random: how many, and the outline of where."""
        things = []
        for count, area in groups:
            before, area, (x0, y0, x1, y1) = len(things), Polygon(area), Polygon(area).bounds
            for _ in range(20000):
                x, y = rng.uniform((x0, y0), (x1, y1))
                i, j = int((fine_shape[0] / PX - y) * PX), int(x * PX)
                if len(things) - before < count and area.contains(Point(x, y)) and room[i, j] and all(np.hypot(x - b[0], y - b[1]) > gap for b in things):
                    things.append((x, y, z[i, j], rng.uniform(0, 2 * np.pi)))
            assert len(things) - before == count, f"room for only {len(things) - before} of {count}"
        return np.reshape(things, (-1, 4))
    rowboats = scatter([place["rowboats"]] if "rowboats" in place else [], distance_transform_edt(water) > 7 * PX, 12)
    free = distance_transform_edt(~(m_building | water | vegetation | m_stone)) > 1.8 * PX
    deer, visitors = scatter(place.get("deer", []), free, 3.5), scatter(place.get("visitors", []), free, 2.2)
    np.savez(os.path.join(out, "objects.npz"), torii=np.reshape(place.get("torii", []), (-1, 5)), pagodas=np.reshape(place.get("pagodas", []), (-1, 6)),
             rowboats=rowboats, deer=deer, visitors=visitors, halls=np.reshape(place.get("halls", []), (-1, 5)), cloud_sea=sea, trees=trees_out[:, :5], leaves=np.clip(leaves, 0, 255)[trees_out[:, 5].astype(int)],
             cars=np.reshape(cars, (-1, 4)), ferries=np.reshape(ferries, (-1, 6)), keep=np.reshape(place.get("keep", []), (-1, 4)),
             herons=np.reshape(place.get("herons", []), (-1, 5)), clouds=np.reshape(place.get("clouds", []), (-1, 5)), roofs=roofs, walls=walls, roof_colour=rgb("building"))
    print(f"{name}: {fine_shape[1]}x{fine_shape[0]} px, height {z.min():.1f} to {z.max():.1f} m, "
          f"buildings {m_building.mean():.1%}, vegetation {vegetation.mean():.1%}, water {water.mean():.1%}")


if __name__ == "__main__":
    main()
