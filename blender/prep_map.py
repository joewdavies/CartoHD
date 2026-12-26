"""CartoHD cartography from open LiDAR, written as two images for Blender:
height.tif (metres, float) and colour.png (flat map colours, no shading).
Run as: python prep_map.py conwy
Then render_map.py and layout.py. See readme.md.
"""
import glob
import json
import os
import subprocess
import sys
import zipfile

import numpy as np
import rasterio
import requests
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.features import rasterize, shapes
from rasterio.fill import fillnodata
from rasterio.transform import from_origin
from rasterio.windows import from_bounds
from scipy.ndimage import distance_transform_edt, gaussian_filter, label, uniform_filter, zoom
from shapely.geometry import LineString, Polygon, shape
from shapely.ops import polygonize, unary_union
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cartoHD import sequential_buffer_tiff, smooth

OSM_CREDIT = "Map data © OpenStreetMap contributors."
# cogs: national surface and terrain models, only the needed window is downloaded. OSM gives the buildings.
# otherwise: classified point clouds, where buildings and vegetation come from the LiDAR like in CartoHD.
SOURCES = {
    "wales": dict(crs=27700, cell=1, cogs={
        "dsm": "https://dmwproductionblob.blob.core.windows.net/cogs/lidar/wales_dsm_32bit_cog.tif",
        "dtm": "https://dmwproductionblob.blob.core.windows.net/cogs/lidar/wales_dtm_32bit_cog.tif"},
        credit="LiDAR: Welsh Government and Natural Resources Wales, via DataMapWales, Open Government Licence."),
    "luxembourg": dict(crs=2169, cell=0.5, cogs={
        "dsm": "https://download.data.public.lu/resources/bd-l-lidar2024-releve-3d-du-territoire-luxembourgeois/20241223-093912/MNS_Lidar2024.tif",
        "dtm": "https://download.data.public.lu/resources/bd-l-lidar2024-releve-3d-du-territoire-luxembourgeois/20241223-093912/MNT_Lidar2024.tif"},
        credit="LiDAR 2024: Administration du cadastre et de la topographie, Luxembourg (CC0)."),
    "switzerland": dict(crs=2056, cell=0.5, stac="https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swisssurface3d/items",
        credit="LiDAR: swissSURFACE3D, © swisstopo."),
    # the Spanish site asks for a human: download the tiles by hand into tmp/<place>/input
    "spain": dict(crs=25830, cell=0.5, credit="LiDAR: PNOA-LiDAR, CC-BY 4.0 scne.es."),
}

# bounds are xmin, ymin, xmax, ymax in whole metres, in the CRS of the source.
# Only by the sea: water is the height (m) of its surface when the LiDAR was flown, and high_tide the ground
# height below which land joined to it is tidal sand. Elsewhere water comes from OSM.
# basins: water that neither finds, as (highest water level, outline).
PLACES = {
    "conwy": dict(source="wales", title="Conwy", subtitle="Conwy County, Wales",
                  bounds=(277650, 377050, 278750, 378050), water=-2.25, high_tide=3.5),
    "caernarfon": dict(source="wales", title="Caernarfon", subtitle="Gwynedd, Wales",
                       bounds=(247300, 362200, 248400, 363200), water=-2.0, high_tide=2.5, basins=[
        (3.5, [(247780, 363130), (247840, 363192), (247960, 363192), (247960, 363130), (247800, 362975), (247725, 363005), (247722, 363040)]),
        (-1.5, [(247625, 362730), (247665, 362730), (247675, 362640), (247700, 362590), (247620, 362590)]),
        (0.6, [(247600, 362630), (247700, 362630), (247820, 362600), (247900, 362560), (248020, 362480), (248150, 362370),
               (248230, 362300), (248230, 362200), (248020, 362200), (248020, 362330), (247900, 362430),
               (247760, 362480), (247620, 362500)])]),
    "cardiff": dict(source="wales", title="Cardiff", subtitle="Caerdydd, Wales", bounds=(317600, 175950, 318700, 176950)),
    "luxembourg": dict(source="luxembourg", title="Luxembourg", subtitle="Lëtzebuerg", bounds=(76900, 74550, 78000, 75550)),
    "bern": dict(source="switzerland", title="Bern", subtitle="Old City, Switzerland",
                 bounds=(2600700, 1199100, 2601800, 1200100)),
    # Spanish tiles are named by their left and top edge in km: PNOA_<year>_<region>_306-4068_...
    "ronda": dict(source="spain", title="Ronda", subtitle="Andalucía, Spain",  # tiles 306-4068 and 306-4069
                  bounds=(306000, 4067600, 307000, 4068600)),
    "toledo": dict(source="spain", title="Toledo", subtitle="Castilla-La Mancha, Spain",  # tiles 412-4412 and 412-4413
                   bounds=(412000, 4411700, 413000, 4412700)),
}

PX = 4  # output pixels per metre

COLOURS = {
    "ground": "#f3efc9", "town": "#f1eadb", "field": "#e4e8b0", "grass": "#bfdc8c", "wood": "#a9cc78",
    "pitch": "#4f9a56", "court": "#d39b78", "play": "#ecd3a0", "parking": "#e3dfd8", "yard": "#ddd6c8", "rock": "#cfc5b4",
    "sand": "#ead9ae", "water": "#8fc1d6",
    "casing": "#a5977f", "primary": "#f6b758", "secondary": "#fbdc82", "minor": "#ffffff",
    "pedestrian": "#f3dccb", "path": "#c9ac7c", "rail": "#8d8781", "deck": "#d8d2c6",
    "contour": "#c08a4a", "vegetation": "#8dbb55", "building": "#ea6a45", "stone": "#cdb795",
}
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


def read_cog(url, path, bounds, cell):
    if not os.path.exists(path):
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"), rasterio.open("/vsicurl/" + url) as src:
            z = src.read(1, window=from_bounds(*bounds, src.transform)).astype("float32")
        if z.shape != grid(bounds, cell)[0] or (z < -1000).any():
            sys.exit("the LiDAR does not fully cover these bounds, choose another area")
        write(path, z, bounds, cell, nodata=-9999)
    return read(path)


def download_swiss(stac, folder, bounds, crs):
    w, s, e, n = Transformer.from_crs(crs, 4326, always_xy=True).transform_bounds(*bounds)
    r = requests.get(stac, params={"bbox": f"{w},{s},{e},{n}", "limit": 100}, timeout=60)
    r.raise_for_status()
    tiles = {}
    for item in sorted(r.json()["features"], key=lambda f: f["id"]):  # the id has the year: the newest wins
        km = item["id"].split("_")[-1]
        x, y = (int(v) * 1000 for v in km.split("-"))
        if x < bounds[2] and x + 1000 > bounds[0] and y < bounds[3] and y + 1000 > bounds[1]:
            tiles[km] = next(a["href"] for a in item["assets"].values() if a["href"].endswith(".las.zip"))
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
    if (dsm == -9999).mean() > 0.2:
        sys.exit("the LiDAR tiles do not cover these bounds")
    dtm = fillnodata(dtm, dtm != -9999, max_search_distance=400)
    dtm = np.where(dtm == -9999, dtm[dtm != -9999].min(), dtm)
    dsm = np.where(dsm == -9999, fillnodata(dsm, dsm != -9999, max_search_distance=20), dsm)
    dsm = np.where(dsm == -9999, dtm, dsm)
    return np.maximum(dsm, dtm), dtm, trees != -9999, building != -9999


def read_osm(bounds, out, crs):
    """OSM features as (tags, geometry in the given CRS)."""
    path = os.path.join(out, "osm_landcover.json")
    if not os.path.exists(path):
        w, s, e, n = Transformer.from_crs(crs, 4326, always_xy=True).transform_bounds(*bounds)
        box = f"({s},{w},{n},{e})"
        keys = ["building", "highway", "railway", "man_made", "historic", "natural", "barrier", "leisure", "landuse", "amenity"]
        query = "[out:json][timeout:50];(" + "".join(f'way["{k}"]{box};relation["{k}"]{box};' for k in keys) + ");out geom;"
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


def upsample(a, f):
    """Bilinear, keeping pixel areas aligned."""
    return zoom(a.astype("float32"), f, order=1, mode="nearest", grid_mode=True)


def flat_top(z, valid, f):
    """Give every pixel the height of the nearest valid one, so walls can be cut cleanly at a footprint."""
    i, j = distance_transform_edt(~valid, return_distances=False, return_indices=True)
    return upsample(z[i, j], f)


def main():
    name = sys.argv[1]
    place = PLACES[name]
    source, bounds = SOURCES[place["source"]], place["bounds"]
    water_level, high_tide = place.get("water"), place.get("high_tide")
    cell = source["cell"]
    n = round(1 / cell)  # LiDAR pixels per metre
    f = round(PX * cell)  # output pixels per LiDAR pixel
    out = os.path.join(HERE, "tmp", name)
    os.makedirs(out, exist_ok=True)
    classified = "cogs" not in source
    if classified:
        dsm, dtm, trees, building = read_points(source, out, bounds)
    else:
        dsm, dtm = (read_cog(source["cogs"][k], os.path.join(out, k + ".tif"), bounds, cell) for k in ("dsm", "dtm"))
    osm = [(t, g) for t, g in read_osm(bounds, out, source["crs"])
           if t.get("location") != "underground" and t.get("parking") != "underground"]
    coarse_shape, coarse_tf = grid(bounds, cell)
    fine_shape, fine_tf = grid(bounds, 1 / PX)

    def burn(geoms, coarse=False):
        geoms = [g for g in geoms if not g.is_empty]
        if not geoms:
            return np.zeros(coarse_shape if coarse else fine_shape, bool)
        return rasterize(geoms, out_shape=coarse_shape if coarse else fine_shape,
                         transform=coarse_tf if coarse else fine_tf).astype(bool)

    def is_stone(t):
        return (t.get("building") == "castle" or t.get("wall") == "castle_wall" or t.get("barrier") == "city_wall"
                or t.get("historic") == "city_gate" or t.get("tower:type") == "defensive")

    # widened a little: many walls are barely 1 LiDAR pixel thick
    stone = [g.buffer(0.4) for t, g in osm if is_stone(t) and g.area]
    buildings = [g for t, g in osm if "building" in t and t.get("man_made") != "bridge" and not is_stone(t) and g.area]
    if classified:
        # clean and vectorise the building points, like cartoHD.py
        raw, clean = os.path.join(out, "building_raw.tif"), os.path.join(out, "building_clean.tif")
        write(raw, building.astype("uint8"), bounds, cell, nodata=0)
        sequential_buffer_tiff(raw, clean, [n, -2 * n, n])
        mask = read(clean)
        outlines = [shape(g).simplify(0.7).buffer(0) for g, _ in shapes(mask, mask == 1, transform=coarse_tf)]
        buildings = [g.difference(unary_union([c for c in stone if c.intersects(g)])) for g in outlines if g.area > 8]
    decks = [g for t, g in osm if t.get("man_made") == "bridge" and g.area]
    decks += [g.buffer((ROADS.get(t.get("highway"), (None, 3))[1] / 2 + CASING), cap_style="flat") for t, g in osm
              if t.get("bridge", "no") != "no" and not g.area]
    # OSM also maps parts of bridges and castles as plain buildings: colour them like what they belong to
    castles = unary_union([g for t, g in osm if t.get("historic") == "castle" and g.area])
    all_decks = unary_union(decks)
    stone += [g for g in buildings if g.intersection(castles).area > g.area / 2]
    decks += [g for g in buildings if g.intersection(all_decks).area > g.area / 2]
    buildings = [g for g in buildings if g.intersection(castles.union(all_decks)).area <= g.area / 2]
    land = sorted(((land_colour(t), g) for t, g in osm if g.area and "building" not in t and land_colour(t)),
                  key=lambda c: (c[0] in ("pitch", "court"), -c[1].area))
    pitches = [g for c, g in land if c in ("pitch", "court")]
    lakes = [g for t, g in osm if (t.get("natural") == "water" or t.get("leisure") == "swimming_pool") and g.area]
    on_ground = [(t, g) for t, g in osm if t.get("tunnel", "no") in ("no", "building_passage")]
    # squares are areas already, everything else is a centre line
    roads = [(colour, [g if g.area else g.buffer(width / 2) for t, g in on_ground if t.get("highway") == kind])
             for kind, (colour, width) in ROADS.items()]
    all_roads = [g for _, geoms in roads for g in geoms]
    paths = [g.buffer(0.5) for t, g in on_ground if not g.area and t.get("highway") in ("footway", "path", "steps", "cycleway")]
    rails = [g.buffer(0.8) for t, g in on_ground if t.get("railway") in ("rail", "narrow_gauge")]

    # without point classes: tall + not built = vegetation. Then CartoHD's noise filter
    height = dsm - dtm
    tidal = np.zeros(coarse_shape, bool)
    if water_level is not None:
        lab, _ = label(dtm < high_tide)
        tidal = lab == np.bincount(lab[dtm < water_level]).argmax()
    if classified:
        green = trees & (height > 1)
    else:
        # smooth tall surfaces are ramps, unmapped roofs or boats, not trees
        rough = uniform_filter(np.abs(dsm - uniform_filter(dsm, 2 * n + 1)), 4 * n + 1) > 0.25
        green = (height > 1.5) & rough & ~burn([g.buffer(1.5) for g in stone + buildings + decks], coarse=True) & ~tidal
    green &= ~burn(pitches, coarse=True)  # goalposts and floodlight rigs, not trees
    raw, clean = os.path.join(out, "vegetation_raw.tif"), os.path.join(out, "vegetation.tif")
    write(raw, green.astype("uint8"), bounds, cell, nodata=0)
    sequential_buffer_tiff(raw, clean, [-n, n])
    vegetation = upsample(read(clean) == 1, f) > 0.5

    m_building, m_stone, m_deck = burn(buildings), burn(stone), burn(decks)

    # height: LiDAR surface, with walls cut vertically at the footprints
    z = upsample(dsm, f)
    ground = upsample(dtm, f)
    skirt = burn([g.buffer(1.5) for g in stone + buildings]) & ~vegetation & ~m_deck
    z[skirt] = ground[skirt]
    m_roads = burn(all_roads)
    parked = m_roads & ~vegetation & ~m_deck & (upsample(height, f) < 3)  # clear cars and signs off the roads
    z[parked] = ground[parked]
    m_pitch = burn(pitches)
    z[m_pitch] = ground[m_pitch]
    for mask, geoms in ((m_deck, decks), (m_building, buildings), (m_stone, stone)):
        z[mask] = flat_top(dsm, burn(geoms, coarse=True) & (height > 2), f)[mask]
    z_tidal = upsample(tidal, f) > 0.5
    water = np.zeros(fine_shape, bool)
    if water_level is not None:
        water = z_tidal & (ground < water_level) & ~m_deck
        z[water] = water_level
    lakes = burn(lakes) & ~z_tidal
    for level, outline in place.get("basins", []):
        lakes |= burn([Polygon(outline)]) & (ground < level)
    lakes &= ~m_deck & ~water
    if lakes.any():
        # LiDAR gets few echoes from water and leaves bumps: smooth it along the river
        weight = gaussian_filter(lakes.astype("float32"), 20 * PX, truncate=2)
        z[lakes] = (gaussian_filter(np.where(lakes, ground, 0), 20 * PX, truncate=2) / np.maximum(weight, 1e-6))[lakes]
        water |= lakes
    vegetation &= ~water

    # contours: constant line width, from CartoHD's smoothed DTM; every 5 m is bolder
    write(os.path.join(out, "dtm_filled.tif"), dtm, bounds, cell, nodata=-9999)
    smooth(os.path.join(out, "dtm_filled.tif"), os.path.join(out, "dtm_smoothed.tif"), 2 * n)
    with rasterio.open(os.path.join(out, "dtm_smoothed.tif")) as src:
        zs = src.read(1, out_shape=fine_shape, resampling=Resampling.cubic_spline)
    gy, gx = np.gradient(zs, 1 / PX)
    slope = np.maximum(np.hypot(gx, gy), 0.02)
    contour = ((np.abs(zs - np.round(zs)) / slope < 0.2) & (slope < 1)) | (np.abs(zs - 5 * np.round(zs / 5)) / slope < 0.45)
    contour &= ~z_tidal & ~m_pitch & (slope < 3)  # cliffs would turn solid brown

    colour = np.empty((*fine_shape, 3), "uint8")

    def paint(mask, name):
        colour[mask] = [int(COLOURS[name][i:i + 2], 16) for i in (1, 3, 5)]

    paint(np.ones(fine_shape, bool), "ground")
    for kind, g in land:
        paint(burn([g]), kind)
    paint(contour, "contour")
    paint(z_tidal, "sand")
    paint(water, "water")

    m_paths, m_rails, m_casing = burn(paths), burn(rails), burn([g.buffer(CASING) for g in all_roads])
    m_kinds = [(burn(geoms), kind) for kind, geoms in roads]

    def paint_transport(where):
        paint(m_paths & where, "path")
        paint(m_casing & where, "casing")
        for mask, kind in m_kinds:
            paint(mask & where, kind)
        paint(m_rails & where, "rail")

    paint_transport(~water)
    paint(vegetation, "vegetation")
    paint(m_deck, "deck")
    paint_transport(m_deck)  # again, for what runs over the bridges
    paint(m_building, "building")
    paint(m_stone, "stone")

    assert np.isfinite(z).all() and z.min() >= dsm.min() - 1 and z.max() <= dsm.max() + 1, "bad heights"
    assert m_building.any() and vegetation.any(), "no buildings or no vegetation found"
    with rasterio.open(os.path.join(out, "height.tif"), "w", driver="GTiff", height=fine_shape[0], width=fine_shape[1],
                       count=1, dtype="float32", crs=source["crs"], transform=fine_tf) as dst:
        dst.write(z.astype("float32"), 1)
    Image.fromarray(colour).save(os.path.join(out, "colour.png"))
    print(f"{name}: {fine_shape[1]}x{fine_shape[0]} px, height {z.min():.1f} to {z.max():.1f} m, "
          f"buildings {m_building.mean():.1%}, vegetation {vegetation.mean():.1%}, water {water.mean():.1%}")


if __name__ == "__main__":
    main()
