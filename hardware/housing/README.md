# A printable housing for the board

A small round puck for the Seeed ReSpeaker XVF3800 with the XIAO ESP32-S3 and its speaker (a CQRobot 3 W, 4 Ω
box speaker with a JST PH2.0 plug). 108.8 mm across and 30.3 mm tall. It's two parts, a shell and a base,
printed together in one colour with no supports, and it goes together without glue or screws.

![the base with the speaker in, labelled](renders_v2/v2_base_labelled.jpg)

## Print

`stl_v2/plate_body.stl` has the shell and the base, laid out for a 220 × 220 mm bed (about 2 hours, under 60 g of
PLA with a 0.4 mm nozzle at 0.20 mm layers on textured PEI). The plate is in bed coordinates: **turn the
slicer's auto-arrange and automatic brim off**, or the two parts can end up off the bed or joined. The shell
prints lid down, so the top takes the bed's texture. Or slice `stl_v2/shell.stl` and `stl_v2/base.stl` on
their own.

PLA softens around 55 °C. For a unit that sits in the sun or near heat, PETG is safer.

`stl_v2/coupons_plate.stl` is optional: small test pieces (about an hour) for the twist lock and the speaker
cradle, to check the fits on your printer before the long print.

## Put it together

Work with the shell lid down on the table.

1. **Board,** LED side down, onto the three pins. The USB-C and the audio jack slide down two grooves inside
   the wall to their openings.
2. **Speaker into the base,** like a battery: lead end against the low spring wall, push that wall back a
   little, lower the speaker flat until the two side hooks click over it, and let go. The spring slides the far
   end under the two lips.
3. **Plug the lead** into the board's speaker socket and wind the spare round the two posts on the base.
4. **Base:** lower it in with its arrow pointing at the USB-C opening, then turn it clockwise (seen from below)
   until it clicks. Four fins on the base sit just under the board's rim and keep it on its pins.
5. Turn it over and plug in USB-C.

To open it: turn the base anticlockwise with two fingers in its cups and lift it out.

| Board in | Base, without and with the speaker | Underneath |
|---|---|---|
| ![](renders_v2/v2_inside.jpg) | ![](renders_v2/v2_base.jpg) | ![](renders_v2/v2_underside.jpg) |

The board's echo canceller is tuned for the speaker sitting beside its mics, as it does here. Expect it to
take 8 to 40 seconds to settle after the first start.

## Change it

`housing_v2.py` is the CadQuery source: every size is a named constant near the top, and the board's own
positions come from `housing.py`. `pip install cadquery svgelements shapely`, then
`python hardware/housing/housing_v2.py` rewrites `stl_v2/`. `check_assembly_v2.py` moves every part along its
assembly path against Seeed's model of the board and reports any overlap (about 25 minutes; the link to the
model is in the file). `render_v2.py` makes these pictures in Blender.
