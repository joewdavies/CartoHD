"""Where the LiDAR comes from, and what is special about each place."""
import os

OSM_CREDIT = "Map data © OpenStreetMap contributors."
BUILDINGS_CREDIT = "Some buildings: Microsoft (ODbL), via Overture Maps."
# cogs: national surface and terrain models, only the needed window is downloaded. OSM gives the buildings.
# otherwise: classified point clouds, where buildings and vegetation come from the LiDAR like in CartoHD.
EA = "https://environment.data.gov.uk/spatialdata/{}/wcs?service=WCS&version=2.0.1&request=GetCoverage&format=image/tiff&CoverageId={}"
IGN = "https://data.geopf.fr/wms-r/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&STYLES=&CRS=EPSG:2154&FORMAT=image/geotiff&LAYERS=IGNF_LIDAR-HD_{}_ELEVATION.ELEVATIONGRIDCOVERAGE.LAMB93"
SCOT = "https://srsp-open-data.s3.eu-west-2.amazonaws.com/lidar/phase-5/{}/27700/gridded/{}_50CM_{}_PHASE5.tif"
AHN = "https://service.pdok.nl/rws/ahn/wcs/v1_0?SERVICE=WCS&VERSION=1.0.0&REQUEST=GetCoverage&CRS=EPSG:28992&FORMAT=GEOTIFF&COVERAGE={}_05m"
USGS = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public/{}/ept.json"
JAPAN = "https://japan-pointcloud.s3.ap-northeast-1.amazonaws.com/"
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
    "netherlands": dict(crs=28992, cell=0.5, cogs={"dsm": AHN.format("dsm"), "dtm": AHN.format("dtm")}, credit="LiDAR: AHN, via PDOK."),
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
        credit="LiDAR: swissSURFACE3D, buildings: swissBUILDINGS3D, © swisstopo."),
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
    **{name: dict(crs=6673, cell=0.5, credit="LiDAR 2021-2022: Hyogo Prefecture (CC BY 4.0).", cogs={  # one sheet of 4 x 3 km
        k: f"{JAPAN}Hyogo/2022/01/LP/{n}/TXT/05/{sheet}/05{sheet.replace('/', '')}.zip"
        for k, n in (("dsm", "DSM"), ("dtm", "DEM"))}) for name, sheet in (("hyogo", "OE/28"), ("hyogo_takeda", "MF/51"))},
    "tokyo": dict(crs=6677, cell=0.5, cogs=dict(dsm=None, dtm=None), tokyo={k: JAPAN + "Tokyo/2024/01/LP" for k in ("Grid/TIFF", "Original/LAS")},
                  credit="LiDAR 2024: Tokyo Metropolitan Government (CC BY)."),
    "yamanashi": dict(crs=6676, cell=0.5, cogs=dict(dsm=None, dtm=None), tokyo={"Grid/TIFF": JAPAN + "Yamanashi/2024/03/LP", "Original/LAS": JAPAN + "Yamanashi/2024/01/LP"},
                      credit="LiDAR: Yamanashi Prefecture (CC BY 4.0)."),
    "itsukushima": dict(crs=6671, cell=0.25, cogs=dict(dsm=None, dtm=None), modelled=True,
                        credit="Terrain: GSI Japan. Tree heights: Meta, WRI (CC BY 4.0)."),
    "kyoto": dict(crs=6674, cell=0.25, cogs=dict(dsm=None, dtm=None), modelled=True,
                  credit="Terrain: GSI Japan. Tree heights: Meta, WRI (CC BY 4.0)."),
    # the Spanish site asks for a human: download the tiles by hand into tmp/<place>/input
    "spain": dict(crs=25830, cell=0.5, credit="LiDAR: PNOA-LiDAR, CC-BY 4.0 scne.es."),
}

ANIME = dict(look=dict(sun_colour=(1, 0.93, 0.8), sky=(0.72, 0.87, 1), sky_strength=0.55), colours={  # like an animated film
    "ground": "#f8f0d0", "town": "#f8efdb", "field": "#dbe99a", "grass": "#b4dc74", "wood": "#8fc862", "pitch": "#86c667", "court": "#e6b896",
    "play": "#f3dca6", "parking": "#ece6da", "yard": "#ece2cc", "rock": "#d6cbb4", "water": "#7ecfca", "casing": "#bba98a",
    "primary": "#f7cd84", "secondary": "#fbe3a8", "minor": "#fffaee", "pedestrian": "#f7e3cf", "path": "#d9bd8b", "contour": "#cfa26b", "deck": "#e4dac6",
    "vegetation": "#62ae52", "building": "#6d97b3", "stone": "#d3c6aa", "keep": "#fbf6ea", "rampart": "#fff6e2", "blossom": "#f7b7c9"})

# bounds are xmin, ymin, xmax, ymax in whole metres, in the CRS of the source.
# Only by the sea: water is the height (m) of its surface when the LiDAR was flown, and high_tide the ground
# height below which land joined to it is tidal sand. Elsewhere water comes from OSM.
# boats: draw boat-sized objects on the water, the sand and in the boatyards as boats. cars: same in the car parks.
# Luxembourg has no cars to find: its surface model comes without them.
# not_boats: boxes with walls, embankments and riverside trees that look like boats to the LiDAR.
# labels: (text, metres east and north of the lower left corner to its middle, size in % of the map width).
# For a point instead of an area: its exact spot, and the side for the name ("ne", "se", "sw" or "nw").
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
# moved: buildings that OSM has in the wrong place, as (x, y, metres east, metres north). surf: foam along the shore, invented.
# moored: ferries, invented, as (x, y, bearing, length, width).
# models: Swiss 3D buildings (swissBUILDINGS3D) for clean roofs. closeups: middle of each detail image, in metres like the labels.
# basins: water that neither finds, as (highest water level, outline).
PLACES = {
    "conwy": dict(source="wales", closeups={"castle-bridges": (764, 426), "walled-town": (463, 553), "sands": (828, 800)},
                     title="Conwy", subtitle="Conwy County, Wales",
                  bounds=(277650, 377050, 278750, 378050), labels=[
        ("River Conwy", 715, 765, 3.6), ("Conwy Castle", 728, 399, 2.4, "se"), ("Suspension Bridge", 894, 463, 2.2, "ne"),
        ("Town Walls", 250, 570, 2.2), ("The Quay", 655, 610, 2.2)], stone=[(278429, 377461)], water=-2.25, high_tide=3.5, boats=True, cars=True,
                  not_boats=[(278385, 377530, 278450, 377560), (278550, 377560, 278580, 377585), (278660, 377530, 278685, 377550), (278335, 377565, 278350, 377580), (278190, 377315, 278210, 377335), (278515, 377295, 278530, 377325), (278395, 377390, 278415, 377405), (278170, 377770, 278190, 377785)]),
    "caernarfon": dict(source="wales", closeups={"castle": (488, 466), "harbour": (498, 800), "hill": (298, 202)},
                     title="Caernarfon", subtitle="Gwynedd, Wales",
                       bounds=(247300, 362200, 248400, 363200), labels=[
        ("Menai Strait", 190, 880, 3.8), ("Afon Seiont", 700, 245, 2.6), ("Caernarfon Castle", 487, 463, 2.4, "sw"),
        ("Victoria Dock", 530, 905, 2.2), ("Y Maes", 640, 470, 2.2)], water=-2.0, high_tide=2.5, boats=True, cars=True,
                       not_boats=[(247705, 362980, 247720, 363030), (247695, 362820, 247705, 362840), (247615, 362570, 247660, 362645), (247915, 362395, 247965, 362435), (247965, 362355, 248000, 362385), (248010, 362320, 248065, 362360), (248065, 362200, 248090, 362290)],
                       boatyards=[[(247918, 362550), (247931, 362560), (247968, 362539), (247956, 362522)]], basins=[
        (4.1, [(247780, 363130), (247840, 363192), (247960, 363192), (247960, 363130), (247800, 362975), (247725, 363005), (247722, 363040)]),
        (-1.5, [(247625, 362730), (247665, 362730), (247675, 362640), (247700, 362590), (247620, 362590)]),
        (0.6, [(247600, 362630), (247700, 362630), (247820, 362600), (247900, 362560), (248020, 362480), (248150, 362370),
               (248230, 362300), (248230, 362200), (248020, 362200), (248020, 362330), (247900, 362430),
               (247760, 362480), (247620, 362500)])]),
    "cardiff": dict(source="wales", closeups={"stadium": (370, 200), "castle": (470, 652), "arcades": (741, 402)},
                     title="Cardiff", subtitle="Caerdydd, Wales", bounds=(317600, 175950, 318700, 176950), labels=[
        ("River Taff", 110, 650, 2.8), ("Bute Park", 300, 770, 2.6), ("Cardiff Castle", 475, 643, 2.4, "ne"),
        ("Arms Park", 300, 335, 2.2), ("Principality Stadium", 367, 192, 2.4, "se")], cars=True),
    "luxembourg": dict(source="luxembourg", closeups={"alzette": (848, 616), "old-town": (502, 587), "petrusse": (200, 294)},
                     title="Luxembourg", subtitle="Lëtzebuerg", bounds=(76900, 74550, 78000, 75550),
                       labels=[
        ("Alzette", 800, 850, 3), ("Pétrusse", 410, 215, 3), ("Bock", 895, 712, 2.4, "ne"), ("Grund", 760, 400, 2.4),
        ("Place Guillaume II", 409, 560, 2.2, "sw"), ("Palais Grand-Ducal", 552, 596, 2.2, "ne")]),
    "exeter": dict(source="england", closeups={"cathedral": (562, 650), "quay": (450, 250), "terraces": (900, 200)},
                     title="Exeter", subtitle="Devon, England", bounds=(291550, 91900, 292650, 92900), cars=True, walls=True,
                   labels=[
        ("River Exe", 270, 72, 3.4), ("Exeter Cathedral", 558, 649, 2.4, "nw"), ("The Quay", 500, 205, 2.2),
        ("Southernhay", 800, 660, 2.2), ("Princesshay", 655, 800, 2.2)]),
    "lyon": dict(source="france", closeups={"cathedral": (483, 495), "fourviere": (200, 660), "bellecour": (825, 200)},
                     title="Lyon", subtitle="Vieux Lyon, France", bounds=(841550, 6519050, 842650, 6520050), cars=True, labels=[
        ("Saône", 705, 690, 3.4), ("Fourvière", 126, 705, 2.4, "se"), ("Vieux Lyon", 500, 850, 2.4), ("Cathédrale Saint-Jean", 482, 493, 2.2, "nw"),
        ("Place Bellecour", 865, 190, 2.4), ("Saint-Nizier", 960, 951, 2.2, "sw")]),
    "trier": dict(source="rhineland", closeups={"kaiserthermen": (1250, 267), "roemerbruecke": (267, 450), "dom": (1383, 850)},
                     title="Trier", subtitle="Rheinland-Pfalz, Germany", bounds=(328900, 5513300, 330550, 5514800), px=3,
                  cars=True, labels=[
        ("Mosel", 200, 850, 2.8), ("Römerbrücke", 145, 447, 2, "se"), ("Porta Nigra", 1407, 1250, 2, "nw"), ("Trierer Dom", 1385, 965, 2),
        ("Hauptmarkt", 1221, 970, 1.9, "sw"), ("Konstantinbasilika", 1355, 582, 1.9, "sw"), ("Palastgarten", 1340, 430, 2),
        ("Kaiserthermen", 1227, 192, 2, "nw")]),
    # the LiDAR was flown at low tide: the water is raised to a middle tide, which fills the channels
    "mont-saint-michel": dict(source="france", closeups={"abbey": (360, 410), "ramparts": (450, 363)},
                     title="Mont-Saint-Michel", subtitle="Normandy, France", bounds=(367400, 6846400, 368150, 6847080),
                              px=6, water=3.2, high_tide=6.5, walls=25, terraces=[(367680, 6846755, 367830, 6846870)], labels=[
        ("Baie du Mont-Saint-Michel", 545, 640, 2.8), ("Couesnon", 205, 225, 2.8), ("Abbaye", 356, 410, 2.6, "ne"), ("Tour Gabriel", 253, 361, 1.9, "sw"),
        ("Passerelle", 411, 127, 2, "se")]),
    "san-juan": dict(source="puerto_rico", closeups={"el-morro": (288, 1352), "old-town": (900, 778), "san-cristobal": (1600, 965)},
                     title="Old San Juan", subtitle="Puerto Rico", bounds=(232440, 269250, 234300, 270940),
                     water=0.8, high_tide=1.2, islands=400, ships=[(234170, 269520, 234245, 269775)], walls=True, steep="stone", labels=[
        ("Atlantic Ocean", 1230, 1440, 2.8), ("San Juan Bay", 300, 420, 2.8), ("El Morro", 208, 1338, 2.2, "ne"), ("La Perla", 1140, 1195, 2),
        ("Castillo San Cristóbal", 1638, 957, 1.9, "nw"), ("La Fortaleza", 560, 560, 1.9), ("Catedral", 897, 770, 1.7, "se")]),
    "manhattan": dict(source="new_york", closeups={"world-trade-center": (575, 1248), "battery": (250, 285), "wall-street": (875, 735)},
                     title="Lower Manhattan", subtitle="New York City, USA", bounds=(298330, 59280, 299930, 60740),
                      water=0.3, high_tide=0.5, tapered=[(298886, 60668, 57)],
                      look=dict(exaggeration=0.6, sun_altitude=52), labels=[
        ("Hudson River", 112, 185, 2.4), ("East River", 1330, 230, 2.6), ("The Battery", 330, 225, 2.2), ("One World Trade Center", 556, 1388, 1.8, "sw"),
        ("9/11 Memorial", 555, 1170, 1.8), ("Wall Street", 860, 660, 1.8), ("Pier 17", 1505, 392, 1.7)]),
    "alcatraz": dict(source="san_francisco", closeups={"prison": (228, 270), "lighthouse": (350, 180), "dock": (421, 215)},
                     title="Alcatraz", subtitle="San Francisco Bay, USA", bounds=(550512, 4186500, 551047, 4186986),
                     px=8, surf=True, water=0.3, high_tide=0.6, walls="all", steep="rock",
                     moved=[(550841, 4186695, 13.8, -2.4), (550653, 4186916, 4, -0.3)], stone=[(550854.8, 4186692.6), (550657, 4186915.7)],  # lighthouse and chimney
                     moored=[(550977, 4186747, 329, 32, 8.5)],
                     areas=[("pedestrian", [(550681, 4186807), (550688, 4186815), (550707, 4186822), (550712, 4186815), (550726, 4186801), (550735, 4186788), (550751, 4186755), (550746, 4186755), (550726, 4186749.5), (550721, 4186751)])],  # recreation yard
                     labels=[
        ("San Francisco Bay", 95, 60, 3.4), ("Main Prison", 272, 236, 2.7, "ne"), ("Recreation Yard", 200, 284, 2.7, "sw"),
        ("Lighthouse", 345, 190, 2.7, "se"), ("Dock", 478, 282, 2.7), ("Water Tower", 184, 340, 2.7, "ne"), ("Powerhouse", 124, 410, 2.7, "nw"),
        ("Warden's House", 362, 202, 2.7, "ne"), ("Agave Trail", 453, 92, 2.7, "se")]),
    "himeji": dict(source="hyogo", closeups={"castle": (450, 308), "blossom": (250, 150), "moat": (150, 367)},
                     title="Himeji", subtitle="Hyōgo, Japan", bounds=(32540, -129000, 33420, -128200), px=6, steep="stone", blossom=0.4,
                   keep=[(445.6, 300.2, 46, 3.051)],
                   herons=[(392, 262, 82, 0.55, 8), (381, 263, 80, 0.5, 7.5), (388, 250, 84, 0.62, 8), (369, 262, 79, 0.45, 7.5), (381, 238, 82, 0.6, 7.5)],
                   clouds=[(528, 372, 150, 0.35, 85), (236, 372, 155, -0.2, 80)],
                   **ANIME,
                   labels=[("Himeji Castle", 447, 298, 2.6, "ne"), ("Sannomaru", 312, 70, 2), ("Kōko-en", 78, 165, 2), ("Museum of Art", 715, 268, 1.8),
                           ("Shirotopia Park", 545, 560, 2), ("Inner Moat", 175, 48, 1.8)]),
    "tokyo": dict(source="tokyo", closeups={"budokan": (356, 420), "boats": (170, 120), "blossom": (260, 250)}, title="Chidorigafuchi",
                  subtitle="Tokyo, Japan", bounds=(-7910, -34445, -7250, -33835), px=8, contours=5, blossom=0.3, blossom_bank=30, petals=True, tiled_gates=True,
                  cars=True, seal="千鳥ヶ淵", **ANIME, rowboats=(16, [(120, 40), (260, 40), (260, 100), (190, 160), (150, 220), (120, 160)]),
                  herons=[(306, 78, 60, 0.75, 10), (294, 83, 58, 0.7, 9.5), (301, 65, 61, 0.82, 10), (281, 86, 57, 0.66, 9.5), (295, 52, 60, 0.8, 9.5)],
                  clouds=[(40, 560, 150, 0.3, 120), (622, 585, 150, -0.35, 120)],
                  labels=[("Nippon Budokan", 356, 428, 3, "ne"), ("Chidorigafuchi", 268, 24, 3), ("Boat Pier", 137, 139, 2.7, "nw"), ("Tayasu Gate", 305, 505, 2.7, "nw"),
                          ("Kitanomaru Park", 470, 225, 3), ("Ushigafuchi", 520, 455, 2.7)]),
    "chureito": dict(source="yamanashi", title="Chūreitō Pagoda", subtitle="Fujiyoshida, Japan", bounds=(27080, -55620, 27500, -55230), px=12, contours=5,
                     blossom=0.65, blossom_height=15, petals=True, cars=True, stairs=True, seal="新倉浅間", pagodas=[(258.7, 332.9, 852, 1.145, 0.72, 5)], **ANIME,
                     labels=[("Chūreitō Pagoda", 258.7, 332.9, 3, "nw"), ("398 Steps", 215, 218, 2.7, "se")]),
    "itsukushima": dict(source="itsukushima", closeups={"shrine": (370, 210), "torii": (240, 335), "pagoda": (445, 345)}, title="Itsukushima",
                        subtitle="Miyajima, Japan", bounds=(13720, -189220, 14360, -188650), px=8, contours=5, water=1.2, high_tide=1.5, surf=True,
                        blossom=0.3, blossom_bank=22, seal="安芸宮島", torii=[(223, 346, 1.2, 0.824, 1.4)], pagodas=[(463, 335, 17.3, 0.4, 1.1, 5)],
                        rowboats=(7, [(110, 310), (190, 400), (290, 470), (320, 400), (265, 385), (185, 320)]),
                        herons=[(120, 500, 60, 0.75, 9), (108, 505, 58, 0.7, 8.5), (115, 487, 61, 0.82, 9), (95, 508, 57, 0.66, 8.5), (109, 474, 60, 0.8, 8.5)],
                        **{**ANIME, "colours": {**ANIME["colours"], "shrine": "#b98563", "veranda": "#e8583a", "stage": "#e39a68"}},
                        labels=[("Great Torii", 223, 346, 3, "nw"), ("Itsukushima Shrine", 385, 200, 3, "se"), ("Five-storied Pagoda", 463, 335, 2.7, "ne"),
                                ("Senjokaku", 420, 350, 2.7, "nw")]),
    "kiyomizu": dict(source="kyoto", closeups={"stage": (232, 112), "pagoda": (120, 160)}, title="Kiyomizu-dera", subtitle="Kyoto, Japan",
                     bounds=(-19856, -111618, -19516, -111308), px=12, contours=5, blossom=0.6, seal="京都清水", platforms=[(233, 109, 115.9)], pagodas=[(124, 153, 112.2, -0.339, 0.95, 3)],
                     **{**ANIME, "colours": {**ANIME["colours"], "shrine": "#b98563", "veranda": "#e8583a", "stage": "#f4c391"}},
                     labels=[("Main Hall", 229, 130, 3, "ne"), ("Wooden Stage", 233, 109, 3, "sw"), ("Three-storied Pagoda", 124, 153, 2.7, "sw"),
                             ("Nio Gate", 78, 194, 2.7, "nw"), ("Jishu Shrine", 228, 170, 2.7, "ne"), ("Otowa Waterfall", 251, 82, 2.7, "se")]),
    "todaiji": dict(source="kyoto", closeups={"hall": (127, 385), "south-gate": (126, 60)}, title="Tōdai-ji", subtitle="Nara, Japan", bounds=(-14798, -145823, -14238, -145303),
                    px=8, contours=5, blossom=0.45, blossom_bank=18, petals=True, seal="奈良大仏", halls=[(127, 397, 102.7, -0.005, 0), (126, 43, 101.4, -0.005, 1), (125, 273, 101.9, -0.005, 2)],
                    deer=[(34, [(105, 60), (175, 60), (175, 175), (105, 175)]), (45, [(255, 5), (400, 5), (400, 128), (255, 128)]), (12, [(240, 170), (380, 170), (380, 240), (240, 240)]), (10, [(90, 5), (170, 5), (170, 30), (90, 30)])],
                    visitors=[(70, [(112, 55), (140, 55), (140, 260), (112, 260)]), (28, [(115, 285), (134, 285), (134, 362), (115, 362)]), (25, [(440, 340), (510, 340), (510, 420), (440, 420)])],
                    **ANIME,
                    labels=[("Great Buddha Hall", 127, 397, 3, "ne"), ("Middle Gate", 125, 273, 2.7, "nw"), ("Great South Gate", 126, 43, 2.7, "ne"), ("Mirror Pond", 173, 215, 2.7),
                            ("Nigatsu-dō", 529, 428, 2.7, "nw"), ("Hokke-dō", 512, 369, 2.7, "sw"), ("Great Bell", 331, 366, 2.7, "nw")]),
    "takeda": dict(source="hyogo_takeda", closeups={"keep": (160, 215), "north-bailey": (285, 275), "south-bailey": (170, 100)}, title="Takeda Castle", subtitle="Asago, Hyōgo, Japan", bounds=(44915, -77700, 45315, -77330), px=10,
                   ramparts=318, blossom=0.75, seal="竹田城跡", **ANIME, cloud_sea=(292, 322),
                   herons=[(232, 150, 372, 0.7, 7), (221, 153, 370, 0.65, 6.5), (228, 139, 373, 0.78, 7), (210, 155, 369, 0.6, 6.5), (222, 128, 371, 0.75, 6.5)],
                   labels=[("Keep Site", 163, 217, 2.8, "ne"), ("North Bailey", 306, 281, 2.8, "ne"), ("South Bailey", 158, 97, 2.8, "se"), ("Flower Residence", 104, 254, 2.8, "nw")]),
    "naarden": dict(source="netherlands", title="Naarden", subtitle="North Holland, Netherlands", bounds=(138990, 478035, 140310, 479225),
                    cars=True, walls=True, stone=[(139455.4, 478907.2)], labels=[
        ("Grote Kerk", 694, 627, 2.4, "ne"), ("Utrechtse Poort", 903, 583, 2.2, "se"), ("Oude Haven", 703, 828, 2.1, "ne")]),
    "carcassonne": dict(source="france", title="Carcassonne", subtitle="Occitanie, France", bounds=(647835, 6234051, 648555, 6234711),
                        px=6, cars=True, walls=12, stone=[(648401, 6234392), (648148, 6234296), (648426.4, 6234370.6)], labels=[
        ("Château Comtal", 379, 379, 2.6, "nw"), ("Basilique Saint-Nazaire", 352, 162, 2.4, "se"), ("Porte Narbonnaise", 566, 341, 2.4, "se")]),
    "florence": dict(source="florence", closeups={"duomo": (750, 1288), "ponte-vecchio": (512, 750), "palazzo-vecchio": (725, 862)},
                     title="Florence", subtitle="Tuscany, Italy", bounds=(680850, 4847850, 682500, 4849450), cars=True,
                     labels=[
        ("Arno", 1290, 535, 3.8), ("Duomo", 759, 1296, 2.4, "ne"), ("Santa Maria Novella", 175, 1453, 1.7, "se"), ("San Lorenzo", 557, 1494, 1.7, "ne"),
        ("Ponte Vecchio", 500, 726, 1.9, "sw"), ("Palazzo Vecchio", 735, 873, 1.8, "se"), ("Santa Croce", 1185, 848, 1.9), ("Palazzo Pitti", 275, 415, 1.8, "nw"),
        ("Giardino di Boboli", 225, 195, 2.2), ("Piazzale Michelangelo", 1468, 173, 1.7, "nw")]),
    "edinburgh": dict(source="scotland", closeups={"castle": (500, 1200), "calton-hill": (1500, 1900)},
                     title="Edinburgh", subtitle="Scotland",
                      bounds=(324800, 672300, 327800, 674850), px=2, contours=5, cars=True,
                      stone=[(326301, 674155), (325586, 673902), (326256, 674113)],  # Scott, Nelson and National monuments
                      labels=[
        ("Edinburgh Castle", 332, 1200, 1.8, "se"), ("St Giles' Cathedral", 929, 1279, 1.5, "se"), ("Princes Street Gardens", 340, 1467, 1.5),
        ("New Town", 385, 1800, 2.2), ("Calton Hill", 1475, 1975, 1.9), ("Holyrood Palace", 2138, 1617, 1.7, "ne"),
        ("Salisbury Crags", 2225, 985, 2.1), ("Arthur's Seat", 2725, 480, 2.3), ("The Meadows", 1067, 350, 1.9)]),
    "gstaad": dict(source="swiss_rasters", closeups={"village": (1825, 2025), "palace": (2175, 1925), "eggli": (550, 850)},
                     title="Gstaad", subtitle="Bernese Oberland, Switzerland",
                   bounds=(2586400, 1145000, 2589150, 1147500), px=2, contours=5, cars=True, labels=[
                       ("Gstaad", 1960, 2030, 3), ("Gstaad Palace", 2170, 1810, 1.8), ("Eggli", 310, 680, 2.8), ("Saane", 1450, 1900, 2.2)]),
    "bern": dict(source="switzerland", closeups={"nydegg": (763, 644), "old-city": (256, 512), "matte": (570, 387)},
                     title="Bern", subtitle="Old City, Switzerland",
                 bounds=(2600700, 1199100, 2601800, 1200100), cars=True, models="https://data.geo.admin.ch/ch.swisstopo.swissbuildings3d_3_0/swissbuildings3d_3_0_2021_1166-42/swissbuildings3d_3_0_2021_1166-42_2056_5728.gdb.zip",
                 labels=[
        ("Aare", 480, 262, 4), ("Münster", 290, 468, 2.4, "se"), ("Matte", 565, 425, 2.4), ("Nydeggkirche", 726, 647, 2.2, "ne"),
        ("Untertorbrücke", 820, 712, 2.2, "ne"), ("Bärengraben", 898, 560, 2.2, "se"), ("Rosengarten", 975, 955, 2.4)]),
    # Spanish tiles are named by their left and top edge in km: PNOA_<year>_<region>_306-4068_...
    "ronda": dict(source="spain", title="Ronda", subtitle="Andalucía, Spain",  # tiles 306-4068 and 306-4069
                  bounds=(306000, 4067600, 307000, 4068600)),
    "toledo": dict(source="spain", title="Toledo", subtitle="Castilla-La Mancha, Spain",  # tiles 412-4412 and 412-4413
                   bounds=(412000, 4411700, 413000, 4412700)),
}

# places to keep out of git: tmp is ignored
private = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmp", "private_places.py")
if os.path.exists(private):
    with open(private, encoding="utf8") as f:
        PLACES.update(eval(f.read()))
