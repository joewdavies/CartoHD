## For Blender 5.0

Blender needs images instead of GeoTiffs, so we adjust the process a bit.

Put your lidar files in /tmp/inputs

For Spain download them here: https://centrodedescargas.cnig.es/CentroDescargas/lidar-tercera-cobertura

Here are the exact Anaconda / Conda commands, in the correct order, for CartoHD + Blender export on Windows.

1️⃣ Create the environment  
`conda create -n cartohd python=3.11 -y`

2️⃣ Activate it  
`conda activate cartohd`

You should now see:

(cartohd)

3️⃣ Install core geo stack (CRITICAL: conda-forge)  
`conda install -c conda-forge -y ^
  gdal ^
  pdal ^
  numpy ^
  scipy ^
  rasterio ^
  geopandas ^
  shapely ^
  fiona ^
  pyproj`


⚠️ Do not use pip for GDAL / Fiona / Rasterio on Windows

4️⃣ Verify binaries (important sanity check)  
`gdalinfo --version
pdal --version`


Both must print versions (no errors).

5️⃣ Run CartoHD

From the CartoHD root folder:  

`python src\process-blender.py`

6️⃣ (Optional) Blender-only reruns

After your changes, you can safely rerun with:

forBlender=True
override=False


in process-blender.py.

7️⃣ (Optional) Export again manually

If you ever need to re-export the heightmap:  

`gdal_translate ^
  -ot UInt16 ^
  -scale ^
  -a_nodata none ^
  -of PNG ^
  tmp\es\output\dtm.tif ^
  tmp\es\output\dtm_height.png`

TL;DR
conda create -n cartohd python=3.11 -y
conda activate cartohd
conda install -c conda-forge gdal pdal numpy scipy rasterio geopandas shapely fiona pyproj -y
python src\process-blender.py

## CartoHD meets geoblender

CartoHD style maps (red roofs, green trees, 1 m contours), with the hillshade and shadows ray traced by
Blender using the [geoblender](https://github.com/joewdavies/geoblender) recipe.
Needs the `cartohd` environment above and Blender 5.0 or later. From this folder:

```
conda activate cartohd
python prep_map.py conwy
"C:\Program Files\Blender Foundation\Blender 5.0\blender.exe" -b -P render_map.py -- tmp/conwy
python layout.py conwy
```

- Places: `conwy`, `caernarfon`, `cardiff`, `luxembourg`, `bern`, `exeter`, `lyon`, `trier`, `gstaad`,
  `florence`, `edinburgh`, `mont-saint-michel`, `san-juan`, `manhattan`, `alcatraz`, `himeji`, `takeda`, `tokyo`, `chureito`, `itsukushima`, `kiyomizu`, `todaiji`, `naarden`, `carcassonne`, `ronda`, `toledo`.
  Add your own to `PLACES` in `prep_map.py`.
- Add a percentage to the Blender command for a quick test: `-- tmp/conwy 35`.
- Results are in `tmp/<place>`: `poster.png` (with title and scale bar), `map.png`, and `map.blend` to adjust by hand.
- Light and vertical exaggeration are at the top of `render_map.py`, or per place in `look`.

- Colours: roads by class, OSM land cover (parks, pitches, courts, fields...), castle walls and towers, town walls and
  ruins in stone, all other buildings in one roof colour.
- `labels` in `PLACES` are the handwritten place names. Trees are split at the treetops, each with its own green.
  The ripples and the darker blue away from the shore are decoration, not measurements.
- `boats` and `cars` in `PLACES` draw what the LiDAR saw on the water and in the car parks. Position, direction and
  boat size are measured, the shapes and colours are made up.
- Houses missing from OSM come from [Overture Maps](https://overturemaps.org) and, with the 1 m data, from flat roofs in the LiDAR.

### Settings for a place

`source`, `title`, `subtitle` and `bounds` (xmin, ymin, xmax, ymax in whole metres, in the CRS of the source) are
required. The rest is optional:

| Setting | What it does |
|---|---|
| `labels` | place names: text, metres east and north of the lower left corner, size in % of the map width. For a point instead of an area, give its exact spot and add the side for the name (`"ne"`, `"se"`, `"sw"` or `"nw"`): a short line joins them |
| `moved` | Buildings that OSM has in the wrong place: `(x, y, metres east, metres north)` |
| `surf` | `True` for broken lines of foam along the shore, invented |
| `moored` | Ferries, invented: `(x, y, bearing, length, width)` |
| `px` | output pixels per metre, 4 by default. Use less for a large area |
| `contours` | metres between two contours, 1 by default. Every fifth one is bolder |
| `water`, `high_tide` | by the sea only: height of the water when the LiDAR was flown, and the height below which land beside it is tidal sand |
| `basins` | water that is missing otherwise: highest water level and outline |
| `boats`, `cars` | `True` to draw them |
| `boatyards`, `not_boats` | outlines of places on land with boats, and boxes where things only look like boats |
| `stone` | a point inside each extra building to draw in stone, such as monuments |
| `walls` | `True` to also draw city walls that OSM maps as lines, `"all"` for ordinary walls too. For thick walls over 6 m high: the height in metres of the highest |
| `terraces` | boxes around buildings on a steep hill, where the terrain model cuts black trenches into the courtyards |
| `tapered` | glass towers that get narrower, whose sloping sides the laser misses: a point inside, and the height of the podium. The sides are reconstructed |
| `islands` | point clouds by the sea: smallest size in m² of a real island, anything smaller is taken for a wave |
| `ships` | point clouds by the sea: boxes to clear of docked ships |
| `look` | light and relief: `exaggeration`, `sun_altitude`, `sun_colour`, `sky`, `sky_strength` |
| `colours` | other colours for this place, with the same names as `COLOURS` in `prep_map.py` |
| `steep` | the colour of ground steeper than 45°, such as `"stone"` for ramparts or `"rock"` for cliffs |
| `blossom` | share of the small trees in parks to draw as cherry trees in flower, from 0 to 1. Invented |
| `blossom_height` | only trees below this height (m) flower, 9 if not set |
| `blossom_bank` | most trees within this many metres of water flower too. Invented |
| `autumn` | share of the trees in autumn colours, from 0 to 1. Invented |
| `petals` | `True` for fallen blossom that drifts on the water. Invented |
| `rowboats` | rowing boats: how many, and the outline of where to scatter them. Invented |
| `herons`, `clouds` | birds as `(x, y, height, direction, wingspan)` and clouds as `(x, y, height, direction, length)`. Invented |
| `cloud_sea` | fills the valleys with cloud: the height of its top, and of the highest puffs. Invented |
| `ramparts` | ruined castles with a `castle_type` in OSM: draws the steep walls above this ground height in pale blocks. The walls are measured, the blocks invented |
| `keep` | the keep of Himeji Castle as a 3D model: position, height of its foot, direction |
| `stairs` | `True` to clear the trees from stairs that have a name in OSM |
| `torii`, `pagodas` | the great gate of Itsukushima and a five-storied pagoda as 3D models: `(x, y, height of the foot, direction, size)`, and the number of storeys for pagodas. Details are invented |
| `halls` | the great hall (0), south gate (1) and middle gate (2) of Tōdai-ji as 3D models: `(x, y, height of the foot, direction, kind)`. Simplified from outlines in OSM |
| `deer`, `visitors` | how many, and the outline of where to scatter them, as a list of groups. Invented, and drawn larger than life |
| `platforms` | open wooden decks, such as the stage of Kiyomizu-dera: a point inside the building in OSM, and the height of the floor |
| `tiled_gates` | `True` to give historic city gates a tiled roof instead of stone |
| `seal` | four characters in a red seal beside the title. Needs the Windows font Yu Gothic Bold |
| `cranes` | `True` to remove construction cranes, for classified point clouds only |
| `ground` | for open country: the land colour where OSM maps nothing, such as `"field"`. See below |
| `areas` | ground that OSM does not map: its colour, such as `"pedestrian"` for concrete, and its outline |
| `not_hedges` | open country only: boxes where tracks or crags look like hedges |
| `sheep` | how many to scatter in each field, and its outline |

Setting `ground` also traces hedges, banks and fences as long narrow ridges in the LiDAR (made for 1 m data),
removes lone bumps from the fields, and lifts streams under trees so that they are not lost in the shadow.
It cannot tell a hedge from a bank, and some old banks or tracks may show up as hedges.
The sheep are invented, and drawn about three times life size. For example:

```python
"my_valley": dict(source="wales", title="My Valley", subtitle="Wales", bounds=(xmin, ymin, xmax, ymax),
                  px=3, contours=5, ground="field", sheep=[(30, [(x1, y1), (x2, y2), (x3, y3)])]),
```

### Sources

| Source | Data | Buildings and trees from | Download |
|---|---|---|---|
| `wales` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `england` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `scotland` | 0.5 m surface and terrain models, only the two sheets around Edinburgh so far | OpenStreetMap outlines, height | automatic, only the map area |
| `netherlands` | 0.5 m surface and terrain models (AHN), without heights for water: it gets the lowest level on the map, so choose flat land | OpenStreetMap outlines, height | automatic, only the map area |
| `florence` | 0.5 m surface and terrain models of the city | OpenStreetMap outlines, height | automatic, 500 m tiles |
| `rhineland` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `france` | 0.5 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `luxembourg` | 0.5 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `switzerland` | classified point cloud | LiDAR classes | automatic, 1 km tiles |
| `swiss_rasters` | 0.5 m surface and terrain models, lighter for large areas | OpenStreetMap outlines, height | automatic, 1 km tiles |
| `puerto_rico`, `new_york`, `san_francisco` | [USGS point clouds](https://usgs.entwine.io), no classes for buildings or trees | OpenStreetMap outlines, height | automatic, only the map area |
| `tokyo` | 0.5 m terrain model and point cloud without classes, 2024. The sheets of the inner Imperial Palace are not published | OpenStreetMap outlines, height | automatic, sheets of 400 x 300 m, 115 MB each |
| `yamanashi` | 0.5 m terrain model and point cloud without classes, 2024 release. [CC BY 4.0 or ODbL](https://www.geospatial.jp/ckan/dataset/yamanashi-pointcloud-2024) | OpenStreetMap outlines, height | automatic, sheets of 400 x 300 m |
| `itsukushima`, `kyoto` | no surface model: 1 m terrain of Japan's mapping agency (GSI), and [tree heights estimated from satellite images](https://registry.opendata.aws/dataforgood-fb-forests/) by Meta and WRI. Roofs are modelled on the OpenStreetMap outlines, single trees are invented | OpenStreetMap outlines, estimated tree heights | automatic, only the map area |
| `hyogo`, `hyogo_takeda` | 0.5 m surface and terrain models, only the sheets around Himeji and Takeda Castle so far | OpenStreetMap outlines, height | automatic, one large zip per model |
| `spain` | classified point cloud | LiDAR classes | by hand, see below |

The Spanish [download site](https://centrodedescargas.cnig.es/CentroDescargas/lidar-tercera-cobertura) checks that
you are human, so save the tiles listed next to each place in `prep_map.py` into `tmp/<place>/input` yourself.

`layout.py` prints the credit for each source on the poster. Keep it when publishing.

### One command

`python make.py conwy bern` (in the `cartohd` environment) runs all steps, and `-p 40` makes a quick preview. Read `tmp/<place>/check.png`
afterwards: it enlarges the darkest spots, where mistakes show. `--layout` only redoes the poster.

- `places.py`: sources and places. Places in `tmp/private_places.py` (a Python dict) stay out of git.
- `prep_map.py`: heights, colours, and the positions of trees and cars.
- `objects3d.py`: the 3D trees, cars, water and building models. Tree shapes are invented; positions and sizes come from the LiDAR.
- `japan.py`: the castle keep, gate, pagoda, herons, rowing boats and clouds that it places on the maps of Japan.
- `models` in a place: a swissBUILDINGS3D tile for clean roofs. `closeups`: middle of each detail image, in metres. A square `tmp/<place>/closeup_<name>.png`, rendered separately, is used instead.
