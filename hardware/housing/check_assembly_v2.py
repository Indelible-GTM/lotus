"""Check the V2 housing against Seeed's board model: every assembly step is moved along its path in small steps
(straight moves and the base's twist) and any overlap is reported. Also checks the base only goes in one way.

    curl -O https://files.seeedstudio.com/wiki/respeaker_xvf3800_usb/3d/respeaker_mic_array_xvf3800_1_with-xiao-0820.stp
    python hardware/housing/check_assembly_v2.py respeaker_mic_array_xvf3800_1_with-xiao-0820.stp hardware/housing

Prints OK/FAIL per step and "ALL CLEAR" at the end. Takes about 25 minutes.

What it cannot check: how the springs and click arms behave when they bend (the springs overlap the speaker on
purpose, that is their preload; the click nubs are only checked at rest in their two grooves, not riding the
wall between them), and anything about the real speaker's shape beyond its box.
"""
import math
import sys

import cadquery as cq

sys.path.insert(0, sys.argv[2])
import housing_v2 as H

Z = cq.Vector(0, 0, 1)
O = cq.Vector(0, 0, 0)


def solids(x):
    if isinstance(x, list):
        return [s for y in x for s in solids(y)]
    if isinstance(x, cq.Workplane):
        return x.solids().vals()
    return [x]


# What reaches inwards from the shell, from housing_v2's own numbers so the shortcut below follows the design:
# the lid's pins, standoffs and mic bosses end at the pin tips; the key nubs reach in to the buttons.
Z_BELOW_LID = -H.PIN_LEN - 0.1
KEYS = [b for b in H.BUTTONS if b.get("style") != "pinhole"]
R_INSIDE_NUBS = min([b["tip_r"] + H.KEY_GAP for b in KEYS], default=H.R_IN) - 0.1
Z_BELOW_NUBS = H.BUTTON_Z - H.KEY_NUB_HALF - 0.2


def inside_shell(bb):
    """True if a box is wholly in the open space inside the shell (nothing of the shell reaches it), so the
    slow exact test against the shell can be skipped: inside the key nubs and below the lid's features, or
    inside the wall and below the nubs."""
    r = math.hypot(max(abs(bb.xmin), abs(bb.xmax)), max(abs(bb.ymin), abs(bb.ymax)))
    return bb.zmin > H.Z_RIM and ((r < R_INSIDE_NUBS and bb.zmax < Z_BELOW_LID)
                                  or (r < H.R_IN - 0.7 and bb.zmax < Z_BELOW_NUBS))


SHELLS = []     # the shell solids, for the shortcut above


def overlap(moving, fixed, dz=0.0, turn=0.0):
    v = 0.0
    for a in solids(moving):
        a2 = a.rotate(O, Z, turn) if turn else a
        a2 = a2.translate(cq.Vector(0, 0, dz)) if dz else a2
        ab = a2.BoundingBox()
        clear_of_shell = inside_shell(ab)
        for b in fixed:
            if clear_of_shell and any(b is s for s in SHELLS):
                continue
            bb = b.BoundingBox()
            if (ab.xmax < bb.xmin or ab.xmin > bb.xmax or ab.ymax < bb.ymin or ab.ymin > bb.ymax
                    or ab.zmax < bb.zmin or ab.zmin > bb.zmax):
                continue
            try:
                v += a2.intersect(b).Volume()
            except Exception as e:      # an unmeasured pair is not a clear one
                print(f"  boolean failed at dz {dz} turn {turn}: {e}", flush=True)
                v += 1.0
    return v


def report(name, bad, expect_blocked=False):
    ok = bool(bad) if expect_blocked else not bad
    tail = "" if not bad else f"  overlaps at (dz, turn): {bad[:6]}"
    if expect_blocked:
        tail = "  (blocked, as it should be)" if bad else "  NOT blocked"
    print(f"{'OK  ' if ok else 'FAIL'} {name}{tail}", flush=True)
    return ok


def straight(name, moving, fixed, start, turn=0.0, expect_blocked=False):
    """Move along z from `start` mm away into place."""
    sgn = 1 if start > 0 else -1
    steps = [start - sgn * k for k in range(0, int(abs(start)) - 2)] + [sgn * x for x in (2.5, 2, 1.5, 1, 0.5, 0.2, 0)]
    fx = solids(fixed)
    bad = []
    for d in steps:
        v = overlap(moving, fx, d, turn)
        if v > 1e-3:
            bad.append((round(d, 1), turn, round(v, 2)))
            if expect_blocked:
                break
    return report(name, bad, expect_blocked)


def static(name, moving, fixed):
    v = overlap(moving, solids(fixed))
    return report(name, [(0, 0, round(v, 2))] if v > 1e-3 else [])


def twist(name, moving, fixed, start, step=0.5):
    fx = solids(fixed)
    n = int(abs(start) / step)
    bad = [(0, round(t, 1), round(v, 2)) for t in [start * (1 - i / n) for i in range(n + 1)]
           for v in [overlap(moving, fx, 0.0, t)] if v > 1e-3]
    return report(name, bad)


board_all = cq.importers.importStep(sys.argv[1]).translate((-150, 80, -1.11)).solids().vals()
board = [s for s in board_all if s.Volume() > 0.3]      # drop dust-sized passives; PCB and all parts kept
print(f"board: {len(board)} solids", flush=True)

shell = H.shell().val()
shell_plain = H.shell(logo=False).val()                 # without the logo opening: more material, so if this
SHELLS += [shell, shell_plain]                          # clears, the real shell does, and it is much faster
inlay = H.logo_inlay(nubs=False)                        # the nubs press 0.1 into the board on purpose
island = H.logo_islands(nubs=False)
base = H.base(clicks=False)                             # springs included: they must clear the board too
base_rigid = H.base(springs=False, clicks=False)
spk_nom = H.speaker_ref()
spk_max = H.speaker_ref(H.SPK_L[1], H.SPK_W[1], H.SPK_H[1] + 0.5)     # largest box plus 0.5 mm of air on top
load = [base, spk_max]

ok = True
print("== lid down on the table; parts go in from above (-z is up here)")
ok &= straight("logo inlay drops into the lid", inlay, [shell], -8)
ok &= straight("logo island drops into the inlay", island, [shell, inlay], -8)
ok &= straight("board drops onto the pins", board, [shell_plain, inlay, island], -45)
print("== base with the speaker in it")
ok &= static("speaker (nominal) sits clear of the cradle's rigid parts", spk_nom, [base_rigid])
ok &= straight("base pushed in, 8 degrees before home", load, [shell_plain] + board, -45, turn=-H.TRAVEL)
ok &= twist("base twisted home", load, [shell_plain] + board, -H.TRAVEL)
print("== it only goes in one way")
for k in (90, 180, 270):
    ok &= straight(f"base turned {k} degrees is refused", base_rigid, [shell_plain], -12, turn=k - H.TRAVEL, expect_blocked=True)
print("== assembled")
ok &= static("base and largest speaker vs board and shell", load, [shell_plain] + board)
ok &= static("inlay and island vs shell", [inlay, island], [shell])
full = H.base()                                         # with the click nubs
ok &= static("click nubs sit in their grooves when locked", full, [shell_plain])
ok &= report("click nubs ride in their entry grooves", [(0, -H.TRAVEL, round(v, 2)) for v in
             [overlap(full, [shell_plain], 0.0, -H.TRAVEL)] if v > 1e-3])
print("ALL CLEAR" if ok else "SOMETHING COLLIDES")
