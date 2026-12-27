"""Render the images from prep_map.py with the geoblender recipe: plane, adaptive subdivision,
true displacement, orthographic camera and a sun from the north-west, plus the objects of objects3d.py. See readme.md.

blender -b -P render_map.py -- <folder> [percent of full size, default 100]
"""
import json
import math
import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from objects3d import add_objects

args = sys.argv[sys.argv.index("--") + 1:]
folder = os.path.abspath(args[0])
percent = int(args[1]) if len(args) > 1 else 100

with open(os.path.join(folder, "px.txt")) as f:  # from prep_map.py
    PIXELS_PER_METRE = int(f.read())
look = {}
if os.path.exists(os.path.join(folder, "look.json")):  # what this place changes
    with open(os.path.join(folder, "look.json")) as f:
        look = json.load(f)
EXAGGERATION = look.get("exaggeration", 1.3)
SUN_ALTITUDE = look.get("sun_altitude", 40)     # degrees; lower = longer shadows
SUN_SOFTNESS = 12     # degrees; geoblender uses 90 for mountains, a town needs crisper shadows

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

height = bpy.data.images.load(os.path.join(folder, "height.tif"))
height.colorspace_settings.name = "Non-Color"
colour = bpy.data.images.load(os.path.join(folder, "colour.png"))
width_px, height_px = height.size
sx, sy = width_px / 1000, height_px / 1000
units_per_metre = 2 * PIXELS_PER_METRE / 1000

# plane
bpy.ops.mesh.primitive_plane_add(size=2)
plane = bpy.context.object
plane.scale = (sx, sy, 1)
subdivision = plane.modifiers.new("Subdivision", "SUBSURF")
subdivision.subdivision_type = "SIMPLE"
subdivision.use_adaptive_subdivision = True

# material
material = bpy.data.materials.new("Map")
material.use_nodes = True
material.displacement_method = "BOTH"
plane.data.materials.append(material)
nodes, links = material.node_tree.nodes, material.node_tree.links
bsdf = nodes["Principled BSDF"]
bsdf.inputs["Roughness"].default_value = 1
bsdf.inputs["Specular IOR Level"].default_value = 0
height_node, colour_node = nodes.new("ShaderNodeTexImage"), nodes.new("ShaderNodeTexImage")
height_node.image, colour_node.image = height, colour
height_node.extension = colour_node.extension = "EXTEND"
displacement = nodes.new("ShaderNodeDisplacement")
displacement.inputs["Midlevel"].default_value = 0
displacement.inputs["Scale"].default_value = units_per_metre * EXAGGERATION
links.new(colour_node.outputs["Color"], bsdf.inputs["Base Color"])
links.new(height_node.outputs["Color"], displacement.inputs["Height"])
links.new(displacement.outputs["Displacement"], nodes["Material Output"].inputs["Displacement"])

add_objects(folder, material, (-sx, -sy), units_per_metre, EXAGGERATION)

# sun from the north-west, plus soft sky light so shadows keep their colour
sun = bpy.data.objects.new("Sun", bpy.data.lights.new("Sun", "SUN"))
sun.data.energy = 3.0
sun.data.color = look.get("sun_colour", (1, 1, 1))
sun.data.angle = math.radians(SUN_SOFTNESS)
sun.rotation_euler = (0, math.radians(90 - SUN_ALTITUDE), math.radians(135))
scene.collection.objects.link(sun)
scene.world = bpy.data.worlds.new("Sky")
scene.world.use_nodes = True
background = scene.world.node_tree.nodes["Background"]
background.inputs["Color"].default_value = (*look.get("sky", (0.88, 0.94, 1)), 1)
background.inputs["Strength"].default_value = look.get("sky_strength", 0.4)

# camera
camera = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
camera.data.type = "ORTHO"
camera.data.ortho_scale = 2 * max(sx, sy)
camera.location = (0, 0, 100)  # above any mountain
camera.data.clip_end = 200
scene.collection.objects.link(camera)
scene.camera = camera

# render
scene.render.engine = "CYCLES"
scene.render.resolution_x, scene.render.resolution_y = width_px, height_px
scene.render.resolution_percentage = percent
scene.view_settings.view_transform = "Standard"  # keep the map colours as designed
scene.cycles.samples = 128
scene.cycles.use_denoising = True
preferences = bpy.context.preferences.addons["cycles"].preferences
try:
    preferences.compute_device_type = "OPTIX"
    preferences.refresh_devices()
    scene.cycles.device = "GPU"
except TypeError:
    print("No OptiX GPU, rendering on the CPU")

scene.render.filepath = os.path.join(folder, "map.png")
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(folder, "map.blend"))
bpy.ops.render.render(write_still=True)
