// The room page: this device is Lotus's mic and speaker, as a board would be. It speaks the board's protocol (board.py)
// through the relay to its person's own Lotus, on their Mac or a cloud machine (docs/room.md, "The wire"): 20 ms frames of 16 kHz mono up,
// Lotus's voice down, "led:<state>", "flush" and "link:off" (a link it didn't take) down. Opus via WebCodecs where the browser has it, else "codec:pcm".
// It also says "aec:1" or "aec:0" (whether the browser cancels Lotus's echo, so Lotus can trust it) and, after each
// reply, "echo:<reply dBFS>:<room dBFS>" for Lotus's log; and "played:<ms>", how much of Lotus's voice this page's speaker
// has played so far, at ready and as it plays: a reply it didn't play wasn't heard, and Lotus says it again. And
// "card:<id>" as it draws a card, so Lotus says an add card is on the screen only once it is; "link:<url>", a link someone gave
// Lotus here; and "tap:<id>:<close|summarize|keep>", what they did with a card.
"use strict";

const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const meta = (n) => (document.querySelector(`meta[name="${n}"]`) || {}).content || "";
const store = {
  get(k) { try { return localStorage.getItem("lotus." + k); } catch { return null; } },
  set(k, v) { try { v == null ? localStorage.removeItem("lotus." + k) : localStorage.setItem("lotus." + k, v); } catch {} },
};

// Where the token goes comes only from the page itself (its meta tags or its own origin), never from the address bar:
// a link with ?relay=wss://elsewhere would otherwise send this device's token to whoever runs elsewhere.
// The device token: this page's own pairing, or the one Lotus ID's pairing page saves on the same site.
function deviceToken() { return store.get("token") || store.get("device_token"); }
function forgetToken() { store.set("token", null); store.set("device_token", null); }

function relayUrl() {
  const u = meta("lotus-relay");
  if (u) return u.replace(/^http/, "ws").replace(/\/$/, "");
  if (/relay|localhost|127\.0\.0\.1/.test(location.hostname)) return location.origin.replace(/^http/, "ws");   // served by the relay
  return "wss://lotus-relay.fly.dev";
}
const RELAY = relayUrl();
const LOTUS_ID = meta("lotus-id").replace(/\/$/, "");   // the same: never from the URL, or a pairing code could go elsewhere
const TAIL = 0.3;            // s the mic stays gated after Lotus's voice stops, in half-duplex (mac.py's TAIL)
const RETRY = {offline: 5, off: 10, lotus: 5, mac: 3, board: 30, error: 3, unavailable: 10};
const ACCOUNT = LOTUS_ID ? LOTUS_ID + "/account" : meta("lotus-setup") ? "/account" : "";   // Lotus ID's own page, where this one knows it
// This load of the page, so the relay knows it again after a blink. Never stored: a reload is a new one (docs/room.md, "A board").
const PAGE = crypto.getRandomValues(new Uint32Array(4)).join("-");
// A phone ends the session when it locks or another app comes up; a Mac tab keeps going in the background.
const MOBILE = /iPhone|iPad|iPod|Android/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
// Automatic gain can lift what's left of Lotus's voice after echo cancellation, so it's off unless ?agc=1.
const AGC = params.get("agc") === "1";

// A pairing link (…/room/#token=…) leaves the token here once, then the address is cleaned (the fragment never reaches
// a server). On iOS a home-screen app keeps its own storage, so pairing happens in whichever one will be used.
// A link can't quietly re-pair a paired device (someone else's link would send this room's audio to their Lotus).
if (location.hash.startsWith("#token=")) {
  const t = decodeURIComponent(location.hash.slice(7)), had = deviceToken();
  if (!had || had === t || confirm("Pair this device again from this link? It replaces the pairing it has now. Only do this with a link from your own Lotus setup.")) store.set("token", t);
  history.replaceState(null, "", location.pathname + location.search);
}

const S = {
  ws: null, want: false, ready: false, codec: null, enc: null, dec: null, mic: null, play: null, micCtx: null,
  playCtx: null, stream: null, lastEnd: null, wake: null, starts: 0, playing: false, played: null, gateUntil: 0, led: "offline",
  retry: null, ts: 0,
  halfDuplex: store.get("duplex") === "half" || params.get("duplex") === "half",
  // This page's mute (not Lotus's own "mute for 10 minutes"): the mic track is switched off and every frame sent is
  // silence, so nothing the room says reaches the relay. Lotus still speaks. Kept per device, so a reload stays as it was:
  // "1" muted, "0" not. A device that has never chosen starts muted.
  muted: store.get("muted") !== "0",
  diag: {standalone: matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
         ua: navigator.userAgent, relay: RELAY},
  counts: {up: 0, down: 0, gated: 0, encIn: 0, encOut: 0},
  echo: {cur: null, replies: [], quiet: 0},
};

// --- What the person sees -------------------------------------------------------------------------------------------

function show(status, detail = "") { $("status").textContent = status; $("detail").textContent = detail; }
// What's happening (connecting, offline...), kept so it comes back after the muted words give way.
function say(status, detail = "") { S.said = [status, detail]; if (!(S.muted && S.ready)) show(status, detail); }
function ring() {
  const s = !S.ready ? "offline" : S.playing ? "speaking" : S.led;
  $("ring").dataset.s = s;
  $("ring").toggleAttribute("data-hushed", S.muted);
  $("joinroom").classList.toggle("quiet", S.ready);   // in their own room: there, but out of the way
  $("clip").hidden = !S.ready; if (!S.ready) { linkForm(false); linkSays(""); }
  notice();
}
// Steady, always there while this page's mic is sending to Lotus (every state, muted and private too): people in the
// room should be able to see that Lotus hears it, and that what's said may be kept (attendees.py). Not an alarm: a small
// dot and a few words.
const KEPT = "People here may keep the text.";
const NOTICE_WORDS = {muted: `Lotus is listening (muted: it won't act). ${KEPT}`,
                      private: "Lotus is listening for its name only (private: nothing kept)"};
function notice() {
  const live = !!(S.stream && S.ready), el = $("notice");
  el.hidden = !live && !S.muted;
  if (el.hidden) return;
  el.dataset.s = S.muted ? "hushed" : S.led;
  el.querySelector("span").textContent = S.muted ? MUTED : NOTICE_WORDS[S.led] || `Lotus is listening. ${KEPT}`;
}
const MUTED = "Muted: Lotus can't hear you";
function setMuted(m) {
  S.muted = m; store.set("muted", m ? "1" : "0");
  if (S.stream) S.stream.getAudioTracks().forEach((t) => { t.enabled = !m; });   // the browser captures nothing
  $("mute").textContent = m ? "Unmute" : "Mute"; $("mute").setAttribute("aria-pressed", String(m));
  ring(); status();
}
// Notes from Lotus (board.Wifi.note through the relay): an answer the room talked over, said at the next pause; and the
// jobs running now. An empty one clears it; so does losing the room (the next room sends them again when they change).
// The answer's card ends at its "until" (an hour on): Lotus still says it, but the page stops showing it.
function owed(to, text, until) {
  S.owedUntil = Number(until) > 0 ? Number(until) : 0;
  $("owed").hidden = !text || ended(S.owedUntil);
  $("owed").querySelector("b").textContent = (to ? `${to}, ` : "") + "Lotus has an answer for you";
  $("owed").querySelector("p").textContent = text || "";
}
function working(what) {
  const w = (Array.isArray(what) ? what : []).filter(Boolean);
  $("working").hidden = !w.length;
  $("working").textContent = w.length ? "Working on: " + w.join("; ") : "";
}
// Cards Lotus puts on this screen (screen.py, one "screen" note with them all): a key or connection to save (connect), a
// program's sign-in (signin), words, a link or a few steps (show), a finished job's link (done) and the day's list of them (finished), a link they gave Lotus (given),
// someone to add (add), "is this you?" on a call (call). Kept by id, so what someone is typing
// into one isn't lost when another comes or goes. Links are https only. A connect card's values go to Lotus ID's
// /device/keys with this device's token, and from there only to this person's own Lotus (signin.py), which closes the
// card once it's saved. An add card's invite goes the same way (/device/people), to the address as it stands at Send.
const HTTPS = /^https:\/\/[^\s"'<>\\]+$/;
const DEVICE = LOTUS_ID ? LOTUS_ID + "/device/" : meta("lotus-setup") ? "/device/" : "";   // Lotus ID serves this page itself
function el(tag, props = {}, ...kids) { const e = document.createElement(tag); Object.assign(e, props); e.append(...kids.filter((k) => k != null)); return e; }
function linkTo(u, text, cls = "") { return HTTPS.test(u || "") ? el("a", {href: u, target: "_blank", rel: "noopener", textContent: text, className: cls}) : ""; }
// Each card ends at its "until" (epoch seconds) here too, whatever Lotus says after: a page that lost its Lotus never shows a
// stale one (sweep, every few seconds). A card with none (an older relay) lasts until Lotus takes it down.
let shown = [];
function ended(until, now = Date.now() / 1000) { return Number(until) > 0 && Number(until) <= now; }
function sweep(now) {
  if (shown.some((c) => ended(c.until, now)) || popped && popped !== popping(now)) cards(shown, now);
  for (const n of $("cards").querySelectorAll("[data-since]")) if (n.textContent !== since(n)) n.textContent = since(n);      // "just now" doesn't stay
}
// A finished job with a link (done) stays in `shown` all day, for the list. By itself it opens only until its "pop" (half an
// hour), or until they close it, and only the newest. The list opens from the yellow light, or when Lotus puts a "finished" card up.
// "Today" is this page's: Lotus keeps them for 24 hours, and a hosted machine's midnight isn't theirs.
// What they tap goes at once here, and "tap:<id>:<what>" tells Lotus. It may not have arrived when the connection is lost (drop):
// then the next cards Lotus sends say what is still there.
const closed = new Set();
let listOpen = false, popped = null;
const isToday = (at) => new Date(at * 1000).toDateString() === new Date().toDateString();
const doneToday = () => shown.filter((c) => c.kind === "done" && HTTPS.test(c.link || "") && (!c.at || isToday(c.at) || c.pop > Date.now() / 1000)).sort((a, b) => (b.at || 0) - (a.at || 0));
function popping(now = Date.now() / 1000) { const c = doneToday()[0]; return c && Number(c.pop) > now && !closed.has(String(c.id)) ? c : null; }
const listing = () => listOpen || shown.some((c) => c.kind === "finished");
// Who is here with them, as far as their Lotus knows (listener.Room.page_people): in through the code, or known by voice in the last few
// minutes. `alone` is true only when it heard them and nobody else. The list opens from the blue light, and only one list is open at a time.
let here = {people: [], alone: false}, hereOpen = false;
function people(m) {
  const list = m && Array.isArray(m.people) ? m.people.filter((p) => p && p.name) : [];
  here = {people: list, alone: !!m && m.alone === true && !list.length};
  if (!m) hereOpen = false;
  $("withyou").hidden = !list.length && !here.alone;
  $("withyou").textContent = list.length ? "Here with you: " + list.map((p) => p.name).join(", ") : here.alone ? "Just you" : "";
  const was = [...$("cards").children].find((n) => n.dataset.id === "people");      // open: its lines change where it is, with the keyboard still on it
  if (!hereOpen || !was) return;
  const held = was.contains(document.activeElement), n = card({id: "people", kind: "people", ...here});
  was.replaceWith(n); if (held) n.querySelector("button").focus();
}
function hereList(on) { if (on && listing()) finishedList(false); hereOpen = on; cards(shown); }
const clockAt = (at) => new Date(at * 1000).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
function onPage(now) {
  const done = doneToday(), list = listing();
  popped = popping(now);
  const rest = shown.filter((c) => c.kind !== "done" && c.kind !== "finished" || c === popped && !list);      // oldest first, as Lotus sends them
  if (list) rest.push({id: "finished " + done.map((c) => c.id).join(" "), kind: "finished", done});
  if (hereOpen) rest.push({id: "people", kind: "people", ...here});
  return rest;
}
function tapCard(c, what = "close") { closed.add(String(c.id)); send(`tap:${c.id}:${what}`); cards(shown); }
function finishedList(on) {
  listOpen = on; if (on) hereOpen = false;
  if (on) { const c = popping(); if (c) closed.add(String(c.id)); }      // it's the first line of the list: closing that isn't going back to it
  else { linkForm(false); for (const c of shown.filter((c) => c.kind === "finished")) tapCard(c); }
  cards(shown);
}
function cards(list, now) {
  if (hereOpen && Array.isArray(list) && list.some((c) => c.kind === "finished" && !closed.has(String(c.id)) && !shown.some((s) => s.id === c.id))) hereOpen = false;      // they asked Lotus for the other list
  shown = (Array.isArray(list) ? list : []).filter((c) => !ended(c.until, now) && !(closed.has(String(c.id)) && c.kind !== "done"));
  const box = $("cards"), want = new Map(onPage(now).map((c) => [String(c.id), c]));
  for (const n of [...box.children]) if (!want.has(n.dataset.id)) n.remove();
  const have = new Set([...box.children].map((n) => n.dataset.id));
  for (const [id, c] of want) if (!have.has(id)) {
    const n = card(c);
    if (!n) continue;
    const typing = [...box.children].find((k) => k.contains(document.activeElement) && document.activeElement.matches("input"));
    if (typing) typing.after(n); else box.prepend(n);      // the newest on top, but never moving a field they are typing in
    if (c.kind !== "finished" && c.kind !== "people") send("card:" + id);   // Lotus says an add card is on their screen only once it is
  }
  box.hidden = !box.children.length;
}
// Whose link it is, by its address alone: nothing is fetched. The logo is the app's own, where the page has the design's art.
const APPS = [["docs.google.com/document", "Google Docs", "google-drive"], ["docs.google.com/spreadsheets", "Google Sheets", "google-drive"], ["docs.google.com/presentation", "Google Slides", "google-drive"],
  ["docs.google.com", "Google Drive", "google-drive"], ["drive.google.com", "Google Drive", "google-drive"], ["mail.google.com", "Gmail", "gmail"], ["calendar.google.com", "Google Calendar", "google-calendar"],
  ["notion.so", "Notion", "notion"], ["notion.site", "Notion", "notion"], ["notion.com", "Notion", "notion"], ["linear.app", "Linear", "linear"], ["github.com", "GitHub", "github"], ["figma.com", "Figma", "figma"],
  ["slack.com", "Slack", "slack"], ["dropbox.com", "Dropbox", "dropbox"], ["asana.com", "Asana", "asana"], ["atlassian.net", "Atlassian", "atlassian"], ["hubspot.com", "HubSpot", "hubspot"], ["canva.com", "Canva", "canva"],
  ["calendly.com", "Calendly", "calendly"], ["attio.com", "Attio", "attio"], ["granola.ai", "Granola", "granola"], ["fireflies.ai", "Fireflies", "fireflies"], ["fathom.video", "Fathom", "fathom"]];
function appOf(link) {
  let u; try { u = new URL(link); } catch { return {name: "A link", logo: null}; }      // HTTPS lets through a few no browser can read
  const host = u.hostname.replace(/^www\./, "");
  const a = APPS.find(([at]) => { const [h, path] = at.split("/"); return (host === h || host.endsWith("." + h)) && (!path || u.pathname.startsWith("/" + path + "/")); });
  return {name: a ? a[1] : host, logo: a && a[2]};
}
function logo(app) {
  if (!app.logo) return null;
  const i = el("img", {className: "logo", alt: "", src: `/static/design/logo/${app.logo}.webp`}); i.onerror = () => i.remove(); return i;
}
function when(at) {
  if (!(Number(at) > 0)) return "";
  return Date.now() / 1000 - at < 120 ? "just now" : clockAt(at);
}
const since = (n) => [n.dataset.app, when(n.dataset.since)].filter(Boolean).join(" \u00b7 ");
function timed(n, at, app = "") { n.dataset.since = at || ""; n.dataset.app = app; n.textContent = since(n); return n; }      // kept right by sweep
const top_ = (cap, at, x, count) => el("div", {className: "top"}, el("span", {className: "cap", textContent: cap}), at ? timed(el("span", {className: "when"}), at) : count ? el("span", {className: "when", textContent: String(count)}) : null, x ? button("\u2715", x, {className: "x", ariaLabel: "Close"}) : null);
const item = (app, title, sub, at) => el("div", {className: "item"}, logo(app), el("div", {}, el("b", {textContent: title}), timed(el("p", {className: "small"}), at, sub)));
function button(text, onclick, more = {}) { return el("button", {type: "button", textContent: text, onclick, ...more}); }
function copies(text) {
  const b = button("Copy", () => navigator.clipboard.writeText(text).then(() => { b.textContent = "Copied"; }, () => { b.textContent = "Couldn't copy"; }));
  return b;
}
function card(c) {
  const box = el("section", {className: "card"}); box.dataset.id = String(c.id); box.dataset.kind = c.kind;
  if (c.kind === "show") {
    const open = linkTo(c.link, "Open \u2197", "button"), text = String(c.text || "");
    box.append(top_("From Lotus", c.at), el("b", {textContent: c.title || ""}));
    if (text) box.append(el("div", {className: "words"}, ...text.split(/\n{2,}/).map((p) => el("p", {textContent: p}))));
    if ((c.steps || []).length) box.append(el("ol", {}, ...c.steps.map((s) => el("li", {textContent: s}))));
    box.append(el("div", {className: "acts"}, open || null, text ? copies(text) : null, button("Done", () => tapCard(c), {className: "end"})));
  } else if (c.kind === "done") {
    const app = appOf(c.link);
    box.append(top_("Finished", c.at), item(app, c.title || app.name, app.name),
               el("div", {className: "acts"}, linkTo(c.link, "Open \u2197", "button"), button("Done", () => tapCard(c), {className: "end"})));
  } else if (c.kind === "finished") {
    box.append(top_("Finished today", 0, () => finishedList(false), c.done.length || ""));
    if (!c.done.length) box.append(el("p", {textContent: "Nothing yet. When a job ends with a link, it stays here for the day."}));
    for (const d of c.done) { const app = appOf(d.link); box.append(el("div", {className: "line"}, item(app, d.title || app.name, app.name, d.at), linkTo(d.link, "Open \u2197", "button"))); }
  } else if (c.kind === "people") {
    box.append(top_("Here with you", 0, () => hereList(false), c.people.length || ""));
    if (!c.people.length) box.append(el("p", {textContent: "People show here when I know their voice, or when they join with the room’s code."}));
    for (const p of c.people) box.append(el("div", {className: "line"}, el("div", {className: "item"}, el("div", {}, el("b", {textContent: p.name})))));   // names only (design round 11)
  } else if (c.kind === "given") {
    if (!HTTPS.test(c.link || "")) return null;
    const app = appOf(c.link);
    box.append(top_("From you", c.at, () => tapCard(c)), item(app, app.name, c.link.replace(/^https:\/\/(www\.)?/, "").replace(/[?#].*/, "")),
               el("div", {className: "acts"}, linkTo(c.link, "Open it", "button"), button("Summarize it", () => tapCard(c, "summarize")), button("Keep for later", () => tapCard(c, "keep"))),
               el("p", {className: "small", textContent: "Or just say what you want."}));
  } else if (c.kind === "signin") {
    if (!HTTPS.test(c.url || "")) return null;
    box.append(el("b", {textContent: `Sign in to ${c.tool || "it"}`}));
    if (c.code) {
      box.append(el("p", {className: "small", textContent: "You'll be asked for this code."}), el("p", {className: "code", textContent: c.code}), copies(c.code));
    }
    box.append(linkTo(c.url, "Sign in", "button"));
  } else if (c.kind === "connect") {
    box.append(el("b", {textContent: `Lotus needs ${c.name || "a key"}`}));
    if (c.why) box.append(el("p", {textContent: c.why}));
    box.append(linkTo(c.where, "Where to find it"));
    const form = el("form"), msg = el("p", {className: "small"}), save = el("button", {type: "submit", textContent: "Save"});
    for (const f of c.fields || []) form.append(el("label", {}, f.label || f.env, el("input", {type: f.secret ? "password" : "text", name: f.env, autocomplete: "off", required: true})));
    form.append(save, msg);
    if (!DEVICE) { save.hidden = true; msg.textContent = "Save it from your Lotus account page."; }
    form.onsubmit = (e) => {
      e.preventDefault();
      const fields = Object.fromEntries([...form.querySelectorAll("input")].map((i) => [i.name, i.value]));
      sendCard("keys", {card: c.id, fields}, save, msg, "Saving…", () => { form.reset(); return "Saved on your Lotus."; });
    };
    box.append(form);
  } else if (c.kind === "add") {
    if (!DEVICE) return null;   // nowhere to send it from here: Lotus points to the account page
    const email = el("input", {type: "email", name: "email", autocomplete: "off", maxLength: 200, required: true, value: c.email || ""});
    const msg = el("p", {className: "small"}), go = el("button", {type: "submit", textContent: "Send invite"});
    const to = el("p", {className: "small"}), whole = () => { to.textContent = email.value ? `Goes to ${email.value}` : ""; };   // a long address runs past the box
    email.oninput = whole; whole();
    const form = el("form", {}, el("label", {}, "Their email", email), to, go, msg);
    box.append(el("b", {textContent: `Add ${c.name || "someone"} to your people`}),
               el("p", {textContent: `${c.email ? "Check the address, then send the invite." : "Type their address, then send the invite."} Your Lotus knows their voice once they say yes.`}), form);
    form.onsubmit = (e) => {
      e.preventDefault();
      sendCard("people", {card: c.id, email: email.value.trim()}, go, msg, "Sending…", (d) => d.already ? `Still waiting for ${d.added} to say yes.`
        : d.emailed ? `Sent to ${d.added}.` : `Added, but the email to ${d.added} didn't go out. They can say yes on their own Lotus page.`);
    };
  } else if (c.kind === "call") {   // its words are Lotus's (screen.CALL_ME); the tap is theirs, with this device's token
    if (!DEVICE) return null;
    const msg = el("p", {className: "small"}), go = el("button", {type: "button", textContent: c.button || "That's me"});
    go.onclick = () => sendCard("call-me", {card: c.id}, go, msg, "Telling Lotus\u2026", () => "Lotus knows it's you.");
    box.append(el("b", {textContent: c.title || ""}), el("p", {textContent: c.text || ""}), go, msg);
  } else return null;
  return box;
}
// What someone filled in on a card, to Lotus ID; `done` gives the words for its answer.
async function sendCard(path, body, btn, msg, busy, done) {
  btn.disabled = true; msg.textContent = busy;
  try {
    const r = await fetch(DEVICE + path, {method: "POST", headers: {"Content-Type": "application/json", "Authorization": "Bearer " + deviceToken()},
                                          body: JSON.stringify(body)});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || `It didn't go through (${r.status}).`);
    msg.textContent = done(d);
  } catch (err) { msg.textContent = err.message; btn.disabled = false; }
}
// Their board has the room, or waits for this one (docs/room.md, "A board"). Each button shows only when the relay says it
// works (an older relay says nothing), and only a tap sends "take": never a retry or a reload.
const UNPLUG = "To use this device, unplug the board and wait about a minute.";
function boardHas(m, status, detail) {
  later("board", status, m.take === false ? `${detail} ${UNPLUG}` : detail);
  S.board = m; boardUi();
}
function boardUi() {
  $("take").hidden = !(S.board && S.board.take === true);
  $("finish").hidden = !(S.board && S.board.hosted && ACCOUNT);
  $("give").hidden = !S.boardWaits;
}
function showStart(label) { $("start").textContent = label || "Start"; $("start").hidden = false; }
function hideStart() { $("start").hidden = true; }
function duplexLabel() { $("duplex").textContent = S.halfDuplex ? "Talk-over: off (half-duplex)" : "Talk-over: on"; }

const LED_WORDS = {idle: "Listening", addressed: "Thinking…", work: "Working on it", muted: "Lotus is muted",
                   private: "Private: not recording", trouble: "Lotus is having trouble", speaking: "Speaking"};

const dbfs = (x) => Math.round(20 * Math.log10(x));   // an RMS level (0 to 1) in dBFS
const floor = (x) => Math.max(-120, dbfs(x));   // ...never below -120, the least board.py and telemetry take
function showDiag() {
  if ($("diag").hidden) return;
  const d = S.diag, c = S.counts, e = S.echo;
  const db = (x) => (x > 0 ? dbfs(x) : "-inf") + " dBFS";
  $("diag").textContent = [
    `mode       ${d.standalone ? "installed app" : "browser tab"}`,
    `relay      ${d.relay}; join ${d.join ?? "-"}`,
    `webcodecs  enc ${d.encoder ?? "?"} / dec ${d.decoder ?? "?"}  -> codec ${S.codec || "-"}`,
    `mic        permission ${d.permission ?? "?"}; asked AGC ${AGC ? "on" : "off"}; ${d.track ?? "-"}`,
    `device     ${MOBILE ? "phone/tablet (ends on lock or app switch)" : "computer (keeps going in the background)"}`,
    `contexts   mic ${d.micRate ?? "-"} Hz, play ${d.playRate ?? "-"} Hz; started without a tap: ${d.autostart ?? "?"}`,
    `audioSess  ${d.audioSession ?? "n/a"}`,
    `wake lock  ${d.wake ?? "-"}`,
    `duplex     ${S.halfDuplex ? "half (mic gated while Lotus speaks)" : "full (talk over Lotus)"}`,
    `frames     up ${c.up}, down ${c.down}, gated ${c.gated}`,
    `room quiet ${db(e.quiet)}`,
    `echo       mic during Lotus's last replies (peak 100 ms): ${e.replies.map(db).join(", ") || "-"}`,
    `last end   ${S.lastEnd ? `${S.lastEnd.at}: ${S.lastEnd.why}` : "-"}`,
    `errors     ${d.error ?? "-"}`,
  ].join("\n");
}
setInterval(showDiag, 500);
setInterval(() => { sweep(); if (!$("owed").hidden && ended(S.owedUntil)) $("owed").hidden = true; }, 2000);   // cards and the owed answer end on time

// --- Audio ----------------------------------------------------------------------------------------------------------

async function pickCodec() {
  if (params.get("codec") === "pcm") return "pcm";
  const cfg = {codec: "opus", sampleRate: 16000, numberOfChannels: 1};
  try {
    const e = typeof AudioEncoder !== "undefined" && (await AudioEncoder.isConfigSupported({...cfg, bitrate: 32000})).supported;
    const d = typeof AudioDecoder !== "undefined" && (await AudioDecoder.isConfigSupported(cfg)).supported;
    S.diag.encoder = e ? "opus" : "none"; S.diag.decoder = d ? "opus" : "none";
    return e && d ? "opus" : "pcm";
  } catch (err) {
    S.diag.encoder = S.diag.decoder = "error: " + err.name;
    return "pcm";
  }
}

async function startAudio() {
  // iOS: the mic switches the session to play-and-record; saying so first keeps Lotus on the loudspeaker, not the earpiece.
  if (navigator.audioSession) {
    try { navigator.audioSession.type = "play-and-record"; S.diag.audioSession = navigator.audioSession.type; } catch {}
  }
  if (!S.stream) {
    const got = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true,
                                                                   autoGainControl: AGC, channelCount: 1}});
    if (S.stream) got.getTracks().forEach((x) => x.stop());   // two starts asked: the first mic is kept, and nothing is left on
    else {
      S.stream = got;
      const t = S.stream.getAudioTracks()[0], st = t.getSettings ? t.getSettings() : {};
      S.aec = st.echoCancellation === true;
      S.diag.track = `echoCancellation ${st.echoCancellation}, noiseSuppression ${st.noiseSuppression}, autoGainControl ${st.autoGainControl}, ${st.sampleRate || "?"} Hz`;
      t.onended = () => end("mic", "The microphone was turned off.");
      t.enabled = !S.muted;
    }
  }
  // Two contexts: capture at 16 kHz where the browser allows it, playback at the device's own rate (one shared context
  // has gone silent on Mac Safari in others' reports).
  if (!S.micCtx) {
    try { S.micCtx = new AudioContext({sampleRate: 16000}); } catch { S.micCtx = new AudioContext(); }
    await S.micCtx.audioWorklet.addModule("mic-worklet.js");
    const src = S.micCtx.createMediaStreamSource(S.stream);
    S.mic = new AudioWorkletNode(S.micCtx, "mic");
    S.mic.port.onmessage = (e) => onMicFrame(new Int16Array(e.data.frame), e.data.rms);
    src.connect(S.mic);
    const sink = S.micCtx.createGain(); sink.gain.value = 0; S.mic.connect(sink).connect(S.micCtx.destination);
    S.diag.micRate = S.micCtx.sampleRate;
  }
  if (!S.playCtx) {
    S.playCtx = new AudioContext();
    await S.playCtx.audioWorklet.addModule("play-worklet.js");
    S.play = new AudioWorkletNode(S.playCtx, "play", {outputChannelCount: [2]});
    S.played = null;
    S.play.port.onmessage = (e) => {
      if (e.data.played === undefined) return onPlaying(e.data.playing);
      S.played = e.data.played; tellPlayed();
    };
    S.playCtx.onstatechange = sound;
    S.play.connect(S.playCtx.destination);
    S.diag.playRate = S.playCtx.sampleRate;
  }
  await Promise.all([S.micCtx.resume(), S.playCtx.resume()]).catch(() => {});
  return S.micCtx.state === "running" && S.playCtx.state === "running";
}

// The browser can stop this page's sound while the room is open (a phone call, Siri, another app): Lotus's voice would go
// nowhere with the page still saying "Listening". Asked for back at once and on every touch; until it is, the page says so.
const silent = () => !!S.playCtx && S.playCtx.state !== "running";
function sound() {
  if (S.want && silent()) for (const c of [S.micCtx, S.playCtx]) if (c && c.state !== "running") c.resume().catch(() => {});
  if (S.ready && !silent()) tellPlayed();   // it's back: an answer that wasn't heard is said now
  status();
}

// Nothing until the worklet has counted: an older play-worklet.js from the browser's cache never does, and a page that
// began with "played:0" and then said no more would have every reply taken for unheard, and said again.
function tellPlayed() { if (S.played !== null) send(`played:${S.played}`); }

function setupCodec() {
  closeCodec();
  if (S.codec !== "opus") return;
  S.counts.encIn = S.counts.encOut = 0;
  S.enc = new AudioEncoder({
    output: (chunk) => { S.counts.encOut++; const b = new Uint8Array(chunk.byteLength); chunk.copyTo(b); send(b); },
    error: (e) => toPcm("encoder: " + e.message),
  });
  S.enc.configure({codec: "opus", sampleRate: 16000, numberOfChannels: 1, bitrate: 32000, opus: {frameDuration: 20000}});
  S.dec = new AudioDecoder({
    output: (data) => { toSpeaker(audioDataToFloat(data), data.sampleRate); data.close(); },
    error: (e) => toPcm("decoder: " + e.message),
  });
  S.dec.configure({codec: "opus", sampleRate: 16000, numberOfChannels: 1});
}

// Opus that fails (an error, or frames going in and no packets coming out) would leave Lotus deaf with the page still
// saying "Listening": drop to PCM for the rest of this page's life. board.py reads the codec on every frame, so the
// open socket switches over (a few frames already on their way are lost).
function toPcm(why) {
  if (S.codec !== "opus") return;
  S.diag.error = `${why}; switched to PCM`; S.codec = "pcm";
  closeCodec();
  if (S.ready) send("codec:pcm");
}
function closeCodec() {
  for (const k of ["enc", "dec"]) { try { S[k] && S[k].state !== "closed" && S[k].close(); } catch {} S[k] = null; }
}

function audioDataToFloat(d) {
  const n = d.numberOfFrames, fmt = d.format;
  try { const out = new Float32Array(n); d.copyTo(out, {planeIndex: 0, format: "f32-planar"}); return out; } catch {}
  // a browser that won't convert: read its own format (interleaved or planar, int16 or float), first channel
  const s16 = fmt.startsWith("s16"), step = fmt === "s16" || fmt === "f32" ? d.numberOfChannels : 1;
  const raw = s16 ? new Int16Array(n * step) : new Float32Array(n * step), out = new Float32Array(n);
  d.copyTo(raw, {planeIndex: 0});
  for (let i = 0; i < n; i++) out[i] = raw[i * step] * (s16 ? 1 / 32768 : 1);
  return out;
}

function toSpeaker(samples, rate) {
  if (!S.play) return;
  S.play.port.postMessage({samples: samples.buffer, rate}, [samples.buffer]);
}

function onPlaying(p) {
  S.playing = p;
  if (!p) S.gateUntil = performance.now() + TAIL * 1000;
  if (p) S.echo.cur = 0;
  else if (S.echo.cur !== null) {
    S.echo.replies = [S.echo.cur, ...S.echo.replies].slice(0, 6);
    // -120 is a silent mic during the reply (a canceller that gates it whole); not sent before the room is heard
    if (S.echo.quiet > 0) send(`echo:${floor(S.echo.cur)}:${floor(S.echo.quiet)}`);
    S.echo.cur = null;
  }
  ring(); status();
}

let win = [];   // the last 5 frames' RMS (100 ms), for the echo figure
function onMicFrame(frame, rms) {
  if (S.muted) { frame.fill(0); rms = 0; S.echo.cur = null; }   // and the track is off: silence, so listen.py's clock still holds; a reply heard muted has no echo figure
  $("level").firstChild.style.width = Math.min(100, Math.sqrt(rms) * 160) + "%";
  win = [...win.slice(-4), rms];
  const r100 = Math.sqrt(win.reduce((a, x) => a + x * x, 0) / win.length);
  if (S.playing && S.echo.cur !== null) S.echo.cur = Math.max(S.echo.cur, r100);
  else if (!S.playing) S.echo.quiet = S.echo.quiet ? 0.995 * S.echo.quiet + 0.005 * r100 : r100;
  if (!S.ready) return;
  if (S.halfDuplex && (S.playing || performance.now() < S.gateUntil)) { frame.fill(0); S.counts.gated++; }   // silence, not nothing: listen.py's clock holds
  S.counts.up++;
  if (S.codec === "opus") {
    if (!S.enc || S.enc.state !== "configured") return;
    if (++S.counts.encIn - S.counts.encOut > 50) return toPcm("encoder: no packets for 1 s");
    const ad = new AudioData({format: "s16", sampleRate: 16000, numberOfFrames: frame.length, numberOfChannels: 1,
                              timestamp: S.ts, data: frame});
    S.ts += 20000;
    S.enc.encode(ad); ad.close();
  } else send(frame.buffer);
}

function onDown(buf) {
  S.counts.down++;
  if (S.codec === "opus") {
    if (!S.dec || S.dec.state !== "configured") return;
    S.dec.decode(new EncodedAudioChunk({type: "key", timestamp: S.counts.down * 20000, data: buf}));
  } else {
    if (buf.byteLength % 2) return;   // an Opus packet still on its way when the page switched to PCM
    const x = new Int16Array(buf), f = new Float32Array(x.length);
    for (let i = 0; i < x.length; i++) f[i] = x[i] / 32768;
    toSpeaker(f, 16000);
  }
}

function flush() { if (S.play) S.play.port.postMessage({flush: true}); }

// --- The relay ------------------------------------------------------------------------------------------------------

function send(data) { if (S.ws && S.ws.readyState === 1) S.ws.send(data); }

function status() {
  if (!S.ready) return S.said && show(...S.said);
  if (silent()) return show("Tap to hear Lotus", "Something stopped this page's sound.");
  if (S.muted) return show(MUTED, S.playing ? "Lotus is speaking. It still can't hear you." : "Tap Unmute when you want Lotus to hear the room.");
  const w = LED_WORDS[S.playing ? "speaking" : S.led] || "Listening";
  say(w, S.halfDuplex && S.playing ? "Wait for Lotus to finish (half-duplex)." : S.hint || "");
}

function connect({take = false, again = false} = {}) {   // take: they tapped for it; again: the page's own retry
  clearTimeout(S.retry); S.retry = null;
  const token = deviceToken();
  if (!token) return pairing();
  say("Connecting…", "Reaching your Lotus.");
  S.joinAt = performance.now(); S.woke = false; S.diag.join = "connecting";
  const ws = S.ws = new WebSocket(RELAY + "/room");
  ws.binaryType = "arraybuffer";
  ws.onopen = () => ws.send(JSON.stringify({type: "hello", token, page: PAGE, take, again}));
  ws.onmessage = (e) => {
    if (ws !== S.ws) return;
    if (typeof e.data !== "string") return onDown(e.data);
    if (e.data.startsWith("led:")) { S.led = e.data.slice(4); ring(); status(); return; }
    if (e.data === "flush") return flush();
    if (e.data === "link:off") return linkOff();
    if (!e.data.startsWith("{")) return;
    const m = JSON.parse(e.data);
    if (m.type === "ready") {
      if (S.codec === "pcm") ws.send("codec:pcm");
      ws.send(S.aec ? "aec:1" : "aec:0"); tellPlayed();
      setupCodec(); S.ready = true; S.led = "idle"; S.board = null; boardUi(); ring(); status();
      S.diag.join = `${((performance.now() - S.joinAt) / 1000).toFixed(1)} s to ready${S.woke ? " (woke it)" : ""}`;
    } else if (m.type === "waking") {
      S.woke = true; S.board = null; boardUi(); say("Waking your Lotus…", "It was asleep. This takes up to a minute; keep this page open.");
    } else if (m.type === "off") later("off", "Your Lotus is turned off", "Turn it on from your account page.");
    else if (m.type === "offline") later("offline", "Your Lotus isn't connected", "Is it running? Trying again…");
    else if (m.type === "busy" && m.reason === "board" && m.other) boardHas(m, "Lotus is on your other device", "You chose it over the board, so this device stays off.");
    else if (m.type === "busy" && m.reason === "board") boardHas(m, "Your Lotus board is in this room", "The board is listening, so this device stays off." + (m.take === false ? "" : " Trying again in a while."));
    else if (m.type === "busy" && m.reason === "busy") later("lotus", "Lotus is busy", "It's in the middle of something. Trying again…");
    else if (m.type === "busy") later("lotus", "Lotus is restarting", "It's back in a moment. Trying again…");
    else if (m.type === "moved") end("moved", "Lotus moved to your other device", "This device is no longer listening.", "Use this device", m.take === true);
    else if (m.type === "board") { S.boardWaits = m.waiting === true; boardUi(); }
    else if (m.type === "ended" && m.reason === "board") boardHas(m, "Your Lotus board took over", "The board is listening now.");
    else if (m.type === "ended" && m.reason === "lotus") later("lotus", "Lotus is restarting", "It's back in a moment. Trying again…");
    else if (m.type === "ended") later("mac", "Your Lotus went offline", "Trying again…");
    else if (m.type === "unavailable") later("unavailable", "Can't check this device right now", "Lotus ID isn't answering. Trying again…");
    else if (m.type === "owed") owed(m.to, m.text, m.until);
    else if (m.type === "working") working(m.what);
    else if (m.type === "people") people(m);
    else if (m.type === "screen") { cards(m.cards); linkTaken(); }
    else if (m.type === "denied") { forgetToken(); end("denied", "This device isn't paired any more", ""); pairing(); }
  };
  ws.onclose = () => {
    if (ws !== S.ws) return;
    const was = S.ready; drop();
    if (S.want && !S.retry) later("error", was ? "Lost the connection" : "Can't reach Lotus", "Trying again…");
  };
}

// Off the relay: the socket closed, the codecs and any queued voice dropped. The mic and speaker stay open.
function drop() {
  S.ready = false; S.board = null; S.boardWaits = false; boardUi(); people(); owed(); working(); listOpen = false; cards(); closed.clear(); clearTimeout(given.wait); given.wait = null;
  const ws = S.ws; S.ws = null; if (ws) ws.close();
  closeCodec(); flush(); ring();
}

function later(why, status, detail) {
  drop(); S.why = why; say(status, detail);
  clearTimeout(S.retry);
  S.retry = setTimeout(() => { S.retry = null; if (S.want) connect({again: true}); }, (RETRY[why] || 5) * 1000);
}

// --- The session ----------------------------------------------------------------------------------------------------

async function wakeLock() {
  if (!("wakeLock" in navigator)) { S.diag.wake = "not supported"; return; }
  if (S.wake && !S.wake.released) return;
  try { S.wake = await navigator.wakeLock.request("screen"); S.diag.wake = "held"; S.wake.onrelease = () => { S.diag.wake = "released"; }; }
  catch (e) { S.diag.wake = "refused: " + e.name; }
}

async function start(tapped, take = false) {
  if (!$("join").hidden || !$("leave").hidden) return;   // a restart on a timer (a room left, the phone unlocked), and they're typing a code by now, or in a room
  hideStart();
  if (!deviceToken()) return pairing();
  S.want = true;
  const n = ++S.starts;
  // Ended while the browser was still asking for the mic (Join a room tapped): this start must not open a room under it.
  const stale = () => { if (n === S.starts) return false; if (!S.want) release(); return true; };
  try {
    if (!S.codec) S.codec = await pickCodec();
    // A phone that had to ask for the mic will ask again each time the Shortcut opens the page: say how to stop that.
    try {
      if (MOBILE && !S.stream && (await navigator.permissions.query({name: "microphone"})).state === "prompt")
        S.hint = "So Lotus doesn't ask for the microphone every time: aA › Website Settings › Microphone › Allow.";
    } catch {}
    const running = await startAudio();
    if (stale()) return;
    if (!tapped) S.diag.autostart = running ? "yes" : "no";
    if (!running) { S.want = false; say("Tap to start", "The browser needs a tap before Lotus can talk."); return showStart(); }
  } catch (e) {
    if (stale()) return;
    S.want = false; S.diag.error = `${e.name}: ${e.message}`;
    if (e.name === "NotAllowedError") say("Microphone blocked", "Allow the microphone for this page (aA menu → Website Settings in Safari), then tap Start.");
    else say("Couldn't start the microphone", e.message);
    return showStart("Try again");
  }
  try { S.diag.permission = (await navigator.permissions.query({name: "microphone"})).state; } catch { S.diag.permission = "n/a"; }
  if (stale()) return;
  wakeLock();
  connect({take});
}

function release() {   // the mic and the speaker
  if (S.stream) { S.stream.getTracks().forEach((t) => { t.onended = null; t.stop(); }); S.stream = null; }
  for (const k of ["micCtx", "playCtx"]) { if (S[k]) S[k].close().catch(() => {}); S[k] = null; }
  S.mic = S.play = null; S.playing = false;
}

function give() { send(JSON.stringify({type: "give"})); }   // a room taken from the board goes back to it now
function end(why, status, detail = "", button = "Start", take = false) {
  give();
  S.startTakes = take;   // Start, after another device of theirs took the room by a tap, takes it back
  S.want = false; S.starts++; clearTimeout(S.retry); S.retry = null;
  drop();
  release();
  if (S.wake) { S.wake.release().catch(() => {}); S.wake = null; }
  S.lastEnd = {why, at: new Date().toLocaleTimeString()};
  ring(); say(status, detail);
  if (why !== "denied") showStart(button);
}

// Locking the phone or switching apps ends the session (the mic would stop anyway); coming back starts a new one,
// which is what the Action Button does.
document.addEventListener("visibilitychange", () => {
  if (!MOBILE) {   // a computer keeps the session; the browser let go of the wake lock while hidden
    if (document.visibilityState === "visible" && S.want) wakeLock();
    return;
  }
  if (document.visibilityState === "hidden") {
    if (S.want || S.stream) end("hidden", "Session ended", "The phone locked or you switched apps.");
  } else if (!S.want && deviceToken() && !jamTicket() && S.lastEnd && S.lastEnd.why === "hidden") {
    say("Session ended", `Ended at ${S.lastEnd.at} when the phone locked or you switched apps. Starting again…`);
    setTimeout(() => start(false), 600);
  }
});
addEventListener("pagehide", () => { if (S.want) end("closed", "Session ended", "The page was closed."); });

// Not paired: where the site has a setup page (lotus-setup), send the person there; otherwise the code box.
function pairing(why) {
  hideStart();
  $("mute").hidden = true;   // nothing to mute until this device is paired (code box or setup link alike)
  const setup = meta("lotus-setup");
  if (setup) {
    const what = MOBILE ? "phone" : "browser";
    $("setup").href = setup; $("setup").textContent = `Set up this ${what}`; $("setup").hidden = false;
    return say(`This ${what} isn't connected to your Lotus yet`, why || "Tap below to connect it. It takes a few seconds.");
  }
  $("pair").hidden = false;
  say("Pair this device", why || (LOTUS_ID ? "Enter the pairing code Lotus showed you." :
      "Open the pairing link from your Lotus setup page, or paste a device token."));
}

// --- A link for Lotus -----------------------------------------------------------------------------------------------
// Pasted in the box, pasted on the page, or dropped on it: one https link goes to Lotus as "link:<url>". Not files yet.
// Sending it proves nothing (an older Lotus ignores it, a phone's network may be gone): what says Lotus has it is its own
// card with that link, one that wasn't on the screen when the link was given.
const LINK_MAX = 2000;      // board.py ignores a longer one, and cut short it would be another link (screen.py's LINK)
const LINK_WAIT_S = 10;     // Lotus looks every 2 s (listener.py's SCREEN_S); after this, it may not be coming
const LINK_SAYS_S = 12;     // how long what the page says about a link stays
const LINK_OFF = "I didn't take the link: I'm keeping nothing right now. Give it to me again when I'm no longer private.";
const given = {url: null, had: [], wait: null, says: null};   // the last link with no card yet, the cards there were then, the timers

function linkSays(text, stays = false) {      // goes by itself, but for the one that waits for Lotus
  $("linksays").textContent = text; $("linksays").hidden = !text;
  clearTimeout(given.says); given.says = text && !stays ? setTimeout(() => linkSays(""), LINK_SAYS_S * 1000) : null;
}
function linkForm(on) { const held = !on && $("givelink").contains(document.activeElement); $("givelink").hidden = !on; if (held) $("clip").focus(); $("clip").setAttribute("aria-expanded", String(on)); if (on) { linkSays(""); $("linkbox").focus(); } }
function giveLink(text, files) {
  const url = (text || "").trim();
  if (!HTTPS.test(url)) {   // dragging a picture off a web page brings its link and a file: the link is what counts
    if (files) linkSays("Lotus can't take files here yet. A link to it works.");
    else if (url) linkSays("Lotus only takes a link here, one that starts with https://");
    return;
  }
  if (url.length > LINK_MAX) return linkSays(`That link is too long for Lotus (over ${LINK_MAX} characters).`);
  if (S.led === "private") return linkSays(LINK_OFF);
  linkSays("Giving it to Lotus…", true);
  if (given.wait && given.url === url) return;   // already on its way
  clearTimeout(given.wait);
  given.url = url; given.had = shown.map((c) => c.id);
  given.wait = setTimeout(() => { given.wait = null; linkSays("No word back from Lotus yet. Ask it if it has the link."); }, LINK_WAIT_S * 1000);
  send("link:" + url);
}
// Lotus didn't take it. Its light doesn't always say private then: a call that went off the record, or trouble shown instead.
function linkOff() { clearTimeout(given.wait); given.wait = null; linkSays(LINK_OFF); }      // given.url stays: it may be a later link, whose card is coming
// Lotus sent its cards: the one for the link given may be among them, however late.
function linkTaken() {
  if (!given.url || !shown.some((c) => c.kind === "given" && c.link === given.url && !given.had.includes(c.id))) return;
  clearTimeout(given.wait); given.wait = null;
  if ($("linkbox").value.trim() === given.url) { $("linkbox").value = ""; linkForm(false); }
  given.url = null; linkSays("");
}
$("clip").onclick = () => linkForm($("givelink").hidden);
$("linkno").onclick = () => linkForm(false);
$("givelink").onsubmit = (e) => { e.preventDefault(); giveLink($("linkbox").value); };
const typingIn = (e) => !!(e.target.closest && e.target.closest("input, textarea"));   // a card's field, the pairing code: theirs, not a link
const hasFiles = (d) => [...d.types].includes("Files");   // all a dragover may see: what's dragged is readable only once dropped
// The link in a paste or a drop: a dragged link comes as a list of addresses, where # starts a comment.
const linkIn = (d) => d.getData("text/uri-list").split(/\r?\n/).find((l) => l && !l.startsWith("#")) || d.getData("text/plain");
addEventListener("paste", (e) => { if (S.ready && !typingIn(e)) giveLink(linkIn(e.clipboardData), hasFiles(e.clipboardData)); });
// Always caught, room or no room: the browser would open what's dropped in place of this page, and end the session. Text dropped
// in a field is the field's, but a file there would be opened too.
const dropping = (on) => document.documentElement.classList.toggle("dropping", on && S.ready);
for (const type of ["dragover", "drop"]) addEventListener(type, (e) => {
  if (typingIn(e) && !hasFiles(e.dataTransfer)) return dropping(false);
  e.preventDefault(); dropping(type === "dragover");
  if (type === "drop" && S.ready) giveLink(linkIn(e.dataTransfer), hasFiles(e.dataTransfer));
});
addEventListener("dragleave", (e) => { if (!e.relatedTarget) dropping(false); });      // off the page, or Escape
$("jobs").onclick = () => finishedList(!listing());
$("people").onclick = () => hereList(!hereOpen);
addEventListener("keydown", (e) => { if (e.key !== "Escape") return; if (!$("givelink").hidden) linkForm(false); else if (hereOpen) hereList(false); else if (listing()) finishedList(false); });

$("pair").onsubmit = async (e) => {
  e.preventDefault();
  let v = $("code").value.trim();
  if (!v) return;
  const linked = v.match(/#token=([^\s&]+)/);   // a pasted pairing link (a home-screen app can't scan the QR code)
  if (linked) v = decodeURIComponent(linked[1]);
  if (v.length >= 24 || !LOTUS_ID) { store.set("token", v); }   // a whole device token, pasted (testing)
  else {
    try {
      const kind = /iPhone|Android/.test(navigator.userAgent) ? "phone" : "browser";
      const name = /iPhone/.test(navigator.userAgent) ? "iPhone" : /Mac/.test(navigator.userAgent) ? "Mac browser" : "Browser";
      const r = await fetch(LOTUS_ID + "/devices/pair", {method: "POST", headers: {"Content-Type": "application/json"},
                                                         body: JSON.stringify({code: v, kind, name})});
      const j = await r.json();
      if (!r.ok || !j.token) throw new Error(j.error || "that code didn't work");
      store.set("token", j.token);
    } catch (err) { return say("Couldn't pair", err.message); }
  }
  $("pair").hidden = true; $("code").value = ""; $("mute").hidden = false;
  start(true);
};

// --- Someone else's room, joined with its code (docs/room.md, "Joining a room") ----------------------------------------
// A /jam socket says only that this person is there: no audio goes on it. Meanwhile this device's own room is off,
// so the room isn't heard twice. The relay's rejoin ticket brings it back after the phone locks (a 10-minute grace).

const J = {ws: null, host: null, step: null, wait: null, friends: false, code: ""};      // code: the one last sent, so the question and the join are about one room
const JAM_WAIT_S = 12;   // a code's answer takes a moment (the relay gives Lotus ID 10 s); after this it isn't coming
const JAM_LOST = "Couldn't reach Lotus. Check your connection and try again.";

function jamTicket() { return store.get("jam"); }

function jamOpen(then) {
  const token = deviceToken();
  if (!token) return pairing();
  if (J.ws && J.ws.readyState === 1) return then();
  const ws = J.ws = new WebSocket(RELAY + "/jam");
  ws.onopen = () => { ws.send(JSON.stringify({type: "hello", token})); then(); };
  ws.onmessage = (e) => { if (ws === J.ws && typeof e.data === "string" && e.data.startsWith("{")) jamSays(JSON.parse(e.data)); };
  ws.onclose = () => {
    if (ws !== J.ws) return;
    J.ws = null;
    if (J.wait) return jamForm(JAM_LOST);
    if (jamTicket() && document.visibilityState === "visible") setTimeout(jamBack, 2000);   // the network blinked: back in
  };
}

function jamSend(m) { if (J.ws && J.ws.readyState === 1) J.ws.send(JSON.stringify(m)); }

// A code sent: say so, and say when no answer comes, or Next looks dead and only a reload helps.
function jamAsk(code, jobs = false) {
  jamBusy(true); J.code = code;
  say("Join a room", J.step === "join" ? "Joining…" : "Checking the code…");
  J.wait = setTimeout(() => { jamQuit(); jamForm(JAM_LOST); }, JAM_WAIT_S * 1000);
  jamOpen(() => jamSend({type: J.step, code, jobs}));
}
// Off the socket for good: an answer still on its way must not join them after all.
function jamQuit() { jamWaited(); jamSend({type: "leave"}); jamClose(); }
function jamClose() { const ws = J.ws; J.ws = null; if (ws) ws.close(); }   // J.ws first, so its onclose does nothing
function jamWaited() { clearTimeout(J.wait); J.wait = null; jamBusy(false); }
function jamBusy(b) { for (const i of ["jamgo", "jamyes", "jamjust"]) $(i).disabled = b; }

const initials = (name) => name.split(/\s+/).filter(Boolean).map((n) => n[0]).slice(0, 2).join("").toUpperCase();
function jamSays(m) {
  if (m.type !== "ticket") jamWaited();
  if (m.type === "host") {
    const host = J.host = m.name || "", room = host ? `${host}’s room` : "this room";
    J.friends = m.friends === true; J.step = "join"; say("Join a room", "");
    $("jamtitle").textContent = `Join ${room}?`; $("jambadge").textContent = initials(host);
    // With their own accounts only in a friend's room: anywhere else their Lotus has none unless they say so
    $("jamwho").textContent = `${host ? host + "’s" : "Its"} Lotus will know your voice while you’re there, and your own Lotus answers you${J.friends ? ", with your own accounts" : ""}.`;
    $("jammeta").textContent = `Room ${J.code} · Keep this page open`;
    $("jamjust").textContent = J.friends ? `Join ${room}` : "Just join"; $("jamyes").hidden = $("jammeans").hidden = J.friends;   // a friend's room asks nothing more
    jamConfirm();
  } else if (m.type === "ticket") store.set("jam", m.rejoin);   // a fresh one while connected (they run out soon after leaving)
  else if (m.type === "jobs") jamMine(m.on === true);
  else if (m.type === "did") jamDid(m.jobs);
  else if (m.type === "unavailable" && jamTicket() && $("join").hidden) {   // on the way back in: the socket closes now, and its onclose tries again
    $("leave").hidden = false; $("mute").hidden = true; $("joinroom").hidden = true;
    say(`Can't get back to ${jamRoom()} yet`, "Trying again. Leave takes you back to your own Lotus.");
  } else if (m.type === "unavailable") jamForm("Joining rooms isn't working right now. Try again in a minute.");
  else if (m.type === "denied") { forgetToken(); jamForget(); $("leave").hidden = true; jamForm(); }   // not paired any more
  else if (m.type === "in") {
    store.set("jam", m.rejoin); store.set("jamhost", m.host || J.host || ""); J.novoice = m.voiceprint === false;
    if (S.want || S.stream) end("jam", "", "");
    hideStart(); $("joining").close(); $("join").hidden = true; $("leave").hidden = false; $("mute").hidden = true; $("joinroom").hidden = true;
    S.led = "idle"; ring(); jamMine(m.jobs === true); $("mine").hidden = m.friends === true;
    say(`In ${jamRoom()}`, J.novoice
      ? "Lotus can't use your voice in other people's rooms yet, so it can't tell you apart there. Allow it on your Lotus page."
      : "Lotus knows your voice there and your own Lotus answers you. Keep this page open; leave when you go.");
  } else if (m.type === "wrong") jamForm("That code didn't work. Check it with whoever's room it is.");
  else if (m.type === "slow") jamForm("Too many tries. Wait a few minutes, then try again.");
  else if (m.type === "offline") jamForm("That room's Lotus isn't on right now.");
  else if (m.type === "full") jamForm("That room is full.");
  else if (m.type === "moved") jamDone("You joined from another device", "This one is back to your own Lotus.");
  else if (m.type === "out") jamDone(m.why === "expired" ? "Your time in the room ran out" : m.why === "removed" ? "You were taken out of the room" : "You've left the room", "");
}

// In that room: the switch for what their own Lotus may do there, and what it was asked to do, in the words its worker got
// (guest.py). It comes from their own machine, and what they choose goes back to it: the room's machine is on neither way.
const DID = {waiting: "Next", running: "Doing it now", done: "Done", failed: "Didn't work", stopped: "Stopped"};
function jamMine(on) { $("jobson").checked = on; store.set("jamjobs", on ? "1" : null); }
function jamDid(jobs = []) {
  $("did").replaceChildren(...jobs.map((j) => { const li = el("li", {}, el("b", {textContent: DID[j.state] || ""}), j.what); li.dataset.s = j.state; return li; }).reverse());
  $("stopjobs").hidden = !jobs.some((j) => j.state === "running" || j.state === "waiting");
}

// Enter joins a friend's room. In anyone else's it must choose nothing, so Not now has the focus.
function jamConfirm() { if (!$("joining").open) $("joining").showModal(); $(J.friends ? "jamjust" : "jamnot").focus(); }
function jamForm(why) {
  jamWaited(); $("joining").close(); $("mine").hidden = true;
  if (!deviceToken()) { $("join").hidden = true; $("joinroom").hidden = false; return pairing("Connect it to your own Lotus first, then tap Join a room."); }
  $("join").hidden = false; J.step = "check";
  $("mute").hidden = true; $("joinroom").hidden = true;
  say("Join a room", why || "Type the code the room's Lotus said.");
  setTimeout(() => $("jamcode").focus(), 50);
}

function jamBack() {   // a stored ticket: back into that room (the page reopened, or the phone unlocked)
  if (!jamTicket() || (J.ws && J.ws.readyState <= 1)) return;
  say(`Back to ${jamRoom()}…`, "");
  jamOpen(() => jamSend({type: "rejoin", ticket: jamTicket(), jobs: store.get("jamjobs") === "1"}));
}

function jamForget() { for (const k of ["jam", "jamhost", "jamjobs"]) store.set(k, null); $("leaving").close(); $("joining").close(); }

function jamDone(status, detail) {
  jamForget(); jamClose(); jamDid(); $("mine").hidden = true;
  $("leave").hidden = true; $("join").hidden = true; $("joinroom").hidden = false; $("mute").hidden = false;
  say(status, detail || "Back to your own Lotus.");
  setTimeout(() => start(true), 800);
}

$("joinroom").onclick = () => { if (S.want || S.stream) end("jam", "", ""); hideStart(); jamForm(); };
$("jamcancel").onclick = () => {
  jamQuit(); jamForget();   // out of any room they were in too: start() does nothing while Leave shows
  $("join").hidden = true; $("leave").hidden = true; $("mute").hidden = false; $("joinroom").hidden = false; start(true);
};
$("join").onsubmit = (e) => {
  e.preventDefault();
  const code = $("jamcode").value.replace(/\D/g, "");
  if (code.length !== 6) return say("Join a room", "The code is six digits.");
  if (J.step === "join") return jamConfirm();   // the question was closed without an answer: it is asked again, never answered here
  jamAsk(code);
};
const jamGo = (jobs) => { $("joining").close(); jamAsk(J.code, jobs); };
$("jamyes").onclick = () => jamGo(true);
$("jamjust").onclick = () => jamGo(false);
$("jamnot").onclick = () => jamForm();
$("joining").oncancel = (e) => { e.preventDefault(); jamForm(); };
for (const [d, no] of [["joining", "jamnot"], ["leaving", "stay"]]) $(d).onclick = (e) => { if (e.target === $(d) || e.target.className === "ring") $(no).click(); };   // its ring, or a tap outside it
$("jobson").onchange = () => { const on = $("jobson").checked; $("jobson").checked = !on; jamSend({type: "jobs", on}); };   // it moves when the relay says so: never only here
$("stopjobs").onclick = () => jamSend({type: "stop"});
addEventListener("pagehide", () => jamSend({type: "closing"}));   // closed, what they chose ends; a reload is back in a moment, and keeps it
addEventListener("pageshow", (e) => { if (e.persisted && jamTicket()) { jamClose(); jamBack(); } });   // the browser kept this page, and it's back
$("jamcode").oninput = () => { if (J.step === "join") jamForm(); };
// Leave always reaches the relay: with the socket down (the phone just unlocked, a blip), it comes back with the
// ticket first, then leaves, so the person is out at once and not after the 10-minute grace.
// Leave asks first. Its own `hidden` says whether they're in someone's room.
$("leave").onclick = () => {
  $("leavewho").textContent = `Leave ${jamRoom()}?`;
  $("leaving").showModal(); $("stay").focus();
};
function jamRoom() { const host = store.get("jamhost"); return host ? `${host}’s room` : "their room"; }
$("stay").onclick = () => $("leaving").close();      // the browser gives Leave its focus back
$("leaveyes").onclick = () => {
  const ticket = jamTicket();
  if (J.ws && J.ws.readyState === 1) jamSend({type: "leave"});
  else if (ticket) {
    const token = deviceToken(), ws = new WebSocket(RELAY + "/jam");
    ws.onopen = () => { ws.send(JSON.stringify({type: "hello", token})); ws.send(JSON.stringify({type: "rejoin", ticket}));
                        ws.send(JSON.stringify({type: "leave"})); setTimeout(() => ws.close(), 3000); };
  }
  jamDone("You've left the room", "");
};
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && jamTicket()) jamBack(); });

$("start").onclick = () => start(true, S.startTakes);
$("take").onclick = () => { drop(); connect({take: true}); };
$("give").onclick = () => { S.boardWaits = false; boardUi(); give(); };
if (ACCOUNT) $("finish").querySelector("a").href = ACCOUNT;
// Safari grants the wake lock only after a tap: a session that started by itself takes it at the first touch.
addEventListener("pointerdown", () => { if (S.want && (!S.wake || S.wake.released)) wakeLock(); if (S.want && silent()) sound(); });
$("duplex").onclick = () => { S.halfDuplex = !S.halfDuplex; store.set("duplex", S.halfDuplex ? "half" : null); duplexLabel(); status(); };
$("showdiag").onclick = () => { $("diag").hidden = !$("diag").hidden; showDiag(); };
$("mute").onclick = () => setMuted(!S.muted);
duplexLabel(); setMuted(S.muted);
if (params.get("join")) { $("jamcode").value = params.get("join").replace(/\D/g, "").slice(0, 6); jamForm(); }
else if (jamTicket()) jamBack();
else start(false);
