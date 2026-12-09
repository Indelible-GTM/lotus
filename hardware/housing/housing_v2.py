"""Lotus housing V2: a one-piece shell with a twist-lock base, for the same board and speaker as V1's puck.

    python hardware/housing/housing_v2.py         # writes stl_v2/ (print-oriented) and build_v2/ (assembled frame)

Needs CadQuery, svgelements and shapely (`pip install cadquery svgelements shapely`). Board numbers that the first
real build proved (mic holes, LED ring, mounting holes, logo placement) are imported from housing.py; everything
new is a constant below. See README.md for printing and putting it together.

Frame (same as V1): board centre at the origin, PCB front face (LED ring, mic inlets) at z = 0 facing +z,
+y towards the XIAO's USB-C (12 o'clock), -y towards the XMOS USB-C (6 o'clock, the cable).

Printed parts:
  shell       lid, wall and feet in one piece; printed lid down, so the top face has the bed's texture
  base        closes the shell from below with an 8 degree twist; carries the speaker and holds the board up
  logo_inlay  drops into the lid from inside before the board; the board keeps it there (no glue, no press fit)
  logo_island the bean inside the mark, in the shell's colour; drops into the inlay the same way
"""
import math
import os

import cadquery as cq

import housing as V1
from housing import HOLES, LED_N, LED_PHASE, LED_R, MICS, MUTE_LED, arcs_mask, cyl, revolve, ring

# ---------------------------------------------------------------- board, measured on Seeed's STEP
# Past the 50 mm board edge: XMOS USB-C to r 53.16 (x +-5.4), 3.5 mm jack to r 53.16 (x 14.9..20.7), right
# button to r 51.6. Both connectors point along -y, so their openings are cut along y, not radially.
USB_XMOS = dict(x=0.0, z=-2.9, w=13.5, h=7.6)       # power and data: the cable
JACK = dict(x=17.8, z=-3.7, w=8.6, h=7.6)           # 3.5 mm out (unused by Lotus; the socket still needs room)
USB_XIAO = dict(x=0.0, z=-3.5, w=13.0, h=7.5)       # ESP32 flashing (service), at +y
# Side buttons. Seen from above with the cable (USB-C and jack) at 6 o'clock, Mute is at 9 o'clock (checked on
# the real board, 2026-11-19) and Reset at 3. style "key" = a pressable key (below), marked if mark=True;
# "pinhole" = just a 3 mm hole for a pen tip, so Reset can't be pressed by a hand around the unit.
BUTTONS = [dict(angle=0, tip_r=51.6, style="pinhole"), dict(angle=180, tip_r=50.25, style="key", mark=True)]
BUTTON_Z = -2.95            # centre of the button plungers
# The back of the board is low in the middle: the deepest part under a centred 72.5 x 32 mm footprint is 2.89 mm
# below the PCB front (the 7.9 mm speaker socket is out at the edge). So the speaker sits right under the board.
BACK_DEPTH_MID = 2.89

# ---------------------------------------------------------------- speaker (CQRobot 3 W 4 ohm box)
# Never measured: the datasheet says 70 x 30 x 16.5 (+-0.5), CQRobot says 70 x 31 x 16, and V1 showed the
# ear-hole spacing on the datasheet is wrong. So nothing here uses the ear holes; the cradle takes any box
# inside these ranges.
SPK_L = (69.5, 71.5)
SPK_W = (29.5, 31.5)
SPK_H = (16.0, 17.0)
SPK_NOM = (70.0, 30.0, 16.5)    # stand-in for renders and checks

# ---------------------------------------------------------------- shell
R_IN = 52.0                 # 0.4 past the right button; the connectors ride in grooves inside the wall
WALL = 2.4
R_OUT = R_IN + WALL         # 54.4 -> 108.8 mm across
LID_T = 2.0
LID_GAP = 1.6               # lid underside above the PCB front (front parts are <= 1.19 tall)
Z_TOP = LID_GAP + LID_T
TOP_CHAMFER = 2.0
MIC_HOLE_D = 2.0
MIC_BOSS_GAP = 0.4          # boss around each mic hole stops this far above the PCB (V1: 0.8)
LED_HOLE_D = 3.0
PIN_D = 1.8                 # lid pins through the board's 2.2 mm holes
PIN_LEN = 1.7               # from the PCB front: through the board, cone tip beyond it
GROOVE_R = 53.5             # grooves inside the wall that let the USB-C and jack slide down to their openings

SPK_CLEAR = 0.8             # air between the tallest speaker and the deepest board part above it
Z_FLOOR = -(BACK_DEPTH_MID + SPK_CLEAR) - SPK_H[1]     # top of the base's floor: the speaker's face sits here
FLOOR_T = 2.0
Z_BASE = Z_FLOOR - FLOOR_T                             # underside of the base
PLENUM = 4.0                # air under the base: the speaker fires down into it and out through the slots
Z_RIM = Z_BASE - PLENUM                                # the table

FEET = (45.0, 135.0, 225.0, 315.0)     # the wall comes down to the table at four feet, 26 degrees wide each;
FOOT_HALF = 13.0            # between them it stops short, and the sound leaves through that gap all round
GAP_H = 3.2                 # (the base sits 0.8 mm higher, so the gap shows only shadow)

# Mute / Reset keys: a strip of the lid, hinged in the lid, carries the piece of wall in front of the button.
# Press the top edge down (or the wall in): the strip bends the way it was printed (flat), not across layers.
KEY_W = 9.0
KEY_SLOT = 0.8
KEY_R0 = 34.5               # where the strip is rooted in the lid
KEY_LEAF_T = 1.2            # strip thickness (first six layers): about 3 N to press, 0.8 mm of travel at the edge
KEY_RECESS = 0.5            # the wall piece sits this far below the wall, so a hand around the unit doesn't press it
KEY_Z_LO = -7.2             # bottom of the wall piece
KEY_GAP = 0.15              # nub to button at rest
KEY_NUB_HALF = 1.35         # the nub spans this far above and below the button's centre
KEY_MARK = dict(r=46.0, d=5.6, line=0.7, depth=0.45)   # mute mark on the key: a struck-through circle, two layers
                            # deep, out near the edge where the strip bends least

# ---------------------------------------------------------------- twist lock (shell <-> base)
FIT_R = 0.3                 # radial gap, base edge to shell wall
R_BASE = R_IN - FIT_R
TABS = (49.0, 139.0, 229.0, 319.0)     # base tabs when locked: their channels sit inside the four feet
TAB_W = (8.0, 8.0, 8.0, 12.0)          # degrees; one tab is wider, so the base only goes in one way
TAB_OUT = 1.2               # how far the tabs stick out past the base edge
TRAVEL = 8.0                # degrees of twist; anticlockwise from above = clockwise seen from below
R_CH = R_BASE + TAB_OUT + 0.2          # back of the channels in the wall
CH_BELOW = 0.15             # under the tab (this face is a bridge when printed, and droops the gap shut)
CH_ABOVE = 0.20
DETENTS = (74.0, 250.0)     # click arms on the base (angle of the nub when locked)
DET_ARM = 14.5              # arm length, degrees
DET_T = 1.8                 # arm thickness (radial)
DET_NUB = 0.8               # nub proud of the base edge (0.5 into the wall's groove)

# ---------------------------------------------------------------- base: what holds the board
# Four fins reach up to the bare rim of the PCB's back and stop just short of it (see FIN_TOP). The rim is clear
# of parts over these arcs and over the 8 degrees each fin sweeps as the base twists home (checked on the STEP:
# ring r 48.4..50.6).
FINS = ((18.0, 40.0), (154.0, 171.0), (213.0, 222.0), (331.0, 351.0))
FIN_R = (48.6, 50.2)
FIN_PLINTH_R = 47.0         # fins are thicker below the reach of any board part
FIN_PLINTH_TOP = -9.5
FIN_TOP = -1.3              # fin tops. A real board is 1.2 thick (0.1 of play; V1's posts had 0.2 and that worked);
                            # the STEP's is 1.11. With CH_BELOW this leaves 0.25 before the twist could bind.

# ---------------------------------------------------------------- base: speaker cradle
# The speaker lies face down, long axis along x, lead end at -x (under the board's speaker socket).
# One end: two rigid pillars with a 45 degree lip. Other end: a spring wall pushes the box under the lips.
# Long sides: two spring walls with hooks. Every spring is a wall that swings like a door (it starts at the
# bed in a slot through the floor), so it bends within its layers, never across them.
CR_STOP_X = -35.6           # pillar face
CR_LIP = 1.5                # lip overhang and height (45 degrees)
CR_LIP_Z = 15.6             # lip starts this far above the floor (below the shortest box's top edge)
CR_PILLAR_Y = (6.0, 11.0)
CR_END_REST = 34.5          # +x spring wall, inner face at rest (its contact bump is 0.55 proud)
CR_END_T = 1.8
CR_END_BUMP_Y = 7.0         # one contact bump, far from the root (a long lever) and off the middle, where the lead is
CR_END_H = 12.0             # above the floor
CR_SIDE_REST = 14.6         # side spring walls, inner face at rest (half of the narrowest box, less preload)
CR_SIDE_T = 1.6
CR_HOOK_X = (19.0, 27.0)
CRADLE_TURN = 180.0         # the cradle is drawn with its rigid end at -x, then turned: the rigid pillars end up
                            # at +x and the low spring wall under the board's speaker socket (-x), clear of the plug
CR_SLOT_CLEAR = 0.35
GRILLE = dict(n=7, pitch=6.4, w=4.2, l=22.0)   # slots in the floor under the cone: 620 mm2, as V1's plate

# ---------------------------------------------------------------- logo (lid)
LOGO = os.environ.get("LOTUS_HOUSING_LOGO") == "1"   # off: a plain lid, one print in one colour. On: the mark in logo.svg, inlaid in a second colour
LOGO_H = V1.TOP_LOGO_H      # 40 mm, as V1: clear of the mute LED, LED windows and standoffs
LOGO_Y = V1.TOP_LOGO_Y
LOGO_MIN_W = 1.2            # places in the mark narrower than this...
LOGO_THICKEN = 0.2          # ...are made this much wider on each side (the narrowest joint goes from 0.6 to 1.0 mm)
LOGO_CLEAR = 0.15           # gap all round the inlay
LOGO_FLARE = ((0.65, 0.25), (0.85, 0.50), (1.05, 0.75))   # (depth from the face, extra width): a stepped 45 deg seat
assert LOGO_FLARE[0][1] > LOGO_CLEAR, "the first step must be wider than the opening above it, or nothing seats"
LOGO_BEVEL = (0.25, 0.20)   # tiny bevel round the opening: takes up the first layer's squish (elephant's foot)
LOGO_SPARE = 0.10           # the "loose" spare inlay and island are this much smaller at the face (0.25 gap there),
                            # where the first layer's squish makes a fit tight. The steps behind the face keep
                            # their size, so a spare seats on the same shoulder, at the same depth
INLAY_SINK = 0.05           # inlay face below the lid face
INLAY_BACK = 0.35           # inlay back above the PCB front; three crush nubs reach the board
INLAY_NUB = 0.45


# ================================================================ helpers
def wedge(r0, r1, a0, a1, z0, z1):
    """Part of a ring between two angles (degrees)."""
    return ring(r1, r0, z0, z1).intersect(arcs_mask([(a0, a1)], z0 - 1, z1 + 1))


def rbox(angle, r0, r1, t0, t1, z0, z1):
    """Box from r0..r1 (radial), t0..t1 (tangential), z0..z1, then turned to `angle`."""
    return (cq.Workplane().box(r1 - r0, t1 - t0, z1 - z0)
            .translate(((r0 + r1) / 2, (t0 + t1) / 2, (z0 + z1) / 2)).rotate((0, 0, 0), (0, 0, 1), angle))


def prism(pts, z0, z1):
    """Plan-view polygon extruded from z0 to z1."""
    return cq.Workplane("XY", origin=(0, 0, z0)).polyline(pts).close().extrude(z1 - z0)


def mirror_y(pts):
    return [(x, -y) for x, y in pts][::-1]


# ================================================================ logo outline (shapely)
_logo_cache = {}


def logo_poly():
    """The logo as a shapely polygon, placed as on the lid (40 mm tall, read from the front)."""
    if "p" in _logo_cache:
        return _logo_cache["p"]
    from shapely import affinity
    from shapely.geometry import Polygon
    from svgelements import SVG, Path, Shape

    svg = SVG.parse(V1.LOGO_SVG)
    loops = []
    for el in svg.elements():
        if not isinstance(el, Shape) or el.fill is None or el.fill.value is None:
            continue
        for sub in Path(el).as_subpaths():
            sp = Path(sub)
            n = max(48, int(sp.length() / 1.5))
            pts = [sp.point(i / n) for i in range(n)]
            pts = [(p.x, -p.y) for p in pts if p is not None]
            if len(pts) >= 3:
                loops.append(pts)
    poly = None
    for lp in sorted(loops, key=lambda l: -abs(Polygon(l).area)):   # even-odd fill
        p = Polygon(lp).buffer(0)
        poly = p if poly is None else poly.symmetric_difference(p)
    x0, y0, x1, y1 = poly.bounds
    k = LOGO_H / (y1 - y0)
    poly = affinity.translate(poly, -(x0 + x1) / 2, -(y0 + y1) / 2)
    poly = affinity.scale(poly, k, k, origin=(0, 0))
    poly = affinity.rotate(poly, 180, origin=(0, 0))            # top of the mark towards the cable (-y)
    poly = affinity.translate(poly, 0, LOGO_Y).simplify(0.02)
    # Thicken the thin places. At this size one joint between two arms is 0.6 mm wide, and that is where V1's
    # inlay snapped. Whatever is narrower than LOGO_MIN_W gets LOGO_THICKEN more on each side (about 1% of
    # the mark's area changes, by 0.2 mm).
    thin = poly.difference(poly.buffer(-LOGO_MIN_W / 2, join_style=1).buffer(LOGO_MIN_W / 2 + 0.01, join_style=1))
    from shapely.ops import unary_union
    necks = [g for g in (thin.geoms if hasattr(thin, "geoms") else [thin]) if g.area > 0.3]   # not corner slivers
    poly = unary_union([poly] + [n.buffer(LOGO_THICKEN, join_style=1) for n in necks])
    poly = poly.buffer(0.05, join_style=1).buffer(-0.05, join_style=1).simplify(0.02)
    if poly.geom_type != "Polygon":
        raise RuntimeError("logo is not one piece")
    _logo_cache["p"] = poly
    return poly


def poly_solid(poly, z0, z1):
    """Extrude a shapely (Multi)Polygon from z0 to z1."""
    polys = list(poly.geoms) if hasattr(poly, "geoms") else [poly]
    out = []
    for p in polys:
        if p.is_empty or p.area < 0.05:
            continue
        w = lambda ring_: cq.Wire.makePolygon([cq.Vector(x, y, z0) for x, y in list(ring_.coords)[:-1]], close=True)
        face = cq.Face.makeFromWires(w(p.exterior), [w(i) for i in p.interiors])
        out.append(cq.Solid.extrudeLinear(face, cq.Vector(0, 0, z1 - z0)))
    return cq.Workplane().add(cq.Compound.makeCompound(out))


def logo_shapes():
    """(outline of the whole mark, [islands inside it]) as shapely polygons."""
    from shapely.geometry import Polygon
    poly = logo_poly()
    return Polygon(poly.exterior), [Polygon(i) for i in poly.interiors]


def nub_points(shape, n):
    """Up to n points deep inside a shapely shape, spread out: where crush nubs go. A small shape gives fewer."""
    from shapely.geometry import Point
    keep = shape.buffer(-1.3)
    centre = [(shape.representative_point().x, shape.representative_point().y)]
    if keep.is_empty:
        return centre
    x0, y0, x1, y1 = shape.bounds
    cand = []
    y = y0
    while y <= y1:
        x = x0
        while x <= x1:
            p = Point(x, y)
            if keep.contains(p):
                cand.append((x, y, shape.boundary.distance(p)))
            x += 0.5
        y += 0.5
    if not cand:        # too small for the grid: one point is all there is room for
        return centre
    picks = [max(cand, key=lambda c: c[2])]
    while len(picks) < min(n, len(cand)):
        picks.append(max(cand, key=lambda c: min(math.hypot(c[0] - p[0], c[1] - p[1]) for p in picks) + 2 * c[2]))
    return [(p[0], p[1]) for p in picks]


def stepped(shape_at, top, bottom):
    """Solid that is straight at the face and flares 45 degrees behind it, in steps one layer tall.
    shape_at(grow) -> shapely shape for a step that is `grow` wider than the face. top/bottom: z of the ends."""
    steps = [(0.0, 0.0)] + list(LOGO_FLARE)
    out = None
    for i, (depth, grow) in enumerate(steps):
        z1 = top if i == 0 else Z_TOP - depth
        z0 = Z_TOP - steps[i + 1][0] if i + 1 < len(steps) else bottom
        if z1 - z0 < 1e-6:
            continue
        s = poly_solid(shape_at(grow), z0, z1)
        out = s if out is None else out.union(s)
    return out


def crush_nubs(body, pts):
    """Small cones on the back that reach the PCB front (0.1 mm into it: they flatten to the exact height)."""
    nub = revolve([(0, INLAY_BACK + 0.01), (0.8, INLAY_BACK + 0.01), (0.25, INLAY_BACK - INLAY_NUB), (0, INLAY_BACK - INLAY_NUB)])
    for x, y in pts:
        body = body.union(nub.translate((x, y, 0)))
    return body


def back_dimple(body, x, y):
    """A small dimple on the back: marks a looser spare, so the two can be told apart off the bed."""
    return body.cut(cyl(0.8, INLAY_BACK - 0.01, INLAY_BACK + 0.4, x, y))


def logo_inlay(nubs=True, shrink=0.0):
    """The mark, in the contrast colour. Its hole for each island widens towards the back, like the lid's
    opening does, so the island piece is trapped the same way the inlay is. shrink > 0 makes a looser spare
    (that much smaller at the face only, so it still seats on the shoulder), marked with a dimple on its back."""
    ext, islands = logo_shapes()

    def at(grow):
        shape = ext.buffer(grow - (shrink if grow == 0 else 0.0), join_style=1)
        for isl in islands:
            shape = shape.difference(isl.buffer(grow, join_style=1))
        if shape.geom_type != "Polygon":
            raise RuntimeError("the inlay is not one piece at this size")
        return shape
    body = stepped(at, Z_TOP - INLAY_SINK, INLAY_BACK)
    pts = nub_points(at(LOGO_FLARE[-1][1]), 4)
    if shrink and len(pts) > 3:
        body = back_dimple(body, *pts[3])
    return crush_nubs(body, pts[:3]) if nubs else body


def logo_islands(nubs=True, shrink=0.0):
    """The piece(s) of lid colour inside the mark (the bean). Dropped into the inlay from behind.
    shrink > 0 makes a looser spare (smaller at the face only), marked with a dimple on its back."""
    _, islands = logo_shapes()
    out = None
    for isl in islands:
        body = stepped(lambda grow: isl.buffer(grow - LOGO_CLEAR - (shrink if grow == 0 else 0.0), join_style=1),
                       Z_TOP - INLAY_SINK, INLAY_BACK)
        pts = nub_points(isl, 2)
        if shrink and len(pts) > 1:
            body = back_dimple(body, *pts[1])
        if nubs:
            body = crush_nubs(body, pts[:1])
        out = body if out is None else out.union(body)
    return out


def logo_opening(part):
    """Cut the mark's outline through the lid: stepped seat behind, a tiny bevel at the face."""
    ext, _ = logo_shapes()
    cut = stepped(lambda grow: ext.buffer(LOGO_CLEAR + grow, join_style=1), Z_TOP + 1, LID_GAP - 1)
    cut = cut.union(poly_solid(ext.buffer(LOGO_CLEAR + LOGO_BEVEL[1], join_style=1), Z_TOP - LOGO_BEVEL[0], Z_TOP + 1))
    before = part.val().Volume()
    part = part.cut(cut)
    if before - part.val().Volume() < 0.8 * LID_T * ext.area:
        raise RuntimeError("logo cut came out empty or partial")
    return part


# ================================================================ shell
def y_window(x, z, w, h, sign, r=None):
    """Rounded opening through the wall, cut along y at the +y (sign 1) or -y side. It starts 6 mm inside the
    wall's nearest point, so it clears the whole wall even off-centre, and stops short of the lid's standoffs."""
    b = cq.Workplane().box(w, 12, h).edges("|Y").fillet(r or min(w, h) / 2 - 0.3)
    return b.translate((x, sign * R_IN, z))


def key(part, b):
    """Mute/Reset key: lid strip + wall piece + nub (see KEY_* above)."""
    a, half = b["angle"], KEY_W / 2
    if b.get("style") == "pinhole":
        hole = cyl(1.5, R_IN - 2, R_OUT + 2).rotate((0, 0, 0), (0, 1, 0), 90).translate((0, 0, BUTTON_Z))
        return part.cut(hole.rotate((0, 0, 0), (0, 0, 1), a))
    # slots: both sides, from the root in the lid, over the edge and down the wall, joined under the wall piece
    for t0, t1 in ((-half - KEY_SLOT, -half), (half, half + KEY_SLOT)):
        part = part.cut(rbox(a, KEY_R0, R_OUT + 2, t0, t1, LID_GAP - 1, Z_TOP + 1))
        part = part.cut(rbox(a, R_IN - 1, R_OUT + 2, t0, t1, KEY_Z_LO - KEY_SLOT, Z_TOP + 1))
    part = part.cut(rbox(a, R_IN - 1, R_OUT + 2, -half - KEY_SLOT, half + KEY_SLOT, KEY_Z_LO - KEY_SLOT, KEY_Z_LO))
    part = part.cut(rbox(a, R_OUT - KEY_RECESS, R_OUT + 2, -half, half, KEY_Z_LO, Z_TOP - TOP_CHAMFER - 0.4))
    # thin the strip from inside so it bends; full thickness is kept for the last 1.5 mm before the wall
    part = part.cut(rbox(a, KEY_R0, R_IN - 1.5, -half, half, LID_GAP - 0.01, Z_TOP - KEY_LEAF_T))
    if b.get("mark"):
        m = KEY_MARK
        disc = cyl(m["d"] / 2, Z_TOP - m["depth"], Z_TOP + 1, m["r"], 0)
        sign = disc.cut(cyl(m["d"] / 2 - m["line"], Z_TOP - 2, Z_TOP + 2, m["r"], 0))
        slash = (cq.Workplane().box(m["line"], m["d"], 4).rotate((0, 0, 0), (0, 0, 1), 45)
                 .translate((m["r"], 0, Z_TOP)).intersect(disc))
        part = part.cut(sign.union(slash).rotate((0, 0, 0), (0, 0, 1), a))
    # nub towards the button; its lid side ramps at 45 degrees so it prints lid down
    nub_in = b["tip_r"] + KEY_GAP
    d = R_IN + 0.4 - nub_in
    zb, zt = BUTTON_Z - KEY_NUB_HALF, BUTTON_Z + KEY_NUB_HALF
    nub = (cq.Workplane("XZ").polyline([(nub_in, zb), (R_IN + 0.4, zb), (R_IN + 0.4, zt + d), (nub_in, zt)])
           .close().extrude(2.5, both=True).rotate((0, 0, 0), (0, 0, 1), a))
    return part.union(nub)


def shell(logo=None):
    logo = LOGO if logo is None else logo
    s = cyl(R_OUT, Z_RIM, Z_TOP).faces(">Z").edges().chamfer(TOP_CHAMFER)
    s = s.cut(cyl(R_IN, Z_RIM - 1, LID_GAP))
    # ---- lid: mics, LEDs, standoffs and pins
    for x, y in MICS:
        s = s.union(ring(2.6, MIC_HOLE_D / 2, MIC_BOSS_GAP, LID_GAP + 0.01).translate((x, y, 0)))
        s = s.cut(cyl(MIC_HOLE_D / 2, MIC_BOSS_GAP - 1, Z_TOP + 1, x, y))
    for i in range(LED_N):
        a = math.radians(LED_PHASE + i * 360 / LED_N)
        s = s.cut(cyl(LED_HOLE_D / 2, LID_GAP - 1, Z_TOP + 1, LED_R * math.cos(a), LED_R * math.sin(a)))
    s = s.cut(cyl(1.2, LID_GAP - 1, Z_TOP + 1, *MUTE_LED))
    pin = revolve([(0, LID_GAP), (2.3, LID_GAP), (2.3, 0), (PIN_D / 2, 0), (PIN_D / 2, -PIN_LEN + 0.5),
                   (0.45, -PIN_LEN), (0, -PIN_LEN)])
    for x, y in HOLES:      # standoff down to the PCB front, pin through the hole
        s = s.union(pin.translate((x, y, 0)))
    # ---- openings; the two connectors that reach past the wall slide down grooves inside it
    s = s.cut(y_window(USB_XMOS["x"], USB_XMOS["z"], USB_XMOS["w"], USB_XMOS["h"], -1))
    s = s.cut(y_window(USB_XIAO["x"], USB_XIAO["z"], USB_XIAO["w"], USB_XIAO["h"], +1))
    s = s.cut(y_window(JACK["x"], JACK["z"], JACK["w"], JACK["h"], -1, r=2.2))
    groove = ring(GROOVE_R, R_IN - 0.1, Z_RIM - 1, 0)
    for x0, x1, ztop in ((-5.9, 5.9, USB_XMOS["z"]), (14.4, 21.2, JACK["z"])):
        box = cq.Workplane().box(x1 - x0, 20, ztop - (Z_RIM - 1)).translate(((x0 + x1) / 2, -50, (ztop + Z_RIM - 1) / 2))
        s = s.cut(groove.intersect(box))
    # ---- keys
    for b in BUTTONS:
        s = key(s, b)
    # ---- four feet; between them the wall stops GAP_H short of the table (the sound's way out)
    for i, f in enumerate(FEET):
        nxt = FEET[(i + 1) % len(FEET)] + (360 if i + 1 == len(FEET) else 0)
        s = s.cut(wedge(R_IN - 1, R_OUT + 1, f + FOOT_HALF, nxt - FOOT_HALF, Z_RIM - 1, Z_RIM + GAP_H))
    # ---- twist lock: for each tab an entry channel up from the rim, and a channel along the wall to turn into
    z_lo, z_hi = Z_BASE - CH_BELOW, Z_FLOOR + CH_ABOVE
    for t, w in zip(TABS, TAB_W):
        a0 = t - TRAVEL - w / 2 - 0.6
        s = s.cut(wedge(R_IN - 0.1, R_CH, a0, t - TRAVEL + w / 2 + 0.6, Z_RIM - 1, z_hi))
        s = s.cut(wedge(R_IN - 0.1, R_CH, a0, t + w / 2 + 0.4, z_lo, z_hi))
    # click grooves: one where each nub rides in, one where it rests when locked
    for d in DETENTS:
        for a in (d - TRAVEL, d):
            c = R_IN - 1.8 + (DET_NUB - FIT_R + 0.25)     # a round-bottomed groove, 0.75 deep
            s = s.cut(cyl(1.8, Z_RIM - 1, z_hi, c * math.cos(math.radians(a)), c * math.sin(math.radians(a))))
    return logo_opening(s) if logo else s


# ================================================================ base
def side_arm_pts():
    """Plan outline (+y side) of a side spring wall: rooted at its tower, slanting in to the hook."""
    y, t = CR_SIDE_REST, CR_SIDE_T
    return [(-10.0, 16.0), (CR_HOOK_X[0], y), (CR_HOOK_X[1], y), (CR_HOOK_X[1], y + t), (CR_HOOK_X[0], y + t), (-10.0, 16.0 + t)]


def side_slot_pts():
    y, c = CR_SIDE_REST, CR_SLOT_CLEAR
    return [(-9.7, 16.0 - c), (CR_HOOK_X[0], y - c), (CR_HOOK_X[1] + 0.5, y - c), (CR_HOOK_X[1] + 0.5, 19.8),
            (CR_HOOK_X[0], 19.8), (-9.7, 18.2)]


END_ROOT_Y = -28.0          # the +x spring wall is rooted at a tower on the -y side


def end_arm_pts():
    x, t = CR_END_REST, CR_END_T
    return [(x + 1.2, END_ROOT_Y), (x, -9.5), (x, 9.5), (x + t, 9.5), (x + t, -9.5), (x + 1.2 + t, END_ROOT_Y)]


def end_slot_pts():
    x, c = CR_END_REST, CR_SLOT_CLEAR
    return [(x + 1.2 - c, END_ROOT_Y + 0.3), (x - c, -9.5), (x - c, 10.0), (x + 6.0, 10.0), (x + 6.0, -9.5), (x + 3.9, END_ROOT_Y + 0.3)]


def cradle(springs=True):
    """(what to cut from the floor, what to add) for the speaker cradle, in its own frame: rigid pillars at -x,
    the end spring at +x. base() turns it by CRADLE_TURN."""
    zf, zb = Z_FLOOR, Z_BASE
    cut = prism(side_slot_pts(), zb - 1, zf + 1).union(prism(mirror_y(side_slot_pts()), zb - 1, zf + 1))
    cut = cut.union(prism(end_slot_pts(), zb - 1, zf + 1))
    # rigid end: two pillars with a 45 degree lip the box tucks under
    x0, lz, lip = CR_STOP_X, CR_LIP_Z, CR_LIP
    prof = [(x0 - 3.0, -0.01), (x0, -0.01), (x0, lz), (x0 + lip, lz + lip), (x0 + lip, lz + lip + 1.0), (x0 - 3.0, lz + lip + 1.0)]
    add = None
    for y0, y1 in (CR_PILLAR_Y, (-CR_PILLAR_Y[1], -CR_PILLAR_Y[0])):
        p = cq.Workplane("XZ", origin=(0, y1, zf)).polyline(prof).close().extrude(y1 - y0)
        add = p if add is None else add.union(p)
    # towers the spring walls are rooted in
    side_h = SPK_H[0]
    for s in (1, -1):
        add = add.union(cq.Workplane().box(5.0, 5.0, side_h + FLOOR_T).translate((-12.5, s * 18.5, zb + (side_h + FLOOR_T) / 2)))
    add = add.union(cq.Workplane().box(4.6, 4.0, CR_END_H + FLOOR_T)
                    .translate((CR_END_REST + 1.2 + CR_END_T / 2, END_ROOT_Y - 2.0, zb + (CR_END_H + FLOOR_T) / 2)))
    if springs:
        # side walls with hooks: the hook's 45 degree underside presses the box down, whatever its height
        y, t = CR_SIDE_REST, CR_SIDE_T
        hook = [(y, lz - 0.01), (y - lip, lz + lip), (y - lip, lz + lip + 0.3), (y + 0.8, lz + lip + 0.3 + 1.33),
                (y + t, lz + lip + 0.3 + 1.33), (y + t, lz - 0.01)]
        for s in (1, -1):
            pts = side_arm_pts() if s == 1 else mirror_y(side_arm_pts())
            add = add.union(prism(pts, zb, zf + lz))
            add = add.union(cq.Workplane("YZ", origin=(CR_HOOK_X[0], 0, zf)).polyline([(s * yy, zz) for yy, zz in hook]).close()
                            .extrude(CR_HOOK_X[1] - CR_HOOK_X[0]))
        # end wall with a rounded contact bump (it starts 1 mm above the floor, so it stays free of it)
        add = add.union(prism(end_arm_pts(), zb, zf + CR_END_H))
        yb = CR_END_BUMP_Y
        add = add.union(cyl(1.0, zf + 1.0, zf + CR_END_H - 2.0, CR_END_REST + 0.45, yb)
                        .intersect(cq.Workplane().box(1.2, 4, 60).translate((CR_END_REST - 0.6, yb, zf + 6))))
    return cut, add


def base(springs=True, clicks=True):
    """springs / clicks = False leave out the spring walls / click nubs (for the collision checks, where those
    parts overlap the speaker or wall on purpose)."""
    zf, zb = Z_FLOOR, Z_BASE
    b = cyl(R_BASE, zb, zf)
    for t, w in zip(TABS, TAB_W):
        b = b.union(wedge(R_BASE - 1.0, R_BASE + TAB_OUT, t - w / 2, t + w / 2, zb, zf))
    # ---- grille under the cone
    g = GRILLE
    for i in range(g["n"]):
        x = (i - (g["n"] - 1) / 2) * g["pitch"]
        b = b.cut(cq.Workplane().box(g["w"], g["l"], FLOOR_T + 2).edges("|Z").fillet(g["w"] / 2 - 0.05)
                  .translate((x, 0, (zf + zb) / 2)))
    # ---- speaker cradle (built lead-end-left, then turned half a turn: see CRADLE_TURN)
    cut, add = cradle(springs)
    b = b.cut(cut.rotate((0, 0, 0), (0, 0, 1), CRADLE_TURN)).union(add.rotate((0, 0, 0), (0, 0, 1), CRADLE_TURN))
    # ---- fins that hold the board up against the lid's standoffs
    for a0, a1 in FINS:
        b = b.union(wedge(FIN_R[0], FIN_R[1], a0, a1, zf - 0.01, FIN_TOP))
        b = b.union(wedge(FIN_PLINTH_R, FIN_R[1], a0, a1, zf - 0.01, FIN_PLINTH_TOP))
    # ---- click arms in the edge (they bend in the plane of the floor)
    for d in DETENTS:
        r_in = R_BASE - DET_T
        b = b.cut(wedge(r_in - 1.0, r_in, d - DET_ARM, d + 2.7, zb - 1, zf + 1))
        b = b.cut(wedge(r_in - 1.0, R_BASE + 1, d + 2.1, d + 2.7, zb - 1, zf + 1))
        if clicks:
            c = R_BASE + DET_NUB - 1.4
            b = b.union(cyl(1.4, zb, zf, c * math.cos(math.radians(d)), c * math.sin(math.radians(d)))
                        .cut(cyl(R_BASE - 0.01, zb - 1, zf + 1)))
    # ---- finger cups underneath, to twist with (blind: a wall and a roof inside)
    for y in (33.0, -33.0):
        b = b.union(cyl(9.2, zf - 0.01, zf + 3.4, 0, y)).cut(cyl(8.0, zb - 1, zf + 2.6, 0, y))
    # ---- two posts to wind the speaker's spare lead round
    post = revolve([(0, zf - 0.01), (2.5, zf - 0.01), (2.5, zf + 8.5), (4.0, zf + 10.0), (4.0, zf + 10.8), (0, zf + 10.8)])
    for x in (-23.0, 23.0):
        b = b.union(post.translate((x, 31.0, 0)))
    # ---- arrow underneath: points at the USB-C opening when the base is ready to twist
    a = math.radians(270 + TRAVEL)
    tri = prism([(-2.6, 0), (2.6, 0), (0, 4.5)], zb - 1, zb + 0.4).rotate((0, 0, 0), (0, 0, 1), 180 + TRAVEL)
    b = b.cut(tri.translate((45.5 * math.cos(a), 45.5 * math.sin(a), 0)))
    return b


def speaker_ref(l=SPK_NOM[0], w=SPK_NOM[1], h=SPK_NOM[2]):
    """Stand-in for the speaker as it sits in the cradle: tucked under the pillars' lips."""
    x0 = CR_STOP_X + max(0.0, h - CR_LIP_Z)
    return cq.Workplane().box(l, w, h).translate((x0 + l / 2, 0, Z_FLOOR + h / 2)).rotate((0, 0, 0), (0, 0, 1), CRADLE_TURN)


# ================================================================ fit coupons (same geometry, cut small)
def coupons(sh, ba):
    """Quick prints to check the three fits before the long ones: the twist lock, the speaker cradle, the logo."""
    out = {}
    out["coupon_lock_ring"] = sh.intersect(ring(R_OUT + 1, R_IN - 3, Z_RIM - 1, Z_FLOOR + 3.0))
    out["coupon_lock_base"] = ba.intersect(ring(R_OUT, R_BASE - 9, Z_BASE - 1, Z_FLOOR + 0.001))   # the floor's rim
    out["coupon_cradle"] = ba.intersect(cq.Workplane().box(81, 55, 60).translate((0.0, 5.5, Z_BASE + 29)))
    if LOGO:
        x0, y0, x1, y1 = logo_poly().bounds
        patch = cq.Workplane().box(x1 - x0 + 5, y1 - y0 + 5, 10).translate(((x0 + x1) / 2, (y0 + y1) / 2, Z_TOP - 2))
        out["coupon_logo"] = sh.intersect(patch)
    return out


# ================================================================ build
BED_CENTRE = (110.0, 110.0)     # SV06 ACE: 220 x 220 mm


def parts(with_coupons=False):
    sh, ba = shell(), base()
    p = {"shell": sh, "base": ba}
    if LOGO:
        p["logo_inlay"], p["logo_inlay_loose"] = logo_inlay(), logo_inlay(shrink=LOGO_SPARE)
    bean = logo_islands() if LOGO else None
    if bean is not None:
        p["logo_island"] = bean
        p["logo_island_loose"] = logo_islands(shrink=LOGO_SPARE)
    if with_coupons:
        p.update(coupons(sh, ba))
    return p


def print_pose(name, shape):
    """Flat face on the bed, no supports: the shell, the inlay and the lid coupon print lid down."""
    if name in ("shell", "coupon_logo") or name.startswith("logo_"):
        shape = shape.rotate((0, 0, 0), (1, 0, 0), 180)
    bb = shape.val().BoundingBox()
    return shape.translate((-(bb.xmin + bb.xmax) / 2, -(bb.ymin + bb.ymax) / 2, -bb.zmin))


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    for d in ("stl_v2", "build_v2"):
        os.makedirs(os.path.join(here, d), exist_ok=True)
    print(f"V2: {2 * R_OUT:.1f} mm across, {Z_TOP - Z_RIM:.1f} mm tall  (floor {Z_FLOOR:.2f}, base {Z_BASE:.2f}, rim {Z_RIM:.2f})")
    built = parts(with_coupons=True)
    for name, shape in built.items():
        bb = shape.val().BoundingBox()
        n = len(shape.solids().vals())
        print(f"{name:17s} {bb.xlen:6.1f} x {bb.ylen:6.1f} x {bb.zlen:5.1f} mm  solids={n} valid={shape.val().isValid()}", flush=True)
        if not name.startswith("coupon"):
            cq.exporters.export(shape, os.path.join(here, "build_v2", f"{name}.stl"), tolerance=0.02, angularTolerance=0.1)
        cq.exporters.export(print_pose(name, shape), os.path.join(here, "stl_v2", f"{name}.stl"),
                            tolerance=0.02, angularTolerance=0.1)
    cq.exporters.export(speaker_ref(), os.path.join(here, "build_v2", "speaker_ref.stl"))
    # One plate with every fit test in the shell's colour, laid out by hand with at least 10 mm between parts
    # (the slicer's auto-arrange once left 1 mm and two parts fused). The inlay prints on its own, in its colour.
    spots = {"coupon_lock_ring": (-45, -45), "coupon_lock_base": (45, 45), "coupon_cradle": (60, -62),
             "coupon_logo": (-62, 58), "logo_island": (-62, 95)}
    # The whole housing in two prints, one per colour. Two 109 mm parts only fit a 220 mm bed on the diagonal;
    # these leave 11 mm between them and 13 mm to the bed's edge. The spares are the looser logo pieces.
    plates = {"coupons_plate": spots,
              "plate_body": {"shell": (-42, -42), "base": (42, 42), "logo_island": (62, -62), "logo_island_loose": (-62, 62)},
              "plate_logo": {"logo_inlay": (-22, 0), "logo_inlay_loose": (22, 0)}}
    if not LOGO: del plates["plate_logo"]   # one print, one colour
    for plate, where in plates.items():
        # Plates are written in bed coordinates (centre 110, 110): slice them with auto-arrange OFF. With it on,
        # the slicer turned plate_body 45 degrees and pushed both big parts off the sides of the bed.
        posed = [print_pose(n, built[n]).translate((BED_CENTRE[0] + x, BED_CENTRE[1] + y, 0)).val()
                 for n, (x, y) in where.items() if n in built]      # a logo with no island has no bean to place
        cq.exporters.export(cq.Workplane().add(cq.Compound.makeCompound(posed)), os.path.join(here, "stl_v2", plate + ".stl"),
                            tolerance=0.02, angularTolerance=0.1)
