"""Trees, cars, building models and wet water on top of the relief, for render_map.py.
Positions and sizes come from prep_map.py; the shapes of the trees and cars are invented."""
import math
import os

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

import japan

CARS = ("#f4f4f2", "#c9cdd1", "#8b9299", "#3c4248", "#b8382f", "#35608f", "#f4f4f2", "#5b6066")


def linear(rgb):
    """sRGB from 0 to 255, or a hex code, as Blender's linear colours."""
    if isinstance(rgb, str):
        rgb = [int(rgb[i:i + 2], 16) for i in (1, 3, 5)]
    c = np.asarray(rgb, float) / 255
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def maths(tree, operation, *values):
    """A math node; the values are numbers or the outputs of other nodes."""
    node = tree.nodes.new("ShaderNodeMath")
    node.operation = operation
    for socket, value in zip(node.inputs, values):
        if isinstance(value, (int, float)):
            socket.default_value = value
        else:
            tree.links.new(value, socket)
    return node.outputs[0]


def new_material(name, colour=None, roughness=1, specular=0):
    """Without a colour, each object brings its own."""
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    tree = material.node_tree
    bsdf = tree.nodes["Principled BSDF"]
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Specular IOR Level"].default_value = specular
    if colour is None:
        tree.links.new(tree.nodes.new("ShaderNodeObjectInfo").outputs["Color"], bsdf.inputs["Base Color"])
    else:
        bsdf.inputs["Base Color"].default_value = (*linear(colour), 1)
    return material


def new_mesh(name, vertices, faces, material):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v) for v in vertices], [], [tuple(map(int, f)) for f in faces])
    mesh.materials.append(material)
    return mesh


def broadleaf(seed, material, leaves=5200):
    """An irregular crown, 1 wide and 1 high: a few uneven boughs covered with small tilted leaves."""
    rng = np.random.default_rng(seed)
    n = rng.integers(7, 11)
    angle, out = np.sort(rng.uniform(0, 2 * math.pi, n)), rng.uniform(0.3, 0.62, n)
    boughs = np.c_[out * np.cos(angle), out * np.sin(angle), rng.uniform(-0.28, 0.22, n)]
    boughs = np.r_[boughs, [[*rng.uniform(-0.15, 0.15, 2), 0.22]], [[*rng.uniform(-0.15, 0.15, 2), -0.05]]]
    radius = np.r_[rng.uniform(0.3, 0.5, n), 0.5, 0.6]
    bm = bmesh.new()
    for c, r in zip(boughs, radius):  # solid inside, so that no ground shows through
        bmesh.ops.create_icosphere(bm, subdivisions=2, radius=r * 0.86, matrix=Matrix.Translation(c))
    vertices = [tuple(v.co) for v in bm.verts]
    bm.verts.index_update()
    faces = [tuple(v.index for v in f.verts) for f in bm.faces]
    bm.free()
    bough = rng.choice(len(boughs), leaves, p=radius ** 2 / (radius ** 2).sum())
    way = rng.normal(size=(leaves, 3))
    way[:, 2] = np.abs(way[:, 2]) * 1.2 - 0.3
    way /= np.linalg.norm(way, axis=1)[:, None]
    at = boughs[bough] + way * (radius[bough] * rng.uniform(0.84, 1.1, leaves))[:, None]
    hidden = (np.linalg.norm(at[:, None] - boughs, axis=2) < radius * 0.8).any(1)
    for p, w in zip(at[~hidden], way[~hidden]):
        normal = w + rng.normal(size=3) * 0.38
        a = np.cross(normal, rng.normal(size=3))
        b = np.cross(normal, a)
        size = rng.uniform(0.035, 0.07)
        a, b = a / np.linalg.norm(a) * size * 1.5, b / np.linalg.norm(b) * size
        faces.append(range(len(vertices), len(vertices) + 4))
        vertices += [p + a, p + b, p - a, p - b]
    v = np.array(vertices)
    v[:, :2] /= np.percentile(np.hypot(v[:, 0], v[:, 1]), 98)
    v[:, 2] = (v[:, 2] - v[:, 2].max()) / np.ptp(v[:, 2])
    return new_mesh("broadleaf", v, faces, material)


def conifer(seed, material, layers=16, branches=15):
    rng = np.random.default_rng(seed)
    vertices, faces = [], []
    for k in range(layers):
        z, turn, top = -1 + k / layers, rng.uniform(0, 6), len(vertices)
        vertices.append((0, 0, z + 2.6 / layers))
        for i in range(2 * branches):  # tips and the gaps between them
            r = (1 - k / layers) * (0.78 if i % 2 else 1) * rng.uniform(0.85, 1.06)
            a = turn + math.pi * i / branches
            vertices.append((r * math.cos(a), r * math.sin(a), z + (0.03 if i % 2 else -0.05)))
        faces += [(top, top + 1 + i, top + 1 + (i + 1) % (2 * branches)) for i in range(2 * branches)]
    return new_mesh("conifer", vertices, faces, material)


def car_mesh():
    bm = bmesh.new()

    def block(length, width, bottom, top, back=0, taper=1):
        corners = bmesh.ops.create_cube(bm, size=1)["verts"]
        for v in corners:
            t = taper if v.co.z > 0 else 1
            v.co = Vector((v.co.x * length * t + back, v.co.y * width * t, bottom if v.co.z < 0 else top))
        return corners
    body = block(4.4, 1.8, 0.25, 0.95)
    bmesh.ops.bevel(bm, geom=list({e for v in body for e in v.link_edges}), offset=0.25, segments=3, affect="EDGES")
    windows = len(bm.faces)
    block(2.5, 1.62, 0.93, 1.42, -0.2, 0.82)
    roof = len(bm.faces)
    block(1.75, 1.3, 1.42, 1.47, -0.2, 0.97)
    for i, face in enumerate(bm.faces):
        face.material_index = int(windows <= i < roof)
    mesh = bpy.data.meshes.new("car")
    bm.to_mesh(mesh)
    bm.free()
    mesh.materials.append(new_material("paint", None, 0.35, 0.5))
    mesh.materials.append(new_material("glass", "#2f3a43", 0.15, 0.5))
    return mesh


def ferry_mesh(length, width):
    """A passenger ferry in metres, bow towards +x and the waterline at 0. Shapes invented."""
    colours = {"hull": "#24476b", "white": "#fbfaf6", "deck": "#c3b89f", "glass": "#2b3640", "floor": "#9fb2bb", "seat": "#2f6f9f", "raft": "#e8672c", "metal": "#6d757c"}
    names, vertices, faces, kinds = list(colours), [], [], []

    def skin(rings, kind, closed=True):
        """Join outlines of (x, y, z) of equal length, one above the other, and close the last one."""
        start, n = len(vertices), len(rings[0])
        for ring in rings:
            vertices.extend(ring)
        for k in range(len(rings) - 1):
            faces.extend((start + k * n + i, start + k * n + (i + 1) % n, start + (k + 1) * n + (i + 1) % n, start + (k + 1) * n + i) for i in range(n))
        if closed:
            faces.append(tuple(range(start + (len(rings) - 1) * n, start + len(rings) * n)))
        kinds.extend([names.index(kind)] * (len(faces) - len(kinds)))

    def outline(back, front, breadth, z, nose, round_stern=0.08):
        """Seen from above: straight sides, a curved front that is nose long, slightly rounded corners at the back."""
        t = np.linspace(0, 1, 40)
        x = back + (front - back) * t
        half = np.ones(40)
        ahead = np.clip((x - (front - nose)) / nose, 0, 1)
        half *= (1 - ahead ** 2.2) ** 0.8
        half *= 1 - round_stern * np.clip(1 - (x - back) / 1.2, 0, 1) ** 2
        side = np.c_[x, half * breadth / 2, np.full(40, z)]
        return np.r_[side, (side * (1, -1, 1))[::-1]]

    def box(x, y, z0, z1, long, wide, kind):
        ring = np.array([(-1, -1), (1, -1), (1, 1), (-1, 1)]) * (long / 2, wide / 2) + (x, y)
        skin([np.c_[ring, np.full(4, z)] for z in (z0, z1)], kind)

    a, b = -length / 2, length / 2
    bow = length * 0.42
    skin([outline(a + 0.4, b - 2.2, width * 0.84, -0.6, bow), outline(a, b - 0.2, width * 0.98, 1.3, bow)], "hull")
    skin([outline(a, b - 0.2, width * 0.98, 1.3, bow), outline(a - 0.05, b, width, 2.5, bow),  # bulwark
          outline(a + 0.2, b - 0.5, width - 0.5, 2.5, bow), outline(a + 0.2, b - 0.5, width - 0.5, 1.6, bow)], "white", closed=False)
    skin([outline(a + 0.2, b - 0.5, width - 0.5, 1.6, bow)] * 2, "deck")
    # saloon with a band of windows, and the open deck on top of it
    c, d, nose = a + length * 0.07, b - length * 0.2, length * 0.16
    skin([outline(c, d, width * 0.8, z, nose) for z in (1.6, 2.4)], "white")
    skin([outline(c - 0.03, d + 0.03, width * 0.8 + 0.06, z, nose) for z in (2.4, 3.5)], "glass")
    skin([outline(c - 0.4, d + 0.4, width * 0.88, z, nose) for z in (3.8, 4.1)], "white")
    skin([outline(c - 0.1, d + 0.1, width * 0.82, 4.12, nose)] * 2, "floor")
    skin([outline(c - 0.4, d + 0.4, width * 0.88, 5.1, nose), outline(c - 0.25, d + 0.25, width * 0.88 - 0.3, 5.1, nose),
          outline(c - 0.25, d + 0.25, width * 0.88 - 0.3, 4.12, nose)], "white", closed=False)  # railing
    # wheelhouse
    front = d - length * 0.03
    back = front - length * 0.17
    skin([outline(back, front, width * 0.5, z, 2.2) for z in (4.1, 5.1)], "white")
    skin([outline(back - 0.02, front + 0.02, width * 0.5 + 0.04, z, 2.2) for z in (5.1, 6.2)], "glass")
    skin([outline(back - 0.3, front + 0.5, width * 0.58, z, 2.4) for z in (6.3, 6.6)], "white")
    box((back + front) / 2 - 0.6, 0, 6.6, 9.0, 0.2, 0.2, "metal")
    box((back + front) / 2 - 0.6, 0, 7.8, 8.0, 0.3, 2.2, "metal")
    # rows of benches on both sides of the aisle, then an awning, funnels and life rafts
    for x in np.arange(c + 1.2, back - 3.6, 1.15):
        for side in (-1, 1):
            box(x, side * width * 0.215, 4.12, 4.6, 0.5, width * 0.27, "seat")
            box(x - 0.25, side * width * 0.215, 4.6, 5.0, 0.12, width * 0.27, "seat")
    box(back - 1.6, 0, 6.0, 6.15, 3.0, width * 0.7, "white")
    for side in (-1, 1):
        for x in (back - 2.9, back - 0.4):
            box(x, side * width * 0.32, 4.1, 6.0, 0.12, 0.12, "metal")
        box(back - 1.6, side * width * 0.2, 6.15, 7.3, 1.3, 0.8, "hull")
        box(back - 1.6, side * width * 0.2, 7.3, 7.35, 0.9, 0.45, "metal")
        for x in (front + 1.0, a + length * 0.045):
            box(x, side * width * 0.27, 1.6 if x < c else 4.12, 2.3 if x < c else 4.7, 1.0, 0.6, "raft")
    box(b - length * 0.13, 0, 1.6, 2.2, 1.3, 0.9, "metal")  # winch
    mesh = bpy.data.meshes.new("ferry")
    mesh.from_pydata([tuple(map(float, v)) for v in vertices], [], faces)
    for name, colour in colours.items():
        mesh.materials.append(new_material(name, colour, 0.5, 0.3))
    mesh.polygons.foreach_set("material_index", kinds)
    return mesh


def tile_courses(material, colour, metre):
    """Faint lines of equal height on sloping roofs."""
    tree = material.node_tree
    geometry, position, normal, mix = (tree.nodes.new("ShaderNode" + n) for n in ("NewGeometry", "SeparateXYZ", "SeparateXYZ", "Mix"))
    tree.links.new(geometry.outputs["Position"], position.inputs[0])
    tree.links.new(geometry.outputs["True Normal"], normal.inputs[0])
    lines = maths(tree, "SINE", maths(tree, "MULTIPLY", position.outputs["Z"], 2 * math.pi / (0.62 * metre)))
    sloping = maths(tree, "LESS_THAN", maths(tree, "ABSOLUTE", normal.outputs["Z"]), 0.97)
    mix.data_type = "RGBA"
    tree.links.new(maths(tree, "MULTIPLY", lines, sloping), mix.inputs[0])
    mix.inputs[6].default_value, mix.inputs[7].default_value = (*linear(colour), 1), (*linear(colour) * 0.84, 1)
    tree.links.new(mix.outputs[2], tree.nodes["Principled BSDF"].inputs["Base Color"])


def wet(ground, path, metre):
    """A soft shine and small waves where the map shows water."""
    tree = ground.node_tree
    bsdf = tree.nodes["Principled BSDF"]
    image, geometry, waves, bump = (tree.nodes.new("ShaderNode" + n) for n in ("TexImage", "NewGeometry", "TexNoise", "Bump"))
    image.image = bpy.data.images.load(path)
    image.image.colorspace_settings.name = "Non-Color"
    image.extension = "EXTEND"
    water = image.outputs["Color"]
    tree.links.new(maths(tree, "SUBTRACT", 1, maths(tree, "MULTIPLY", water, 0.55)), bsdf.inputs["Roughness"])
    tree.links.new(maths(tree, "MULTIPLY", water, 0.3), bsdf.inputs["Specular IOR Level"])
    for name, value in (("Scale", 0.22 / metre), ("Detail", 1), ("Distortion", 0.6)):
        waves.inputs[name].default_value = value
    tree.links.new(geometry.outputs["Position"], waves.inputs["Vector"])
    bump.inputs["Distance"].default_value = 0.5 * metre
    tree.links.new(maths(tree, "MULTIPLY", water, 0.5), bump.inputs["Strength"])
    tree.links.new(waves.outputs["Fac"], bump.inputs["Height"])
    tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])


def add_objects(folder, ground, corner, metre, exaggeration):
    """corner: bottom left of the map in Blender units. metre: length of one in Blender units."""
    data = np.load(os.path.join(folder, "objects.npz"))
    rng = np.random.default_rng(3)
    scale = np.array((metre, metre, metre * exaggeration))

    def add(mesh, at, size, turn, colour):
        thing = bpy.data.objects.new(mesh.name, mesh)
        thing.location, thing.scale, thing.rotation_euler = at * scale + (*corner, 0), size * scale, (0, 0, turn)
        thing.color = (*np.clip(colour, 0, 1), 1)
        bpy.context.scene.collection.objects.link(thing)

    for name, colour in (("roofs", data["roof_colour"]), ("walls", "#efe3cf")):
        corners = (data[name] * scale + (*corner, 0)).reshape(-1, 3)
        if len(corners):
            material = new_material(name, colour)
            if name == "roofs":
                tile_courses(material, colour, metre * exaggeration)
            mesh = new_mesh(name, corners, np.arange(len(corners)).reshape(-1, 3), material)
            bpy.context.scene.collection.objects.link(bpy.data.objects.new(name, mesh))

    leaf = new_material("leaf")
    broad, firs = [broadleaf(i, leaf) for i in range(8)], [conifer(i, leaf) for i in range(3)]
    for (x, y, z, height, radius), colour in zip(data["trees"], linear(data["leaves"]) * (1.03, 1.19, 1.08)):
        fir = height > 11 and height / radius > 5.5 and rng.random() < 0.45 and colour[1] > colour[0]  # a guess: some of the tall narrow ones
        width = radius * (1.2 if fir else 1.14) * rng.uniform(0.95, 1.08)
        size = np.array((width, width * rng.uniform(0.92, 1.08), height * 0.85 if fir else min(height * 0.85, 1.9 * radius)))
        add(firs[rng.integers(3)] if fir else broad[rng.integers(8)], np.array((x, y, z + height * 1.03)), size,
            rng.uniform(0, 2 * math.pi), colour * ((0.55, 0.72, 0.75) if fir else 1))

    if len(data["cars"]):
        car = car_mesh()
        for x, y, z, angle in data["cars"]:
            add(car, np.array((x, y, z)), np.ones(3), angle + math.pi * rng.integers(2), linear(CARS[rng.integers(len(CARS))]))

    for x, y, z, angle, length, width in data["ferries"]:
        add(ferry_mesh(length, width), np.array((x, y, z)), np.ones(3), angle, np.ones(3))

    if len(data["rowboats"]):
        kinds = [japan.rowboat_mesh(colour) for colour in ("#fbf7ee", "#e2553f", "#f2c14b", "#3f7fb5")]
        for k, (x, y, z, angle) in enumerate(data["rowboats"]):
            add(kinds[k % 4], np.array((x, y, z)), np.full(3, 1.7), angle, np.ones(3))  # larger than life, to be seen
    for name, kinds, size in (
            ("deer", [lambda k=k: japan.deer_mesh(k == 1) for k in range(3)], 2.6),  # also larger than life
            ("visitors", [lambda c=c, k=k: japan.visitor_mesh(c, k % 3 == 0) for k, c in enumerate(
                ("#e2553f", "#3f6fa5", "#f4efe4", "#f2c14b", "#5b8f6a", "#d97a9b", "#e2553f", "#54505a"))], 1.9)):
        if len(data[name]):
            kinds = [make() for make in kinds]
            for k, (x, y, z, angle) in enumerate(data[name]):
                add(kinds[k % len(kinds)], np.array((x, y, z)), np.full(3, size), angle, np.ones(3))
    for x, y, z, angle, kind in data["halls"]:
        add(japan.hall_mesh(list(japan.HALLS)[int(kind)]), np.array((x, y, z)), np.ones(3), angle, np.ones(3))
    for kind, model in (("torii", japan.torii_mesh), ("pagodas", japan.pagoda_mesh)):
        for x, y, z, angle, size, *storeys in data[kind]:
            add(model(*storeys), np.array((x, y, z)), np.full(3, size), angle, np.ones(3))
    for x, y, z, angle in data["keep"]:
        add(japan.keep_mesh(), np.array((x, y, z)), np.ones(3), angle, np.ones(3))
    if len(data["herons"]):
        beats = [japan.heron_mesh(beat) for beat in (0.25, 0.9, -0.5)]
        for k, (x, y, z, angle, span) in enumerate(data["herons"]):
            add(beats[k % 3], np.array((x, y, z)), np.full(3, span), angle, np.ones(3))
    if len(data["clouds"]):
        white = japan.cloud_material(data["clouds"][0][4] * metre)
        for k, (x, y, z, angle, length) in enumerate(data["clouds"]):
            add(japan.cloud_mesh(k, white), np.array((x, y, z)), np.full(3, length), angle, np.ones(3))

    if data["cloud_sea"].size:
        sea = japan.cloud_sea_mesh(data["cloud_sea"], japan.cloud_material(60 * metre, 1 / 45))
        add(sea, np.zeros(3), np.ones(3), 0, np.ones(3))

    wet(ground, os.path.join(folder, "water.png"), metre)
