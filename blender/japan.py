"""A castle keep, temple halls, deer, visitors, herons, rowing boats and clouds for the maps of Japan, for objects3d.py.
The keep of Himeji: position, size and roof heights are measured in the LiDAR, the details are simplified by hand."""
import math

import bmesh
import bpy
import numpy as np
from mathutils import Matrix

# every roof from below: half length, half width and height of its edge above the foot of the stone base, in metres
ROOFS = ((18.3, 14.2, 18.6), (16.5, 12.4, 23.0), (14.0, 10.8, 28.2), (11.4, 9.2, 34.2), (8.6, 7.2, 40.8))
RIDGE = 46.2
MATERIALS = {"tile": "#8fa0b0", "joint": "#dfe5e8", "plaster": "#fffdf7", "stone": "#c9bda4", "dark": "#4a4f57", "gold": "#f2b632"}


class Builder:
    def __init__(self):
        self.vertices, self.faces, self.kinds = [], [], []

    def grid(self, rows, kind, closed=False):
        """rows: lists of points of equal length. kind: one material, or a function of the column."""
        start, n = len(self.vertices), len(rows[0])
        for row in rows:
            self.vertices.extend(tuple(map(float, p)) for p in row)
        for r in range(len(rows) - 1):
            for c in range(n if closed else n - 1):
                d = (c + 1) % n
                self.faces.append([start + r * n + c, start + r * n + d, start + (r + 1) * n + d, start + (r + 1) * n + c])
                self.kinds.append(kind(c) if callable(kind) else kind)

    def polygon(self, points, kind):
        start = len(self.vertices)
        self.vertices.extend(tuple(map(float, p)) for p in points)
        self.faces.append(list(range(start, start + len(points))))
        self.kinds.append(kind)

    def beam(self, a, b, size, kind):
        """A square bar from a to b."""
        a, b = np.asarray(a, float), np.asarray(b, float)
        way = (b - a) / np.linalg.norm(b - a)
        side = np.cross(way, (0, 0, 1) if abs(way[2]) < 0.9 else (1, 0, 0))
        side *= size / 2 / np.linalg.norm(side)
        up = np.cross(side, way)
        ring = [side + up, side - up, -side - up, up - side]
        self.grid([[a + r for r in ring], [b + r for r in ring]], kind, closed=True)
        self.polygon([a + r for r in ring], kind)
        self.polygon([b + r for r in ring], kind)

    def mesh(self, name, materials):
        from objects3d import new_material
        names = list(materials)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(self.vertices, [], self.faces)
        for key, colour in materials.items():
            mesh.materials.append(new_material(f"{name} {key}", colour, 0.6, 0.3 if key == "gold" else 0.1))
        mesh.polygons.foreach_set("material_index", [names.index(k) for k in self.kinds])
        mesh.update()
        return mesh


def outline(half, z):
    x, y = half
    return [(-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]


def sides(half):
    """The four sides of a rectangle: middle, direction along it, direction outwards, half length."""
    x, y = half
    return [((0, -y), (1, 0), (0, -1), x), ((x, 0), (0, 1), (1, 0), y), ((0, y), (-1, 0), (0, 1), x), ((-x, 0), (0, -1), (-1, 0), y)]


def skirt(b, inner, top, outer, edge):
    """A hipped roof around a wall: hollow slope, corners that turn up, and rows of tiles with white plaster between them."""
    for (m0, along, out, h0), (m1, _, _, h1) in zip(sides(inner), sides(outer)):
        columns = 4 * round(h1 / 0.42) + 1
        share = np.linspace(-1, 1, columns)
        rows = []
        for t in np.linspace(0, 1, 9):
            half, middle = h0 + (h1 - h0) * t, np.array(m0) + (np.array(m1) - m0) * t
            z = edge + (top - edge) * (1 - t) ** 1.5 + 1.0 * t ** 2 * np.abs(share) ** 5
            z = z + 0.12 * (np.arange(columns) % 4 == 0)
            rows.append([(*(middle + np.array(along) * s * half), h) for s, h in zip(share, z)])
        b.grid(rows, lambda c: "joint" if c % 4 == 0 else "tile")
        lip = np.array(rows[-1])
        b.grid([lip + (*(-0.3 * np.array(out)), 0.3), lip + (*(0.15 * np.array(out)), 0.2), lip + (*(0.15 * np.array(out)), -0.45)], "plaster")
        b.grid([lip + (*(0.1 * np.array(out)), -0.45), [(p[0] * inner[0] / outer[0], p[1] * inner[1] / outer[1], edge - 0.3) for p in lip]], "plaster")
    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):  # hip ridges
        line = [(sx * (inner[0] + (outer[0] - inner[0]) * t), sy * (inner[1] + (outer[1] - inner[1]) * t),
                 edge + (top - edge) * (1 - t) ** 1.5 + t ** 2 + 0.25) for t in np.linspace(0, 1, 7)]
        for p, q in zip(line, line[1:]):
            b.beam(p, q, 0.55, "joint")


def gable(b, tier, side, shift, half, rise, reach=0.86):
    """A triangular gable on a roof: tiles left and right of a ridge that points outwards, white plaster in front."""
    outer, edge = ROOFS[tier][:2], ROOFS[tier][2]
    middle, along, out, _ = sides(outer)[side]
    middle, along, out = (np.array((*v, 0.0)) for v in (middle, along, out))
    front = middle + along * shift + out * (reach - 1) * 3.6 + (0, 0, edge + 0.4)
    back = front - out * 5.5
    n = 9
    for s in (-1, 1):
        t = np.linspace(0, 1, n)
        fall = [along * s * half * v + np.array((0, 0, rise * (1 - v) ** 1.35)) for v in t]
        lines = [[p + front * (1 - w) + back * w for p in fall] for w in np.linspace(0, 1, 23)]
        for k, (p, q) in enumerate(zip(lines, lines[1:])):
            b.grid([p, q], "joint" if k % 4 == 0 else "tile")
        for p, q in zip(lines[0], lines[0][1:]):
            b.beam(p, q, 0.3, "plaster")
    b.polygon([front - out * 0.35 - along * half, front - out * 0.35 + along * half, front - out * 0.35 + (0, 0, rise)], "plaster")
    b.beam(front + (0, 0, rise + 0.2), back + (0, 0, rise + 0.2), 0.6, "joint")


def gabled(b, x, y, edge, ridge):
    """The top roof: a hipped skirt with a gabled roof on it. Returns half the length of the ridge."""
    long, deep, waist = x - 2.3, y - 3.0, edge + 1.7
    skirt(b, (long, deep), waist, (x, y), edge)
    for s in (-1, 1):
        rows = []
        n = 4 * round(long / 0.42) + 1
        for t in np.linspace(0, 1, 9):
            z = waist + (ridge - waist) * (1 - t) ** 1.25
            rows.append([(u, s * deep * t, z + 0.12 * (i % 4 == 0)) for i, u in enumerate(np.linspace(-long - 0.5, long + 0.5, n))])
        b.grid(rows, lambda c: "joint" if c % 4 == 0 else "tile")
        b.polygon([(s * long, -deep, waist), (s * long, deep, waist), (s * long, 0, ridge - 0.1)], "plaster")
        for w in (-1, 1):
            b.beam((s * (long + 0.5), 0, ridge), (s * (long + 0.5), w * deep, waist + 0.1), 0.45, "plaster")
    b.beam((-long - 0.6, 0, ridge + 0.35), (long + 0.6, 0, ridge + 0.35), 0.8, "joint")
    return long


def keep_mesh():
    b = Builder()
    first = ROOFS[0]
    # the stone base widens towards its foot in a curve
    b.grid([outline((first[0] - 1.8 + 3.4 * (1 - t) ** 2, first[1] - 1.8 + 3.4 * (1 - t) ** 2), 14.5 * t) for t in np.linspace(0, 1, 8)], "stone", closed=True)
    b.polygon(outline((first[0] - 1.8, first[1] - 1.8), 14.5), "stone")
    foot = 14.5
    for k, (x, y, edge) in enumerate(ROOFS):
        wall = (x - 2.0, y - 2.0)
        b.grid([outline(wall, foot), outline(wall, edge + 0.3)], "plaster", closed=True)
        if k + 1 < len(ROOFS):
            inner = (ROOFS[k + 1][0] - 2.0, ROOFS[k + 1][1] - 2.0)
            skirt(b, inner, edge + 2.5, (x, y), edge)
            foot = edge + 2.3
    x, y, edge = ROOFS[-1]
    long = gabled(b, x, y, edge, RIDGE)
    for s in (-1, 1):  # golden fish with raised tails at the ends of the ridge
        for a, c, size in (((long - 0.2, 0.7), (long - 1.0, 1.1), 0.75), ((long - 0.2, 0.7), (long + 0.35, 2.1), 0.5), ((long + 0.35, 2.1), (long - 0.1, 2.8), 0.7)):
            b.beam((s * a[0], 0, RIDGE + a[1]), (s * c[0], 0, RIDGE + c[1]), size * 1.25, "gold")
    # sides: 0 and 2 are the long ones
    for side in (1, 3):
        gable(b, 1, side, 0, 6.6, 4.9)
        gable(b, 3, side, 0, 3.0, 2.4)
    for side in (0, 2):
        for shift in (-6.4, 6.4):
            gable(b, 2, side, shift, 3.5, 2.9)
        gable(b, 1, side, 0, 4.6, 3.6)
        gable(b, 3, side, 0, 3.2, 2.3)
    return b.mesh("keep", MATERIALS)


def column(b, x, y, bottom, top, low, high, kind):
    """A round pillar that gets narrower."""
    a = np.linspace(0, 2 * np.pi, 16, endpoint=False)
    b.grid([[(x + r * np.cos(v), y + r * np.sin(v), z) for v in a] for r, z in ((low, bottom), ((low + high) / 2 * 0.95, (bottom + top) / 2), (high, top))], kind, closed=True)


def torii_mesh():
    """The great gate of Itsukushima in the sea, 24 m long, with its ridge along x."""
    b = Builder()
    for s in (-1, 1):
        column(b, s * 5.45, 0, -2, 13.6, 1.75, 1.2, "red")
        for t in (-1, 1):  # four smaller pillars hold it up
            column(b, s * 5.45, t * 4.6, -2, 8.2, 0.75, 0.6, "red")
            b.beam((s * 5.45, t * 4.6, 8.2), (s * 5.45, t * 4.6, 8.7), 1.9, "bark")
        for z in (3.2, 6.6):
            b.beam((s * 5.45, -5.6, z), (s * 5.45, 5.6, z), 0.7, "red")
    b.beam((-8.6, 0, 11.2), (8.6, 0, 11.2), 1.3, "red")
    b.beam((0, 0, 11.6), (0, 0, 14), 1.2, "gold")
    x = np.linspace(-1, 1, 25)
    for kind, long, wide, low, high in (("red", 11.6, 2.1, 13.2, 14.6), ("white", 11.7, 1.6, 14.6, 14.9), ("bark", 12.1, 1.15, 14.9, 16.1)):
        lift = 1.3 * np.abs(x) ** 2.5
        ring = [(-wide, low), (-wide, low + 0.35 * (high - low)), (0, high), (wide, low + 0.35 * (high - low)), (wide, low)]
        b.grid([[(u * long, y, z + v) for y, z in ring] for u, v in zip(x, lift)], kind, closed=True)
        for k in (0, -1):
            b.polygon([(x[k] * long, y, z + lift[k]) for y, z in ring], kind)
    return b.mesh("torii", {"red": "#e8482c", "bark": "#8d6246", "white": "#f6ead8", "gold": "#e2b04a"})


def pagoda_mesh(storeys):
    """A pagoda: 28 m high with five storeys, 21 m with three."""
    b, n = Builder(), int(storeys)
    for k in range(n):
        edge, outer, wall = 4 + 3.7 * k, 7.2 - 0.95 * k, 3 - 0.22 * k
        b.grid([outline((wall, wall), edge - 3.6), outline((wall, wall), edge + 0.2)], "plaster", closed=True)
        inner = 0.25 if k == n - 1 else wall
        skirt(b, (inner, inner), edge + (3.2 if k == n - 1 else 1.7), (outer, outer), edge)
    column(b, 0, 0, edge + 2.7, edge + 10.2, 0.35, 0.12, "gold")
    for z in np.linspace(edge + 4.7, edge + 8.2, 7):
        column(b, 0, 0, z, z + 0.2, 0.75, 0.75, "gold")
    return b.mesh("pagoda", {"tile": "#8d6246", "joint": "#a87a58", "plaster": "#e8482c", "gold": "#e2b04a"})


# the halls and gates of Todai-ji. Roofs from below: half length, half width and height of the edge; then the height of the
# ridge, and half its length for a hipped roof, None for a gabled one. Sizes from the outlines in OSM, the hall is 49 m high
HALLS = {"great": (((36.5, 31.5, 13), (28, 23.5, 27)), 46, 13), "gate": (((20.5, 11, 9.5), (18.5, 10, 17)), 24.5, None),
         "middle": (((16.8, 7.8, 7.5), (15, 7, 12.5)), 17.5, None)}


def hall_mesh(kind):
    """A temple hall with two roofs, its long side along x and its front towards -y."""
    b = Builder()
    roofs, ridge, half = HALLS[kind]
    foot = 0
    for (x, y, edge), following in zip(roofs, roofs[1:] + (None,)):
        overhang = 0.18 * y
        b.grid([outline((x - overhang, y - overhang), foot), outline((x - overhang, y - overhang), edge + 0.3)], "plaster", closed=True)
        if following:
            inner = (following[0] - 0.18 * following[1], 0.82 * following[1])
            foot = edge + 0.5 * (x - inner[0])
            skirt(b, inner, foot, (x, y), edge)
    if half is None:
        half = gabled(b, x, y, edge, ridge)
    else:
        skirt(b, (half, 0.25), ridge, (x, y), edge)
        b.beam((-half - 0.6, 0, ridge + 0.5), (half + 0.6, 0, ridge + 0.5), 1.3, "joint")
        for s in (-1, 1):  # golden tails at the ends of the ridge
            b.beam((s * half, 0, ridge + 0.6), (s * (half + 0.9), 0, ridge + 2.2), 1.9, "gold")
            b.beam((s * (half + 0.9), 0, ridge + 2.2), (s * (half + 0.1), 0, ridge + 3.6), 1.4, "gold")
        # the arched gable over the entrance
        x, y, edge = roofs[0]
        u = np.linspace(-1, 1, 33)
        arch = edge + 0.7 + 3.6 * (0.5 + 0.5 * np.cos(np.pi * u)) ** 0.8
        b.grid([[(6.5 * v, w, z + 0.12 * (i % 4 == 0)) for i, (v, z) in enumerate(zip(u, arch))] for w in np.linspace(-y - 0.6, -y + 8, 9)],
               lambda c: "joint" if c % 4 == 0 else "tile")
        front = [(6.5 * v, -y - 0.6, z) for v, z in zip(u, arch)]
        for p, q in zip(front, front[1:]):
            b.beam(p, q, 0.6, "gold")
    return b.mesh("hall " + kind, {"tile": "#6d97b3", "joint": "#a5c1d1", "plaster": "#f3e6d2", "gold": "#f2b632"})


def deer_mesh(antlers):
    """A deer of Nara, standing, 1.5 m long, its head towards +x."""
    b = Builder()
    a = np.linspace(0, 2 * np.pi, 12, endpoint=False)
    b.grid([[(x, w * np.cos(v), z + h * np.sin(v)) for v in a] for x, w, h, z in (
        (-0.62, 0.05, 0.06, 0.78), (-0.52, 0.19, 0.2, 0.75), (-0.2, 0.22, 0.24, 0.73), (0.2, 0.2, 0.23, 0.75), (0.42, 0.14, 0.18, 0.82),
        (0.62, 0.08, 0.1, 1.08), (0.7, 0.1, 0.1, 1.2), (0.86, 0.07, 0.07, 1.17), (0.96, 0.03, 0.03, 1.14))], "fur", closed=True)
    b.beam((-0.68, 0, 0.8), (-0.46, 0, 0.9), 0.24, "white")
    for x, y in ((0.28, 0.12), (0.28, -0.12), (-0.42, 0.13), (-0.42, -0.13)):
        b.beam((x, y, 0.65), (x, y, 0), 0.08, "fur")
    for i, x in enumerate((-0.36, -0.22, -0.08, 0.06, 0.2)):  # spots
        for s in (-1, 1):
            b.beam((x, s * (0.1 + 0.03 * (i % 2)), 0.93), (x + 0.05, s * (0.1 + 0.03 * (i % 2)), 0.95), 0.05, "white")
    for s in (-1, 1):
        b.beam((0.68, s * 0.08, 1.26), (0.6, s * 0.24, 1.32), 0.08, "fur")
        if antlers:
            b.beam((0.7, s * 0.05, 1.28), (0.5, s * 0.2, 1.62), 0.05, "horn")
            b.beam((0.58, s * 0.14, 1.48), (0.76, s * 0.2, 1.66), 0.045, "horn")
    return b.mesh("deer", {"fur": "#b9703a", "white": "#fff6e6", "horn": "#6b4a33"})


def visitor_mesh(colour, parasol):
    """A visitor, 1.7 m tall, some under a paper parasol."""
    b = Builder()
    column(b, 0, 0, 0, 1.4, 0.2, 0.24, "clothes")
    b.polygon([(0.24 * np.cos(v), 0.24 * np.sin(v), 1.4) for v in np.linspace(0, 2 * np.pi, 16, endpoint=False)], "clothes")
    column(b, 0, 0, 1.42, 1.72, 0.13, 0.1, "hair")
    b.polygon([(0.1 * np.cos(v), 0.1 * np.sin(v), 1.72) for v in np.linspace(0, 2 * np.pi, 16, endpoint=False)], "hair")
    if parasol:
        a = np.linspace(0, 2 * np.pi, 24, endpoint=False)
        b.grid([[(r * np.cos(v), r * np.sin(v), z) for v in a] for r, z in ((0.62, 1.95), (0.4, 2.08), (0.04, 2.2))], lambda c: "clothes" if c % 3 else "white", closed=True)
    return b.mesh("visitor", {"clothes": colour, "hair": "#33261f", "white": "#fff6e6"})


def rowboat_mesh(colour):
    """An open rowing boat of 4 m with two people and oars, bow towards +x."""
    b = Builder()
    t = np.linspace(-1, 1, 15)
    half = 0.68 * (1 - np.clip(t, 0, 1) ** 2.2) ** 0.7 * (1 - 0.25 * np.clip(-t, 0, 1) ** 3)

    def rim(share, z):
        return [(2 * u * (0.93 if share < 1 else 1), s * w * share, z) for s, us, ws in ((1, t, half), (-1, t[::-1], half[::-1])) for u, w in zip(us, ws)]
    b.grid([rim(0.8, -0.1), rim(1, 0.5), rim(0.82, 0.5)], "hull", closed=True)
    b.grid([rim(0.82, 0.5), rim(0.8, 0.12)], "wood", closed=True)
    b.polygon(rim(0.8, 0.12), "wood")
    for x in (-1.2, -0.1, 0.9):
        b.beam((x, -0.5, 0.4), (x, 0.5, 0.4), 0.26, "bench")
    for x, shirt in ((-1.2, "red"), (-0.1, "blue")):
        b.beam((x, 0, 0.4), (x, 0, 1.0), 0.46, shirt)
        b.beam((x, 0, 1.0), (x, 0, 1.3), 0.3, "hair")
    for s in (-1, 1):
        b.beam((-0.2, s * 0.35, 0.65), (0.5, s * 2.1, 0.15), 0.07, "bench")
        b.beam((0.45, s * 1.95, 0.18), (0.7, s * 2.55, 0.05), 0.2, "bench")
    return b.mesh("rowboat", {"hull": colour, "wood": "#c99a63", "bench": "#f0d9ae", "red": "#d9483b", "blue": "#35608f", "hair": "#3a2c26"})


def heron_mesh(beat):
    """A white heron in flight, 1 wide, flying towards +x. beat: how far its wings are raised."""
    b = Builder()
    for s in (-1, 1):
        # across the wing: distance from the body, front edge, back edge, height
        wing = [(0.03, 0.13, -0.13, 0), (0.14, 0.18, -0.13, 0.5), (0.26, 0.19, -0.11, 0.8), (0.38, 0.11, -0.12, 0.9), (0.46, 0.01, -0.13, 0.95), (0.5, -0.09, -0.13, 1)]
        b.grid([[(front + (back - front) * t, s * y, h * beat * 0.2 + 0.02 * math.sin(math.pi * t)) for t in np.linspace(0, 1, 5)] for y, front, back, h in wing],
               lambda c: "shade" if c == 3 else "white")
    t = np.linspace(0, 2 * math.pi, 10, endpoint=False)
    for spine, kind in (([(0.27, 0.015), (0.2, 0.04), (0.08, 0.055), (-0.08, 0.05), (-0.22, 0.03), (-0.27, 0.008)], "white"), ([(0.4, 0.003), (0.26, 0.014)], "bill")):
        b.grid([[(x, r * math.cos(a), r * math.sin(a)) for a in t] for x, r in spine], kind, closed=True)
    for s in (-1, 1):
        b.beam((-0.24, s * 0.012, 0), (-0.42, s * 0.016, 0), 0.013, "leg")
    return b.mesh("heron", {"white": "#ffffff", "shade": "#dfe8ee", "bill": "#f0b030", "leg": "#3b3f45"})


def cloud_mesh(seed, material):
    """A puffy cloud about 1 long: many balls melted into one, with smaller bumps on top."""
    rng = np.random.default_rng(seed)
    bm = bmesh.new()
    n = 13
    middles = np.c_[np.linspace(-0.42, 0.42, n), rng.uniform(-0.1, 0.1, n), rng.uniform(-0.02, 0.03, n)]
    radius = 0.17 * np.cos(np.linspace(-1.2, 1.2, n)) * rng.uniform(0.75, 1.25, n)
    for m, r in zip(middles, radius):
        bmesh.ops.create_icosphere(bm, subdivisions=3, radius=r, matrix=Matrix.Translation(m))
        for _ in range(22):
            way = rng.normal(size=3)
            way[2] = abs(way[2]) * 0.8
            way /= np.linalg.norm(way)
            bmesh.ops.create_icosphere(bm, subdivisions=3, radius=r * rng.uniform(0.15, 0.5), matrix=Matrix.Translation(m + way * r * 0.92))
    mesh = bpy.data.meshes.new("cloud")
    bm.to_mesh(mesh)
    bm.free()
    thing = bpy.data.objects.new("cloud", mesh)
    bpy.context.scene.collection.objects.link(thing)
    remesh = thing.modifiers.new("Melt", "REMESH")
    remesh.mode, remesh.voxel_size, remesh.use_smooth_shade = "VOXEL", 0.009, True
    smooth = thing.modifiers.new("Smooth", "SMOOTH")
    smooth.factor, smooth.iterations = 0.5, 9
    melted = bpy.data.meshes.new_from_object(thing.evaluated_get(bpy.context.evaluated_depsgraph_get()))
    bpy.data.objects.remove(thing)
    melted.materials.clear()
    melted.materials.append(material)
    return melted


def cloud_material(length, noise_scale=1):
    """Mist that is thick in the middle and frays at the rim. length: of the cloud in Blender units."""
    material = bpy.data.materials.new("cloud")
    material.use_nodes = True
    tree = material.node_tree
    tree.nodes.remove(tree.nodes["Principled BSDF"])
    mist = tree.nodes.new("ShaderNodeVolumePrincipled")
    mist.inputs["Color"].default_value = (0.97, 0.98, 1, 1)
    mist.inputs["Anisotropy"].default_value = 0.1
    mist.inputs["Emission Color"].default_value = (0.8, 0.9, 1, 1)
    mist.inputs["Emission Strength"].default_value = 1.5 / length
    where, noise, ramp = (tree.nodes.new(f"ShaderNode{n}") for n in ("TexCoord", "TexNoise", "MapRange"))
    noise.inputs["Scale"].default_value = 9 * noise_scale
    noise.inputs["Detail"].default_value = 5
    for name, value in (("From Min", 0.38), ("From Max", 0.62), ("To Min", 0), ("To Max", 55 / length)):
        ramp.inputs[name].default_value = value
    tree.links.new(where.outputs["Object"], noise.inputs["Vector"])
    tree.links.new(noise.outputs["Fac"], ramp.inputs["Value"])
    tree.links.new(ramp.outputs["Result"], mist.inputs["Density"])
    tree.links.new(mist.outputs["Volume"], tree.nodes["Material Output"].inputs["Volume"])
    bpy.context.scene.cycles.volume_bounces = 12
    return material


def cloud_sea_mesh(top, material):
    """A closed body of cloud. top: heights of its surface, one per metre, from the north-west corner."""
    rows, cols = top.shape
    y, x = np.mgrid[:rows, :cols]
    x, y = x.ravel(), rows - y.ravel()
    x, y = np.where(x == cols - 1, cols + 1, x), np.where(y == 1, 0, y)  # up to the frame
    n = rows * cols
    ids = np.arange(n).reshape(rows, cols)
    cells = np.stack([ids[1:, :-1], ids[1:, 1:], ids[:-1, 1:], ids[:-1, :-1]], -1).reshape(-1, 4)
    rim = np.concatenate([ids[0, :-1], ids[:-1, -1], ids[-1, :0:-1], ids[:0:-1, 0]])
    after = np.roll(rim, -1)
    faces = np.concatenate([cells, cells[:, ::-1] + n, np.stack([rim, after, after + n, rim + n], -1)])
    mesh = bpy.data.meshes.new("cloud sea")
    mesh.from_pydata(np.concatenate([np.c_[x, y, top.ravel()], np.c_[x, y, np.full(n, top.min() - 150)]]).tolist(), [], faces.tolist())
    mesh.materials.append(material)
    return mesh
