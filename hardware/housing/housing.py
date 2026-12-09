"""Lotus housings: three form factors for the Seeed ReSpeaker XVF3800 + XIAO ESP32-S3 board.

    python hardware/housing/housing.py            # writes stl/ (print-oriented) and build/ (assembled frame)

Needs CadQuery (`pip install cadquery`) and, for the logo, `pip install svgelements`. Every dimension is a constant below; change the board, speaker or fit
there and re-run.

Frame: board centre at the origin, PCB front face (LED ring and mic inlets, the side with the Seeed logo) at
z = 0 facing +z, +y towards the XIAO's USB-C (12 o'clock), -y towards the XMOS USB-C (6 o'clock).
Board numbers come from Seeed's 2D drawing and 3D model of the board (Seeed's wiki for the XVF3800).
"""
import math
import os

import cadquery as cq

# ---------------------------------------------------------------- board (Seeed drawing + STEP)
BOARD_R = 50.0          # PCB is a 100 mm disc with small tabs
EDGE_MAX_R = 52.0       # furthest thing from centre: USB-C tab at 6 o'clock (51.8 + margin)
BACK_DEPTH = 7.9        # tallest part on the back (XIAO side), measured from the PCB front
MICS = [(33, 33), (-33, 33), (-33, -33), (33, -33)]      # mic inlet holes through the PCB
LED_R, LED_N, LED_PHASE = 40.0, 12, 15.0                  # 12 x WS2812 ring, first at 15 deg
MUTE_LED = (0.0, -16.2)                                   # red mute LED, front side
HOLES = [(0.0, -34.0), (21.4, 24.5), (-21.4, 24.5)]       # 3 x M2 (2.2 mm) mounting holes
# Openings in the side wall: angle (deg, 0 = +x, 90 = XIAO edge), z centre, width, height
PORTS = {
    "usb_xmos": dict(angle=-90, z=-2.4, w=14.0, h=8.5),   # power + data: the cable exit (room for bulky plugs)
    "usb_xiao": dict(angle=90, z=-3.5, w=13.0, h=7.5),    # ESP32 flashing (service)
    "jack": dict(angle=-70, z=-3.6, w=8.0, h=8.0),        # 3.5 mm out (optional; unused by Lotus)
}
# Side-actuated buttons at 3 and 9 o'clock (Mute and Reset). tip_r = how far the button cap reaches.
BUTTONS = [dict(angle=0, z=-2.6, tip_r=51.6), dict(angle=180, z=-2.6, tip_r=50.25)]

# ---------------------------------------------------------------- speaker (not in Seeed's kit)
# The kit speaker: CQRobot 3 W 4 ohm enclosed box speaker with a JST-PH2.0 plug (the generic part also sold by
# AZ-Delivery, whose datasheet has the drawing): a sealed 70 x 30 x 16.5 mm box, oval cone on the front face,
# four ears in the front face with 3.2 mm holes at 62.5 x 23.5 mm, lead out of one short end.
SPK_L, SPK_W, SPK_H = 70.0, 30.0, 16.5     # box, front face to back
SPK_EARS = (62.5, 23.5)                    # ear hole pitch
SPK_EAR_HOLE = 3.2
SPK_PIN_H = 5.0         # locating pins through the ears; the divider above holds the speaker down (no glue)
SPK_GRILLE = (40.0, 22.0)                  # oval of grille holes over the cone

# ---------------------------------------------------------------- housing
FIT = 0.4               # diametral clearance for push fits: snug (SV06 ACE calib02: 0.2 tight, 0.4 snug, 0.5 slides)
WALL = 2.4
R_IN = EDGE_MAX_R + 0.3
R_OUT = R_IN + WALL     # 54.7 -> 109.4 mm across
LID_GAP = 1.6           # lid underside above the PCB front (front parts are <= 1.2 tall)
LID_T = 2.4
Z_TOP = LID_GAP + LID_T
Z_SKIRT = -10.5         # bottom of the shared top part
SPIGOT_H = 3.5
DIV_T = 2.0             # divider between board bay and speaker chamber
PLATE_T = 2.4
MIC_HOLE_D = 2.0
LED_HOLE_D = 3.2
# No screws, glue or feet: the board is held on pins and posts, the speaker on pins under the divider, and the
# sound leaves through channels in the base.
BOARD_BACK = -1.2       # PCB back face (front at z = 0)
PIN_D = 1.8             # lid pins through the board's 2.2 mm mounting holes (0.4 = snug: the posts do the holding)
PIN_LEN = 2.2           # from the PCB front: 1.2 through the board + 1.0 into the post's socket
POST_D = 4.5            # posts on the divider / wall-tile back that hold the board up against the lid pins
POST_GAP = 0.2          # play between post tops and the board, and between divider and speaker
SOCKET_D = 2.5
KEY_ANGLE = 180.0       # rib in the body, notches in the top's spigot and the divider: one way to assemble
KEY_W = 2.0
CH_H = 6.0              # sound channels under the base plate: depth
CH_W = 6.0              # width (the plate bridges over them)
CH_X = (-16.0, -8.0, 0.0, 8.0, 16.0)       # channel centres; they run front to back (y), under the speaker

# ---------------------------------------------------------------- branding (puck and tower bodies)
FLUTE_N = 30            # vertical ribs around the body (0 = plain)
FLUTE_DEPTH = 0.7       # rib depth; leaves at least 1.7 mm of the 2.4 mm wall
LOGO_ANGLE = 90.0       # front, opposite the cable (USB-C exits at -90)
LOGO_SVG = os.environ.get("LOTUS_LOGO_SVG") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo.svg")
LOGO_DEPTH = 0.6        # deboss depth; keep logo strokes >= 0.8 mm wide at print size
LOGO_H = {"puck": 16.0, "tower": 34.0}     # logo height on each body
PANEL_MARGIN = 5.0      # smooth band around the logo, mm each side
TOP_LOGO_H = 40.0       # logo on the lid (top of puck/tower, face of the wall tile); 0 = none
TOP_LOGO_Y = 11.0       # centre, mm towards +y: at 40 mm the outline stays >= 6 mm from the mute LED and LED
                        # windows and >= 5 mm from the screw posts (measured on the outline, both orientations)
TOP_LOGO_DEPTH = 0.85   # four layers (0.25 first + 3 x 0.2); the lid prints face down, so layer five bridges it
INLAY_CLEAR = 0.1       # per side: the black logo inlay presses into the recess (0.2 overall = calib02 "tight")

TOWER_H = 82.0          # body height below the top part
TOWER_BASE_R = 62.0     # tower flares to 124 mm at the base
TILE_SPK_Y = 80.0       # wall tile: speaker centre above board centre
TILE_BOT = -17.5        # wall tile: back face of the shell


def cyl(r, z0, z1, x=0.0, y=0.0):
    return cq.Workplane("XY", origin=(x, y, z0)).circle(r).extrude(z1 - z0)


def ring(r_out, r_in, z0, z1):
    return cq.Workplane("XY", origin=(0, 0, z0)).circle(r_out).circle(r_in).extrude(z1 - z0)


def revolve(pts):
    """Revolve a closed (r, z) profile about the z axis."""
    return cq.Workplane("XZ").polyline(pts).close().revolve(360, (0, 0, 0), (0, 1, 0))


def radial_box(angle, r_mid, z, radial, tangential, height, fillet=0.0):
    b = cq.Workplane().box(radial, tangential, height)
    if fillet:
        b = b.edges("|X").fillet(fillet)
    return b.translate((r_mid, 0, z)).rotate((0, 0, 0), (0, 0, 1), angle)


def speaker_mount(plate_t):
    """Pins (add) and grille (cut) for the box speaker, face down on a plate whose top is z = 0."""
    px, py = SPK_EARS[0] / 2, SPK_EARS[1] / 2
    pins = cq.Workplane().pushPoints([(sx * px, sy * py) for sx in (-1, 1) for sy in (-1, 1)]) \
        .circle((SPK_EAR_HOLE - 0.5) / 2).extrude(SPK_PIN_H).translate((0, 0, -0.01))   # 0.5 = sliding fit (3.2 +-0.2)
    a, b = SPK_GRILLE[0] / 2 - 1.5, SPK_GRILLE[1] / 2 - 1.5
    holes = [(x, y) for x, y in hex_points(a, 4.0) if (x / a) ** 2 + (y / b) ** 2 <= 1]
    grille = cq.Workplane("XY", origin=(0, 0, -plate_t - 1)).pushPoints(holes).circle(1.5).extrude(plate_t + 1.02)
    return pins, grille


def hex_points(radius, pitch):
    pts, row = [], 0
    y = -radius
    while y <= radius:
        x0 = -radius + (pitch / 2 if row % 2 else 0)
        x = x0
        while x <= radius:
            if math.hypot(x, y) <= radius:
                pts.append((x, y))
            x += pitch
        y += pitch * math.sqrt(3) / 2
        row += 1
    return pts


# ---------------------------------------------------------------- board-facing features (shared)
# Board parts that stick out past the top's wall (r 52.3) or its spigot (r 50.5), from Seeed's STEP:
# USB-C 264-277 deg to r 53.2, jack 285-296 deg to r 53.2, right button / edge tab 355-5 deg to r 51.6,
# left button 178-182 deg to r 50.25. The USB-C and jack windows are opened into slots down to the open end
# of the shell, and the spigot is left out at those angles, so the board can pass in and out.
SLOT_PORTS = ("usb_xmos", "jack")
SPIGOT_ARCS = ((12, 168), (192, 256), (304, 348))   # degrees; gaps clear the board's protrusions and the key rib
SPK_LEAD = (-42.0, -12.0)    # divider slot for the speaker lead, under the board's speaker socket, clear of the
SPK_LEAD_SLOT = (8.0, 7.0)   # speaker box; big enough for the JST-PH plug (about 6 x 4.5 mm) to pass


def board_features(part, ports=("usb_xmos", "usb_xiao", "jack"), vents=True, open_to=None):
    """Mic ports, LED windows, board standoffs, side ports and button flexures for a lid at LID_GAP..Z_TOP."""
    through = (LID_GAP - 1, Z_TOP + 1)
    for x, y in MICS:
        part = part.union(ring(2.5, MIC_HOLE_D / 2, 0.8, LID_GAP + 0.01).translate((x, y, 0)))  # gasket boss
        part = part.cut(cyl(MIC_HOLE_D / 2, 0.8, through[1], x, y))
    for i in range(LED_N):
        a = math.radians(LED_PHASE + i * 360 / LED_N)
        part = part.cut(cyl(LED_HOLE_D / 2, *through, LED_R * math.cos(a), LED_R * math.sin(a)))
    part = part.cut(cyl(1.2, *through, *MUTE_LED))
    for x, y in HOLES:   # standoff + pin through the board's mounting hole (no screws)
        part = part.union(cyl(2.3, 0, LID_GAP + 0.01, x, y)).union(cyl(PIN_D / 2, -PIN_LEN, 0.01, x, y))
    r_mid = R_IN + WALL / 2
    for name in ports:
        p = PORTS[name]
        if open_to is not None and name in SLOT_PORTS:   # slot from the window to the shell's open end
            part = part.cut(radial_box(p["angle"], r_mid, (p["z"] + open_to) / 2, WALL + 4, p["w"], p["z"] - open_to))
        part = part.cut(radial_box(p["angle"], r_mid, p["z"], WALL + 4, p["w"], p["h"],
                                   fillet=min(p["w"], p["h"]) / 2 - 0.3))
    for b in BUTTONS:    # a tongue in the wall, hinged at the lid, with a nub that presses the button
        tw, slot, z_lo, z_hi = 9.0, 0.8, -8.0, 0.5
        u = radial_box(b["angle"], r_mid, (z_lo - slot + z_hi) / 2, WALL + 4, tw + 2 * slot, z_hi - z_lo + slot)
        tongue = radial_box(b["angle"], r_mid, (z_lo + z_hi + 2) / 2, WALL + 4, tw, z_hi + 2 - z_lo)
        part = part.cut(u.cut(tongue))
        part = part.cut(radial_box(b["angle"], R_OUT + 1.2, (z_lo + z_hi) / 2, 3.2, tw + 0.1, z_hi - z_lo))
        nub_in = b["tip_r"] + 0.2
        d = R_IN + 0.4 - nub_in      # nub depth; its top ramps back into the tongue at 45 deg so it prints
        zb, zt = b["z"] - 1.5, b["z"] + 1.5   # (the lid prints face down, so a flat top would hang)
        nub = (cq.Workplane("XZ").polyline([(nub_in, zb), (R_IN + 0.4, zb), (R_IN + 0.4, zt + d), (nub_in, zt)])
               .close().extrude(2.5, both=True).rotate((0, 0, 0), (0, 0, 1), b["angle"]))
        part = part.union(nub)
    if vents:
        for a in list(range(30, 61, 10)) + list(range(120, 151, 10)):
            part = part.cut(radial_box(a, r_mid, -5.0, WALL + 4, 1.6, 6.0, fillet=0.7))
    return part


# ---------------------------------------------------------------- shared round top (puck + tower)
def lid_logo_solid(up_deg, height, inset=0.0):
    """The lid logo as a solid from z = Z_TOP - TOP_LOGO_DEPTH up `height`, placed as on the lid, outline shrunk
    by `inset` per side (holes grown by the same)."""
    faces, _ = svg_faces(LOGO_SVG, TOP_LOGO_H)
    if inset:
        shrunk = []
        for f in faces:
            outer = f.outerWire().offset2D(-inset, "arc")
            if len(outer) != 1:   # a thin neck split in two: say so rather than drop a piece of the logo
                raise RuntimeError(f"logo inset {inset} mm splits an outline into {len(outer)} pieces")
            outer = outer[0]
            holes = [w.offset2D(inset, "arc")[0] for w in f.innerWires()]
            g = cq.Face.makeFromWires(outer, holes)
            if g.Area() >= f.Area():   # offset went the wrong way round
                raise RuntimeError("logo inset grew the outline")
            shrunk.append(g)
        faces = shrunk
    prisms = [cq.Solid.extrudeLinear(f, cq.Vector(0, 0, height)) for f in faces]
    return (cq.Workplane().add(cq.Compound.makeCompound(prisms)).rotate((0, 0, 0), (0, 0, 1), up_deg - 90)
            .translate((0, TOP_LOGO_Y, Z_TOP - TOP_LOGO_DEPTH))), faces


def logo_inlay():
    """Black logo inlay for the lid recess (same part for the top and the wall tile; it only fits one way up).
    Printed with its visible face on the bed, like the lid, so both have the textured-sheet finish."""
    if not TOP_LOGO_H or not LOGO_SVG or not os.path.exists(LOGO_SVG):
        return None
    return lid_logo_solid(-90, TOP_LOGO_DEPTH, inset=INLAY_CLEAR)[0]


def lid_logo(part, up_deg):
    """Sink the logo TOP_LOGO_DEPTH into the lid's outer face (z = Z_TOP). up_deg: where the logo's top points."""
    if not TOP_LOGO_H or not LOGO_SVG or not os.path.exists(LOGO_SVG):
        return part
    cut, faces = lid_logo_solid(up_deg, TOP_LOGO_DEPTH + 1)
    before = part.val().Volume()
    part = part.cut(cut)
    if before - part.val().Volume() < 0.5 * TOP_LOGO_DEPTH * sum(f.Area() for f in faces):
        raise RuntimeError("lid logo cut came out empty or partial")
    return part


def arcs_mask(arcs, z0, z1, r=80.0):
    """Wedges covering the given (start, end) degree ranges, for cutting rings into arcs."""
    m = None
    for a0, a1 in arcs:
        n = max(2, int((a1 - a0) / 5))
        pts = [(0, 0)] + [(r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
                           r * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]
        w = cq.Workplane("XY", origin=(0, 0, z0)).polyline(pts).close().extrude(z1 - z0)
        m = w if m is None else m.union(w)
    return m


def top_round():
    t = cyl(R_OUT, Z_SKIRT, Z_TOP).faces(">Z").edges().chamfer(1.2)
    t = t.cut(cyl(R_IN, Z_SKIRT - 1, LID_GAP))
    r_sp_out, r_sp_in = R_IN - FIT / 2, R_IN - FIT / 2 - 1.6
    # 45-degree band inside the skirt foot carries the spigot (prints without supports, lid down)
    band = revolve([(R_IN + 0.01, Z_SKIRT), (r_sp_in, Z_SKIRT), (R_IN + 0.01, Z_SKIRT + (R_IN - r_sp_in))])
    band = band.union(ring(r_sp_out, r_sp_in, Z_SKIRT - SPIGOT_H, Z_SKIRT + 0.01))
    t = t.union(band.intersect(arcs_mask(SPIGOT_ARCS, Z_SKIRT - SPIGOT_H - 1, Z_SKIRT + 3)))
    return lid_logo(board_features(t, open_to=Z_SKIRT - SPIGOT_H - 1), up_deg=-90)   # read from the front (+y side), opposite the cable


Z_DIV = Z_SKIRT - SPIGOT_H - 0.3 - DIV_T    # divider underside (= ledge top), shared by puck and tower


def divider():
    """Closes the board bay off from the speaker space; rests on the body's ledge (keyed), clamped by the top's
    spigot. Its posts hold the board up against the lid's pins, and its underside holds the speaker down."""
    d = cyl(R_IN - 0.3, Z_DIV, Z_DIV + DIV_T)   # 0.6 overall: drops in (calib02: 0.6 = loose)
    d = d.cut(cq.Workplane().box(*SPK_LEAD_SLOT, DIV_T + 2).edges("|Z").fillet(1.5)
              .translate((*SPK_LEAD, Z_DIV + DIV_T / 2)))   # speaker lead + plug
    d = d.cut(radial_box(KEY_ANGLE, R_IN - 0.2, Z_DIV + DIV_T / 2, 3.2, KEY_W + 0.6, DIV_T + 2))
    top = BOARD_BACK - POST_GAP
    for x, y in HOLES:
        d = d.union(cyl(POST_D / 2, Z_DIV + DIV_T - 0.01, top, x, y)).cut(cyl(SOCKET_D / 2, top - 1.6, top + 1, x, y))
    return d


def plate_top(height):
    """z of the base plate's top (where the speaker face sits) for a body `height` tall."""
    return Z_SKIRT - height + CH_H + PLATE_T


def puck_height():
    """Puck body height so the divider sits POST_GAP above the speaker's back (holds it without glue)."""
    return SPIGOT_H + 0.3 + DIV_T + POST_GAP + SPK_H + PLATE_T + CH_H


def tower_spacer():
    """Tower only: a tube between the speaker's back and the divider, so the speaker is held without glue."""
    z0 = plate_top(TOWER_H) + SPK_H
    h = Z_DIV - POST_GAP - z0
    return (cq.Workplane("XY", origin=(0, 0, z0)).rect(40, 20).extrude(h)
            .cut(cq.Workplane("XY", origin=(0, 0, z0 - 1)).rect(36, 16).extrude(h + 2)))


def svg_faces(path, height):
    """Filled shapes of an SVG as planar faces in XY (mm), centred, `height` tall. Holes follow even-odd nesting."""
    from svgelements import SVG, Path, Shape   # pip install svgelements

    svg = SVG.parse(path)
    bx0, by0, bx1, by1 = svg.bbox()
    mm_per_unit = height / (by1 - by0)
    loops = []
    for el in svg.elements():
        if not isinstance(el, Shape) or el.fill is None or el.fill.value is None:
            continue
        for sub in Path(el).as_subpaths():
            sp = Path(sub)
            n = max(24, int(sp.length() * mm_per_unit / 0.2))   # a point every 0.2 mm at print size
            pts = [sp.point(i / n) for i in range(n)]
            pts = [(p.x, -p.y) for p in pts if p is not None]
            if len(pts) >= 3:
                loops.append(pts)
    if not loops:
        raise ValueError(f"no filled shapes in {path}")
    xs = [x for lp in loops for x, _ in lp]
    ys = [y for lp in loops for _, y in lp]
    k = height / (max(ys) - min(ys))
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2
    loops = [[((x - cx) * k, (y - cy) * k) for x, y in lp] for lp in loops]

    def area(lp):
        return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(lp, lp[1:] + lp[:1])) / 2

    def inside(pt, lp):
        x, y, c = pt[0], pt[1], False
        for (x0, y0), (x1, y1) in zip(lp, lp[1:] + lp[:1]):
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                c = not c
        return c

    loops.sort(key=lambda lp: -abs(area(lp)))
    parents = [[j for j in range(i) if inside(loops[i][0], loops[j])] for i in range(len(loops))]
    def wire(lp, ccw):   # outers anticlockwise, holes clockwise, so the face's normal is +z
        if (area(lp) > 0) != ccw:
            lp = lp[::-1]
        return cq.Wire.makePolygon([cq.Vector(x, y, 0) for x, y in lp], close=True)

    faces = []
    for i, lp in enumerate(loops):
        if len(parents[i]) % 2:
            continue   # a hole; attached to its outer below
        holes = [wire(loops[j], False)
                 for j in range(len(loops)) if len(parents[j]) == len(parents[i]) + 1 and i in parents[j]]
        f = cq.Face.makeFromWires(wire(lp, True), holes)
        if f.normalAt().z < 0:
            raise ValueError("logo face points the wrong way")
        faces.append(f)
    return faces, (max(xs) - min(xs)) * k


def ribbed_outline(r, smooth, pts_per_rib=24):
    """Closed outline of radius r with FLUTE_N smooth vertical ribs (a cosine wave cut up to FLUTE_DEPTH into the
    wall). No sharp corners, so the printer doesn't slow down at every rib. `smooth` = [(angle, half_width_deg)]
    ranges where the wave fades out (logo panel, cable groove)."""
    n = FLUTE_N * pts_per_rib
    out = []
    for i in range(n):
        a = 360.0 * i / n
        w = 1.0
        for c, h in smooth:   # fade to a plain circle over 4 degrees at each panel edge
            d = abs((a - c + 180) % 360 - 180)
            w = min(w, 0.0 if d <= h else 1.0 if d >= h + 4 else 0.5 - 0.5 * math.cos(math.pi * (d - h) / 4))
        rr = r - w * FLUTE_DEPTH * 0.5 * (1 - math.cos(math.radians(a) * FLUTE_N))
        out.append((rr * math.cos(math.radians(a)), rr * math.sin(math.radians(a))))
    return out


def logo_cut(z_mid, height, z_top, z_bot, r_top, r_bot):
    """The logo, wrapped onto the wall at LOGO_ANGLE and LOGO_DEPTH deep. None if there is no logo file."""
    if not LOGO_SVG or not os.path.exists(LOGO_SVG):
        return None, 0.0
    faces, width = svg_faces(LOGO_SVG, height)
    prisms = [cq.Solid.extrudeLinear(f, cq.Vector(0, 0, 40)) for f in faces]
    # XY face, extruded along +Z  ->  tangential = Y, up = Z, radial = X  (cyclic axis swap)
    prism = (cq.Workplane().add(cq.Compound.makeCompound(prisms))
             .rotate((0, 0, 0), (1, 1, 1), 120).translate((r_top - 20, 0, z_mid)))
    outer = cq.Workplane("XY", origin=(0, 0, z_bot)).circle(r_bot + 5).workplane(offset=z_top - z_bot).circle(r_top + 5).loft()
    inner = (cq.Workplane("XY", origin=(0, 0, z_bot)).circle(r_bot - LOGO_DEPTH)
             .workplane(offset=z_top - z_bot).circle(r_top - LOGO_DEPTH).loft())
    skin = outer.cut(inner)
    cut = prism.intersect(skin)
    # OCC can return an empty result instead of failing (e.g. inside-out or very dense outlines): refuse that
    if sum(s.Volume() for s in cut.solids().vals()) < 0.5 * LOGO_DEPTH * sum(f.Area() for f in faces):
        raise RuntimeError(f"logo cut from {LOGO_SVG} came out empty or partial")
    return cut.rotate((0, 0, 0), (0, 0, 1), LOGO_ANGLE), width


def body_round(height, r_bot, cable_groove=False, logo_h=None):
    z_top, z_bot = Z_SKIRT, Z_SKIRT - height
    r_in_bot = r_bot - WALL
    if FLUTE_N:
        smooth = [(-90, 6.0)] if cable_groove else []
        if logo_h:   # plain panel around the logo
            w = svg_faces(LOGO_SVG, logo_h)[1] if LOGO_SVG and os.path.exists(LOGO_SVG) else logo_h
            smooth.append((LOGO_ANGLE, math.degrees((max(w, logo_h) / 2 + PANEL_MARGIN) / R_OUT)))
        outer = (cq.Workplane("XY", origin=(0, 0, z_bot)).polyline(ribbed_outline(r_bot, smooth)).close()
                 .workplane(offset=height).polyline(ribbed_outline(R_OUT, smooth)).close().loft(ruled=True))
    else:
        outer = (cq.Workplane("XY", origin=(0, 0, z_bot)).circle(r_bot)
                 .workplane(offset=height).circle(R_OUT).loft())
        outer = outer.faces("<Z").edges().chamfer(1.0)
    base_t = CH_H + PLATE_T
    inner = (cq.Workplane("XY", origin=(0, 0, z_bot + base_t)).circle(r_in_bot)
             .workplane(offset=height - base_t + 1).circle(R_IN + (R_IN - r_in_bot) / height).loft())
    b = outer.cut(inner)

    def r_in_at(z):
        return r_in_bot + (R_IN - r_in_bot) * (z - z_bot) / height

    z_ledge = Z_SKIRT - SPIGOT_H - 0.3 - DIV_T
    r_l = r_in_at(z_ledge)
    b = b.union(revolve([(r_l + 0.5, z_ledge), (R_IN - 2.2, z_ledge), (r_l + 0.5, z_ledge - (r_l + 0.5 - R_IN + 2.2))]))
    # key rib: the top's spigot and the divider only go in one way round
    b = b.union(radial_box(KEY_ANGLE, (R_IN - 1.2 + r_l + 0.6) / 2, (z_ledge + z_top) / 2,
                           r_l + 0.6 - (R_IN - 1.2), KEY_W, z_top - z_ledge))
    # speaker: face down on the base plate, four pins through its ears; it fires through slots in the plate into
    # channels under the base that run out front and back, so the body sits flat on the table (no feet)
    pz = z_bot + base_t
    pins, _ = speaker_mount(PLATE_T)
    b = b.union(pins.translate((0, 0, pz)))
    for x in CH_X:
        b = b.cut(cq.Workplane().box(CH_W, 2 * r_bot + 10, CH_H + 0.01).translate((x, 0, z_bot + CH_H / 2 - 0.01)))
        b = b.cut(cq.Workplane().box(CH_W, SPK_GRILLE[1], PLATE_T + 0.4).edges("|Z").fillet(CH_W / 2 - 0.01)
                  .translate((x, 0, pz - PLATE_T / 2)))
    if cable_groove:     # outside channel from the USB-C exit down to the table, follows the flare
        tilt = math.degrees(math.atan2(r_bot - R_OUT, height))
        slant = math.hypot(height, r_bot - R_OUT)
        r_mid = (R_OUT + r_bot) / 2
        groove = (cq.Workplane().box(6.0, 6.5, slant + 4).edges("|X").fillet(3.0).rotate((0, 0, 0), (0, 1, 0), -tilt)
                  .translate((r_mid + 3.0 - 1.6, 0, (z_top + z_bot) / 2)))   # 1.6 deep, leaves 0.8 mm of wall
        # no inner rib: it used to reach the top and block the spigot and divider; the groove is shallow instead
        b = b.cut(groove.rotate((0, 0, 0), (0, 0, 1), -90))
    if logo_h:
        cut, _ = logo_cut((z_top + z_bot) / 2, logo_h, z_top, z_bot, R_OUT, r_bot)
        if cut is not None:
            b = b.cut(cut)
    return b


# ---------------------------------------------------------------- wall tile
def pill(r, z0, z1):
    return (cq.Workplane("XY", origin=(0, 0, z0)).center(0, TILE_SPK_Y / 2)
            .slot2D(TILE_SPK_Y + 2 * r, 2 * r, angle=90).extrude(z1 - z0))


def tile_front():
    t = pill(R_OUT, TILE_BOT, Z_TOP).faces(">Z").edges().chamfer(1.2)
    t = t.cut(pill(R_IN, TILE_BOT - 1, LID_GAP))
    t = lid_logo(board_features(t, ports=("usb_xmos", "jack"), vents=False, open_to=TILE_BOT - 1), up_deg=90)   # hung with +y up
    y_part = TILE_SPK_Y - SPK_W / 2 - 4
    wall = cq.Workplane().box(2 * R_IN + 0.2, 2.4, LID_GAP - TILE_BOT).translate((0, y_part, (LID_GAP + TILE_BOT) / 2))
    wall = wall.cut(cq.Workplane().box(9, 6, 16).translate((-30, y_part, TILE_BOT)))   # lead + plug notch (8 tall)
    t = t.union(wall)
    # speaker face against the inside of the front, firing forward (mount flipped: pins point into the tile)
    pins, grille = speaker_mount(LID_T)
    flip = lambda w: w.rotate((0, 0, 0), (1, 0, 0), 180).translate((0, TILE_SPK_Y, LID_GAP))
    return t.union(flip(pins)).cut(flip(grille))


def tile_back():
    p = pill(R_OUT, TILE_BOT - PLATE_T, TILE_BOT)
    lip = pill(R_IN - FIT / 2, TILE_BOT - 0.01, TILE_BOT + 3).cut(pill(R_IN - FIT / 2 - 1.6, TILE_BOT - 1, TILE_BOT + 4))
    y_part = TILE_SPK_Y - SPK_W / 2 - 4
    lip = lip.cut(cq.Workplane().box(300, 8, 10).translate((0, y_part, TILE_BOT)))    # clear the partition
    p = p.union(lip)
    for x in (-30, 30):   # keyholes for two screws, 6 mm heads
        kh = (cq.Workplane("XY", origin=(x, 0, TILE_BOT - PLATE_T - 1)).circle(3.4).extrude(PLATE_T + 2)
              .union(cq.Workplane().box(3.6, 8, PLATE_T + 2).translate((x, 4, TILE_BOT - PLATE_T / 2))))
        p = p.cut(kh)
    for x in range(-20, 21, 5):   # vents behind the board
        p = p.cut(cq.Workplane().box(1.8, 20, 10).edges("|Z").fillet(0.8).translate((x, -20, TILE_BOT)))
    top = BOARD_BACK - POST_GAP   # posts hold the board up against the front's pins (no screws)
    for x, y in HOLES:
        p = p.union(cyl(POST_D / 2, TILE_BOT - 0.01, top, x, y)).cut(cyl(SOCKET_D / 2, top - 1.6, top + 1, x, y))
    pad_top = LID_GAP - SPK_H - POST_GAP    # pads hold the speaker against the front (no glue)
    for x in (-25, 25):
        for dy in (-8, 8):
            p = p.union(cyl(3.0, TILE_BOT - 0.01, pad_top, x, TILE_SPK_Y + dy))
    return p


# ---------------------------------------------------------------- build
def parts():
    inlay = logo_inlay()
    return {
        "top": top_round(),
        "divider": divider(),
        "tower_spacer": tower_spacer(),
        "puck_body": body_round(puck_height(), R_OUT, logo_h=LOGO_H["puck"]),
        "tower_body": body_round(TOWER_H, TOWER_BASE_R, cable_groove=True, logo_h=LOGO_H["tower"]),
        "tile_front": tile_front(),
        "tile_back": tile_back(),
        **({"logo_inlay": inlay} if inlay is not None else {}),
    }


def print_pose(name, shape):
    """Rotate/raise each part so its flat face is on the bed and nothing needs supports."""
    if name in ("top", "tile_front", "logo_inlay"):
        shape = shape.rotate((0, 0, 0), (1, 0, 0), 180)
    bb = shape.val().BoundingBox()
    return shape.translate((-(bb.xmin + bb.xmax) / 2, -(bb.ymin + bb.ymax) / 2, -bb.zmin))


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    os.makedirs(os.path.join(here, "stl"), exist_ok=True)
    os.makedirs(os.path.join(here, "build"), exist_ok=True)
    for name, shape in parts().items():
        bb = shape.val().BoundingBox()
        print(f"{name:11s} {bb.xlen:6.1f} x {bb.ylen:6.1f} x {bb.zlen:5.1f} mm  valid={shape.val().isValid()}")
        cq.exporters.export(shape, os.path.join(here, "build", f"{name}.stl"), tolerance=0.02, angularTolerance=0.1)
        cq.exporters.export(print_pose(name, shape), os.path.join(here, "stl", f"{name}.stl"),
                            tolerance=0.02, angularTolerance=0.1)
    # stand-in for the speaker (face at z = 0), for renders and fit checks only
    px, py = SPK_EARS[0] / 2, SPK_EARS[1] / 2
    spk = (cq.Workplane().box(SPK_L, SPK_W, SPK_H).translate((0, 0, SPK_H / 2))
           .cut(cq.Workplane().pushPoints([(sx * px, sy * py) for sx in (-1, 1) for sy in (-1, 1)])
                .circle(SPK_EAR_HOLE / 2).extrude(SPK_H + 2).translate((0, 0, -1))))
    cq.exporters.export(spk, os.path.join(here, "build", "speaker_ref.stl"))
