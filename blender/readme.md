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
  `ronda`, `toledo`.
  Add your own to `PLACES` in `prep_map.py`.
- Add a percentage to the Blender command for a quick test: `-- tmp/conwy 35`.
- Results are in `tmp/<place>`: `poster.png` (with title and scale bar), `map.png`, and `map.blend` to adjust by hand.
- Light and vertical exaggeration are at the top of `render_map.py`.

- Colours: roads by class, OSM land cover (parks, pitches, courts, fields...), castles, town walls, churches and
  cathedrals in stone.
- `labels` in `PLACES` are the handwritten place names. Trees are split at the treetops, each with its own green.
  The ripples and the darker blue away from the shore are decoration, not measurements.
- `boats` and `cars` in `PLACES` draw what the LiDAR saw on the water and in the car parks. Position, direction and
  boat size are measured, the shapes and colours are made up.
- Houses missing from OSM come from [Overture Maps](https://overturemaps.org) and, with the 1 m data, from flat roofs in the LiDAR.

| Source | Data | Buildings and trees from | Download |
|---|---|---|---|
| `wales` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `england` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `rhineland` | 1 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `france` | 0.5 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `luxembourg` | 0.5 m surface and terrain models | OpenStreetMap outlines, height | automatic, only the map area |
| `switzerland` | classified point cloud | LiDAR classes | automatic, 1 km tiles |
| `spain` | classified point cloud | LiDAR classes | by hand, see below |

The Spanish [download site](https://centrodedescargas.cnig.es/CentroDescargas/lidar-tercera-cobertura) checks that
you are human, so save the tiles listed next to each place in `prep_map.py` into `tmp/<place>/input` yourself.

`layout.py` prints the credit for each source on the poster. Keep it when publishing.
