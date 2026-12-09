# A phone, a browser tab or a board as the room

A phone or a Mac browser tab can be Lotus's ears and voice, and so can a board. The room page (`room/`) speaks the
board's own protocol (`board.py`), so to Lotus it is just another board:

```
room page (phone / Mac tab) ──wss──▶                         ◀──wss── relay_bridge.py ──ws──▶ board.Wifi :7860 ─▶ listen.py
                                     relay (relay/relay.py)          (on a Mac, or on a cloud machine)
board ─────────────────────────wss──▶
```

Lotus's machine (a Mac, or a cloud machine run for you) only dials out, so the bridge holds a socket to the relay and,
while a room is open, a local one to `board.Wifi`. The relay joins each page or board to its own person's machine,
waking a cloud machine that is asleep, and passes audio and text both ways. It stores and logs no audio. "The wire",
below, is the protocol.

## Run it

On the Mac, Lotus listens for a board on Wi-Fi, and the bridge connects it to the relay:

```bash
LOTUS_BOARD=wifi LOTUS_BOARD_KEY=... .venv/bin/python -u listen.py
LOTUS_DEVICE_TOKEN=... LOTUS_BOARD_KEY=... LOTUS_RELAY=wss://<relay> .venv/bin/python -u relay_bridge.py
```

Then open `https://<relay>/room/` on the phone or in a Mac browser. The relay serves the page itself. A site can serve
`room/` too, and should set the `lotus-relay` meta tag in `index.html`. The page takes the relay's and Lotus ID's
addresses only from its own meta tags or origin, never from its URL, so a link can't send a device's token elsewhere.

To run your own relay, where this repo includes `relay/`: `python relay/relay.py`, or deploy it to Fly.io with `relay/fly.toml`. It needs one way to check
device tokens: `LOTUS_ID_URL` (a Lotus ID service answering `GET /device`) or `RELAY_DEV_TOKENS` (a JSON map from
token to `{"person_id", "kind", "name", "teams"}`). With neither set, it refuses every token. To wake machines that
sleep, set `RELAY_WAKE_URL` and `RELAY_WAKE_SECRET` ("The wire", waking); without them nothing is woken.

## Naming your devices

Each phone, board and Mac you use with Lotus has a name on the account page ("Office board", "Kitchen", "My phone");
**Rename** changes it. A new one is named by its kind ("Phone", "Board 1") until you do. Your Lotus is told which one
you're talking through when that changes, and each saved line and transcript records it, so "what did we say in the
office" can be found.

## How the page behaves

- **Starting.** The page asks for the mic with echo cancellation and noise suppression on, holds a screen wake lock,
  and connects. If the browser won't start audio without a tap, it shows a Start button.
- **Codec.** It uses Opus through WebCodecs where the browser can encode and decode it: Chrome 110 and later, and
  Safari 26 and later (iOS 26 and macOS). Otherwise it sends `codec:pcm` and uses raw 16-bit PCM both ways (about 256
  kbit/s each way, against 32 for Opus). Older Safari, including iOS 18, needs PCM.
- **Muted at first.** A device that has never chosen starts muted: its mic is off and only silence is sent. After that the
  page starts as it was last left on that device.
- **What it looks like.** On Lotus ID's own site the page is drawn in the new design: `room/look.js` reads what `room.js`
  shows and draws it with Lotus ID's `/static/design.js`; `room/grille.js` moves the grille. Positions and art are in
  `room/design/`, made by `scripts/room_kit.py`. The grille is the mute button (so is the M key). The green jewel is lit
  only while this page's mic reaches Lotus, and tapping it opens **Talk-over** and **Details**; yellow means a job is
  running, red an answer is waiting or Lotus is having trouble, blue that someone is here with you, or you're in someone else's room.
- **Cards.** What Lotus shows is a card under its words (`screen.py` lists the kinds). The page draws it from plain text, steps
  and https links, never from HTML. A finished job whose report has one link opens its card by itself for half an hour, and stays
  in the day's list, which opens from the yellow jewel or by asking Lotus. A link that looks like a sign-in, or like it holds a key, never
  gets a card (`handover.private`).
- **Who is here with you.** Beside the room's name: "Just you", "You + Dev" or "3 here", and the list opens from the blue jewel. Someone is
  on it from joining with the code until they leave, or for five minutes after Lotus knew their voice, unless they said goodbye. "Just you"
  needs Lotus to know your voice, and to have heard you and nobody else in the last five minutes, with nothing off the record or paused for a call; otherwise it says nothing about it. Your machine tells only your own room page (a `people`
  note with names and times, `visits.Team.here`), never a board or a guest's phone.
- **Giving Lotus a link.** Drop it anywhere on the page, paste it, or tap the yellow light, then **Give Lotus a link**. Lotus's own card with that
  link is what says it has it; with none in 10 s the page says so. The page and that card fetch nothing. While nothing is
  recorded (off the record, or paused for a call) Lotus doesn't take a link, and the page says why. No files yet.
- **The plain page.** Where `/static/` isn't served (the relay's own address), the same page is plain. Its ring shows what a
  board's LED ring would: listening, thinking, working, speaking, muted, private, trouble. Grey means not connected.
- **The session ends** when the phone locks or you switch apps, and the page says so. Showing the page again starts a
  new session. On a computer the tab keeps going in the background; it ends only if the mic goes away.
- **The mic prompt.** A phone that had to ask for the microphone shows how to stop that (**aA › Website Settings ›
  Microphone › Allow**); otherwise Safari asks each time the Shortcut opens the page.
- **Gain.** Echo cancellation and noise suppression are on; automatic gain is off, since it can lift what's left of
  Lotus's voice after echo cancellation. `?agc=1` turns it on (for a quiet voice far from the phone).
- **If Opus fails** (an encoder or decoder error, or frames going in and no packets coming out for a second), the page
  switches to PCM and reconnects.
- **Waking.** If your Lotus runs on a cloud machine that is asleep, the page says "Waking your Lotus…" until it is
  up (up to a minute), then starts listening. **Details** shows how long joining took (`join`).
- **One room per Lotus.** Opening the page on another device moves Lotus there, and the first one says "Lotus moved
  to your other device". While your board is in the room, and for a minute after it left, a page stays off and shows
  **Use this device instead** ("A board", below).
- **Talk-over.** In full duplex (the default) the browser's echo canceller takes Lotus's voice out of the mic, so you
  can talk over Lotus to stop it. On a phone that lets some of it through, Lotus knows its own voice and keeps talking
  ("Its own voice", below). If it still keeps stopping, press **Talk-over: on** to switch to half-duplex. Then the mic
  sends silence while Lotus speaks and for 0.3 s after, as `mac.py` does on speakers. The choice is remembered on that
  device. `?duplex=half` in the address does the same.
- **Echo lines.** A line that is Lotus's own voice coming back is dropped, not answered. The page tells Lotus whether the
  browser's echo canceller is on (`aec:1`). When it is on, an unnamed line counts as Lotus's own only if it has at least 5
  words and 90% of them are words Lotus said in the last 30 s. Two kinds of line are treated differently:
  - One that stopped a reply is never dropped. If it has at least 3 different words, and 65% of them are Lotus's in the order
    Lotus said them, it may be Lotus's own voice: on Dec 6 two such lines (4 of 5 words, and 2 of 3) were answered as a
    person's. Someone can say such words too ("Skip the diagnosis"), so the model gets the line with a note that it may be
    an echo, and decides. An answer that was cut off waits for that turn. The page is then known to let Lotus's voice through.
  - One that began while Lotus spoke, on a page known to let its voice through, is dropped at 70%.

  A board drops any line when 70% of its words are Lotus's, then ignores talk-over for 20 s. On a phone on Dec 3, that rule
  dropped 4 lines that people said and ignored one person for about 8 s, so a page doesn't do that (one exception is at the
  end of "Its own voice").
- **Heard or not.** The page tells Lotus how much of its voice the speaker has played (`played:<ms>`). A reply counts as
  said only if the page played it (all but the last second, or half of a short one). If the page went away mid-reply,
  another device took over, or the browser had stopped the page's sound, the reply is still owed to whoever asked: the
  page shows it, and Lotus says it again at a pause. A phone that locked mid-reply hears it when it's back within
  5 minutes; after that, Lotus is told to say it when it next hears them. On a slow connection the page's count can
  arrive after Lotus has given up on a reply. Lotus waits at least 3 s before saying it again, and if the count shows
  it was played, it doesn't (the log says "heard after all"). When the browser stops the page's sound (a
  phone call, Siri), the page says "Tap to hear Lotus". Not covered: a phone with its volume down has played it, as far
  as the browser can tell. A board doesn't say what it played, so there a reply counts as said once it was sent in time.
- **Details** shows what the device did: installed app or browser tab, the WebCodecs answer and the codec in use,
  mic permission and the track's echo-cancellation setting, the audio sample rates, whether audio started without a
  tap, the wake lock, frame counts, and the echo figures below.

## A board

A board reaches its owner's Lotus through the relay from any Wi-Fi: it dials `wss://<relay>/board?key=<its device
token>`, the one address its firmware is built with. A board whose Lotus is asleep wakes it (its ring turns slowly
while that happens, up to a minute), and while the board is connected its Lotus stays awake. A board is the room's
mic: while it is in a room, a phone or tab is told "Your Lotus board is in this room", and a board that arrives takes
the room from a phone, unless you chose the phone:

- **Use this device instead**, on that page, gives it the room at once, whether the board is on, unplugged or only just
  gone. Only your tap does it, on a page of your own. The page's own retries and a reload never do.
- **Your board then stays off.** It stays connected, its ring is steady amber (as when Lotus is muted), and what its mic
  hears goes no further than the relay, which drops it.
- **The board has the room back** as soon as you tap **Give it back to the board** (shown while one is waiting), close,
  reload or leave the page, or lock the phone. If the page only loses its connection, it has 30 s to come back by itself.
- **Two pages:** the one you tapped last has it. One you open without tapping doesn't take it while a board is waiting.
- Lotus's mute and "off the record" stay as they were. In the new design the tap that takes the room (the grille, or the button)
  also unmutes the page, as it says; on the plain page its own **Mute** stays as it was.
- **Signing in to something for Lotus** needs no room: with a hosted Lotus, the page links to the account page, where
  **Your keys** shows the open sign-ins whatever device is the room.
- A relay that restarts forgets your tap, so the board takes the room. Tap again.

The board learns its Wi-Fi and its owner when its firmware is built, so the person who builds it does the steps
marked **(builder)**, with the owner, on a call or in person. The owner's steps are marked **(you)**.

1. **(you)** Say which Wi-Fi the board will use: its name and password. The board hears 2.4 GHz only, which nearly
   every home router has. A phone's hotspot can be a second network (on an iPhone, turn on **Maximize Compatibility**).
2. **(builder)** In `firmware/`, copy `.env.example` to `.env` once, then run
   `LOTUS_ID_URL=<Lotus ID> python3 ../scripts/pair_board.py --name "Kitchen board"`. It shows a pairing code and a
   link, and on a Mac opens the link as a QR code.
3. **(you)** Point your phone's camera at the QR code (or open the link the builder sends you), sign in to Lotus if it
   asks, and press **Pair**. Or type the 8-letter code on the website's pairing page. The builder's screen says
   "Paired to <your name>".
4. **(builder)** `python3 scripts/add_wifi.py` for each network, then build and flash (`docs/BUILD_AND_FLASH.md`
   in `firmware/`), and hand over or post the board.
5. **(you)** Plug the board into a USB-C charger where Lotus should listen. The ring lights while it starts and
   finds the Wi-Fi; within a minute or so it settles to a dim light, and Lotus is listening. Say "Lotus, ..." to it.
6. **(you)** To stop it listening, unplug it. To remove it for good, open the website's devices list and remove the
   board: it stops working at once, and a new owner needs a new build.

A board on the same network as a self-hosted Mac can still dial `board.Wifi` straight (`ws://<mac>:7860/board?key=
<LOTUS_BOARD_KEY>`); through the relay it works from anywhere. The relay can't keep such a board off, so there the page has
no **Use this device instead**: unplug the board and wait about a minute.

## The Action Button (iPhone)

A Shortcut with one action opens the room page. To make it on the iPhone:

1. In Shortcuts, tap **+**, add the **Open URLs** action, and enter the room page's address.
2. Name it "Lotus", then set **Settings › Action Button › Shortcut › Lotus**.
3. To share it, long-press the Shortcut, choose **Share › Copy iCloud Link**, and send the link.

No Action Button? **Settings › Accessibility › Touch › Back Tap › Double Tap › Lotus** runs the same Shortcut when you tap
the back of the phone twice.

Or build a file on a Mac: `python3 scripts/room_shortcut.py https://<site>/room/`, then
`shortcuts sign --mode anyone --input Lotus.shortcut --output Lotus-signed.shortcut`.

**Use the page in Safari, not as a home-screen app, and set its Microphone to Allow once.** A Shortcut's Open URLs opens Safari, not an installed
home-screen app (checked on an iPhone with Back Tap). That suits the microphone: a Safari tab kept its permission
through locking and unlocking (Safari can also remember **Allow** for the site under **aA › Website Settings ›
Microphone**), while the home-screen app asked for the microphone again each time it was reopened (WebKit bug 280394).
Pair the device in Safari, because a home-screen app keeps its own storage. To pair a home-screen app, paste the pairing
link into its pairing box.

## Phone setup guide (/phone)

The Lotus ID website's `/phone` page walks a signed-in person through setting up the device they're holding, one short
screen at a time. It works out the device from the browser and shows only that device's steps. The account page
links to it from "Your Lotus" and "Lotus on your phone".

- **iPhone:** open the page in Safari (shown only in another browser, an app's built-in browser, or a Home Screen
  app); connect this phone; try the microphone, then set Safari's Microphone to Allow (page menu › More › Website
  Settings › Microphone; shown even when the microphone already looks allowed, since a recent one-off Allow looks the
  same); add the Lotus Shortcut and put it on the Action Button, or on Back Tap if the phone has no
  Action Button (the person says which; a web page can't tell the model); try it. It doesn't suggest Add to Home Screen.
- **Android:** open the page in Chrome (shown only in another browser); connect; try the microphone and choose "While
  visiting the site"; add the room to the home screen from Chrome's ⋮ menu; try it.
- **Computer:** a QR code that opens `/phone` on the person's phone; or connect this browser and use a tab; try it.
- **Try it:** with a running Lotus, open the room and say "Lotus, can you hear me?". Without one, check the microphone
  (`/mic-check`) instead.
- **Connected** means Lotus ID still knows the stored device token and it belongs to the person signed in. A removed
  device, or a phone someone else set up, shows the Connect button again.
- **The QR code** is drawn by `lotusid/web/static/qr.js`, written for the site so it loads no outside code. macOS's QR
  detector read back links from 2 to 130 bytes, and the code as drawn on the page.

| | |
|---|---|
| ![iPhone 17, step 1: connect](phone-guide/iphone-1-connect.png) | ![iPhone 17, step 2: microphone, then Allow](phone-guide/iphone-2-microphone.png) |
| ![iPhone 17, step 3: the Shortcut](phone-guide/iphone-3-shortcut.png) | ![iPhone 17 Pro, step 3: the Action Button](phone-guide/iphone-pro-3-action-button.png) |
| ![iPhone Duo, step 3: Back Tap](phone-guide/iphone-duo-3-back-tap.png) | ![iPhone 17, step 4: try it (no Lotus running)](phone-guide/iphone-4-try.png) |
| ![Android, step 1](phone-guide/android-1-connect.jpg) | ![Android, step 3: home screen](phone-guide/android-3-home-screen.jpg) |

![Computer: the QR code for the phone](phone-guide/computer-1-qr.jpg)

**Tested (Dec 3):**
- **iOS 26.5 Simulator** on an iPhone 17, an iPhone 17 Pro and an iPhone Duo: every iPhone step, including connecting,
  Safari's real microphone prompt, and both the Action Button and Back Tap branches. The steps were checked against
  iOS itself: in Safari the page menu has Website Settings under More (⋯), Settings has Action Button, and Shortcuts'
  **+** opens Search Actions, which finds "Open URLs". Safari's pictures were taken on the hosted site, where
  the Simulator does show the Microphone row under Website Settings (it doesn't for a localhost page).
- **Android:** in a desktop browser's phone emulation (an Android Chrome user agent).
- **Computer:** in a desktop browser.
- **Browser detection:** checked against the user agents of iOS Safari, Chrome, Firefox and Instagram, and of Android
  Chrome, Samsung Internet and an app's web view.

**Not tested:**
- Pressing a real Action Button or using Back Tap. Back Tap opening Safari was confirmed on a real iPhone (Dec 2), not
  here.
- A real Android phone, so whether Chrome keeps the microphone permission for a home-screen icon is unchecked. It should,
  since Chrome keeps permissions per site.
- The "try it" step with a hosted Lotus running: only the no-Lotus branch could run locally.
- Scanning the QR code with a phone camera (macOS's detector read it).

## Measuring echo

The **Details** panel shows two figures:

- **room quiet:** the mic's usual level while Lotus is silent.
- **echo:** the loudest 100 ms the mic picked up during each of Lotus's last replies, after the browser's echo
  canceller.

Echo levels near the quiet level mean the canceller is working. Levels well above it mean Lotus's own voice reaches
the mic. Then check `listen.py`'s output: a reply that stops by itself with nobody talking means Lotus heard itself.
`listen.py` also logs both figures after each reply (`(echo level: reply -48 dBFS, room -62 dBFS)`). When Lotus's voice
got through the canceller it logs `(own voice: the page let it through, match 24; Lotus keeps talking)`, or, if Lotus
stopped for it, `(echo: Lotus stopped, for what may be its own voice; this page lets it through)`. A hosted Lotus counts both
(`own_voice` in `telemetry.py`).

To test talk-over, ask a question with a long answer and talk over it for about a second. Run about ten replies with
nobody talking, then about ten talked over. Do this on each device, with the speaker at its usual volume. If Lotus
stops itself on more than one of the ten quiet replies, use half-duplex on that device.

## Its own voice

When a page's mic hears speech while Lotus talks, `ownvoice.py` compares it with the audio Lotus just sent. It asks two
things of the mic's last half second:

- **Is the sent audio in it?** The score says how far the best delay, up to 1.5 s, stands out from all others.
- **Is anyone else in it?** The share is how much of the sound doesn't follow the sent audio at that delay.

Each connection starts clean: 0.3 s of speech stops Lotus, as before, unless both say it's Lotus (a score of 10, a share of
at most 0.4). Then Lotus keeps talking, and that page is known to leak until it reconnects. On such a page Lotus looks every
0.1 s of speech, and two looks in a row that find someone else stop it. Speech with no pause in it for 8 s stops it whatever
the looks say. What the looks find to be Lotus's is silence to the transcript, so it never becomes a line, and an answer given
right after Lotus's last word is a line of its own. A board doesn't use any of this.

Measured on Dec 6, before any phone that fails this way had been recorded:

| Case | Before | Now |
|---|---|---|
| An iPhone whose canceller works, 17 replies with nobody talking | 0 stopped | 0 stopped |
| The same iPhone, a person talking over 7 replies | 7 stopped, 0.29 s after their first word | The same; 0.37 to 0.41 s if the page was already known to leak |
| Simulated phones that let the echo through, 300 of them: each one's first three replies, nobody talking | 100% cut off | 5%, 1% and 4% cut off |
| 150 more such phones, 16 s replies | 100% cut off | 13% cut off |
| Someone talking over that echo, from when they begin | 79% of replies had already stopped | Stops in 0.5 s (median), 0.8 s (9 in 10). 1% never: 4% of those no louder than the echo, 0.3% of those louder |
| Someone talking over Lotus on a simulated phone with no echo | Stops in 0.55 s (median) | The same frame in 600 of 600 |

The simulated phones used voices and people's clips that weren't used to choose the numbers above. On a page that leaks, the
start of what someone says over a loud echo can be lost with it: nothing in over half of cases, up to 0.4 s in 9 of 10.
A look takes under 1 ms on one core of an M5 Mac, and a 6 s reply on a leaking page about 7 ms in all.

Not covered: a phone whose canceller leaves something that no longer follows the sent audio. Its replies still stop, and the
words of the line show whose they were (above). If Lotus's own words come back twice by the canceller's rule, and no look has
ever known them by their sound, talk-over is off for 20 s as on a board, except that 8 s of unbroken speech still stops Lotus.

## What has been checked

| Check | Result |
|---|---|
| A real Lotus (`listen.py`, `LOTUS_BOARD=wifi`) behind the bridge and a hosted relay, asked by a scripted page | Heard and answered, with PCM and with Opus; its voice reached the page about 2.4 s after the question ended |
| Talk-over through the relay, scripted (no speaker, so no echo) | `flush` reached the page 0.30 s after the interruption began; Lotus's voice stopped 0.29 s after it |
| The page in desktop Chrome, with a synthetic mic | Opus and PCM round trips intact; a second device takes over and the first says so; half-duplex gates the mic |
| `board.py`: a board's Opus path, byte for byte, and PCM both ways | `tests/test_board_pcm.py` |
| Relay routing, tasks, a real board taking over, through the real `board.Wifi` | `tests/test_relay.py` |
| iPhone, Safari tab, own speaker at full volume, nobody talking (Dec 2) | Lotus talked for 1.5 to 2 minutes and never stopped itself. The mic peaked at -85 dBFS during its replies, against -57 dBFS for the quiet room: the echo canceller takes Lotus's voice out entirely |
| iPhone, Safari tab: codec, permission, start (Dec 2) | Opus through WebCodecs; the mic context got 16 kHz; audio started without a tap; locking and unlocking brought the session back with no new mic prompt. The wake lock was refused without a tap, so the page now takes it at the first touch |
| Talking over Lotus, iPhone Safari tab, one person in a quiet room (Dec 2) | 5 of 5 interruptions stopped Lotus |
| iPhone, home-screen app: mic permission between launches (Dec 2) | Asked again after the app was closed and reopened (WebKit bug 280394). Use the Safari tab instead |
| The Shortcut opening the page, from Back Tap (Dec 2) | Opens the page in Safari, not the home-screen app, in the same tab each time. With the site's Microphone on "Ask" (the default) every press asked for the mic again; set to **Allow**, three presses in a row asked nothing |
| A Mac tab in Safari and Chrome on its speakers | Not yet |
| A real Lotus (`listen.py` and a brain) on a cloud machine, woken by a page | Not yet: needs the hosted image. Expect the 2.4 s above once it is awake, plus the wake times below, plus `listen.py`'s own start-up if the machine was stopped rather than suspended |
| Several people talking over each other, a noisy room, an older iPhone (PCM) | Not yet |

## Cloud machines: waking and round trips (Dec 3)

Measured on throwaway Fly.io machines (shared CPU, 512 MB, region sjc) running the real `relay_bridge.py` and
`board.Wifi`, with a stand-in for Lotus that answers the first sound after half a second of quiet with a tone at
once, through a second deployment of the relay (sjc). The phone and board were scripts on a Mac on a home connection
(about 40 ms to the relay and back); a phone on mobile data adds its own network's delay. "Ready" is the page's
`ready`; the round trip is from a sound's first frame leaving the device to the first frame of the answer arriving.

| Case | Result |
|---|---|
| Page, machine awake | Ready in 0.09 s. Round trip median 22 to 29 ms over two runs (17 to 36, 30 tries), PCM |
| Board, machine awake | Round trip median 25 ms (22 to 31, 10 tries), Opus both ways |
| The same machine with no relay (a socket straight to `board.Wifi`) | About 10 ms, so the relay path adds 15 to 20 ms |
| Page, machine **stopped** | Ready in 6.6 to 6.9 s (5 tries): the wake hook 1.0 to 1.2 s (Fly's start call), the VM 1.1 s, Python starting the stand-in 4.4 s, the bridge 0.3 s. A real `listen.py` loads much more at start, so stopped machines will be slower |
| Page, machine **suspended** | Ready in 1.1 to 2.4 s (8 tries; about 1 s of it is the wake call). Before the bridge reconnected on waking (below), 3.6 to 11.8 s |
| Page opened within seconds of a suspend (the relay still holds the dead socket) | 14.8 s, then: 10 s waiting for an answer to `open`, then the wake. Now the relay's 15 s ping drops such a socket within 23 s; a hosted machine's bridge also leaves before it is suspended, so this case shouldn't arise there |
| Board, machine stopped / suspended | Its room opened 5 to 6 s / under 1 s after the wake call |
| A teammate's task, their machine stopped / suspended / awake | Answered in 6.3 to 6.4 s / 2.9 to 3.4 s / 0.03 s (the stand-in answers at once) |
| A board connected | The machine's `logs/board-wifi.json` says `connected: true` the whole time, which is what keeps it awake |

On the hosted image itself (Dec 3: `performance-1x`, 2 GB, the real `listen.py`), a page went from
finding no machine to `ready` in 2.3 to 2.8 s from suspended (Fly's resume 0.6 to 1.1 s), and a first boot took about
15 to 25 s from the machine starting to `listen.py` listening on 7860.

So a sleeping machine should be suspended rather than stopped where the platform allows it. A machine back from
suspension holds a relay socket that died while it slept; the bridge notices the clock jump and reconnects at once,
instead of within its 20 s heartbeat (on a Fly suspend the wall clock jumped 92 s while the monotonic clock moved
1 s, which is how the bridge tells sleep from a busy moment).

## The wire

The room page speaks the board's protocol (`board.py`): each binary message is one 20 ms frame at 16 kHz, mic up and
Lotus's voice down, Opus by default. After a text `codec:pcm` from the page, that socket carries 640-byte frames of
16-bit mono PCM both ways instead. Text `led:<state>` and `flush` come down as they would to a board, and `link:off` when a link wasn't taken because nothing is recorded. Up, the page
also sends `aec:1` or `aec:0` at `ready` (its mic track's `echoCancellation`), and `echo:<reply dBFS>:<room dBFS>`
after each reply (the Details echo figures, which `listen.py` logs). It sends `played:<ms>` at `ready`, every 0.25 s
while Lotus speaks and as it stops: the voice its speaker has played since the page started, in all. It sends `card:<id>`
once a card is on its screen, `link:<https url>` (2,000 characters at most) when someone gives Lotus a link, and
`tap:<card id>:<close|summarize|keep>` for a card's buttons (`handover.py`). A board sends none of these.

Every text message that starts with `{` is a relay control message (JSON with a `type`); every other text message
(`led:<state>`, `flush`, `codec:pcm`, `aec:`, `echo:`, `played:`, `card:`, `link:`, `tap:`) and every binary message is the board protocol, passed through
untouched.

- **Relay addresses:** `wss://<relay>/mac` for a Mac's or cloud machine's bridge, `wss://<relay>/room` for a room
  page, `wss://<relay>/board` for a board (`LOTUS_RELAY` on the Mac). `/healthz` answers `ok`. The relay also serves
  `room/` at `/room/`. A call bot uses `https://<relay>/call/<person id>/<path>`, and a bridge dials
  `wss://<relay>/chan` for each of the call's sockets (calls, below).
- **Auth:** the first message on either socket is `{"type": "hello", "token": "<device token>"}` (browsers can't set
  headers on a WebSocket, and a token in the URL ends up in logs). The bridge adds `"name"`. Only a device of kind
  `mac` may use `/mac`; `/room` takes `phone`, `browser` or `mac`. The relay answers
  `{"type": "denied"}` and closes on a bad token (Lotus ID said 401 or 403), or `{"type": "unavailable"}` when Lotus
  ID couldn't answer (the device keeps its token and tries again). Tokens are never logged.
- **Token check (Lotus ID): `GET /device`** with `Authorization: Bearer <device token>` answers
  `{"device": {"id", "kind": "mac"|"phone"|"browser"|"board", "name"}, "person": {"id", "name", "email"}, "teams":
  [{"id", "name", "role"}]}`, or 401 for an unknown or revoked token. The relay asks at connect and again every 60 s
  while the socket is open (a revoked device is dropped within a minute, and teams are re-read). Until Lotus ID is up,
  the relay takes tokens from a secret `RELAY_DEV_TOKENS` (JSON: token to `{person_id, kind, name, teams}`), off when
  unset. A room page on Lotus ID's own site reads the token Lotus ID's pairing saved there (`lotus.device_token`).
- **Voiceprint changes:** Lotus ID POSTs `{"type": "voiceprints_changed", "person_id", "team_ids"}` to the relay's
  `/notify` with `Authorization: Bearer <RELAY_NOTIFY_SECRET>` (Lotus ID's `LOTUSID_RELAY_NOTIFY` and
  `LOTUSID_RELAY_SECRET`). The relay sends `{"type": "voiceprints_changed"}` to every connected Mac of that person or
  those teams, and the bridge POSTs to `LOTUS_SYNC_URL` (the Mac service's sync) if it is set.
- **Boards:** a board dials `wss://<relay>/board?key=<board device token>`: the firmware's one baked-in URL
  (`PIPECAT_SMALLWEBRTC_URL`), so pointing a board at the relay is configuration, not code. That token in a URL is the
  one exception to the rule above: the board can't send a first message, the relay logs no URLs, and an
  `Authorization: Bearer` header is accepted too, for later firmware. Only a device of kind `board` may use `/board`.
  A bad token just closes the socket (the board knows nothing else); a refused token is remembered for 5 minutes (and a
  Lotus ID outage for 5 s), so a board retrying every 2 s doesn't reach Lotus ID each time. The relay sends a board no JSON: only the board protocol,
  plus `led:work` while it waits for its machine.
- **Waking a machine that sleeps:** with `RELAY_WAKE_URL` and `RELAY_WAKE_SECRET` set, the relay POSTs
  `{"person_id", "why": "room"|"board"|"task"|"call", "from"}` (`from`: the asking person, for a task; a copy is a task here) with
  `Authorization: Bearer <secret>` when a person's page, board, call or a teammate's task finds none of their
  machines connected. The hook answers within 10 s: `200 {"state": "starting"|"running"}` (the relay waits up to 120 s for that
  person's bridge), `404 {"state": "none"}` (nothing to wake), `409 {"state": "off"}` (its owner turned it off; the
  page is told `off`, a task gets `off`, a board keeps waiting; remembered like "none", and forgotten when turning it on
  starts the machine and its bridge connects), or `403 {"state": "not-a-teammate"}` (for a task: the two share no team, so nothing is woken). For a room, board or call, "starting"/"running" is reused for 20 s and "none"
  for 10 minutes (or until a machine of theirs connects); a task always asks. The relay pings each bridge every 15 s,
  so a half-open socket (a machine frozen or cut off) is dropped within 23 s; an `open` unanswered for 10 s is asked
  again; a just-woken bridge that refuses with `lotus` (listen.py still starting) is asked again every 2 s. A board
  that is refused otherwise asks again after 5 s, doubling to a minute.
- **Joining a room:** the page's (or board's) person is the host; the relay picks that person's Mac or cloud machine
  (the newest one connected), waking one if none is.
  - **A board wins, decided at the relay:** a board's room replaces a page's (the page gets `ended`, reason `board`),
    and a page is refused (`busy`, `board`) while the person's board is in a room or left one less than 60 s ago. A
    board that reconnects replaces its own old socket. The bridge's own check still covers a board dialled straight
    into a Mac's `board.Wifi`.
  - **Unless the person tapped a page:** the page's hello also has `"page": "<random, new each load>"`, `"take": true` for
    a tap on **Use this device instead**, and `"again": true` for the page's own retry. With `page` set, `busy` and `ended`
    for a board carry `"take": true` (a tap will work; `false` for a board dialled straight into the Mac), `"hosted"`
    (their machine is a hosted one) and, when the room is on another page they tapped, `"other": true`. A `moved` by a tap
    carries `"take": true`. An older relay says none of these and an older page sends none, and nothing changes for them.
    Only a `phone`'s or `browser`'s token may take over (a machine's workers can read its own).
  - While a page has the room by a tap, the relay offers its person's boards to no machine. They stay connected and get
    `led:muted` every 10 s. The page is told `{"type": "board", "waiting": true|false}`. It ends with the page's
    `{"type": "give"}` (the button, and whenever the page ends its session), or 30 s after the page was last heard, if
    the same `page` isn't back by then.
  - **Never close a board that should come back.** By its source (`esp_websocket_client` 1.8.0), the firmware's client
    redials 2 s after a lost connection, but stops after a clean close (`enable_close_reconnect` is off): one LED blinks
    red until it is plugged in again. A board whose machine was updated on 2026-12-06 didn't come back. So when its
    machine or its Lotus goes away, a board stays connected and is let in again: meanwhile it gets `led:work` every
    10 s, and `led:trouble` once it has waited a minute. When the relay itself stops, a board's connection is cut with no close frame. It is closed only when its device
    was removed, or another board of the same person took the room.
  - relay to Mac: `{"type": "open", "room": "<id>", "device": "<device name>", "kind": "phone"|"browser"|"mac"|"board",
    "board": true|false}`. The name is the one the person gave the device in Lotus ID ("Office board", "My phone"),
    else its kind's default. The bridge passes name and kind to `board.Wifi` on the local socket's URL
    (`/board?key=…&device=…&kind=…`; a board dialled straight in passes nothing and is "Board"). Each line in
    `logs/lines-*.jsonl` then carries `device` and `device_kind`, a transcript file says it ("Through: Office board"; the database
    copy keeps it in the meeting's `raw.devices`), and
    when the device changes Lotus is told once, with its next turn: `[automated] Ana is now talking to you through:
    Office board (board)`. Nothing per line goes to the brain.
  - Mac to relay: `{"type": "accept", "room"}`, or `{"type": "refuse", "room", "reason": "board"|"lotus"}`: a real
    board is on the Mac or was within the last minute, or Lotus isn't listening on port 7860.
  - Mac to relay, when its side ends a room: `{"type": "end", "room", "reason": "board"|"lotus"}` (a real board dialled
    in and took over, or Lotus stopped).
  - relay to page: `{"type": "waking"}` (your machine is starting; wait), `{"type": "ready"}` (start the mic now),
    `{"type": "offline"}` (no machine of yours is connected or could be woken; the page retries), `{"type": "off"}`
    (you turned your Lotus off; the page says to turn it on from the account page, and retries),
    `{"type": "busy", "reason": "board"|"lotus"}`.
  - The newest page wins: on accepting it, the relay sends the page it replaces `{"type": "moved"}` and closes it.
  - Either side ending: relay to Mac `{"type": "close", "room"}`; relay to page `{"type": "ended", "reason":
    "mac"|"board"|"lotus"}` (the Mac went away, a real board took over, or Lotus stopped). A board is told nothing and
    waits (above).
  - Binary and board text go only between the Mac and its current page; anything else is dropped.
- **Tasks for another member** (the relay stamps `from` from the sending Mac's token, and checks that the two people
  share a team; it keeps nothing once the result is delivered):
  - Mac to relay: `{"type": "task", "id": "<uuid>", "room", "person": "<person id>", "brief"}`
  - relay to that person's newest Mac: the same plus `"from": "<person id>"`
  - that Mac to relay: `{"type": "result", "id", "text"}`; relay to the first Mac: the same.
  - The teammate's machine asleep: the relay wakes it (`why: task`, `from`), waits for it, then delivers. A task
    waiting for a machine counts as in flight.
  - relay to the first Mac instead, when it can't deliver: `{"type": "result", "id", "error": "offline"|"off"|"not-a-teammate"|"failed"}`
    (also "offline" if that Mac drops before answering), or "duplicate" for an id already in flight. The relay forgets
  an unanswered task after 30 minutes, and re-reads each Mac's teams every 60 s. The other Mac's errors: "unavailable" (no task handler),
    "failed". The bridge adds "timeout" (30 min) and "relay" (not connected) for its local caller.
- **Copies** (`attendees.py`: someone's part of a conversation this machine heard, for their own Lotus) travel like a task:
  the same wake, the same shared team (a room's code is never enough), the same errors. The text is neither kept nor logged.
  - Mac to relay: `{"type": "copy", "id": "<uuid>", "person": "<person id>", "conversation": "<YYYYMMDD-HHMMSS, the room's
    conversation id>", "entries": [{"t": "<ISO time with its offset>", "who": "<name>", "text"}, ...], "made": <number>}`, the person's
    whole part as it is now. No entries (`[]`): what they were sent of that conversation is taken back. `made` is higher for a later message
    (microseconds since 1970): words that arrive after a later message about the same conversation are answered `"refused"` and change nothing. Taking back works whatever its number.
  - relay to that person's newest Mac: `{"type": "copy", "id", "from": "<person id>", "conversation", "entries", "made"}`
  - That Mac trusts only `from`. It checks every time, removes control characters and line breaks, cuts what's too long, and
    writes the transcript itself, in the file of that day's copies from that person: the title and header are its own, with the
    name it knows the sender by, and the times are its local time. Before it saves, it asks Lotus ID (`GET /device`, `person.copies`) whether its own person agreed to
    copies (not when one is taken back). It takes copies one at a time, eight at most, and tells the rest `"busy"`.
  - that Mac to relay: `{"type": "result", "id", "text": "saved"}`, or an error. `"refused"` (not a part of a conversation of
    the last days, or one that a later message came before, or its person hasn't agreed to copies; also the relay's, for one that would grow past what that Mac's socket
    takes) and `"full"` (as much from that person, or from everyone, as it keeps; what's saved stays) are final. `"failed"` (it
    couldn't write the file, or Lotus ID didn't answer) and `"busy"` are sent again later, and so is the relay's
    `"not-a-teammate"`, whose list of teams can be a minute older than Lotus ID's. The same conversation again replaces itself.
  - This Mac's Lotus hands one over with `POST http://127.0.0.1:7863/copy` (`{"person", "conversation", "entries", "made"}`, the key as
    for a task), which waits up to 180 s for the result. Right before each one it asks Lotus ID whether that person may have
    it (not when it's taken back): `POST /device/attendees {"people": [ids]}` answers `{"to": [ids]}`.
- **Calls** (a meeting bot run by a call service, reaching the person's `call.py` on a machine with no public
  address; needs `RELAY_WAKE_SECRET`, so a relay without it serves no calls):
  - The bot's URLs, built by whoever creates the bot (Lotus ID for hosted machines):
    `https://<relay>/call/<person id>/<path>?bot=<intent>&k=<k>&t=<t>`, plus `&role=camera|screen` for the page and
    its socket. `path` is `rt` (the call service's realtime socket: transcript lines and who is talking), `video` (its
    second realtime socket: each participant's video, only for seeing a shared screen), `page` (the bot's camera and
    screen page) or `voice` (that page's socket, found relative to the page). `k` is `call.py`'s own key for the bot, checked only by
    `call.py`. `t` is `relay.call_ticket(secret, person, intent)`: hex HMAC-SHA256 of `call:<person id>:<intent>` under
    `RELAY_WAKE_SECRET`, first 32 characters. A missing or wrong `t` is 403 before anything else, and nothing is woken.
    The relay never logs a call's URL, `k` or `t`.
  - `page` is served by the relay itself (`call_page.html`, labelled "Lotus"), so the bot's tile never waits for a
    machine to wake.
  - `rt`, `video` and `voice` are websockets, accepted at once. What the bot sends on `rt` and `voice` is held (up to
    1000 messages or 2 MB, the oldest dropped beyond that) while the relay finds the person's hosted machine (the device
    named `Lotus cloud`, which holds their call key; never another Mac they paired), or wakes it (`why: call`, waiting
    up to 120 s). Nothing on `video` is held: it's big, and stale by the time the machine is up. The relay never reads
    what any of them carry.
  - relay to that machine's bridge: `{"type": "call", "chan": "<id>", "path": "rt"|"video"|"voice", "query": "<the
    URL's query without t>"}`
  - The bridge opens `ws://127.0.0.1:<LOTUS_CALL_PORT>/<path>?<query>` (7870, `call.py serve`), then a second
    outbound socket, `wss://<relay>/chan`, whose first message is `{"type": "hello", "token": "<device token>",
    "chan": "<id>"}`. The relay splices that leg to the bot's socket (text and binary, both ways): first what it held,
    in order, then everything as it comes, until either side closes, which closes the other. Only a `mac` device of
    the URL's person may take a chan, and only once; anything else on `/chan` (another person's token, a phone's, an
    unknown or used chan) is closed with code 4403 and no message.
  - bridge to relay, when `call.py` refuses (its 403 or 404) or isn't up (503): `{"type": "call_refused", "chan",
    "status"}`. The relay closes the bot's socket; the call service tries again after a few seconds. `call.py` refuses
    `video` (404) until `rt` has started the call: only `rt` starts one.
  - No leg within 10 s, or the machine's main socket gone before it dialled one: the bot's socket is closed too. A leg
    already spliced doesn't depend on the bridge's main socket, so a reconnect leaves the call running.
  - Call legs are separate sockets from a room's: a room and a call on the same machine at once is the normal case.
- **Links: a teammate's own Lotus answering in a room it isn't hosting** (`visits.py`; docs/managed.md, "Each
  speaker's turns on their own Lotus"). The room's machine opens one when it first recognises a teammate's voice. The
  relay checks the two share a team, wakes a sleeping machine as for a task (`why: task`, `from`), passes bodies both
  ways without reading them, and stores and logs none of them. One machine may hold 32 links.
  - Mac to relay: `{"type": "visit", "id": "<uuid>", "person": "<person id>", "room": "<host's name>"}`
  - relay to the room's Mac, when there's no link yet: `{"type": "visiting", "id", "state": "waking"}` (wait),
    or `"offline"`, `"not-a-teammate"`, `"refused"` (an id in use, or too many links). No answer in 15 s (an older
    relay) counts as offline.
  - relay to the teammate's newest Mac: `{"type": "visit", "id", "room", "from": "<person id>", "with": "team"}`, or
    `"with": "code", "visit": "<which visit>"` when the two share no team and the person is in the room only through its
    code. The relay stamps it, and nothing the room's machine sends changes it. A machine treats any link not marked
    `"team"` as a code one ("Joining a room", below). Teams Lotus ID hasn't confirmed for 5 minutes (it can't be asked) don't make
    a new link `team`; links already open go on. A link marked `team` closes when the two stop sharing one, even if the
    person is also in by code, and the next link carries the new mark. A `code` link closes (`reason: "friends"`) once Lotus ID
    confirms that the two share a team, and the room opens a `team` one.
  - either end: `{"type": "link", "id", "body": {...}}`, passed to the other end as it is, or dropped if it would be over
    700,000 bytes (a bridge takes 1 MiB at once, and more would knock it off); `{"type": "unlink", "id",
    "reason"}` closes it. A Mac leaving unlinks all of its links (`reason: "offline"`); two people who stop sharing a
    team (and aren't a room and its guest) have their links closed on the relay's next recheck (`reason: "left"`); the
    bridge answers a visit its own Lotus isn't connected for within 60 s with `unlink`, `reason: "lotus"`.
  - The bodies, between the room and the person's Lotus (`visits.py`):
    - Room to Lotus:
      - `{"t": "turn", "text", "ask": {"text", "top", "at"}, "names": {name: key}, "head": {"host", "device", "named", "whose", "called", "busy"}}`:
        what its person was there for and it hasn't had yet (`presence.py`), then the request. `ask` is the asking line, its voiceprint score and its
        end of speech, used for dedupe. `names` says whose each name in the lines is. The key is a hash of the link's id and
        the person id, so a machine can match someone it knows and learns nothing of anyone else. A voice nobody there knows has
        an empty key. `head` is what the first line of `text` was made from: `called` is false when they spoke without Lotus's name, and `busy` names
        the others whose own Lotus is on a request of theirs.
      - `{"t": "here"}`: their voice is still in the room, so stay awake.
      - `{"t": "spoken", "k", "heard": "said"|"held"|"stopped"|"muted"|"on_call", "cut_after", "looked", "at"}`.
        With `"owed": <number>`, the words weren't heard and the room keeps them: it says them at the next pause, as the
        person's own Lotus's. A later `{"t": "spoken", "k": "", "heard", "words"}` says what became of them, by the words, as
        the link may have dropped since (then on the next one): `heard` is `"said"`,
        `"dropped"`, `"late"` (the conversation moved on, or 5 minutes passed), `"muted"` (anything that mutes the room,
        off the record included, removes them at once) or `"on_call"`. If the link closes first, the Lotus still has the
        words, and gives them to its person in their own room. While any are owed, that Lotus's turns there list them.
      - `{"t": "acted", "k", "text", "names"}`.
    - Lotus to room:
      - `{"t": "hi"}`: linked.
      - `{"t": "speak", "s", "to", "cut", "owe": true, "ours": bool}` (`ours`: it speaks in Skylar or Joseph at home, so the room's own voice may
        say it, else the room's free one does, as when it's missing; `owe`: the room may keep it, as above; an older Lotus doesn't send
        it, an older room ignores it, and then it's tried again once and left to the model), then `{"t": "part", "s", "text"}` for each piece as it is written, then
        `{"t": "done", "s"}`.
      - `{"t": "over", "n"}`: a turn ended, answering n of the room's.
      - `{"t": "dup"}`: that request reached it from another room that heard it better, and is answered there.
      - `{"t": "note", "text"}`: a job started or finished.
      - `{"t": "act", "k", "tool": "mute"|"name_speaker"|"drop_owed", "args"}`.
  - On each machine, `listen.py` holds a WebSocket to its own bridge at `ws://127.0.0.1:7863/link` (the board key in
    `X-Lotus-Key`, no `Origin`, as for tasks), and the bridge passes `visit`, `visiting`, `link` and `unlink` between it
    and the relay. When the relay socket drops, the bridge tells it `{"type": "relay", "up": false}`; when a room opens,
    `{"type": "room", "device": "<the page's or board's device name>"}`.
- **The bridge (`relay_bridge.py`):** `python relay_bridge.py` (or `relay_bridge.Bridge` in
  process) with `LOTUS_DEVICE_TOKEN` (the Mac's device token), `LOTUS_BOARD_KEY`, optionally `LOTUS_RELAY` and
  `LOTUS_BOARD_PORT` (7860) and `LOTUS_CALL_PORT` (7870). `listen.py` must run with `LOTUS_BOARD=wifi`. Tasks: in process, `Bridge(on_task=...)` is
  awaited with the task and returns the result text; run alone, the bridge POSTs the task as JSON to
  `LOTUS_TASK_URL` (the Mac's Lotus service) and relays the `text` of its JSON answer. The other way, the host's Lotus
  sends a task with `POST http://127.0.0.1:7863/task` (`{"person", "brief", "room"}`, with the board key in an
  `X-Lotus-Key` header; a request with an `Origin` header is refused, since a web page on the Mac can reach 127.0.0.1
  too), which answers when the result comes back (`{"text"}` or `{"error"}`).

## Joining a room

Someone who isn't on the room owner's team (family, a friend, a visitor) joins the room with a code its Lotus says.
While they're in, Lotus knows their voice there, and their requests go to their own Lotus, which uses their own accounts.
Being on a team does the same with no code.

- **The code.** Six digits, one per host, from the relay (`{"type": "jam_code"}` from the host's machine). It works for 30
  minutes after it was last asked for. Lotus gives it when asked (the `room_code` tool). It also offers it once when it's
  sure someone new is there: four or more lines over 45 s, far from every voiceprint in the room. That offer is
  `LOTUS_JAM_OFFER=log` (logged as `jam_offer` events, not said) until a replay over partners-only days shows it doesn't
  fire on partners. `on` makes Lotus say it.
- **The button.** **Join a room** is a full-size button in the middle of the page until this device's own room is live,
  then a small one under **Mute**. It's hidden while you're in someone's room. A device that isn't paired is told to
  connect to its own Lotus first. A code that gets no answer in 12 s, or a lost connection, says so.
- **The phone.** The room page's **Join a room** (or `/room/?join=123456`) opens `wss://<relay>/jam`. It sends a hello
  with the device token, then:
  - `check {code}` shows whose room it is before anything happens (`host`, `wrong`, `slow`, `offline`);
  - `join {code, jobs}` returns `in {host, rejoin, jobs, friends}`.

  No audio travels on this socket, and the phone's own room is off meanwhile. A socket that closes (a locked phone, a lost
  signal) leaves after a 10-minute grace. The page comes back with `rejoin {ticket}`, which also works after a relay
  restart. `leave` leaves at once. A person may try 10 codes in 10 minutes. A join lasts at most 12 hours.
- **The host's machines** get `jam_in {person, name, ticket, days, teammates, suggest_team}`, and again whenever they
  reconnect. They get `jam_out {person, why}` when the guest leaves.
  - The bridge keeps the tickets and sends them with every voiceprint sync (`GET /device/voiceprints?jam=`). Lotus ID
    gives the guest's voiceprint only for a ticket signed for that host that hasn't run out. The guest's voiceprint
    consent still applies.
  - Lotus says who joined, in its own words. If it hasn't said their name within 25 s of being able to speak, the code
    says it. The announcement is the room's check, so it is never skipped.
  - The guest's earlier guest lines in this conversation get their name once their voiceprint arrives. A guest with the
    name of someone already there is "Sara (guest)" in the lines ("People Lotus knows" below), and changes nobody's name.
  - The guest's Lotus is sent only what's said aloud while they're there: nothing from before they joined, and none of the
    host's job reports, which can hold the host's mail. Joining counts as arriving, and as no more than that, because their page
    can stay open after they walk off. From then on the rule is the one for teammates (`presence.view`): they were there between
    two of their own lines at most 5 minutes apart, or between joining and their first line, unless they had said goodbye or their
    phone had left. After a longer silence, a goodbye or a leave, a short model call judges from the conversation whether
    they were there (`judge.py`). It can only add to what their Lotus gets.
  - On leaving, their link and routing go.
- **Links** from a room to a guest in it through its code go through without a shared team. The relay checks the join,
  and the wake hook gets `why: jam`. **Tasks** always need a shared team, one Lotus ID confirmed in the last 5 minutes (else the
  asker gets `failed`), for a guest too: a guest's Lotus would run one
  with the guest's own accounts, on the word of a machine the host runs.
- **What the guest's own Lotus may do there** (`guest.py`). The host's machine says who spoke and what they said, and a
  tampered one can say anything. So on a link that isn't marked `team`, the guest's machine never takes it as their word:
  - The turns go to a session of their own, which starts empty: no notes, no day, no people, no `recall`, nothing resumed or
    saved, and not their email. It has `say`, `mute`, `drop_owed`, a web search and one `job` tool, and no other, whichever brain they run.
    That is so whatever they choose below.
  - **One choice, for the whole visit.** Joining the room of someone they haven't added, the page has two buttons: **Join, and
    let my Lotus do things** and **Just join**. The page has a switch after, **Let my Lotus do things here**. Nothing else is
    ever asked. In a friend's room there's one Join button and no switch: their own Lotus answers them, as ever.
  - **Yes:** what their Lotus is asked to do starts at once, as a worker with their connected apps. One runs at a time, and the next
    waits. The answer is said in the room. The host's machine gets the words to say, and "started" or "finished something for
    them", never the report. **No:** it talks, and says once how to turn it on.
  - **What a job has:** the connected apps their workers may use, and a web search done by Anthropic or OpenAI, never from their machine.
    It has no command, file, page fetch or helper of its own, an empty folder, and none of their notes, saved keys or Lotus's tokens
    (`claude_worker.alone`, `codex_worker.alone`). On a hosted Lotus it runs as the worker user, like every worker (`keys.bare_worker`).
    Codex gets no environment at all (`"environments": []`). So it can't make a routine, a reminder, a note or a feature request, add a friend, or
    message another worker: their Lotus says to ask for that in their own room. `tests/test_guest_claude.py` and
    `tests/test_guest_codex.py` check it on the real programs: run both, in Docker, before changing the version of either.
  - **A room that's muted or off the record** hears nothing. An answer that comes meanwhile is said when they next speak there, or
    goes to their own room if they leave first. The same goes for one that room kept for a pause and never said (`guest.There`).
    Until they leave, none of it goes into their own day.
  - **A request sent again**, because its link dropped, goes to the same empty Lotus. It starts nothing if a job began since the
    last turn the room surely knew was over, or if this Lotus never heard a first copy (it may have restarted): they're told, and can
    ask once more. Asking twice is better than a message sent twice. If they say more before it's answered, that still holds.
  - **The list.** Their page shows what their Lotus was asked to do, in the words its worker got, as each starts and ends, with
    **Stop** (what's running, and what waits).
  - **How long it lasts.** A locked phone, a lost signal or a reload changes nothing: the visit has its 10-minute grace, and what
    they chose goes on meanwhile. **Leave** ends it at once. So does closing the page, where the browser says so: nothing starts
    from that moment, and the visit ends 10 s later unless it was a reload; what was waiting starts once the page is back. Then the 10 minutes, and 12 hours at most. A job
    still running when they leave reports to their own room.
  - **If the room drops them.** When the room's machine lets go of the link, Stop still works. After 10 minutes what waits is
    dropped, and the visit ends once the running job does. When the room removes them, their page loses Stop, so the running job is
    stopped and they hear of it in their own room.
  - **If their Lotus there fails.** When its program dies, or hangs for 3 minutes, a new empty one takes over and they hear "Maya, your Lotus
    lost that one. Ask once more." The request isn't sent again by itself, because it may have been begun. A job's report is said by
    the new one.
  - **What yes means.** Until they leave, the host's machine, if someone has tampered with it, can ask their Lotus for anything their
    connected apps can do, in their name: read their mail out in that room, or send some. On their Lotus, a yes ends with the visit.
    What a job did in an app stays after they leave: a message it sent, a document it shared, a mail rule it made. That's the trade
    for not asking each time. What bounds it is the visit's length, one job at a time, the list on their phone, and Stop. The page says to
    say yes only in a room they trust.
  - **Not covered, either way:** the host's machine can make their Lotus talk, which uses their plan. With an API key (the
    Agent SDK brain), or GPT with Claude Code workers (`LOTUS_WORKERS=claude`), there are no jobs: their Lotus only talks there.
  - The wire:
    - phone to relay, on `/jam`: `join {code, jobs}` and `rejoin {ticket, jobs}` (`jobs` counts only where the relay doesn't know the
      visit: it restarted), `{"type": "jobs", "on"}` (the switch), `{"type": "stop"}`, `{"type": "closing"}`. A `jobs` counts only
      from a phone or browser, never from a machine's token, which its workers can read. `check` answers `host {name, friends}`;
    - relay to the guest's own Macs: `"jobs", "closing", "stopped"` on the visit (the choice, whether their page is closing, when
      they last tapped Stop), then the same in `{"type": "guest_jobs", "host", "visit", ...}` when any of it changes or the phone is back, and `guest_out`
      when they've left (`"put_out": true` if the host's machine removed them). Each says how things stand, so it can be told twice. A
      Mac that connects is told all of it again, and so is a Lotus that connects to its bridge;
    - guest's Mac to relay: `{"type": "guest_did", "host", "visit", "jobs": [{"what", "state"}]}`, the whole list each time; relay to
      phone: `{"type": "did", "jobs"}`. The relay keeps none of it.

    The relay picks both ends by whose token the socket has. The host's machine is on neither leg.
  - **The sign-in.** With `claude`, the session's program has a config folder of its own, so it doesn't know the person's email,
    and uses the sign-in where it is (`claude_worker.apart`). A renewed one is written back there, under the same lock as
    every other program of theirs. With Codex, the folder has a link to it.
  - **Memory.** It's a second `claude` or `codex` program beside the day's: about 100-130 MB of its own (measured Dec 6 in a
    2 GB, one-core Linux container with a stand-in model; a worker is about the same before it has read anything). With under
    400 MB free (`guest.NEED_MB`) neither it nor a job starts, and the room hears that their Lotus can't answer, or has too much
    going on. If memory runs out all the same, the kernel stops it and its jobs first (`keys.GIVES_WAY`), not `listen.py`.
  - **Older machines.** A bridge says `"seals": true` in its hello when its Lotus does all this. One that doesn't gets no link to a
    room joined by code: the room hears "Maya, I can't reach your Lotus right now". Friends' rooms don't need it.
  - **Deploy the relay first.** Until a person's machine is updated, their Lotus isn't reachable in a stranger's room. Machines
    updated before the relay see no mark, so a friend's room gets the empty Lotus too.
- **Suggestions.** Lotus ID records each join: who, whose room and when, nothing said (table `jams`). From the third day
  together, the host's Lotus suggests they add each other, and the account page shows an **Add to your people?** card
  (`GET /me/suggestions`, `POST /me/suggestions/{id}/team`).
- **Consent.** A voiceprint goes to a room joined with a code only under the v2 voice terms, which say so. Someone who
  agreed to v1 keeps reaching their people, and the account page asks them to look at the new terms.

## People Lotus knows

What a person sees is one list: **People Lotus knows**, on their account page. The word "team" isn't shown.
- **Adding someone** (`POST /me/people {email}`) emails them. They say yes from the email or their Lotus page. Then each
  Lotus knows the other's voice, and what each asks for runs on their own Lotus. Underneath, each add is a private group
  of just the two of them (a team row), so adding someone never also introduces them to your other people.
- **By voice** ("Lotus, add Ana"): the `add_person` tool, only on the owner's own voice, puts an `add` card on their room
  page with the name and, if it's known, the address. They check or type the address and tap **Send invite**. Nothing is
  sent before that tap.
  - The page posts to Lotus ID (`POST /device/people {card, email}`) with its own device token. Lotus ID takes only a
    phone's or a browser's token, and first asks the person's machine whether that card is open (job `person-add`).
  - The machine's token can't add anyone, because its workers can read it. Someone who is added and says yes gets the
    owner's voiceprint and can send their Lotus tasks, so a misled worker must not be able to add a stranger.
  - The owner's tap, on a card that shows the whole address, is what protects this. Workers can also write card files, so
    the room skips add cards that `add_person` didn't open, or that changed since. That isn't a hard wall: a worker
    could reach the page another way. It still can't tap Send.
  - Lotus says the card is on their screen only once the page says so (`card:<id>`, within 4 s). If it doesn't (a page or
    relay from before add cards), Lotus takes the card down and points to the account page. With no page open (a board),
    or on a person's own Mac, it points there straight away.
- **Two people with one name** are told apart in a room. Anyone may call themselves anything, so a name is only what Lotus
  shows and says. Who a voice is, is their Lotus ID person id, from the voiceprint match on (`pid` in `logs/lines-*.jsonl`):
  whose Lotus answers, whose request a task is, and whether the owner asked all go by it.
  - Everyone has a different name in the lines and for the model (`speaker.room_names`). Names that differ only in case,
    spaces, punctuation or accents count as the same. The room's owner keeps theirs. Two friends called Sara are "Sara 1"
    and "Sara 2"; "Sara" beside "Sara Khan" is "Sara 1"; a friend with the owner's name is "Ana 2". The numbers go by
    person id, so they stay the same until someone of that name comes or goes. The prompts call the owner by their first
    name, or their whole name when someone else there has that first name.
  - The number, and "(guest)", are for the lines, the model and its tools. Nobody is called by them out loud: code's own lines say the
    plain name (`speaker.aloud`), and the model is told to (`speaker.OUT_LOUD`). Nothing takes numbers out of what it says.
  - A name is shown without what can't be seen and without `:`, `[` and `]`, so it can't make a line read as someone else's.
    A name with no letter or digit in it, or that is one of Lotus's own ("Lotus", "Unknown", "Guest 1"), is refused when it's
    typed. Someone who has one all the same is "Friend 1", and still themselves: whether a voice is known goes by the person
    id, never by whether there's a name to show (`speaker.voice_key`, `speaker.usable`).
  - When the model gives a tool just "Sara", the tool asks which one, even if only one of them was heard as "Sara" before. The
    same goes for a name that changed hands in the last two minutes, and when someone else the name fits has spoken since.
  - Someone who takes a new name keeps their Lotus and their place in the conversation. Lotus is told it's the same
    person, at the next line anyone says (`Room.renamed`). The same when a sync brings or removes someone of their name.
  - Each machine has its own names for people, so a name never crosses a link as if it meant the same there. With two Anas, the
    friend is "Ana 2" in the host's room, and the host is "Ana 2" to the friend's Lotus. The visiting machine puts its own
    names in the lines it's sent, by `names`. It puts the room's names back in what it notes and asks for there
    (`visits.Away`). Words said out loud are left as they are ("Ana" is whoever it's said to), unless there's plainly a label in them ("Ana 2"). Someone it doesn't know, with the name of someone it does, is "Sara from Ana's room". What people said is
    left as they said it. An older machine at either end gets the room's names, and is told they are the room's.
  - While it's in someone else's room, a Lotus answers its owner alone and can't hand work to anyone (`teammate_task`).
  - A machine that isn't paired with Lotus ID has no person ids, and goes by the names in its own voiceprints.
- **Groups made before** (an office's team) still count: their members are in your people, shown with the group's name.
- **The list:** `GET /me/people`. **Removing:** `DELETE /me/people/{id}` ends the groups of just the two of you, and
  names any bigger group you share (not yours alone to change). **Taking back an add not yet answered:**
  `DELETE /me/people/waiting/{invite}`.
- **For a visit only,** the room code (above).
- Everything else Lotus knows about a person comes from transcripts and connected tools. People exists for one thing:
  knowing who's talking.
