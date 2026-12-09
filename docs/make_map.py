"""Draws lotus-system-map.svg (and the PNG beside it) in the style of the earlier system maps.
Run: python3 docs/make_map.py, then render the PNG with headless Chrome (see the end of this file)."""
W, H = 2300, 1560
INK, SUB, EDGE = "#253449", "#53657b", "#526176"
C = {"blue": ("#4d87be", "#edf5fd"), "purple": ("#9273bc", "#f4effb"), "orange": ("#ca8a39", "#fff6e9"),
     "teal": ("#489b96", "#edf8f6"), "slate": ("#6e8195", "#f8f9fb"), "red": ("#c0504d", "#fdf0ef")}
out = []
def a(s): out.append(s)
def text(x, y, s, size=18, weight=400, anchor="middle", color=INK, cls=""):
    c = f' class="{cls}"' if cls else ""
    a(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}" style="fill:{color}"{c}>{s}</text>')
def zone(x, y, w, h, title, col, sub=None):
    s, f = C[col]
    a(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="{f}" stroke="{s}" stroke-width="2"/>')
    tw = 15 * len(title) + 40
    a(f'<rect x="{x+18}" y="{y-20}" width="{tw}" height="42" rx="8" fill="{s}"/>')
    text(x + 35, y + 8, title, 25, 700, "start", "white")
    if sub: text(x + 20, y + 48, sub, 15, 400, "start", SUB)
def lane(x, y, w, h, label, col, bottom=False):
    s, _ = C[col]
    a(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="white" fill-opacity="0.55" stroke="{s}" stroke-width="1.5" stroke-dasharray="6 6"/>')
    text(x + 16, y + h - 14 if bottom else y + 26, label, 15, 700, "start", s)

ICONS = {
    "mic": '<rect x="22" y="4" width="20" height="34" rx="10"/><path d="M12 28c0 12 9 20 20 20s20-8 20-20M32 48v10M22 58h20"/>',
    "laptop": '<rect x="10" y="10" width="44" height="30" rx="4"/><path d="M4 50h56l-4-8H8z"/>',
    "wave": '<path d="M4 32h6M14 22v20M22 12v40M30 20v24M38 8v48M46 18v28M54 26v12M60 32h0"/>',
    "shield": '<path d="M32 4l24 9v17c0 15-10 26-24 30C18 56 8 45 8 30V13z"/><path d="M21 31l8 8 14-15"/>',
    "text": '<rect x="8" y="6" width="48" height="52" rx="6"/><path d="M18 20h28M18 30h28M18 40h18"/>',
    "person": '<circle cx="32" cy="18" r="10"/><path d="M12 56c0-12 9-20 20-20s20 8 20 20"/>',
    "judge": '<circle cx="32" cy="32" r="24"/><path d="M32 16v16l11 7"/>',
    "code": '<rect x="4" y="8" width="56" height="48" rx="6"/><path d="M24 22l-10 10 10 10M40 22l10 10-10 10"/>',
    "cal": '<rect x="6" y="10" width="52" height="46" rx="6"/><path d="M6 24h52M20 4v12M44 4v12M16 34h8M28 34h8M40 34h8M16 44h8M28 44h8"/>',
    "chat": '<path d="M8 10h48v32H26l-12 10V42H8z"/><path d="M18 22h28M18 31h18"/>',
    "repo": '<circle cx="18" cy="12" r="6"/><circle cx="18" cy="52" r="6"/><circle cx="46" cy="22" r="6"/><path d="M18 18v28M46 28c0 12-28 8-28 18"/>',
    "globe": '<circle cx="32" cy="32" r="24"/><path d="M8 32h48M32 8c-10 12-10 36 0 48M32 8c10 12 10 36 0 48"/>',
    "rec": '<circle cx="32" cy="32" r="24"/><circle cx="32" cy="32" r="10"/>',
    "upload": '<path d="M16 44a12 12 0 0 1 2-24 16 16 0 0 1 30 4 10 10 0 0 1 0 20z"/><path d="M32 52V30M24 37l8-8 8 8"/>',
    "speaker": '<path d="M8 24h12l14-12v40L20 40H8z"/><path d="M42 22c6 6 6 14 0 20M48 16c10 10 10 22 0 32"/>',
}
def node(cx, cy, icon, col, title, subs=()):
    s, _ = C[col]
    a(f'<rect x="{cx-43}" y="{cy-43}" width="86" height="86" rx="12" fill="#fff" stroke="{s}" stroke-width="2"/>')
    a(f'<g transform="translate({cx-32},{cy-32})" fill="none" stroke="{s}" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round">{ICONS[icon]}</g>')
    text(cx, cy + 72, title, 21, 700)
    for i, t in enumerate(subs): text(cx, cy + 96 + 22 * i, t, 16, 400, "middle", SUB)
def cyl(cx, cy, title, subs, col="slate"):
    s, _ = C[col]
    a(f'<path d="M{cx-80} {cy-30}v60c0 22 160 22 160 0V{cy-30}" fill="#e8edf4" stroke="{s}" stroke-width="2.2"/>')
    a(f'<ellipse cx="{cx}" cy="{cy-30}" rx="80" ry="18" fill="#f7f9fc" stroke="{s}" stroke-width="2.2"/>')
    text(cx, cy + 10, title, 19, 700)
    for i, t in enumerate(subs): text(cx, cy + 32 + 19 * i, t, 15, 400, "middle", SUB)
def edge(pts, label=None, lx=None, ly=None, both=False, dashed=False, sub=None, anchor="middle"):
    p = " ".join(f"{x},{y}" for x, y in pts)
    d = ' stroke-dasharray="9 7"' if dashed else ""
    ms = ' marker-start="url(#arr)"' if both else ""
    a(f'<polyline class="edge" points="{p}" marker-end="url(#arr)"{ms}{d}/>')
    if label: text(lx, ly, label, 17, 400, anchor, INK, "el")
    if sub: text(lx, ly + 20, sub, 14, 400, anchor, SUB, "el")

ICONS["bus"] = '<path d="M4 20h56M4 32h56M4 44h56"/><circle cx="16" cy="20" r="3"/><circle cx="40" cy="32" r="3"/><circle cx="28" cy="44" r="3"/>'
ICONS["queue"] = '<rect x="6" y="8" width="52" height="12" rx="3"/><rect x="6" y="26" width="52" height="12" rx="3"/><rect x="6" y="44" width="52" height="12" rx="3"/>'
ICONS["notes"] = '<rect x="10" y="4" width="44" height="56" rx="5"/><path d="M20 18h24M20 28h24M20 38h14M20 48l4 4 8-8"/>'
ICONS["db"] = '<ellipse cx="32" cy="12" rx="22" ry="7"/><path d="M10 12v40c0 9 44 9 44 0V12M10 32c0 9 44 9 44 0"/>'
ICONS["chart"] = '<path d="M6 56h52M14 48V30M26 48V18M38 48V36M50 48V10"/>'
ICONS["crm"] = '<circle cx="22" cy="22" r="9"/><circle cx="44" cy="26" r="7"/><path d="M6 54c0-10 7-17 16-17s16 7 16 17M36 52c0-8 4-13 8-13s12 5 12 13"/>'
ICONS["play"] = '<rect x="4" y="8" width="56" height="48" rx="6"/><path d="M26 22v20l16-10z"/>'
ICONS["stop"] = '<circle cx="32" cy="32" r="24"/><path d="M22 22l20 20M42 22L22 42"/>'

a(f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">')
a('<defs><pattern id="dots" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1" fill="#dce1e7"/></pattern>'
  f'<marker id="arr" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto-start-reverse"><path d="M1 1L8 4.5L1 8" fill="none" stroke="{EDGE}" stroke-width="1.5" stroke-linejoin="round"/></marker></defs>')
a(f'<style>text{{font-family:Arial,Helvetica,sans-serif}}.edge{{fill:none;stroke:{EDGE};stroke-width:2.5;stroke-linejoin:round;stroke-linecap:round}}.el{{paint-order:stroke;stroke:#fafbfc;stroke-width:7px;stroke-linejoin:round}}</style>')
a(f'<rect width="{W}" height="{H}" fill="#fafbfc"/><rect width="{W}" height="{H}" fill="url(#dots)"/>')
text(50, 54, "LOTUS · OFFICE LISTENER", 35, 700, "start")
text(50, 84, "As built, Nov 9 · hears the whole room · one Opus session a day · background workers · one voice", 22, 400, "start", SUB)
text(2250, 55, "ARCHITECTURE", 17, 700, "end", SUB)
text(2250, 80, "solid = live · dashed = scheduled (launchd)", 15, 400, "end", SUB)

# ---------- zones ----------
zone(50, 160, 430, 700, "The board", "blue", "at the mini on USB · or Wi-Fi from anywhere")
zone(530, 160, 1200, 700, "Mac mini · Lotus", "purple", "its own user account · ~/lotus · runs all day · every line heard is logged")
zone(1780, 160, 470, 700, "Workers + data", "orange", "Opus · effort high · in the team's workspace folder")
zone(530, 920, 1200, 270, "Outputs", "teal", "the record · and alarms when something breaks")
zone(1780, 920, 470, 270, "Keeps it running", "slate", "launchd jobs on the mini")
zone(50, 920, 430, 270, "Onboarding", "red", "v1 at onboarding · then better from the board")

# ---------- office ----------
node(265, 320, "mic", "blue", "ReSpeaker board", ["USB: 6-ch sound card, its own speaker", "Wi-Fi: ESP32 · Opus over wss"])
node(265, 600, "globe", "blue", "Tailscale Funnel", ["the mini's public https address", "any Wi-Fi or a phone hotspot"])
edge([(265, 465), (265, 555)], "Wi-Fi mode", 278, 515, both=True, anchor="start")

# ---------- live path ----------
lane(560, 220, 1140, 300, "LIVE PATH", "purple", bottom=True)
node(640, 320, "wave", "purple", "Ears", ["listen.py · Silero VAD", "Whisper turbo · mini or Groq"])
node(880, 320, "person", "purple", "Who's talking", ["speaker.py · 2 voiceprints", "named if clear, or Guest N"])
node(1120, 320, "judge", "purple", "Jev gate", ["gate.py · ~75 ms a line", "wakes at 0.3 · muted: \"Lotus\" only"])
node(1360, 320, "shield", "purple", "Lotus", ["Opus · one session a day", "does quick reads itself"])
node(1600, 320, "speaker", "purple", "Voice", ["Pocket TTS · Alba", "talks after the 1st sentence"])
edge([(685, 320), (835, 320)])
edge([(925, 320), (1075, 320)])
edge([(1165, 320), (1315, 320)])
edge([(1405, 320), (1555, 320)])
text(1000, 250, "a partner's in", 15, 700, "middle", C["purple"][0])
text(1000, 268, "the conversation", 15, 700, "middle", C["purple"][0])
text(1240, 268, "wake", 15, 700, "middle", C["purple"][0])
text(1480, 268, "say", 15, 700, "middle", C["purple"][0])
edge([(310, 580), (500, 580), (500, 320), (595, 320)], "USB, or board.py :7860", 405, 568)
edge([(1600, 275), (1600, 118), (420, 118), (420, 300), (310, 300)], "Lotus speaks", 1000, 106)
edge([(660, 440), (660, 485), (1620, 485), (1620, 442)], "anyone talks 0.3 s over Lotus: it stops", 1140, 473, dashed=False)
edge([(1360, 275), (1360, 245), (1940, 245), (2015, 275)], "delegate / follow up / report back · async", 1700, 233, both=True)

# ---------- below the live path ----------
node(640, 700, "rec", "purple", "Recordings", ["audio: only if you keep it", "logs/ · every line + turn"])
cyl(880, 720, "archive.py", ["hourly FLAC · verified"])
node(1360, 700, "notes", "purple", "Wrap-up", ["title + summary", "work or personal?"])
edge([(310, 620), (510, 620), (510, 700), (595, 700)], "audio, if kept", 420, 608)
edge([(685, 700), (795, 700)])
edge([(1360, 444), (1360, 655)], "conversation over", 1372, 600, anchor="start")
node(1120, 700, "cal", "purple", "Calls", ["calls.py · calendars · Recall bots", "call.py: Lotus in the call"])
edge([(1120, 655), (1120, 444)], "call starting · named only", 1132, 600, anchor="start")

# ---------- workers + data ----------
node(2015, 320, "queue", "orange", "Workers", ["longer work · in the KB", "follow-ups to the same one"])
for (cx, cy, ic, t, s) in [(1900, 560, "repo", "Team workspace", "CLAUDE.md · pulled hourly"),
                           (2130, 560, "cal", "Google", "via the KB's lib, as you"),
                           (1900, 740, "notes", "Linear", "issues"), (2130, 740, "globe", "Web", "current facts")]:
    node(cx, cy, ic, "orange", t, [s])
edge([(2015, 444), (2015, 480)])

# ---------- outputs ----------
node(880, 1050, "upload", "teal", "R2", ["only if you keep audio", "local copies kept 3 days"])
node(1360, 1050, "db", "teal", "Transcript store", ["Supabase · beside Fireflies calls"])
node(1600, 1050, "chat", "teal", "#alerts", ["watchdog alarms"])
node(1120, 1050, "chart", "teal", "LotusOS", ["dashboard.py · live page", "tailnet only · :8443"])
edge([(640, 834), (640, 890), (1120, 890), (1120, 1005)], "tails logs/", 1132, 960, anchor="start")
edge([(880, 778), (880, 1005)], "hourly", 892, 960, anchor="start", dashed=True)
edge([(1360, 830), (1360, 1005)], "work conversations", 1372, 960, anchor="start")

# ---------- keeps it running ----------
node(1900, 1050, "judge", "slate", "Watchdog", ["every 5 min: hearing?", "unsent · archive · disk"])
node(2130, 1050, "shield", "slate", "Restarts", ["Lotus if it stops", "or the mic stalls 5 s"])
edge([(1855, 1050), (1645, 1050)], "alarms", 1750, 1038, dashed=True)

# ---------- onboarding ----------
node(158, 1050, "mic", "red", "onboard.py", ["everyone, 2-4 min", "→ CLAUDE.md, words"])
node(375, 1050, "person", "red", "voiceprints.py", ["v1 from Fireflies", "refresh.py: v2+ (board)"])
edge([(203, 1050), (330, 1050)])

# ---------- footer ----------
a(f'<rect x="50" y="1250" width="2200" height="260" rx="18" fill="#fff8ec" stroke="#d9a24b" stroke-width="2"/>')
text(78, 1290, "HOW IT'S DOING (measured Oct 30)", 18, 700, "start", "#a5671b")
text(1180, 1290, "ROUGH EDGES · NEXT", 18, 700, "start", "#a5671b")
left = ["Lines reach Lotus 1.3-2.4 s after you stop (MacBook) · it talks after its first sentence",
        "First reply after a restart: no wait, the session opens at start-up (was ~4 s)",
        "A question split by a pause: the stale turn restarts · answered 1.0 s after the 2nd piece",
        "Talk over Lotus for 0.3 s and it stops · its voice starts in ~0.05 s",
        "Who's talking: 362 right, 18 wrong of 700 labelled lines · the rest Unknown (Nov 10)"]
right = ["Echo after moving the board: one cut-off reply, then Lotus ignores its own echo while it re-learns",
         "Only the board's own speaker cancels cleanly · watchdog's hearing check is blind on Wi-Fi",
         "The mini's Whisper is ~5x slower than the MacBook's (0.84 vs 0.17 s a clip)",
         "A conversation's first short lines are often Unknown · \"Lotus\" text check benched",
         "Any voice stops Lotus, a TV included",
         "Unplugging the board while Lotus runs can bring its audio back at 3x: restart Lotus"]
for i, t in enumerate(left): text(80, 1330 + 30 * i, "• " + t, 17, 400, "start")
for i, t in enumerate(right): text(1180, 1330 + 30 * i, "• " + t, 17, 400, "start")
a("</svg>")
open(__file__.replace("make_map.py", "lotus-system-map.svg"), "w").write("\n".join(out))
# PNG: "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --hide-scrollbars \
#      --force-device-scale-factor=2 --window-size=2300,1560 --screenshot=docs/lotus-system-map.png docs/lotus-system-map.svg
