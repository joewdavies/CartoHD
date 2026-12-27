"""CartoHD cartography from open LiDAR, written as two images for Blender:
height.tif (metres, float) and colour.png (flat map colours, no shading).
Run as: python prep_map.py conwy
Then render_map.py and layout.py. See readme.md.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import zipfile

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
from rasterio.windows import from_bounds
from scipy.ndimage import (binary_closing, binary_dilation, binary_fill_holes, binary_opening, binary_propagation, correlate, distance_transform_edt, find_objects, gaussian_filter, grey_opening, label,
                           maximum_filter, minimum_filter, uniform_filter, zoom)
from scipy.signal import fftconvolve
from shapely import STRtree, contains_xy
from scipy.interpolate import LinearNDInterpolator
from shapely.geometry import LineString, MultiPoint, Polygon, box, shape, Point
from shapely.ops import polygonize, unary_union
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cartoHD import sequential_buffer_tiff, smooth

OSM_CREDIT = "Map data © OpenStreetMap contributors."
BUILDINGS_CREDIT = "Some buildings: Microsoft (ODbL), via Overture Maps."
# old releases are deleted after some weeks: take the newest from https://docs.overturemaps.org/release-calendar
OVERTURE = "https://overturemaps-extras-us-west-2.s3.amazonaws.com/tiles/2026-12-16.0/buildings.pmtiles"
# cogs: national surface and terrain models, only the needed window is downloaded. OSM gives the buildings.
# otherwise: classified point clouds, where buildings and vegetation come from the LiDAR like in CartoHD.
EA = "https://environment.data.gov.uk/spatialdata/{}/wcs?service=WCS&version=2.0.1&request=GetCoverage&format=image/tiff&CoverageId={}"
IGN = "https://data.geopf.fr/wms-r/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&STYLES=&CRS=EPSG:2154&FORMAT=image/geotiff&LAYERS=IGNF_LIDAR-HD_{}_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93"
SCOT = "https://srsp-open-data.s3.eu-west-2.amazonaws.com/lidar/phase-5/{}/27700/gridded/{}_50CM_{}_PHASE5.tif"
USGS = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public/{}/ept.json"
SOURCES = {
    "wales": dict(crs=27700, cell=1, cogs={
        "dsm": "https://dmwproductionblob.blob.core.windows.net/cogs/lidar/wales_dsm_32bit_cog.tif",
        "dtm": "https://dmwproductionblob.blob.core.windows.net/cogs/lidar/wales_dtm_32bit_cog.tif"},
        credit="LiDAR: Welsh Government and Natural Resources Wales, via DataMapWales, Open Government Licence."),
    # a web service instead of a file: it cuts out the area itself
    "england": dict(crs=27700, cell=1, cogs={
        "dsm": EA.format("lidar-composite-digital-surface-model-first-return-dsm-1m", "df4e3ec3-315e-48aa-aaaf-b5ae74d7b2bb__Lidar_Composite_Elevation_FZ_DSM_1m"),
        "dtm": EA.format("lidar-composite-digital-terrain-model-dtm-1m", "13787b9a-26a4-4775-8523-806d13af58fc__Lidar_Composite_Elevation_DTM_1m")},
        credit="LiDAR: © Environment Agency, Open Government Licence."),
    # 5 km tiles around Edinburgh, the other phases of the survey have the rest of the country
    "scotland": dict(crs=27700, cell=0.5, cogs={k: [SCOT.format(k, t, k.upper()) for t in ("NT27SW", "NT27SE")] for k in ("dsm", "dtm")},
        credit="LiDAR: © Crown copyright Scottish Government, SEPA and Scottish Water, Open Government Licence."),
    "france": dict(crs=2154, cell=0.5, cogs={"dsm": IGN.format("MNS"), "dtm": IGN.format("MNT")},
        credit="LiDAR HD: © IGN, Licence Ouverte 2.0."),
    # 1 km tiles, named after their lower-left corner
    "rhineland": dict(crs=25832, cell=1, cogs={
        "dsm": "https://geobasis-rlp.de/data/dom1/current/tif/dom1_32_{}_{}_1_rp_2025.tif",
        "dtm": "https://geobasis-rlp.de/data/dgm1/current/tif/dgm1_32_{}_{}_1_rp_2025.tif"},
        credit="LiDAR: © GeoBasis-DE / LVermGeoRP (2025), dl-de/by-2-0, www.lvermgeo.rlp.de [modified]."),
    # 500 m tiles inside one big zip, read without downloading all of it
    "florence": dict(crs=6707, cell=0.5, tile=500, cogs={
        "dsm": "https://datigis.comune.fi.it/grid/MDS_LIDAR_2023_ASCII.zip/32_{}_{}.ASC",
        "dtm": "https://datigis.comune.fi.it/grid/MDT_LIDAR_2023_ASCII.zip/32_{}_{}.ASC"},
        credit="LiDAR 2023: Comune di Firenze, CC-BY 4.0."),
    "luxembourg": dict(crs=2169, cell=0.5, cogs={
        "dsm": "https://download.data.public.lu/resources/bd-l-lidar2024-releve-3d-du-territoire-luxembourgeois/20241223-093912/MNS_Lidar2024.tif",
        "dtm": "https://download.data.public.lu/resources/bd-l-lidar2024-releve-3d-du-territoire-luxembourgeois/20241223-093912/MNT_Lidar2024.tif"},
        credit="LiDAR 2024: Administration du cadastre et de la topographie, Luxembourg (CC0)."),
    "switzerland": dict(crs=2056, cell=0.5, stac="https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swisssurface3d/items",
        credit="LiDAR: swissSURFACE3D, © swisstopo."),
    # the same as height maps: lighter for large areas, but without point classes
    "swiss_rasters": dict(crs=2056, cell=0.5, cogs={
        "dsm": "https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swisssurface3d-raster/items",
        "dtm": "https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissalti3d/items"},
        credit="LiDAR: swissSURFACE3D, swissALTI3D, © swisstopo."),
    # ept: point clouds of the USGS (https://usgs.entwine.io), without classes for buildings and trees: those are found as with cogs
    "puerto_rico": dict(crs=32161, cell=0.5, ept=USGS.format("USGS_LPC_PR_PRVI_E_2018"), credit="LiDAR 2018: USGS 3D Elevation Program."),
    "new_york": dict(crs=32118, cell=0.5, ept=USGS.format("NY_NewYorkCity"), credit="LiDAR: USGS 3D Elevation Program."),
    "san_francisco": dict(crs=32610, cell=0.5, ept=USGS.format("CA_SanFrancisco_1_B23"), credit="LiDAR 2023: USGS 3D Elevation Program."),
    # text files in zips, one of them for each sheet
    "hyogo": dict(crs=6673, cell=0.5, cogs={k: "https://japan-pointcloud.s3.ap-northeast-1.amazonaws.com/Hyogo/2022/01/LP/" + n + "/TXT/05/OE/28/05OE28.zip"
                                            for k, n in (("dsm", "DSM"), ("dtm", "DEM"))},
        credit="LiDAR 2021-2022: Hyogo Prefecture (CC BY 4.0)."),
    # the Spanish site asks for a human: download the tiles by hand into tmp/<place>/input
    "spain": dict(crs=25830, cell=0.5, credit="LiDAR: PNOA-LiDAR, CC-BY 4.0 scne.es."),
}

# bounds are xmin, ymin, xmax, ymax in whole metres, in the CRS of the source.
# Only by the sea: water is the height (m) of its surface when the LiDAR was flown, and high_tide the ground
# height below which land joined to it is tidal sand. Elsewhere water comes from OSM.
# boats: draw boat-sized objects on the water, the sand and in the boatyards as boats. cars: same in the car parks.
# Luxembourg has no cars to find: its surface model comes without them.
# not_boats: boxes with walls, embankments and riverside trees that look like boats to the LiDAR.
# labels: (text, metres east and north of the lower left corner to its middle, size in % of the map width).
# A point instead of an area also gets the (metres east, north) of its exact spot, for a line from the name to it.
# cranes: remove construction cranes from a classified point cloud.
# not_hedges: boxes. sheep: how many to scatter in each field, invented and drawn larger than life.
# ground: land colour where OSM maps nothing, such as "field" in farmland.
# px: output pixels per metre, less for a large area. contours: metres between two contours.
# walls: draw the lines of old city walls too, not only their outlines. For thick ones over 6 m: the height (m) of the highest.
# "all": also ordinary walls.
# terraces: boxes around buildings on a steep hill, whose courtyards the ground model cuts through.
# stone: a point inside each building to draw in stone like the city walls, such as monuments.
# look: light and relief for render_map.py. colours: other colours for this place. steep: colour of ramparts and cliffs.
# blossom: share of the small trees in parks to draw as cherry trees in flower, invented.
# tapered: glass towers that get narrower, as (x, y, height of the podium): the laser misses their sloping sides.
# ships: boxes to clear.
# areas: ground that OSM does not map, as (colour, outline).
# islands: smallest size (m²) of a real one in the sea, for point clouds with waves in them.
# basins: water that neither finds, as (highest water level, outline).
PLACES = {
    "conwy": dict(source="wales", title="Conwy", subtitle="Conwy County, Wales",
                  bounds=(277650, 377050, 278750, 378050), labels=[
        ("River Conwy", 715, 765, 3.6), ("Conwy Castle", 700, 350, 2.4), ("Suspension Bridge", 870, 550, 2.2),
        ("Town Walls", 250, 570, 2.2), ("The Quay", 655, 610, 2.2)], stone=[(278429, 377461)], water=-2.25, high_tide=3.5, boats=True, cars=True,
                  not_boats=[(278385, 377530, 278450, 377560), (278550, 377560, 278580, 377585), (278660, 377530, 278685, 377550), (278335, 377565, 278350, 377580), (278190, 377315, 278210, 377335), (278515, 377295, 278530, 377325), (278395, 377390, 278415, 377405), (278170, 377770, 278190, 377785)]),
    "caernarfon": dict(source="wales", title="Caernarfon", subtitle="Gwynedd, Wales",
                       bounds=(247300, 362200, 248400, 363200), labels=[
        ("Menai Strait", 190, 880, 3.8), ("Afon Seiont", 700, 245, 2.6), ("Caernarfon Castle", 500, 405, 2.4),
        ("Victoria Dock", 530, 905, 2.2), ("Y Maes", 640, 470, 2.2)], water=-2.0, high_tide=2.5, boats=True, cars=True,
                       not_boats=[(247705, 362980, 247720, 363030), (247695, 362820, 247705, 362840), (247615, 362570, 247660, 362645), (247915, 362395, 247965, 362435), (247965, 362355, 248000, 362385), (248010, 362320, 248065, 362360), (248065, 362200, 248090, 362290)],
                       boatyards=[[(247918, 362550), (247931, 362560), (247968, 362539), (247956, 362522)]], basins=[
        (4.1, [(247780, 363130), (247840, 363192), (247960, 363192), (247960, 363130), (247800, 362975), (247725, 363005), (247722, 363040)]),
        (-1.5, [(247625, 362730), (247665, 362730), (247675, 362640), (247700, 362590), (247620, 362590)]),
        (0.6, [(247600, 362630), (247700, 362630), (247820, 362600), (247900, 362560), (248020, 362480), (248150, 362370),
               (248230, 362300), (248230, 362200), (248020, 362200), (248020, 362330), (247900, 362430),
               (247760, 362480), (247620, 362500)])]),
    "cardiff": dict(source="wales", title="Cardiff", subtitle="Caerdydd, Wales", bounds=(317600, 175950, 318700, 176950), labels=[
        ("River Taff", 110, 650, 2.8), ("Bute Park", 300, 770, 2.6), ("Cardiff Castle", 510, 600, 2.4),
        ("Arms Park", 300, 335, 2.2), ("Principality Stadium", 375, 95, 2.4)], cars=True),
    "luxembourg": dict(source="luxembourg", title="Luxembourg", subtitle="Lëtzebuerg", bounds=(76900, 74550, 78000, 75550),
                       labels=[
        ("Alzette", 800, 850, 3), ("Pétrusse", 410, 215, 3), ("Bock", 860, 705, 2.4), ("Grund", 760, 400, 2.4),
        ("Place Guillaume II", 409, 545, 2.2), ("Palais Grand-Ducal", 610, 640, 2.2)]),
    "exeter": dict(source="england", title="Exeter", subtitle="Devon, England", bounds=(291550, 91900, 292650, 92900), cars=True, walls=True,
                   labels=[
        ("River Exe", 270, 72, 3.4), ("Exeter Cathedral", 540, 697, 2.4), ("The Quay", 500, 205, 2.2),
        ("Southernhay", 800, 660, 2.2), ("Princesshay", 655, 800, 2.2)]),
    "lyon": dict(source="france", title="Lyon", subtitle="Vieux Lyon, France", bounds=(841550, 6519050, 842650, 6520050), cars=True, labels=[
        ("Saône", 705, 690, 3.4), ("Fourvière", 125, 595, 2.4), ("Vieux Lyon", 500, 850, 2.4), ("Cathédrale Saint-Jean", 455, 570, 2.2),
        ("Place Bellecour", 865, 190, 2.4), ("Saint-Nizier", 960, 900, 2.2)]),
    "trier": dict(source="rhineland", title="Trier", subtitle="Rheinland-Pfalz, Germany", bounds=(328900, 5513300, 330550, 5514800), px=3,
                  cars=True, labels=[
        ("Mosel", 200, 850, 2.8), ("Römerbrücke", 160, 510, 2), ("Porta Nigra", 1400, 1205, 2), ("Trierer Dom", 1385, 965, 2),
        ("Hauptmarkt", 1190, 985, 1.9), ("Konstantinbasilika", 1350, 665, 1.9), ("Palastgarten", 1340, 430, 2),
        ("Kaiserthermen", 1215, 262, 2)]),
    # the LiDAR was flown at low tide: the water is raised to a middle tide, which fills the channels
    "mont-saint-michel": dict(source="france", title="Mont-Saint-Michel", subtitle="Normandy, France", bounds=(367400, 6846400, 368150, 6847080),
                              px=6, water=3.2, high_tide=6.5, walls=25, terraces=[(367680, 6846755, 367830, 6846870)], labels=[
        ("Baie du Mont-Saint-Michel", 545, 640, 2.8), ("Couesnon", 205, 225, 2.8), ("Abbaye", 365, 358, 2.6), ("Tour Gabriel", 188, 362, 1.9),
        ("Passerelle", 478, 130, 2)]),
    "san-juan": dict(source="puerto_rico", title="Old San Juan", subtitle="Puerto Rico", bounds=(232440, 269250, 234300, 270940),
                     water=0.8, high_tide=1.2, islands=400, ships=[(234170, 269520, 234245, 269775)], walls=True, steep="stone", labels=[
        ("Atlantic Ocean", 1230, 1440, 2.8), ("San Juan Bay", 300, 420, 2.8), ("El Morro", 250, 1470, 2.2), ("La Perla", 1140, 1195, 2),
        ("Castillo San Cristóbal", 1610, 1115, 1.9), ("La Fortaleza", 560, 560, 1.9), ("Catedral", 898, 735, 1.7)]),
    "manhattan": dict(source="new_york", title="Lower Manhattan", subtitle="New York City, USA", bounds=(298330, 59280, 299930, 60740),
                      water=0.3, high_tide=0.5, tapered=[(298886, 60668, 57)],
                      look=dict(exaggeration=0.6, sun_altitude=52), labels=[
        ("Hudson River", 112, 185, 2.4), ("East River", 1330, 230, 2.6), ("The Battery", 330, 225, 2.2), ("One World Trade Center", 500, 1345, 1.8),
        ("9/11 Memorial", 555, 1170, 1.8), ("Wall Street", 860, 660, 1.8), ("Pier 17", 1505, 392, 1.7)]),
    "alcatraz": dict(source="san_francisco", title="Alcatraz", subtitle="San Francisco Bay, USA", bounds=(550450, 4186458, 551080, 4187030),
                     px=6, water=0.3, high_tide=0.6, walls="all", steep="rock",
                     areas=[("pedestrian", [(550681, 4186807), (550688, 4186815), (550707, 4186822), (550712, 4186815), (550726, 4186801), (550735, 4186788), (550751, 4186755), (550746, 4186755), (550726, 4186749.5), (550721, 4186751)])],  # recreation yard
                     labels=[
        ("San Francisco Bay", 120, 90, 3), ("Main Prison", 337, 280, 2.2), ("Recreation Yard", 262, 330, 1.7), ("Lighthouse", 392, 215, 1.7),
        ("Dock", 535, 300, 1.9), ("Parade Ground", 462, 196, 1.7), ("Water Tower", 247, 410, 1.7)]),
    "himeji": dict(source="hyogo", title="Himeji", subtitle="Hyōgo, Japan", bounds=(32540, -129000, 33420, -128200), px=6, steep="stone", blossom=0.4,
                   look=dict(sun_colour=(1, 0.93, 0.8), sky=(0.72, 0.87, 1), sky_strength=0.55), colours={  # like an animated film
        "ground": "#f8f0d0", "town": "#f8efdb", "field": "#dbe99a", "grass": "#b4dc74", "wood": "#8fc862", "pitch": "#86c667", "court": "#e6b896",
        "play": "#f3dca6", "parking": "#ece6da", "yard": "#ece2cc", "rock": "#d6cbb4", "water": "#7ecfca", "casing": "#bba98a",
        "primary": "#f7cd84", "secondary": "#fbe3a8", "minor": "#fffaee", "pedestrian": "#f7e3cf", "path": "#d9bd8b", "contour": "#cfa26b", "deck": "#e4dac6",
        "vegetation": "#62ae52", "building": "#6d97b3", "stone": "#d3c6aa", "keep": "#fbf6ea", "blossom": "#f7b7c9"},
                   labels=[("Himeji Castle", 560, 240, 2.6), ("Sannomaru", 312, 70, 2), ("Kōko-en", 78, 165, 2), ("Museum of Art", 715, 268, 1.8),
                           ("Shirotopia Park", 545, 560, 2), ("Inner Moat", 175, 48, 1.8)]),
    "florence": dict(source="florence", title="Florence", subtitle="Tuscany, Italy", bounds=(680850, 4847850, 682500, 4849450), cars=True,
                     labels=[
        ("Arno", 1290, 535, 3.8), ("Duomo", 740, 1218, 2.4), ("Santa Maria Novella", 195, 1375, 1.7), ("San Lorenzo", 560, 1435, 1.7),
        ("Ponte Vecchio", 375, 775, 1.9), ("Palazzo Vecchio", 850, 808, 1.8), ("Santa Croce", 1185, 848, 1.9), ("Palazzo Pitti", 235, 440, 1.8),
        ("Giardino di Boboli", 225, 195, 2.2), ("Piazzale Michelangelo", 1465, 190, 1.7)]),
    "edinburgh": dict(source="scotland", title="Edinburgh", subtitle="Scotland",
                      bounds=(324800, 672300, 327800, 674850), px=2, contours=5, cars=True,
                      stone=[(326301, 674155), (325586, 673902), (326256, 674113)],  # Scott, Nelson and National monuments
                      labels=[
        ("Edinburgh Castle", 358, 1045, 1.8), ("St Giles' Cathedral", 985, 1222, 1.5), ("Princes Street Gardens", 340, 1467, 1.5),
        ("New Town", 385, 1800, 2.2), ("Calton Hill", 1475, 1975, 1.9), ("Holyrood Palace", 2333, 1690, 1.7),
        ("Salisbury Crags", 2225, 985, 2.1), ("Arthur's Seat", 2725, 480, 2.3), ("The Meadows", 1067, 350, 1.9)]),
    "gstaad": dict(source="swiss_rasters", title="Gstaad", subtitle="Bernese Oberland, Switzerland",
                   bounds=(2586400, 1145000, 2589150, 1147500), px=2, contours=5, cars=True, labels=[
                       ("Gstaad", 1960, 2030, 3), ("Gstaad Palace", 2170, 1810, 1.8), ("Eggli", 310, 680, 2.8), ("Saane", 1450, 1900, 2.2)]),
    "bern": dict(source="switzerland", title="Bern", subtitle="Old City, Switzerland",
                 bounds=(2600700, 1199100, 2601800, 1200100), cars=True, labels=[
        ("Aare", 480, 262, 4), ("Münster", 330, 405, 2.4, (283, 474)), ("Matte", 565, 425, 2.4), ("Nydeggkirche", 610, 815, 2.2, (726, 647)),
        ("Untertorbrücke", 960, 755, 2.2, (812, 711)), ("Bärengraben", 1000, 500, 2.2, (898, 560)), ("Rosengarten", 975, 955, 2.4)]),
    # Spanish tiles are named by their left and top edge in km: PNOA_<year>_<region>_306-4068_...
    "ronda": dict(source="spain", title="Ronda", subtitle="Andalucía, Spain",  # tiles 306-4068 and 306-4069
                  bounds=(306000, 4067600, 307000, 4068600)),
    "toledo": dict(source="spain", title="Toledo", subtitle="Castilla-La Mancha, Spain",  # tiles 412-4412 and 412-4413
                   bounds=(412000, 4411700, 413000, 4412700)),
}

PX = 4  # output pixels per metre, or px in PLACES

COLOURS = {
    "ground": "#f3efc9", "town": "#f1eadb", "field": "#e4e8b0", "grass": "#bfdc8c", "wood": "#a9cc78",
    "pitch": "#4f9a56", "court": "#d39b78", "play": "#ecd3a0", "parking": "#e3dfd8", "yard": "#ddd6c8", "rock": "#cfc5b4",
    "sand": "#ead9ae", "water": "#8fc1d6",
    "casing": "#a5977f", "primary": "#f6b758", "secondary": "#fbdc82", "minor": "#ffffff",
    "pedestrian": "#f3dccb", "path": "#c9ac7c", "rail": "#8d8781", "deck": "#d8d2c6",
    "contour": "#c08a4a", "vegetation": "#8dbb55", "hedge": "#5f8f3c", "building": "#ee7440", "stone": "#cdb795",
    "pontoon": "#b9ab94",
}
HULLS = ("#ffffff", "#2f5d8c", "#ffffff", "#c8443c", "#ffffff", "#2c8c8a", "#f2c14e", "#ffffff", "#1f3a5f")
CARS = ("#fbfbfb", "#b9bec4", "#5b6068", "#fbfbfb", "#3f6ea5", "#33363b", "#c4453c", "#b9bec4", "#e8e4da")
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
        elif "/wms-r/" in url:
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
        if z.shape != grid(bounds, cell)[0] or (z < -1000).any():
            sys.exit("the LiDAR does not fully cover these bounds, choose another area")
        write(path, z, bounds, cell, nodata=-9999)
    return read(path)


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
        dsm, dtm = (read_cog(source["cogs"][k], os.path.join(out, k + ".tif"), bounds, cell, source.get("tile", 1000)) for k in ("dsm", "dtm"))
    osm = [(t, g) for t, g in read_osm(bounds, out, source["crs"])
           if t.get("building") != "no" and t.get("location") != "underground" and t.get("parking") != "underground"]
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

    def is_fort(t):  # stone all over. In Europe these tags are also on forts with tiled buildings
        return "ept" in source and (t.get("historic") == "fort" or t.get("castle_type") == "fortress")

    def is_stone(t):
        return (t.get("building") == "castle" or t.get("wall") == "castle_wall" or t.get("barrier") == "wall" or t.get("barrier") == "city_wall"
                or t.get("historic") == "city_gate" or is_fort(t) or t.get("tower:type") == "defensive")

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
        extra = [g for g in read_other_buildings(bounds, out, source["crs"]) if mapped(g) < 0.1 * g.area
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
    castles = unary_union([g for t, g in osm if t.get("historic") == "castle" and not is_fort(t) and g.area and t.get("building", "castle") == "castle"])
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
    paths = [g.buffer(0.5) for t, g in on_ground if not g.area and t.get("highway") in ("footway", "path", "steps", "cycleway")]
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
        rough = uniform_filter(np.abs(dsm - uniform_filter(dsm, 2 * n + 1)), 4 * n + 1) > 0.25
        free = (height > 1.5) & ~burn([g.buffer(3.5) for g in stone] + [g.buffer(1.5) for g in buildings + decks] + ruined, coarse=True)
        green = free & rough
        green |= free & binary_fill_holes(green)  # smooth treetops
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
    boats, pontoons, cars = [], [], []
    basins = burn([Polygon(o) for _, o in place.get("basins", [])], coarse=True)
    solid = burn([g.buffer(1) for g in stone + buildings + decks], coarse=True)
    if place.get("boats"):
        piers = [(t, g) for t, g in osm if t.get("man_made") in ("pier", "breakwater")]
        fixed = burn([g.buffer(2) for t, g in piers if t.get("floating") != "yes" and not g.area]
                     + [g.buffer(3) for g in stone + buildings] + [g.buffer(12) for g in decks]
                     + [g.buffer(2) for t, g in osm if t.get("highway") in ROADS and not g.area], coarse=True)
        fixed |= burn([box(*b) for b in place.get("not_boats", [])], coarse=True)
        boats = find_boats(height, (tidal | basins) & (dtm < high_tide) & ~fixed & ~green, bounds, cell)
        for outline in place.get("boatyards", []):
            boats += [(m, a, 8.5, 2.9, False) for m, a in pack(Polygon(outline), height, ~solid, bounds, cell, 8.5, 2.9, 1.2, 9)]
            green &= ~burn([Polygon(outline).buffer(2)], coarse=True)
        boats = [boat_parts(*b, HULLS[i % len(HULLS)]) for i, b in enumerate(boats)]
        pontoons = [find_pontoon(g, height, bounds, cell) for t, g in piers if t.get("floating") == "yes" and not g.area]
        pontoons = [g for g in pontoons if g]
        assert boats, "no boats found"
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

    m_building, m_deck = burn(buildings), burn(decks)
    # OSM outlines can be 2 or 3 m off. Walls and castles follow the LiDAR, or its walls would stand beside the outline
    walls = burn([g.buffer(3.5) for g in stone], coarse=True) & (height > 2.5) | forts
    m_stone = burn(stone) | ((upsample(walls, f) > 0.5) & ~vegetation & ~m_building & ~m_deck)

    # height: LiDAR surface, with walls cut vertically at the footprints
    dsm = fill_pits(dsm, burn([g.buffer(cell) for g in stone + buildings], coarse=True), 2 * n + 1)
    z = upsample(dsm, f)
    ground = upsample(dtm, f)
    skirt = burn([g.buffer(1.5) for g in stone + buildings])
    skirt |= burn([g.buffer(3.5) for g in stone + buildings]) & (upsample(height, f) > 1)  # what sticks out of the outlines
    skirt &= ~vegetation & ~m_deck
    z[skirt] = ground[skirt]
    # treetop pixels that the noise filter took off the edge of the trees
    fringe = (distance_transform_edt(~vegetation) < 3 * PX) & ~vegetation & ~m_building & ~m_stone & ~m_deck & (upsample(height, f) > 0.7)
    z[fringe] = ground[fringe]
    m_roads = burn(all_roads)
    parked = m_roads & ~vegetation & ~m_deck & (upsample(height, f) < 3)  # clear cars and signs off the roads
    z[parked] = ground[parked]
    m_pitch = burn(pitches)
    z[m_pitch] = ground[m_pitch]
    for mask, geoms in ((m_deck, decks), (m_building, buildings), (m_stone, stone)):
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
    car_parts = [[rectangle(m, a, 4.4, 1.9), rectangle(m - 0.2 * a, a, 2.7, 1.7), rectangle(m - 0.3 * a, a, 1.5, 1.5)] for m, a in cars]
    if cars:
        cleared = burn(parks) & ~vegetation & ~m_building & ~m_stone & ~m_deck & (upsample(height, f) < 3)
        z[cleared] = ground[cleared]
        for i, h in enumerate((0.9, 1.4, 1.5)):  # body, windows, roof
            m = burn([p[i] for p in car_parts])
            z[m] = ground[m] + h

    rng = np.random.default_rng(1)
    # single trees: the treetops of the smoothed canopy, and what slopes up to them
    crowns = vegetation & ~m_building & ~m_stone & ~m_deck
    canopy = np.where(crowns, np.maximum(gaussian_filter(z, 0.4 * PX) - ground, 0), 0)
    summits, numbers = np.unique(climb(gaussian_filter(canopy, 0.9 * PX))[vegetation], return_inverse=True)
    tree = np.full(fine_shape, -1, "int32")
    tree[vegetation] = numbers
    n_trees = len(summits)
    print(n_trees, "trees")

    def dome(mask, metres):  # 0 at the edge of the mask, rounding up to 1
        return np.sqrt(1 - (1 - np.minimum(distance_transform_edt(mask) / PX / metres, 1)) ** 2)
    gaps = maximum_filter(tree, 3) != minimum_filter(tree, 3)
    canopy *= 0.35 + 0.65 * dome(vegetation | m_building | m_stone, 1.5)  # no black gap along walls
    canopy -= np.minimum(0.2 * canopy, 0.7) * (1 - dome(~gaps, 1.2))  # shallow: deeper gaps look like black outlines
    z[crowns] = (ground + canopy)[crowns]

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
    if "steep" in place:  # ramparts and cliffs
        paint(gaussian_filter((slope > 1).astype("float32"), 0.5 * PX) > 0.5, place["steep"])
    paint(contour, "contour")
    paint(z_tidal, "sand")
    paint(water, "water")
    if water.any():  # deeper blue away from the shore, for looks: the depth is not measured
        off_shore = 1 - np.exp(-distance_transform_edt(water | m_deck) / PX / 18)  # bridges are no shore
        colour[water] = (colour[water] * (1 - off_shore[water, None] * (0.30, 0.17, 0.09))).astype("uint8")

    m_paths, m_rails, m_casing = burn(paths), burn(rails), burn([g.buffer(CASING) for g in all_roads])
    m_paths &= ~z_tidal  # routes over the sand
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
    light, warm = light[tree[vegetation]], warm[tree[vegetation]]
    tint = np.stack([1 + light + warm, 1 + light, 1 + light - warm], 1)
    colour[vegetation] = np.clip(colour[vegetation] * tint, 0, 255).astype("uint8")
    if "blossom" in place:  # cherry trees: a share of the small trees in parks, invented
        park = burn([g for t, g in osm if t.get("leisure") in ("park", "garden") and g.area]).ravel()[summits]
        pink = park & (canopy.ravel()[summits] < 9) & (rng.random(n_trees) < place["blossom"])
        chosen = vegetation.copy()
        chosen[vegetation] = pink[tree[vegetation]]
        paint(chosen, "blossom")
        shade = 1 + 0.6 * rng.uniform(-0.17, 0.17, n_trees)[tree[chosen]]
        colour[chosen] = np.clip(colour[chosen] * shade[:, None], 0, 255).astype("uint8")
    paint(m_deck, "deck")
    paint_transport(m_deck)  # again, for what runs over the bridges
    paint(m_building, "building")
    paint(m_building & burn(stone_built), "stone")
    paint(m_stone, "stone")
    if "keep" in COLOURS:
        paint(m_stone & burn([g.buffer(1) for t, g in osm if t.get("building") == "castle"]), "keep")

    def paint_hex(g, value):
        at, cover = stamp(g, 5)
        rgb = np.array([int(value[j:j + 2], 16) for j in (1, 3, 5)])
        colour[at] = np.round(colour[at] + cover[..., None] * (rgb - colour[at].astype(float)))

    if boats:
        paint(m_pontoon, "pontoon")
    for parts in boats:
        for g, value, _ in parts:
            paint_hex(g, value)
    for i, (body, head) in enumerate(sheep_parts):
        paint_hex(head, "#3b342e")
        paint_hex(body, "#4a413a" if i == 7 else "#fffdf6")  # one black sheep
    for i, (body, windows, roof) in enumerate(car_parts):
        for part, value in ((body, CARS[i % len(CARS)]), (windows, "#3a444d"), (roof, CARS[i % len(CARS)])):
            paint_hex(part, value)

    assert np.isfinite(z).all() and z.min() >= dsm.min() - 1 and z.max() <= dsm.max() + 1, "bad heights"
    assert m_building.any() and vegetation.any(), "no buildings or no vegetation found"
    with open(os.path.join(out, "px.txt"), "w") as f:  # for render_map.py
        f.write(str(PX))
    with open(os.path.join(out, "look.json"), "w") as f:
        json.dump(place.get("look", {}), f)
    with rasterio.open(os.path.join(out, "height.tif"), "w", driver="GTiff", height=fine_shape[0], width=fine_shape[1],
                       count=1, dtype="float32", crs=source["crs"], transform=fine_tf) as dst:
        dst.write(z.astype("float32"), 1)
    Image.fromarray(colour).save(os.path.join(out, "colour.png"))
    print(f"{name}: {fine_shape[1]}x{fine_shape[0]} px, height {z.min():.1f} to {z.max():.1f} m, "
          f"buildings {m_building.mean():.1%}, vegetation {vegetation.mean():.1%}, water {water.mean():.1%}")


if __name__ == "__main__":
    main()
