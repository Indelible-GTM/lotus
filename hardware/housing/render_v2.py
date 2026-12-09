"""Preview renders of the V2 housing (Blender, Cycles).

    blender -b --factory-startup -P hardware/housing/render_v2.py -- hardware/housing/build_v2 board.stl out_dir [v1_build_dir] [only]

board.stl: Seeed's board STEP converted to STL and moved to the housing frame (translate -150, +80, -1.11 mm).
v1_build_dir: hardware/housing/build from housing.py, for the V1-next-to-V2 picture (skipped if missing).
only: comma-separated picture names, to redo just those.
"""
import bpy, sys, math, os, struct
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
BUILD, BOARD, OUT = argv[:3]
V1DIR = argv[3] if len(argv) > 3 and os.path.isdir(argv[3]) else None
ONLY = set(argv[4].split(",")) if len(argv) > 4 else None
os.makedirs(OUT, exist_ok=True)


def reset(res=(1800, 1100)):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"; sc.cycles.samples = 72; sc.cycles.use_denoising = True
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.image_settings.file_format = "JPEG"; sc.render.image_settings.quality = 90
    w = bpy.data.worlds.new("w"); sc.world = w; w.use_nodes = True
    w.node_tree.nodes["Background"].inputs[0].default_value = (0.93, 0.93, 0.94, 1)
    w.node_tree.nodes["Background"].inputs[1].default_value = 0.45
    sc.view_settings.view_transform = "AgX"
    return sc


def mat(name, rgb, rough=0.55):
    m = bpy.data.materials.new(name); m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*rgb, 1); b.inputs["Roughness"].default_value = rough
    return m


def load(path, m, loc=(0, 0, 0), rot=(0, 0, 0)):
    if not os.path.exists(path):              # the logo pieces exist only with LOTUS_HOUSING_LOGO=1
        return
    bpy.ops.wm.stl_import(filepath=path)
    o = bpy.context.selected_objects[0]
    o.data.materials.clear(); o.data.materials.append(m)
    o.location = loc; o.rotation_euler = [math.radians(a) for a in rot]
    return o


def floor(z):
    bpy.ops.mesh.primitive_plane_add(size=4000, location=(0, 0, z))
    bpy.context.object.data.materials.append(mat("floor", (0.86, 0.86, 0.87), 0.85))


def lights(k=1.0):
    bpy.ops.object.light_add(type="AREA", location=(-160, 260, 340)); l = bpy.context.object
    l.data.energy = 2.4e6 * k; l.data.size = 320; l.rotation_euler = (math.radians(-38), 0, math.radians(-150))
    bpy.ops.object.light_add(type="AREA", location=(300, -80, 220)); l = bpy.context.object
    l.data.energy = 0.8e6 * k; l.data.size = 260; l.rotation_euler = (math.radians(60), 0, math.radians(75))
    bpy.ops.object.light_add(type="AREA", location=(-60, -300, 160)); l = bpy.context.object
    l.data.energy = 0.45e6 * k; l.data.size = 260; l.rotation_euler = (math.radians(65), 0, math.radians(-10))


def camera(loc, target, lens=55):
    bpy.ops.object.camera_add(location=loc); c = bpy.context.object
    d = Vector(target) - Vector(loc); c.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()
    c.data.lens = lens; c.data.clip_end = 1e5; bpy.context.scene.camera = c


def render(name):
    bpy.context.scene.render.filepath = os.path.join(OUT, name); bpy.ops.render.render(write_still=True)


def stl_z(path):
    """(zmin, zmax) of a binary STL."""
    data = open(path, "rb").read(); n = struct.unpack("<I", data[80:84])[0]
    zs = [struct.unpack_from("<3f", data, 84 + 50 * i + 12 + 12 * k)[2] for i in range(n) for k in range(3)]
    return min(zs), max(zs)


B = lambda n: os.path.join(BUILD, n + ".stl")
ZRIM, ZTOP = stl_z(B("shell"))
WHITE, BLACK, GREY, PCB, SPK = (0.93, 0.93, 0.91), (0.035, 0.035, 0.04), (0.55, 0.57, 0.6), (0.05, 0.25, 0.12), (0.09, 0.09, 0.1)


def want(name):
    return ONLY is None or name in ONLY


def unit(shell_m, inlay_m, base_m, loc=(0, 0, 0), rot=(0, 0, 0), board=True):
    load(B("shell"), shell_m, loc, rot); load(B("logo_inlay"), inlay_m, loc, rot); load(B("base"), base_m, loc, rot)
    if os.path.exists(B("logo_island")):      # a mark with no island has no bean
        load(B("logo_island"), shell_m, loc, rot)
    if board:
        load(BOARD, mat("pcb", PCB, 0.4), loc, rot)
        load(B("speaker_ref"), mat("spk", SPK, 0.5), loc, rot)


if want("hero"):        # front three-quarter, white with the black logo
    reset(); floor(ZRIM); lights()
    unit(mat("shell", WHITE), mat("logo", BLACK, 0.45), mat("base", WHITE))
    camera((150, 215, 150), (0, 4, -12), 62); render("v2_hero.jpg")

if want("hero_black"):  # the colours of the first real build: black with a white logo
    reset(); floor(ZRIM); lights(1.5)
    unit(mat("shell", (0.045, 0.045, 0.05), 0.42), mat("logo", WHITE, 0.5), mat("base", (0.045, 0.045, 0.05), 0.42))
    camera((150, 215, 150), (0, 4, -12), 62); render("v2_hero_black.jpg")

if want("back"):        # cable side: USB-C, jack
    reset(); floor(ZRIM); lights()
    unit(mat("shell", WHITE), mat("logo", BLACK, 0.45), mat("base", WHITE))
    camera((95, -250, 85), (4, 0, -12), 62); render("v2_back.jpg")

if want("side"):        # the Mute key (9 o'clock), side on
    reset(); floor(ZRIM); lights()
    unit(mat("shell", WHITE), mat("logo", BLACK, 0.45), mat("base", WHITE))
    camera((-235, 95, 120), (0, 0, -8), 70); render("v2_side.jpg")

if want("exploded"):    # in the order and the way up it is put together: lid down, everything drops in
    reset((1500, 1900)); floor(-ZTOP); lights(1.1)
    R = (180, 0, 0)
    load(B("shell"), mat("shell", WHITE), (0, 0, 0), R)
    load(B("logo_inlay"), mat("logo", BLACK, 0.45), (0, 0, 20), R)
    if os.path.exists(B("logo_island")):
        load(B("logo_island"), mat("isl", WHITE), (0, 0, 30), R)
    load(BOARD, mat("pcb", PCB, 0.4), (0, 0, 46), R)
    load(B("speaker_ref"), mat("spk", SPK, 0.5), (0, 0, 78), R)
    load(B("base"), mat("base", GREY), (0, 0, 104), R)
    camera((250, -330, 235), (0, 0, 58), 60); render("v2_exploded.jpg")

if want("underside"):   # turned over: base, finger cups, arrow, sound slots
    reset(); floor(-ZTOP); lights()
    unit(mat("shell", WHITE), mat("logo", BLACK), mat("base", GREY), rot=(180, 0, 0))
    camera((120, -215, 190), (0, 0, 14), 62); render("v2_underside.jpg")

if want("base"):        # the base alone, and with the speaker in
    reset(); zb, _ = stl_z(B("base")); floor(zb); lights()
    load(B("base"), mat("base", GREY), (-62, 0, 0))
    load(B("base"), mat("base2", GREY), (62, 0, 0)); load(B("speaker_ref"), mat("spk", SPK, 0.5), (62, 0, 0))
    camera((0, -300, 310), (0, 2, zb + 6), 70); render("v2_base.jpg")

if want("inside"):      # shell lid down with the inlay and board dropped in, as you see it when assembling
    reset(); floor(-ZTOP); lights()
    load(B("shell"), mat("shell", WHITE), rot=(180, 0, 0)); load(B("logo_inlay"), mat("logo", BLACK), rot=(180, 0, 0))
    if os.path.exists(B("logo_island")):
        load(B("logo_island"), mat("isl", WHITE), rot=(180, 0, 0))
    load(BOARD, mat("pcb", PCB, 0.4), rot=(180, 0, 0))
    camera((110, -200, 230), (0, 0, 8), 62); render("v2_inside.jpg")

if want("empty"):       # shell lid down, empty: pins, standoffs, logo seat, grooves, lock channels
    reset(); floor(-ZTOP); lights()
    load(B("shell"), mat("shell", WHITE), rot=(180, 0, 0))
    camera((110, -200, 230), (0, 0, 8), 62); render("v2_shell_inside.jpg")

if want("v1_v2") and V1DIR:
    V = lambda n: os.path.join(V1DIR, n + ".stl")
    z1 = stl_z(V("puck_body"))[0]
    reset((1900, 900)); floor(0); lights()
    for n, m in (("top", mat("v1top", WHITE)), ("puck_body", mat("v1body", GREY)), ("divider", mat("v1div", GREY)),
                 ("logo_inlay", mat("v1logo", BLACK))):
        load(V(n), m, (-66, 0, -z1))
    unit(mat("shell", WHITE), mat("logo", BLACK), mat("base", WHITE), loc=(66, 0, -ZRIM), board=False)
    camera((0, 640, 95), (0, 0, 18), 85); render("v2_vs_v1.jpg")
