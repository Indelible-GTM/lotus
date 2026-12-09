"""LotusOS: a live page of everything Lotus hears and does, for a screen left open in the office.

    .venv/bin/python -u dashboard.py      # http://127.0.0.1:7861; launchd/install.sh runs it on the mini

It only reads logs/ (lines-*.jsonl, listener-*.jsonl, lotus.log, mute.json): it never writes or locks them, so it can't get in
Lotus's way, and it never touches the Lotus process. The one exception is /calls (recall.py): a meeting link pasted there
sends Recall's notetaker bot, recorded in logs/recall/, never in Lotus's own files. Each browser gets the day in one go, then new lines and events
over Server-Sent Events as they're appended. It listens on localhost only; on the mini, Tailscale Serve (not Funnel)
puts it on the tailnet: the transcripts are private office talk.
"""
import asyncio, datetime, glob, json, os, re, subprocess, time
from aiohttp import web
import mute, recall, screen, team

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.environ.get("LOTUS_LOGS", os.path.join(HERE, "logs"))
PORT = int(os.environ.get("LOTUS_DASHBOARD_PORT") or 7861)   # 7860 is the board's WebSocket
CONSOLE_TAIL = 2_000_000   # bytes of lotus.log read at start-up (it grows by MBs a day): enough for today's echoes
HANDBACK = "This agent's report"   # how a worker's own report starts; other worker events are its background shell steps
SAID = re.compile(r"^(\d\d:\d\d:\d\d) (\S+)\s+(.*?)   \[")   # a heard line in lotus.log (listen.Listener.line)


def day_of(ts):
    """The day a time belongs to: Lotus's day starts at 4 am (listener.day)."""
    return (datetime.datetime.fromisoformat(ts) - datetime.timedelta(hours=4)).date()


def today():
    return day_of(datetime.datetime.now().isoformat())


class Tail:
    """Follows one append-only file from `pos`, a whole line at a time. Starts over if the file is replaced or shrinks."""
    def __init__(self, path, pos=0):
        self.path, self.pos, self.rest, self.ino, self.skip = path, pos, b"", None, pos > 0   # mid-file: drop the cut line

    def read(self):
        try: st = os.stat(self.path)
        except FileNotFoundError: return []
        if self.ino is not None and (st.st_ino != self.ino or st.st_size < self.pos): self.pos, self.rest = 0, b""
        self.ino = st.st_ino
        if st.st_size <= self.pos: return []
        with open(self.path, "rb") as f:
            f.seek(self.pos); data = f.read(st.st_size - self.pos)
        self.pos += len(data)
        *out, self.rest = (self.rest + data).split(b"\n")
        if self.skip and out: out, self.skip = out[1:], False
        return [l.decode("utf-8", "replace") for l in out if l.strip()]


def records(tail):
    out = []
    for l in tail.read():
        try: out.append(json.loads(l))
        except ValueError: pass   # a line being written as we read is finished on the next read
    return out


class Console:
    """lotus.log, followed for what only it has: echo lines dropped (keyed on the heard line printed just before) and
    the Wi-Fi board's connection."""
    def __init__(self):
        p = os.path.join(LOGS, "lotus.log")
        self.tail = Tail(p, max(0, (os.path.getsize(p) if os.path.exists(p) else 0) - CONSOLE_TAIL))
        self.echo, self.board, self.prev = [], None, None
        self.read()

    def read(self):
        for l in self.tail.read():
            if m := SAID.match(l): self.prev = m
            elif "(echo:" in l and self.prev:
                self.echo.append({"t": self.prev[1], "text": self.prev[3]}); self.prev = None
            elif "(board connected" in l: self.board = True
            elif "(board disconnected" in l or "waiting for the board" in l: self.board = False


def lotus_proc():
    """Lotus's listen.py: (pid, start time), or None. Not doppler's wrapper, whose command line also names listen.py."""
    out = subprocess.run(["ps", "-axo", "pid=,lstart=,command="], capture_output=True, text=True).stdout
    for l in out.splitlines():
        f = l.split()
        cmd = " ".join(f[6:])
        if re.search(r"python[\d.]* -u listen\.py", cmd) and "doppler" not in cmd:
            return int(f[0]), datetime.datetime.strptime(" ".join(f[1:6]), "%a %b %d %H:%M:%S %Y")
    return None


def board_mode():
    """LOTUS_BOARD from the environment (Fly sets it in the image) or lotus.env on the mini; only that line is read
    (the file holds keys)."""
    if os.environ.get("LOTUS_BOARD"): return os.environ["LOTUS_BOARD"]
    try:
        for l in open(os.path.join(HERE, "lotus.env")):
            if m := re.match(r"\s*(?:export\s+)?LOTUS_BOARD\s*=\s*['\"]?(\w+)", l): return m[1]
    except FileNotFoundError: pass
    return "usb"


def wifi_board(fallback):
    """Whether the Wi-Fi board is on its socket: board.py's logs/board-wifi.json, else what the console last saw."""
    try:
        with open(os.path.join(LOGS, "board-wifi.json")) as f: return bool(json.load(f)["connected"])
    except (OSError, ValueError, KeyError): return fallback


class Status:
    def __init__(self, console):
        self.console, self.at, self.cache = console, 0, {}

    def get(self):
        if time.time() - self.at < 2: return self.cache
        self.at, d, p = time.time(), today(), lotus_proc()
        ev = [e for e in self.events(d) if p and e.get("at", "") >= p[1].isoformat()]
        # delegate events carry no task id, so running = started minus reported back, counted only since listen.py
        # started: a restart kills its workers, and their reports never come. A follow-up message to a worker that has
        # already reported starts it again (it reports a second time); one to a worker still running doesn't.
        running, reported = 0, set()
        for e in ev:
            if e["kind"] == "delegate": running += 1
            elif e["kind"] == "worker" and str(e.get("summary", "")).startswith(HANDBACK):
                running -= 1; reported.update(re.findall(r'message from "([^"]+)"', e["summary"]))
            elif e["kind"] == "message" and e.get("to") in reported:
                running += 1; reported.discard(e["to"])
        running = max(running, 0)
        mode = board_mode()
        self.cache = {"today": d.isoformat(), "up": bool(p), "since": p[1].isoformat() if p else None,
                      "board": mode, "connected": bool(p) and (wifi_board(self.console.board) if mode == "wifi" else True),
                      "heard": self.last_heard(), "running": max(0, running) if p else 0,
                      "mute": mute.read(os.path.join(LOGS, "mute.json")) if p else None}
        return self.cache

    def events(self, d):
        try: return [json.loads(l) for l in open(os.path.join(LOGS, f"listener-{d:%Y%m%d}.jsonl")) if l.strip()]
        except (FileNotFoundError, ValueError): return []

    def last_heard(self):
        files = sorted(glob.glob(os.path.join(LOGS, "lines-*.jsonl")))
        if not files: return None
        with open(files[-1], "rb") as f:
            f.seek(max(0, os.path.getsize(files[-1]) - 8192))
            for l in reversed(f.read().splitlines()):
                try: return json.loads(l)["t"]
                except (ValueError, KeyError): pass
        return None


def days():
    ds = {datetime.datetime.strptime(re.search(r"(\d{8})", f)[1], "%Y%m%d").date()
          for f in glob.glob(os.path.join(LOGS, "l*-*.jsonl")) if re.search(r"/(lines|listener)-\d{8}\.jsonl$", f)}
    ds.add(today())
    return sorted((d.isoformat() for d in ds), reverse=True)


class Feed:
    """One browser's view of day d: its two lines files (a day runs 4 am to 4 am; lines-*.jsonl go by calendar date)
    and its listener file, each followed from the start."""
    def __init__(self, d):
        self.d = d
        self.lines = [Tail(os.path.join(LOGS, f"lines-{x:%Y%m%d}.jsonl")) for x in (d, d + datetime.timedelta(days=1))]
        self.events = Tail(os.path.join(LOGS, f"listener-{d:%Y%m%d}.jsonl"))
        self.echo = 0

    def read(self, console):
        lines = [r for t in self.lines for r in records(t) if "t" in r and day_of(r["t"]) == self.d]
        echo, self.echo = console.echo[self.echo:], len(console.echo)
        return {"lines": lines, "events": records(self.events), "echo": echo}


async def page(req):
    return web.Response(text=PAGE.replace("PEOPLE_COLORS", json.dumps(team.colors())), content_type="text/html", headers={"Cache-Control": "no-cache"})


async def stream(req):
    app = req.app
    try: d = datetime.date.fromisoformat(req.query.get("d", ""))
    except ValueError: d = today()
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    await resp.prepare(req)
    feed, beat = Feed(d), 0

    async def send(kind, data):
        await resp.write(f"event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode())
    try:
        await send("snapshot", {"day": d.isoformat(), "days": days(), "status": app["status"].get(), **feed.read(app["console"])})
        while True:
            await asyncio.sleep(1); beat += 1
            new = feed.read(app["console"])
            if any(new.values()): await send("delta", new)
            if beat % 3 == 0: await send("status", app["status"].get())
            if beat % 15 == 0: await resp.write(b": ping\n\n")   # keeps the tailnet proxy from closing an idle stream
    except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
        pass
    return resp


async def follow(app):
    async def run():
        while True:
            app["console"].read(); await asyncio.sleep(1)
    app["follow"] = asyncio.create_task(run())


# ---- Calls (recall.py): send Recall's notetaker to a meeting link, see each bot's status and its transcript --------

def calls_routes(app):
    """/calls: a page to paste a meeting link (the test and admin way in; the calendar is the everyday one), and every
    bot with its status from Recall's webhooks and, once there, its transcript. Recall isn't configured: the page says so."""
    async def calls_page(req): return web.Response(text=CALLS, content_type="text/html", headers={"Cache-Control": "no-cache"})

    async def calls_data(req):
        bots = recall.Store().all()
        out = [dict(r, id=k) for k, r in bots.items()]
        out.sort(key=lambda r: r.get("join_at") or r.get("created") or "", reverse=True)
        return web.json_response({"configured": bool(os.environ.get("RECALL_API_KEY")), "bots": out[:100], "me": [c for c in screen.cards() if c["kind"] == "call"],
                                  "calendars": recall.Store().all("calendars.json")})

    async def calls_join(req):
        try:
            body = await req.json()
            at = recall.parse_time(body["at"]) if body.get("at") else None
            client = recall.Recall(recall.Config.from_env(need=("RECALL_API_KEY",)))
        except (ValueError, KeyError, SystemExit) as e:
            return web.json_response({"error": str(e) or "bad request"}, status=400)
        try: r = await asyncio.to_thread(recall.join, client, recall.Store(), body.get("url"), at, "dashboard", "LotusOS")
        except ValueError as e: return web.json_response({"error": str(e)}, status=400)
        return web.json_response(r, status=200 if r["state"] != "failed" else 502)

    async def calls_me(req):
        """"That's me" on a call Lotus is in (screen.py's call card), for a Lotus with no account page."""
        ok = screen.tapped(str((await req.json()).get("card") or ""))
        return web.json_response({"ok": bool(ok)}, status=200 if ok else 404)

    async def calls_transcript(req):
        store = recall.Store()
        r = store.all().get(req.match_info["id"]) or {}
        if not r.get("transcript"): raise web.HTTPNotFound()
        p = os.path.realpath(os.path.join(store.dir, r["transcript"]))
        if not p.startswith(os.path.realpath(store.dir) + os.sep): raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Type": "text/plain; charset=utf-8"})

    app.router.add_get("/calls", calls_page); app.router.add_get("/calls/data", calls_data)
    app.router.add_post("/calls/me", calls_me); app.router.add_post("/calls/join", calls_join); app.router.add_get("/calls/transcript/{id}", calls_transcript)


CALLS = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LotusOS calls</title>
<style>
:root{--bg:#0a0d12;--panel:#10151c;--line:#1d252f;--text:#dbe3ec;--mute:#8592a1;--ok:#7fe3a5;--warn:#f0b65e;--bad:#f07a6e}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:22px 16px}a{color:var(--mute)}h1{font-size:18px;margin:0 0 4px}
p.sub{color:var(--mute);margin:0 0 18px}form{display:flex;gap:8px;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);
border-radius:14px;padding:14px}input{flex:1;min-width:220px;background:#0d1218;color:var(--text);border:1px solid var(--line);
border-radius:9px;padding:9px 11px;font:inherit}input[type=datetime-local]{flex:0 0 auto;min-width:0}
button{background:var(--ok);color:#06100a;border:0;border-radius:9px;padding:9px 16px;font-weight:600;cursor:pointer}
button:disabled{opacity:.5}#msg{width:100%;color:var(--mute);min-height:1.5em;margin:0}.bad{color:var(--bad)!important}
.bot{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:12px 14px;margin-top:10px}
.row{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}.st{font-weight:600}.url{color:var(--mute);word-break:break-all}
.t{color:var(--mute);font-size:12px}pre{white-space:pre-wrap;background:#0d1218;border-radius:9px;padding:10px;max-height:320px;overflow:auto}
</style></head><body><main>
<a href="/">← LotusOS</a>
<h1>Calls</h1>
<p class="sub">Send Lotus's notetaker (a Recall.ai bot) into an online call. It joins as a visible participant, says in the
chat that it's recording, and the transcript appears here after the call. Every call on a connected calendar gets one on its own;
<b>#nolotus</b> in an event's title or description keeps it out.</p>
<form id="f"><input id="url" placeholder="https://meet.google.com/abc-defg-hij" required autocomplete="off">
<input id="at" type="datetime-local" title="Join at (leave empty for now)"><button id="go">Send bot</button><p id="msg"></p></form>
<div id="list"></div>
</main><script>
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const when=s=>s?new Date(s).toLocaleString([], {month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'}):'';
const colour=s=>/fatal|failed|denied/.test(s||'')?'var(--bad)':/recording|ready|done/.test(s||'')?'var(--ok)':'var(--warn)';
const open={};
async function load(){
 const d=await (await fetch('/calls/data')).json();
 if(!d.configured){document.getElementById('msg').textContent='Recall is not configured on this machine (RECALL_API_KEY).';}
 const L=document.getElementById('list'); let h=d.me.map(c=>`<div class="bot"><div class="st">${esc(c.title)}</div><p>${esc(c.text)}</p><button data-me="${esc(c.id)}">${esc(c.button)}</button></div>`).join('');
 for(const b of d.bots){
  h+=`<div class="bot"><div class="row"><span class="st" style="color:${colour(b.status)}">${esc(b.status||b.state)}</span>
  <span class="t">${esc(b.title||b.source||'')} · joins ${when(b.join_at)}${b.bot_id?' · bot '+esc(b.bot_id.slice(0,8)):''}</span></div>
  <div class="url">${esc(b.meeting_url||'')}</div>${b.error?`<div class="bad">${esc(b.error)}</div>`:''}
  ${b.transcript?`<a href="#" data-t="${esc(b.id)}">${open[b.id]?'hide':'show'} transcript</a>${open[b.id]?`<pre>${esc(open[b.id])}</pre>`:''}`:''}</div>`;
 }
 L.innerHTML=h||'<p class="sub">No bots yet.</p>';
}
document.addEventListener('click',async e=>{const me=e.target.dataset&&e.target.dataset.me; if(!me)return;
 await fetch('/calls/me',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({card:me})}); load();});
document.addEventListener('click',async e=>{const id=e.target.dataset&&e.target.dataset.t; if(!id)return; e.preventDefault();
 open[id]=open[id]?null:await (await fetch('/calls/transcript/'+encodeURIComponent(id))).text(); load();});
document.getElementById('f').onsubmit=async e=>{e.preventDefault(); const m=document.getElementById('msg'),b=document.getElementById('go');
 const at=document.getElementById('at').value; b.disabled=true; m.className=''; m.textContent='Asking Recall…';
 try{const r=await fetch('/calls/join',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({url:document.getElementById('url').value,at:at?new Date(at).toISOString():null})});
  const j=await r.json(); if(!r.ok||j.error){m.className='bad'; m.textContent=j.error||'Recall refused the bot';}
  else{m.textContent=j.repeat?'Already sent for that time.':'Bot scheduled.'; document.getElementById('url').value='';}
 }catch(err){m.className='bad'; m.textContent='No answer: '+err;} b.disabled=false; load();};
load(); setInterval(load,5000);
</script></body></html>"""


def main():
    app = web.Application()
    app["console"] = Console(); app["status"] = Status(app["console"])
    app.on_startup.append(follow)
    app.router.add_get("/", page); app.router.add_get("/events", stream)
    calls_routes(app)
    print(f"LotusOS on http://127.0.0.1:{PORT} (logs: {LOGS})")
    # On a Fly machine, "::" so `fly proxy` reaches it over Fly's private network; 7861 isn't a public service in
    # machine/fly.toml, so the internet can't. Everywhere else, localhost only.
    web.run_app(app, host=os.environ.get("LOTUS_DASHBOARD_HOST", "127.0.0.1"), port=PORT, print=None)


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0a0d12">
<title>LotusOS</title>
<style>
:root{--bg:#0a0d12;--panel:#10151c;--panel2:#141a22;--line:#1d252f;--text:#dbe3ec;--mute:#8592a1;--dim:#55606d;
--c1:#5ccbd8;--c2:#f0b65e;--c3:#b7a0f7;--unk:#6c7785;--lotus:#7fe3a5;--warn:#f0b65e;--bad:#f07a6e;--ok:#7fe3a5;
--mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,monospace;--r:14px}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--text)}
body{font:14px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",Inter,system-ui,sans-serif;-webkit-font-smoothing:antialiased;
background:radial-gradient(1200px 600px at 10% -10%,#12202a 0,transparent 60%),radial-gradient(900px 500px at 110% 0,#1a1726 0,transparent 55%),var(--bg);min-height:100vh}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:16px;padding:14px 22px;background:rgba(10,13,18,.82);
backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.brand{display:flex;align-items:center;gap:10px;font-weight:650;letter-spacing:.2px;font-size:16px;white-space:nowrap}
.brand b{font-weight:650}.brand span{color:var(--mute);font-weight:500}
.orb{width:11px;height:11px;border-radius:50%;background:var(--dim);box-shadow:0 0 0 0 transparent}
.orb.up{background:var(--ok);animation:breathe 3.2s ease-in-out infinite}
.orb.down{background:var(--bad)}
.orb.muted{background:var(--warn)}
@keyframes breathe{0%,100%{box-shadow:0 0 0 0 rgba(127,227,165,.45)}50%{box-shadow:0 0 0 7px rgba(127,227,165,0)}}
.clock{font-family:var(--mono);color:var(--mute);font-size:13px}
.grow{flex:1}
.ctl{display:flex;gap:8px;align-items:center}
.ctl button,.ctl select,.ctl input[type=search]{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:9px;
padding:6px 10px;font:inherit;font-size:13px;outline:none}
.ctl button{cursor:pointer;padding:6px 9px}.ctl button:hover{border-color:#2c3744}
.ctl input[type=search]{width:220px}.ctl input:focus,.ctl select:focus{border-color:#35505c}
.toggle{display:flex;align-items:center;gap:6px;color:var(--mute);font-size:12.5px;cursor:pointer;user-select:none}
.strip{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px;padding:16px 22px 4px}
.tile{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--line);border-radius:var(--r);padding:11px 14px;min-width:0}
.tile .k{font-size:11px;text-transform:uppercase;letter-spacing:.9px;color:var(--dim);font-weight:600}
.tile .v{font-size:17px;font-weight:600;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile .s{font-size:12px;color:var(--mute);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.v .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:7px;vertical-align:1px;background:var(--dim)}
.dot.ok{background:var(--ok)}.dot.bad{background:var(--bad)}.dot.warn{background:var(--warn)}
main{display:grid;grid-template-columns:minmax(0,1fr) 380px;gap:18px;padding:14px 22px 40px}
h2{font-size:11.5px;text-transform:uppercase;letter-spacing:1px;color:var(--dim);margin:6px 2px 10px;font-weight:650;display:flex;gap:8px;align-items:center}
h2 .n{color:var(--mute);font-weight:500;letter-spacing:.3px}
.conv{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);margin-bottom:14px;overflow:hidden}
.conv.live{border-color:#22414a;box-shadow:0 0 0 1px rgba(92,203,216,.08),0 10px 30px -18px rgba(92,203,216,.35)}
.ch{padding:12px 16px 10px;border-bottom:1px solid var(--line);background:linear-gradient(180deg,#131a23,transparent)}
.ch .row{display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
.ch .title{font-weight:620;font-size:15px}
.ch .when{font-family:var(--mono);font-size:12px;color:var(--mute)}
.ch .sum{color:var(--mute);font-size:13px;margin-top:4px;max-width:900px}
.pill{font-size:10.5px;text-transform:uppercase;letter-spacing:.7px;border-radius:999px;padding:1px 8px;border:1px solid var(--line);color:var(--mute);font-weight:600}
.pill.work{color:var(--c1);border-color:#244a52}.pill.personal{color:var(--c3);border-color:#3a3352}
.pill.live{color:var(--ok);border-color:#24503a}.pill.run{color:var(--warn);border-color:#4d3d22}
.who-chips{display:flex;gap:6px}
.wc{font-size:11.5px;color:var(--mute)}.wc i{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:4px}
.ls{padding:6px 0}
.ln{display:grid;grid-template-columns:62px 70px minmax(0,1fr) auto;gap:10px;padding:4px 16px;align-items:baseline}
.ln:hover{background:rgba(255,255,255,.018)}
.ln .t{font-family:var(--mono);font-size:11.5px;color:var(--dim)}
.ln .w{font-weight:600;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ln .x{word-wrap:break-word}
.ln .m{font-family:var(--mono);font-size:10.5px;color:var(--dim);white-space:nowrap;display:flex;gap:6px;align-items:center}
.ln.unk .x{color:#a3adb9}
.ln.lotus{background:linear-gradient(90deg,rgba(127,227,165,.06),transparent 70%)}
.ln.lotus .x{color:#e9fff1}
.ln.cut .x{color:#a6b8ad}.ln.cut .x::after{content:" — cut off";color:var(--warn);font-size:12px}
.ln.held .x{color:var(--mute)}.ln.held .x::after{content:" — held back";color:var(--mute);font-size:12px}
.ln.muted{opacity:.4}
.ln.echo{opacity:.45}.ln.echo .x{text-decoration:line-through;text-decoration-color:rgba(255,255,255,.25)}
.ln.note .x{color:var(--mute);font-size:12.5px}
.woke{color:var(--lotus);border:1px solid #24503a;border-radius:6px;padding:0 5px;font-size:10px}
.bar{display:inline-block;width:26px;height:4px;border-radius:2px;background:#1f2731;position:relative;overflow:hidden}
.bar b{position:absolute;inset:0 auto 0 0;border-radius:2px}
.chip{display:inline-flex;gap:6px;align-items:center;font-size:12.5px;border:1px solid var(--line);border-radius:8px;padding:2px 8px;color:var(--mute);background:var(--panel2)}
.chip b{color:var(--text);font-weight:600}
mark{background:rgba(240,182,94,.28);color:inherit;border-radius:3px;padding:0 1px}
.rail{position:sticky;top:76px;align-self:start}
.rail .card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);margin-bottom:14px;overflow:hidden}
.wk{padding:11px 14px;border-bottom:1px solid var(--line)}.wk:last-child{border-bottom:0}
.wk .top{display:flex;gap:8px;align-items:baseline}
.wk .d{font-weight:600;flex:1;min-width:0}
.wk .t{font-family:var(--mono);font-size:11.5px;color:var(--dim)}
.wk details{margin-top:4px}.wk summary{cursor:pointer;color:var(--mute);font-size:12px;list-style:none}
.wk summary::-webkit-details-marker{display:none}.wk summary::before{content:"▸ ";color:var(--dim)}
.wk details[open] summary::before{content:"▾ "}
.wk pre{white-space:pre-wrap;font:12px/1.5 var(--mono);color:#b6c1cd;background:#0c1117;border:1px solid var(--line);border-radius:9px;padding:9px 10px;margin:6px 0 0;max-height:320px;overflow:auto}
.feed{max-height:calc(100vh - 330px);min-height:240px;overflow:auto}
.ev{display:grid;grid-template-columns:62px 18px minmax(0,1fr);gap:6px;padding:7px 14px;border-bottom:1px solid #161d26;font-size:13px}
.ev:last-child{border-bottom:0}
.ev .t{font-family:var(--mono);font-size:11.5px;color:var(--dim);padding-top:1px}
.ev .i{text-align:center}
.ev .b{min-width:0;word-wrap:break-word}.ev .b small{color:var(--mute);display:block;font-size:12px}
.ev.fresh{animation:fresh 2.4s ease-out}
@keyframes fresh{from{background:rgba(127,227,165,.10)}to{background:transparent}}
.ln.fresh{animation:fresh 2.4s ease-out}
.more{padding:4px 16px 6px 88px;color:var(--mute);font-size:12.5px;cursor:pointer}.more:hover{color:var(--text)}
.more::before{content:"▴ ";color:var(--dim)}
.empty{color:var(--dim);padding:30px 16px;text-align:center;border:1px dashed var(--line);border-radius:var(--r)}
.foot{color:var(--dim);font-size:11.5px;padding:0 22px 24px}
.conn{font-size:11.5px;color:var(--dim)}.conn.off{color:var(--bad)}
.hide{display:none!important}
@media (max-width:1100px){.strip{grid-template-columns:repeat(3,minmax(0,1fr))}main{grid-template-columns:minmax(0,1fr) 320px}}
@media (max-width:820px){
 header{flex-wrap:wrap;padding:10px 14px;gap:10px}.grow{display:none}.ctl{width:100%}.ctl input[type=search]{flex:1;width:auto;min-width:0}
 .strip{grid-template-columns:repeat(2,minmax(0,1fr));padding:12px 14px 2px;gap:8px}
 main{grid-template-columns:minmax(0,1fr);padding:10px 14px 30px}.rail{position:static}.feed{max-height:300px}
 .ln{grid-template-columns:52px minmax(0,1fr);gap:2px 8px;padding:5px 12px}.ln .w{grid-column:2}.ln .x{grid-column:1/-1}.ln .m{display:none}
 .clock{display:none}}
</style></head><body>
<header>
 <div class="brand"><div class="orb" id="orb"></div><b>Lotus</b><span>OS</span></div>
 <div class="clock" id="clock"></div><div class="grow"></div>
 <a href="/calls" style="color:var(--mute);text-decoration:none">Calls</a>
 <div class="ctl">
  <button id="prev" title="Earlier day">‹</button><select id="day"></select><button id="next" title="Later day">›</button>
  <input id="q" type="search" placeholder="Search the day" autocomplete="off">
  <label class="toggle"><input type="checkbox" id="detail"> detail</label>
 </div>
</header>
<section class="strip" id="strip"></section>
<main>
 <section><h2>Transcript <span class="n" id="convn"></span></h2><div id="convs"></div></section>
 <aside class="rail">
  <h2>Workers <span class="n" id="wkn"></span></h2><div class="card" id="workers"></div>
  <h2>What Lotus did <span class="n" id="evn"></span></h2><div class="card feed" id="feed"></div>
 </aside>
</main>
<div class="foot"><span class="conn" id="conn">connecting…</span> · reads logs/ on the mini · tailnet only</div>
<script>
const $=id=>document.getElementById(id);
const COL={...PEOPLE_COLORS,Lotus:'var(--lotus)'};   // each person's colour, from team.py
const col=w=>COL[w]||'var(--unk)';
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hms=ts=>ts?ts.slice(11,19):'';
const HANDBACK="This agent's report";
const params=new URLSearchParams(location.search);
let S={day:null,days:[],lines:[],events:[],echo:[],status:{}},seen=new Set(),first=true,es=null;
let q='',detail=localGet('detail')==='1';$('detail').checked=detail;
function localGet(k){try{return localStorage.getItem('jos.'+k)}catch(e){return null}}
function localSet(k,v){try{localStorage.setItem('jos.'+k,v)}catch(e){}}
const open=new Set(),expanded=new Set();
function hl(s){s=esc(s);if(!q)return s;const re=new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'gi');return s.replace(re,m=>'<mark>'+m+'</mark>')}
function hit(s){return !q||String(s??'').toLowerCase().includes(q.toLowerCase())}
function ago(ts){if(!ts)return '—';const s=(Date.now()-new Date(ts))/1000;if(s<60)return Math.max(0,Math.round(s))+'s ago';
 if(s<3600)return Math.round(s/60)+' min ago';if(s<86400)return Math.round(s/3600)+' h ago';return Math.round(s/86400)+' d ago'}
function dur(ts){if(!ts)return '';const s=(Date.now()-new Date(ts))/1000,h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h?`${h}h ${m}m`:`${m}m`}
function gateMax(g){return Math.max(g.addressed||0,g.help||0,g.job||0)}
function woke(g){return g.waking||gateMax(g)>=0.3}   // waking: scored in the minute after Lotus spoke, which wakes it anyway

function connect(d){
 if(es)es.close();
 es=new EventSource('events'+(d?'?d='+d:''));
 es.addEventListener('snapshot',e=>{const x=JSON.parse(e.data);S={...S,...x};seen=new Set();first=true;render();first=false});
 es.addEventListener('delta',e=>{const x=JSON.parse(e.data);S.lines.push(...x.lines);S.events.push(...x.events);S.echo.push(...x.echo);render()});
 es.addEventListener('status',e=>{const x=JSON.parse(e.data);
  if(S.status.today&&x.today!==S.status.today&&S.day===S.status.today){S.status=x;go(x.today);return}
  S.status=x;strip()});
 es.onopen=()=>{$('conn').textContent='live';$('conn').className='conn'};
 es.onerror=()=>{$('conn').textContent='reconnecting…';$('conn').className='conn off'};
}
function go(d){const u=new URL(location);if(d&&d!==S.status.today)u.searchParams.set('d',d);else u.searchParams.delete('d');
 history.replaceState(null,'',u);S.lines=[];S.events=[];S.echo=[];connect(d)}

function build(){
 const gate={},echo=new Set(S.echo.map(e=>e.t+'|'+e.text));
 for(const e of S.events)if(e.kind==='gate')gate[e.conv+'|'+e.text]=e;
 const convs=new Map();
 const conv=id=>{if(!convs.has(id))convs.set(id,{id,items:[],who:new Set(),wrap:null,first:null,last:null});return convs.get(id)};
 for(const l of S.lines){const c=conv(l.conv),who=l.who||l.guest||'Unknown';
  const g=gate[l.conv+'|'+l.text];
  c.items.push({type:'line',at:l.t,who,guest:!l.who&&!!l.guest,maybe:l.who?'':l.probably||'',text:l.text,top:l.top,dur:l.dur,gate:g,echo:echo.has(hms(l.t)+'|'+l.text),muted:!!l.muted,key:'l'+l.t+l.text});
  if(l.who)c.who.add(l.who);c.first=c.first||l.t;c.last=l.t}
 // workers: each report back closes the oldest delegate still open before it (their events carry no task id)
 // a follow-up message to a worker that has already reported starts it again: it gets a row of its own
 const wk=[],reported=new Set();
 for(const e of S.events){
  if(e.kind==='delegate')wk.push({...e,done:null});
  if(e.kind==='message'&&reported.has(e.to)){reported.delete(e.to);wk.push({...e,description:'Follow-up: '+String(e.text||'').slice(0,70),brief:e.text,model:'same worker',done:null})}
  if(e.kind==='worker'&&String(e.summary||'').startsWith(HANDBACK)){const w=wk.find(w=>!w.done&&w.at<=e.at);if(w)w.done=e.at;
   const m=String(e.summary).match(/message from "([^"]+)"/);if(m)reported.add(m[1])}
 }
 const since=S.status.since,live=S.day===S.status.today;
 for(const w of wk)w.state=w.done?'done':(live&&S.status.up&&since&&w.at>=since.slice(0,19))?'running':'ended';
 for(const e of S.events){if(!e.conv||!convs.has(e.conv))continue;const c=convs.get(e.conv);
  if(e.kind==='say'||e.kind==='stopped'||e.kind==='held')c.items.push({type:'line',at:e.at,who:'Lotus',text:e.text,cls:{say:'',stopped:'cut',held:'held'}[e.kind],key:'e'+e.at+e.kind+e.text});
  else if(e.kind==='delegate')c.items.push({type:'chip',at:e.at,html:`<span class="chip">→ worker <b>${hl(e.description)}</b> ${esc(e.model||'')}</span>`,text:e.description,key:'d'+e.at});
  else if(e.kind==='own')c.items.push({type:'chip',at:e.at,html:`<span class="chip">did it itself <b>${hl(e.text)}</b></span>`,text:e.text,key:'q'+e.at+e.text});
  else if(e.kind==='message')c.items.push({type:'chip',at:e.at,html:`<span class="chip">→ same worker <b>${hl(e.text)}</b></span>`,text:e.text,key:'f'+e.at+e.text});
  else if(e.kind==='talked_over')c.items.push({type:'note',at:e.at,text:e.look?'someone was talking as it began':'talked over',key:'o'+e.at});
  else if(e.kind==='mute')c.items.push({type:'note',at:e.at,text:(e.level==='recording'?'recording paused':'muted')+' until '+hms(e.until).slice(0,5)+': '+e.reason,key:'m'+e.at});
  else if(e.kind==='unmute')c.items.push({type:'note',at:e.at,text:'unmuted ('+e.how+'), '+e.dropped+' lines dropped',key:'u'+e.at});
  else if(e.kind==='text'&&detail&&e.text!=='Quiet.')c.items.push({type:'note',at:e.at,text:'not spoken: '+e.text,key:'n'+e.at+e.text});
  else if(e.kind==='wrap_up')c.wrap=e}
 for(const e of S.events)if(e.kind==='wrap_up'&&convs.has(e.conversation))convs.get(e.conversation).wrap=e;
 for(const c of convs.values())c.items.sort((a,b)=>a.at<b.at?-1:a.at>b.at?1:0);
 return {convs:[...convs.values()].sort((a,b)=>a.id<b.id?1:-1),wk};
}

function render(){
 const {convs,wk}=build();
 const live=S.day===S.status.today;
 // transcript
 let html='',shown=0;
 const lastConv=convs[0];
 const quiet=lastConv&&(Date.now()-new Date(lastConv.last))/1000>130;
 for(const c of convs){
  const items=c.items.filter(i=>hit(i.text)||(c.wrap&&q&&(hit(c.wrap.title)||hit(c.wrap.summary))));
  if(q&&!items.length)continue;shown++;
  const isLive=live&&c===lastConv&&!c.wrap&&!quiet;
  const w=c.wrap,work=w?(w.work===true||w.work==='true'||w.work==='True'):null;
  html+=`<div class="conv${isLive?' live':''}"><div class="ch"><div class="row">
   <span class="title">${w?hl(w.title):(isLive?'Listening…':'Conversation')}</span>
   ${isLive?'<span class="pill live">live</span>':''}${w?`<span class="pill ${work?'work':'personal'}">${work?'work':'personal'}</span>`:''}
   <span class="when">${hms(c.first).slice(0,5)}–${hms(c.last).slice(0,5)}</span>
   <span class="who-chips">${[...c.who].map(x=>`<span class="wc"><i style="background:${col(x)}"></i>${esc(x)}</span>`).join('')}</span></div>
   ${w&&w.summary?`<div class="sum">${hl(w.summary)}</div>`:''}</div><div class="ls">`;
  // long conversations show their latest lines, so the live one's newest words stay on screen
  const cut=!q&&!expanded.has(c.id)&&items.length>16?items.length-12:0;
  if(cut)html+=`<div class="more" data-c="${esc(c.id)}">${cut} earlier lines</div>`;
  for(const i of items.slice(cut)){
   const fresh=!first&&!seen.has(i.key)?' fresh':'';seen.add(i.key);
   if(i.type==='chip'){html+=`<div class="ln${fresh}"><span class="t">${hms(i.at)}</span><span></span><span class="x">${i.html}</span><span></span></div>`;continue}
   if(i.type==='note'){html+=`<div class="ln note${fresh}"><span class="t">${hms(i.at)}</span><span></span><span class="x">${hl(i.text)}</span><span></span></div>`;continue}
   const cls=(i.who==='Lotus'?' lotus':i.who==='Unknown'||i.guest?' unk':'')+(i.cls?' '+i.cls:'')+(i.echo?' echo':'')+(i.muted?' muted':'');
   let meta='';
   if(i.echo)meta+='<span title="Lotus heard its own voice; the line was dropped">echo</span>';
    if(i.muted)meta+='<span title="heard while Lotus was muted: not sent to it, not stored">muted</span>';
    if(i.gate&&woke(i.gate))meta+=`<span class="woke" title="addressed ${i.gate.addressed} · help ${i.gate.help} · job ${i.gate.job}">woke</span>`;
   else if(i.gate&&detail)meta+=`<span title="gate: addressed · help · job">${(+i.gate.addressed).toFixed(2)}·${(+i.gate.help).toFixed(2)}·${(+i.gate.job).toFixed(2)}</span>`;
   if(i.top!=null)meta+=`<span class="bar" title="voiceprint ${i.top}"><b style="width:${Math.min(100,i.top*100)}%;background:${i.who?col(i.who):'#3a4552'}"></b></span>`;
   html+=`<div class="ln${cls}${fresh}"><span class="t">${hms(i.at)}</span><span class="w" style="color:${col(i.who)}">${esc(i.who)}${i.maybe?`<br><small>probably ${esc(i.maybe)}</small>`:''}</span><span class="x">${hl(i.text)}</span><span class="m">${meta}</span></div>`;
  }
  html+='</div></div>';
 }
 $('convs').innerHTML=html||`<div class="empty">${q?'Nothing matches.':'Nothing heard yet this day.'}</div>`;
 $('convn').textContent=convs.length?`${convs.length} conversation${convs.length>1?'s':''}`:'';
 // workers
 const wks=wk.filter(w=>hit(w.description)||hit(w.brief)).reverse();
 $('wkn').textContent=wk.length?`${wk.filter(w=>w.state==='running').length} running · ${wk.length} ${S.day===S.status.today?'today':'that day'}`:'';
 $('workers').innerHTML=wks.length?wks.map(w=>`<div class="wk"><div class="top"><span class="d">${hl(w.description)}</span>
   <span class="pill ${w.state==='running'?'run':''}">${w.state==='running'?'running':w.state==='done'?'reported':'ended'}</span></div>
   <div class="t">${hms(w.at)}${w.done?' → '+hms(w.done):''} · ${esc(w.model||'opus')}</div>
   <details data-k="w${esc(w.at)}"${open.has('w'+w.at)?' open':''}><summary>brief</summary><pre>${hl(w.brief)}</pre></details></div>`).join('')
   :`<div class="empty" style="border:0">No workers${q?' match':' this day'}.</div>`;
 // activity
 const ev=[];
 for(const e of S.events){
  const t=e.at;
  if(e.kind==='gate'&&gateMax(e)>=0.3)ev.push([t,'◉',`Woke <small>${hl(e.text)} · addressed ${e.addressed} · help ${e.help} · job ${e.job}</small>`,e.text]);
  else if(e.kind==='say')ev.push([t,'▸',`<span style="color:var(--lotus)">Said</span> <small>${hl(e.text)}</small>`,e.text]);
  else if(e.kind==='stopped')ev.push([t,'■',`<span style="color:var(--warn)">Cut off</span> <small>${hl(e.text)}</small>`,e.text]);
  else if(e.kind==='held')ev.push([t,'‖','Held back <small>'+hl(e.text)+'</small>',e.text]);
  else if(e.kind==='talked_over')ev.push([t,'✕',e.look?'Someone was talking as it began':'Talked over','talked over']);
  else if(e.kind==='mute')ev.push([t,'◌',`<span style="color:var(--warn)">${e.level==='recording'?'Paused recording':'Muted'}</span> <small>until ${hms(e.until).slice(0,5)} · ${hl(e.reason)}</small>`,'muted '+e.reason]);
  else if(e.kind==='unmute')ev.push([t,'◉',`Unmuted <small>${esc(e.how)} · ${e.dropped} lines dropped</small>`,'unmuted']);
  else if(e.kind==='muted_say')ev.push([t,'‖','Muted, not said <small>'+hl(e.text)+'</small>',e.text]);
  else if(e.kind==='delegate')ev.push([t,'→',`Started a worker <small>${hl(e.description)}</small>`,e.description+' '+e.brief]);
  else if(e.kind==='own')ev.push([t,'⚡',`Did it itself <small>${hl(e.text)}</small>`,e.text]);
  else if(e.kind==='message')ev.push([t,'→',`Followed up with the same worker <small>${hl(e.text)}</small>`,e.text]);
  else if(e.kind==='worker'&&String(e.summary||'').startsWith(HANDBACK))ev.push([t,'←','A worker reported back','worker']);
  else if(e.kind==='worker'&&detail)ev.push([t,'·',`<small>worker step ${esc(e.status)}: ${hl(e.summary)}</small>`,e.summary]);
  else if(e.kind==='wrap_up')ev.push([t,'✓',`Wrapped up <small>${hl(e.title)} · ${(e.work===true||e.work==='true')?'work: saved':'personal'}</small>`,e.title+' '+e.summary]);
  // an interrupted turn (a stale one restarted) ends error_during_execution: by design, so only in detail
  else if(e.kind==='turn'&&e.error&&(detail||e.subtype!=='error_during_execution'))ev.push([t,'!',`<span style="color:var(--bad)">Turn error</span> <small>${esc(e.error&&e.error!=='None'?e.error:e.subtype||'')}</small>`,e.error]);
  else if(e.kind==='turn'&&detail)ev.push([t,'·',`<small>turn ${(e.ms/1000).toFixed(1)} s · $${(+e.cost).toFixed(3)}</small>`,'']);
 }
 for(const e of S.echo){const l=S.lines.find(l=>hms(l.t)===e.t&&l.text===e.text);if(l)ev.push([l.t,'⌁','Echo dropped <small>'+hl(e.text)+'</small>',e.text])}
 ev.sort((a,b)=>a[0]<b[0]?1:-1);
 const evs=ev.filter(x=>hit(x[3]));
 $('evn').textContent=ev.length?ev.length+' events':'';
 $('feed').innerHTML=evs.length?evs.slice(0,400).map(([t,i,b])=>{const k='v'+t+b.length+i,f=!first&&!seen.has(k)?' fresh':'';seen.add(k);
  return `<div class="ev${f}"><span class="t">${hms(t)}</span><span class="i">${i}</span><span class="b">${b}</span></div>`}).join('')
  :`<div class="empty" style="border:0">Nothing yet.</div>`;
 days();strip();
}

function days(){
 const sel=$('day');const want=S.days.join();
 if(sel.dataset.v!==want){sel.dataset.v=want;sel.innerHTML=S.days.map(d=>`<option value="${d}">${d===S.status.today?'Today':new Date(d+'T12:00').toLocaleDateString(undefined,{weekday:'short',month:'short',day:'numeric'})}</option>`).join('')}
 sel.value=S.day;const i=S.days.indexOf(S.day);$('prev').disabled=i>=S.days.length-1;$('next').disabled=i<=0;
}

function strip(){
 const st=S.status,live=S.day===st.today;
 $('orb').className='orb '+(st.up?(st.mute?'muted':'up'):'down');
 const mu=live&&st.mute;
 const lines=S.lines.length,heardConv=new Set(S.lines.map(l=>l.conv)).size;
 const k=n=>S.events.filter(e=>e.kind===n).length;
 const nWoke=S.events.filter(e=>e.kind==='gate'&&woke(e)).length;
 const turns=S.events.filter(e=>e.kind==='turn'&&e.total!=null);const cost=turns.length?Math.max(...turns.map(t=>+t.total)):0;
 const t=(k,v,s)=>`<div class="tile"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`;
 const dot=c=>`<span class="dot ${c}"></span>`;
 $('strip').innerHTML=
  (mu?t('Lotus',dot('warn')+(mu.level==='recording'?'Paused':'Muted'),'until '+hms(mu.until).slice(0,5)+' · '+esc(mu.reason))
     :t('Lotus',dot(st.up?'ok':'bad')+(st.up?'Running':'Down'),st.up?'up '+dur(st.since):'listen.py not running'))+
  t('Board',dot(st.connected?'ok':'bad')+(st.board==='wifi'?'Wi-Fi':'USB'),st.connected?'connected':(st.board==='wifi'?'waiting for the board':'no audio'))+
  t('Last heard',ago(st.heard),st.heard?hms(st.heard):'—')+
  t('Workers',(st.running?dot('warn'):dot(''))+(st.running||0)+' running',k('delegate')+(live?' today':' that day'))+
  t(live?'Today':'That day',lines+' lines',heardConv+' conversations · woke '+nWoke+'×')+
  t('Lotus spoke',k('say')+' times',k('stopped')+' cut off · $'+cost.toFixed(2)+' Claude');
}

$('convs').onclick=e=>{const m=e.target.closest('.more');if(m){expanded.add(m.dataset.c);render()}};
$('day').onchange=e=>go(e.target.value);
$('prev').onclick=()=>{const i=S.days.indexOf(S.day);if(i<S.days.length-1)go(S.days[i+1])};
$('next').onclick=()=>{const i=S.days.indexOf(S.day);if(i>0)go(S.days[i-1])};
let qt;$('q').oninput=e=>{clearTimeout(qt);qt=setTimeout(()=>{q=e.target.value.trim();render()},120)};
$('detail').onchange=e=>{detail=e.target.checked;localSet('detail',detail?'1':'0');render()};
document.addEventListener('toggle',e=>{const k=e.target.dataset&&e.target.dataset.k;if(k){e.target.open?open.add(k):open.delete(k)}},true);
setInterval(()=>{$('clock').textContent=new Date().toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});if(S.status.today)strip()},1000);
connect(params.get('d'));
</script></body></html>"""

if __name__ == "__main__":
    main()
