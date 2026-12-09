// Repro: the room page's own join code (room/room.js, from "const J =" to its last handler), run as it is with a
// stand-in socket and page. The phone is in a room; its socket drops (it walked out of wifi range, or the network
// blinked); the person taps Leave. What does the relay get?
// Run: node tests/repro_jam_leave.js
const fs = require("fs"), path = require("path"), vm = require("vm");
const src = fs.readFileSync(path.join(__dirname, "..", "room", "room.js"), "utf8");
const a = src.indexOf("const J = "), b = src.indexOf('$("start").onclick');
const jam = src.slice(a, b);

const sent = [], sockets = [], shown = [], els = {}, kv = {token: "phone-token"};
class WS {
  constructor(url) { this.url = url; this.readyState = 0; sockets.push(this); }
  send(m) { sent.push(JSON.parse(m)); }
  close() { this.readyState = 3; if (this.onclose) this.onclose(); }
  open() { this.readyState = 1; this.onopen(); }
  drop() { this.readyState = 3; this.onclose(); }
}
const ctx = {
  WebSocket: WS, RELAY: "wss://relay.example", S: {}, console,
  $: (id) => els[id] || (els[id] = {hidden: false, textContent: "", value: "", focus() {}, replaceChildren() {}}),
  store: {get: (k) => kv[k] ?? null, set: (k, v) => { if (v === null) delete kv[k]; else kv[k] = v; }},
  deviceToken: () => kv.token, pairing() {}, say: (s, d) => shown.push(s), end() {}, hideStart() {}, ring() {}, start() {},
  document: {visibilityState: "visible", addEventListener() {}},
  clearTimeout() {}, addEventListener() {},
  setTimeout: (f, ms) => 0,   // the page's 2 s "back in" timer hasn't fired yet when Leave is tapped
};
vm.createContext(ctx); vm.runInContext(jam + "\nthis.J = J;", ctx);

// in the room: joined with the code
ctx.$("jamcode").value = "123456"; ctx.J.step = "join";
ctx.$("jamjust").onclick();
sockets[0].open();
sockets[0].onmessage({data: JSON.stringify({type: "in", host: "Ana", rejoin: "ana.999.sig"})});
console.log("joined; sent to the relay so far:", JSON.stringify(sent.map((m) => m.type)), "| ticket kept:", kv.jam);

// control: Leave with the socket up
const before = sent.length;
ctx.$("leave").onclick(); ctx.$("leaveyes").onclick();
console.log("control, Leave with the socket up -> sent:", JSON.stringify(sent.slice(before).map((m) => m.type)), "| page says:", shown.at(-1));

// again, but the socket drops first
ctx.J.step = "join"; ctx.$("jamjust").onclick();
sockets.at(-1).open();
sockets.at(-1).onmessage({data: JSON.stringify({type: "in", host: "Ana", rejoin: "ana.999.sig"})});
const n = sent.length;
sockets.at(-1).drop();
const k = sockets.length;
ctx.$("leave").onclick(); ctx.$("leaveyes").onclick();
if (sockets.length > k) sockets.at(-1).open();   // the page dialled again to say it's leaving: the connection comes up
console.log("Leave after the socket dropped -> sent:", JSON.stringify(sent.slice(n).map((m) => m.type)), "| page says:", shown.at(-1), "| ticket kept:", kv.jam ?? null);
process.exit(sent.slice(n).some((m) => m.type === "leave") ? 0 : 1);
