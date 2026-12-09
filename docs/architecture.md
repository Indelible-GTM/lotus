# How Lotus works

Lotus is an always-on listener for a room. It hears the room all day, works out who is talking, and joins in like a colleague who has been listening. It answers questions, hands research and errands to background workers, and saves work conversations to a transcript store. There's no wake word: Lotus decides for itself when someone needs it.

This page is the long version: every stage, the numbers behind each threshold, and what was tried and set aside. The measurements come from one small office (three people enrolled) that ran Lotus every day from October to December 2026; read them as one deployment's results, not guarantees. A **partner** below is a person enrolled as part of the team (the code's word for them); anyone else is a guest. For setup, start with the [README](../README.md) and [install guide](install.md).

![Lotus system map](lotus-system-map.png)

The map is drawn by `docs/make_map.py`; update it with every change to how Lotus works.

1. **Ears (`listen.py`, `speaker.py`).**
   - Silero VAD cuts the room audio (board ch0) into utterances, and Whisper large-v3-turbo transcribes them, given the names it should know and the conversation's last few lines as context. It runs on a Mac (mlx), or on Groq with `LOTUS_WHISPER=groq` in `lotus.env`, so Lotus needs no Apple-silicon box; if a Groq request fails, the Mac transcribes it; on a cloud machine there's nothing to fall back to and the utterance is dropped. Each utterance is one Groq request, and the free plan allows each model 2,000 a day, refilled evenly, and 20 a minute: in one office on Nov 18 turbo's ran out at 00:37 and 163 utterances were dropped (that office logged 2,728 lines in its busiest 24 h, about 3,300 requests at the 1.2 requests a line Groq's own counter gives). Lotus now uses Groq's two Whisper models, which have separate allowances: turbo while it has over a quarter of its day left, then whichever has more, and a model that answers 429 hands the utterance to the other at once. A count Lotus last heard is topped up by what has refilled since, so turbo comes back first once it has. From a cloud machine large-v3 is as fast as turbo (median 0.27 s, worst 0.64 s on 20 office utterances; 0.38 to 0.61 s on ten of 16 to 25 s), and on a set of labelled office clips it got as many words right. Turbo stays first because of noise: for a sound with no words, turbo mostly writes "Thank you.", which is dropped, where large-v3 writes "Okay." or "I don't know.", which isn't. Together they allow 4,000 a day against that ~3,300: about a fifth to spare on the busiest day so far, so a busier office needs a paid Groq plan or a third place to send Whisper. `listen.py` logs when under a tenth is left across both and the cloud watchdog (`machine/fly_watchdog.py`) alarms under 5% (`groq_left`). Tried and set aside on Nov 18, on 40 office utterances from a laptop: DeepInfra returned empty or invented text when given the conversation as a prompt; Cloudflare Workers AI was right but took a median 1.8 s from that laptop, where Groq's own large-v3 took 1.6 s, so that says little about it from a cloud machine, where it wasn't measured. Whether Groq keeps audio depends on your Groq organisation's data settings (Zero Data Retention is an org setting you turn on); see [privacy and consent](privacy-and-consent.md).
   - A lone "Thank you." from a voice no voiceprint matches is dropped: mostly what Whisper writes for a cough or a TV sting (827 such lines in 11 days, 3% of all lines; some will be real ones from a voice that wasn't recognised).
   - Two voiceprint models name each line from ch1. A person's score is the cosine of the line's first 3 s to the centroid of their voiceprint rows; the best-scoring person is named when their score plus 1.6x how far it stands above the next two reaches 0.77, with a top score of at least 0.34 (`speaker.SPREAD_W`, `BAR`, `TOP_FLOOR`); otherwise the line stays "Unknown", which keeps most guests, calls and TV unnamed. One rule for every company. The 1.6 was fitted on 700 labelled lines (Nov 10), when a score was the mean of a person's 20 closest rows (bar 0.72). Centroid scoring (Dec 3) needs that floor: a voice unlike everyone enrolled drives the other scores near 0, and the spread alone carried a weak top over the bar. Bar and floor were set so that no group of labelled lines gets more wrong names than the old rule (office and Lotus ID voiceprints; calls, phones near and far, 100 Oct board clips, 164 Nov 10 board lines): three enrolled, 13 wrong / 250 partner lines Unknown before, 8 / 248 now. Per-person bars helped only with each office's own labels, so they were left out. People without a voiceprint yet are left out of the comparison, and under three people with voiceprints a flat rule applies (score 0.44 and a lead; it was 0.45 before centroids; over every room of one and two, 302 wrong / 1008 Unknown before, 69 / 1098 now). Untested: offices of many more than three people (fewer lines named), and lines under 1 s (few in the data).
   - A conversation ends after 2 minutes of silence. It reaches Lotus once a partner's voice is named in it or someone says "Lotus"; then every line goes, Unknown ones included. On a machine paired with Lotus ID, Lotus gets, and the machine writes, only what its owner was there for (`presence.py`, `visits.py`).
   - A line reaches Lotus with what the voiceprints made of it (`listener.heard`). An Unknown line carries the three closest people's scores, highest first, and its length (`12:01:03 Unknown [Ana .40 Ben .35 Cy .21, 0.7s]: text`). The right person is still on top for about four in five of a partner's Unknown lines, and Opus has the conversation to tell those from a guest or a TV. A named line carries the top match, the runner-up and its length (`12:01:03 Ana [Ana .62 Ben .30, 2.0s]: text`), since a video can come out under a partner's name; one without scores, and Lotus's own, stay `12:01:03 Ana: text`. A video can also score as high as the real person (one line did, at .50, on Dec 6), so it's a hint and not a check. The Lotus of a guest who joined by room code gets named lines without the scores (`visits.plain`): the runner-up may be someone who isn't there. The lines log and what Jev reads are unchanged, and code that acts on a name before Opus does (opening a conversation, "Lotus" on a call) still sees Unknown. How it was measured is under "Who said it, beyond the voiceprints".
   - Voices no voiceprint names are told apart within a visit (`speaker.Guests`): `Guest 1`, `Guest 2` in place of Unknown, so two guests at a demo aren't one "Unknown". Each line's voice vectors (the same two models) are compared with the centroid of every voice heard so far in the conversation, partners' named lines included; the closest at a cosine of 0.35 or more takes it (`LOTUS_GUEST_SIM`), else the line stays Unknown while its voice is pending. Two lines must agree at the same cosine before Lotus spends a guest number (`LOTUS_GUEST_AGREE` changes the count, and 1 labels the first line). The next label goes on the confirming line, and the stored transcript gives the same label to the earlier lines. The pending list holds up to `LOTUS_GUEST_MAX` voices too, dropping the oldest first. A line under 1.5 s stays Unknown and is left out (`LOTUS_GUEST_MIN_S`): too short to tell voices apart by. A partner's line the bar missed lands on their own voice and stays Unknown, and so does any line that nearly cleared the bar (rule value 0.56 or more, `LOTUS_GUEST_NEAR`; only with three or more people enrolled, where the rule has such a value); at most 8 guests a visit (`LOTUS_GUEST_MAX`); `LOTUS_GUESTS=0` turns it off. A visit, not a conversation, is how long a guest stays the same guest: the voices, in memory only, carry on across conversations and are dropped once no unknown voice has been heard for 30 minutes (`LOTUS_GUEST_VISIT_S`), and the notice to new people (`notice.py`) is said once a visit. Before, a 2-minute lull made the same person a new Guest and told them again. The numbers run on, across a restart too (the count starts from the day's lines log), so a later conversation's Guest can't be read as an earlier one's. The label goes in the lines log as `guest`, beside `who`, which stays None: opening a conversation, "Lotus" on a call, the TV note and refresh.py still see an unrecognised voice, and Jev still reads Unknown. Lotus names a guest with its `name_speaker` tool when the conversation settles who they are; their next lines carry the name and store.py names their earlier ones. Someone who joins by room code brings their own voiceprint: the guest voice at 0.45 or more to it (`LOTUS_GUEST_KNOWN`) takes their name. In a replay of 25 partner voices, each kept from one recording, 0.45 put a name in none of the 102 conversations that person wasn't in; 0.30 did in 3. No guest's voice is kept: the next conversation starts over, and to be recognised another day someone needs an account and a voiceprint of their own. (`spk/guests.npz` may hold voices saved before Dec 7; nothing matches them. `python speaker.py guests` lists them, `python speaker.py forget NAME` deletes one.) Measured under "Guest voices".
   - Anyone talking for 0.3 s while Lotus speaks stops it mid-sentence, as a person would. Any voice counts: over Lotus's own voice the voiceprints can't tell a partner from a TV. On a room page, Lotus's own voice coming back through the mic doesn't: `ownvoice.py` compares what the mic hears with the audio just sent ([room.md](room.md), "Its own voice").
   - The 0.3 s counts from when Lotus began, not from the start of the person's sentence: Lotus may start 0.4 s into a pause, with that sentence still open, and the old count could then never be reached (16 of 102 replies in one office's recordings of Nov 17-18 began that way).
   - Over Wi-Fi there's a last look (`listen.LOOK`). Lotus's voice reaches the room about 0.4 s after it starts sending, so a pause it took for its turn can be over by then, and once its voice plays the board's listening lane goes silent, so nobody can stop it by talking: in those recordings 6 replies began on top of someone who had only paused (up to 10 s long) and 1 was stopped. Until 0.6 s after a reply's first audio, 0.13 s of speech stops it before the room has heard more than a syllable; Lotus is told it wasn't said, and their words reach it next. Replayed over the 102 replies, that stops those 6 and no others, 0.03 to 0.29 s after the first audio (the one reply the old count stopped, on a single frame of speech, is no longer stopped). Not yet checked on the live board. What's said *while* Lotus is speaking still isn't heard: that needs the board's echo suppression retuned (`firmware/docs/XVF3800_REGISTER_COOKBOOK.md`), with someone in the room to test it.
   - A reply someone is waiting for (`say`'s `waiting`, their name: an answer to what they asked, or a result they asked for) isn't dropped when the room keeps talking. Held, it waits up to 10 s for a 1 s pause, about 1.3 s of quiet with Whisper, whoever else is talking (0.7 s until Nov 18; how many fewer replies land isn't measured: an utterance ends at 0.8 s, so the asker's own words were still unread, and a held reply was said inside the sentence that took the request back); it stays held if that person says more or anyone says its name, so Lotus hears that first. Cut off within 1.5 s of starting, it waits for a 1 s pause, so what was said over it is transcribed, and starts over once, but only if no partner's words were what cut it (a cough, a video, its own echo): words are for Lotus to hear first. Everything else keeps the rule above. From the R2 audio, Oct 30 to Nov 12: 1 reply in 5 was held, 26 answers and asked-for results were never heard, and of the 110 held ones someone was waiting for, 94 had a 0.7 s pause within 10 s.
2. **Gate (`gate.py`).**
   - Jev scores every line in about 75 ms: is someone talking to Lotus, could it help, or is the line about a job it's running?
   - Lines wait until a score passes 0.3. Lotus is always woken in the minute after it speaks and when a conversation ends; workers' reports reach it directly.
   - In the minute after Lotus speaks, lines still go straight to it, but Jev scores them too and logs them (`waking`), as data for tuning those wakes.
   - If Jev fails, or takes over 1.5 s to answer for a line (`GATE_S`), everything goes through. Each line's score runs on its own, so a slow one holds up only that line. Without a cap, the SDK's own 10 s timeout and 2 retries allow about 30 s. On Dec 5 one line's score was logged 16 s after the line began and another's a minute after. How much of that was transcription, before the gate, isn't known.
   - The person alone with their own phone or browser (`Room.solo`) is answered without the gate, as in the minute after Lotus speaks. The gate was tuned on an office board, where partners talk to each other. Alone in a phone room, a real request without Lotus's name can score as low as 0.28, and would get no answer. How Lotus knows the person is alone:
     - The room is the person's own phone or browser (`device_kind`). A board, a line with no device, a call, or a room shared with a teammate's Lotus keeps the gate.
     - So far in this conversation, no voice but theirs has been heard. One named voice that isn't theirs, or one Guest voice (`speaker.Guests`), ends solo for the rest of the conversation.
     - An Unknown line counts as theirs, since in a room of one the owner's own lines often go unnamed. On Dec 5 the owner's first line came through Unknown at 0.334. On their own phone or browser an Unknown line also opens the conversation, as a partner's named line does, so Lotus hears them even when the voiceprint misses every line.
     - The gate comes back when a second person is named or their voice has enough agreeing lines for a Guest label.

     Jev still scores and logs these lines (`solo`).
   - Before a partner is in a conversation, only its last 20 lines are kept for Lotus, so a TV on for hours doesn't all reach Opus at once.
3. **Lotus (`listener.py`, `listener_prompt.md`).**
   - One Opus Agent SDK session per day, opened at start-up and resumed after a restart. If more lines arrive while it's still thinking and hasn't acted, the stale turn is restarted so it answers the whole thought. It speaks only through `say`, and waits for a pause before it does. Its words stream in as Opus writes them, so it starts talking after the first sentence, not the whole reply.
   - A line that is only its name ("Hey Lotus.") waits for the request that follows, until the room has been quiet for 3 s (at most 8 s), and both go to Lotus together. The request began within 3 s of the name after 11 of 17 such lines, and Lotus's "Yes?" used to land on top of it; a lone "Lotus?" is now answered about 1.7 s later.
   - A turn with nothing from Opus for 3 minutes (9 while workers run, since restarting kills them) is stuck: the session is dropped and the day resumed in a new process, with the lines that turn was sent and the workers it lost (on a Claude or ChatGPT sign-in they run on, and Lotus is told so). If the resumed session sticks too, the watchdog pages. On 2026-11-06 a turn hung at 11:27 and Lotus answered nobody until the next morning.
   - A quick read it does itself, after a few words ("Let me look."): a web search, the calendar, an email, a doc (`listener.QUICK`, and a connector's tool that only reads: `tools.is_read`). Anything that sends, writes or changes something goes to a worker. While it looks it doesn't hear the room, so its prompt keeps this to one look. docs/managed.md, "Quick reads in the brain", has how each brain is held to reads and what it costs.
   - Everything else goes to a background worker with a self-contained brief, and the worker reports back into the day's session. A follow-up on the same doc, thread or search goes back to that worker, so it starts with what it already has. On a Claude or ChatGPT sign-in, a message to a worker that's still going reaches it at its next step, and Lotus can look at its last few steps when someone asks how it's going (`worker_live.py`). No worker waits on another.
   - Workers get only the tool connections the deployment gives them; see [SECURITY.md](../SECURITY.md) for why to keep those narrow.
4. **Mute (`mute.py`).**
   - "Lotus, mute", "go quiet for an hour": Lotus says so, then calls its `mute` tool. (To stop the recording it calls it at once, and code says it has stopped: the model's own words for it can be held while people talk.) A plain "Lotus, off the record" or "Lotus, can you stop recording" needs no model: code sets the `recording` level as the line is heard, for any voice in the room (named, Guest or Unknown), before the gate and before anyone's Lotus is asked, and says it has stopped and how to bring it back (`mute.off_record`, `Room.go_off_record`). `listen.py`'s thread decides it, once for each line, and Room gets the decision with the line: its name may have been said a breath before ("Hey Lotus." "Right." "Can you stop recording?"), as separate lines or one. A sentence that opens with its name and the plain request is one whatever follows, after a full stop, a comma or nothing, and all that is dropped: a mute that wasn't meant is said aloud, and a secret saved isn't undone. "For ten minutes" is kept to, unless another number follows; then, as with no time, it lasts until its name. The confirmation waits up to a minute for a pause and begins at most twice; if it still isn't heard, the room page shows it. Wording that isn't plain is left to the model. A voice Lotus doesn't know that says its name and may be talking about being recorded or heard (`mute.on_privacy`) always wakes it, whatever the gate thinks; a guest nobody's Lotus answers is told how by code instead (`listener.HOW`, at most once in five minutes). For 40 s after Lotus says how, a line that is only "Off the record, please." needs no name. Its own voice saying so, heard back, ends while it's speaking (`Room.asks_off_record`); on a page whose browser cancels its echo, so short a line is a person's, as everywhere (`Room.echo`). On a call only a partner's voice counts, for any of these. From then on every line is dropped before the gate, so a muted stretch costs no Jev calls and no Opus turns, and none of it lands in Lotus's context. Nothing is spoken but that confirmation; anything it tries to say (a worker's result, say) is held and handed back when it wakes.
   - It wakes when a line says "Lotus", "unmute" or "wake up" (checked in code, before any model), when its minutes run out, and at the latest at 4 am. When its time runs out Lotus is woken at once, so anything it held is said then. Starting a mute drops the lines waiting for the gate (after a plain "off the record" they go to Lotus with its next turn instead), but not `[automated]` notes, so a conversation that just ended is still wrapped up. When it wakes it's told how long it was out and how many lines it missed.
   - Two levels. `agent` (the default): the room is still heard and logged, the lines tagged `muted` (dimmed on the dashboard, left out of the transcript store); on a machine paired with Lotus ID they aren't written. `recording` ("off the record"): no audio, no lines and no transcript in `lotus.log` are written; the ears still run in memory, only to hear its name. The watchdog's hearing check still works while recording is paused, so a crash is still caught. The line that wakes Lotus is always kept, so the conversation it opens isn't missing its first line in the transcript store.
   - When a partner speaks after 15 minutes of only Unknown voices (a TV, most likely), Lotus is told, at most once an hour, so it can offer to go quiet.
   - The mute is kept in `logs/mute.json` while it lasts, so a restart stays muted and LotusOS shows it (an amber orb, "Muted until 16:30 · golf on the TV").
5. **Calls (`calls.py`).** Without this, Lotus can speak up in the middle of a call: it takes the other side's silence for a pause.
   - Every 5 minutes Room reads each partner's Google calendar (with a service account that can read them) for the next 30 minutes. A call is a timed event with a Meet, Zoom or Teams link, no physical address (a shoot across town with an auto-added Meet isn't one) and not declined. The same event on several calendars is one call.
   - 2 minutes before, Lotus gets `[automated] Calendar: "<title>" (<partners>) starts at 8:15, until 9:00 (event ...)`. A worker can read the rest from the calendar if Lotus wants it.
   - Nothing changes on its own. Lotus judges from the day whether a partner on the call is in the room (who it has heard, who said they were heading out or working from home). If so, it announces the call and goes quiet for it with its `quiet_for_call` tool; if not, it does nothing. It can go quiet later if they turn up, or undo it.
   - Once Lotus has gone quiet for a call, from its start (or earlier, if Fireflies is already in it) Lotus speaks only within 90 s of a partner saying its name. A voice no voiceprint knows doesn't count during a call: that's mostly the other side, and on calls about Lotus itself, Lotus is the subject. Anything else it tries to say is held and handed back when the call ends.
   - Once Fireflies' notetaker is in a call Lotus went quiet for (Fireflies' `active_meetings`, matched by link, then title; asked once a minute, only about the partners on a call that's near or on, to keep API use low), the recording pauses: `mute.py`'s `recording` level, tagged with the call, so only that call's end lifts it. A partner saying "Lotus" wakes it as with any mute; it then stays in the call's speak-only-when-named mode. A mute someone asks for, before the call or during it, is separate (`Room.muted`): each ends by itself, and while both last the call's pause, the stricter, applies.
   - If the notetaker isn't in 2 minutes after the start, Lotus sends it in (Fireflies' `addToLiveMeeting`, under the API key's account; it stays for the calendar time left plus 30 minutes, 15-120). If it still isn't in at 5 minutes, the alert channel is told why (the invite failed, or it's waiting to be admitted). The room keeps recording and Lotus keeps listening, so the call is still kept in the transcript store.
   - The call ends when the notetaker leaves (two polls in a row), so calls that end early or run long are followed. Without Fireflies it ends 10 minutes after the calendar end, and in any case an hour after it. If Lotus went quiet for it, it's then told it's over, with anything it held.
   - Fireflies is checked, sent in and flagged for every call, whether or not Lotus went quiet for it.
   - A call that isn't on the calendar: "Lotus, we're on a call" is the `mute` tool, with the call as the reason.
6. **Online calls by bot (`recall.py`, Recall.ai, optional).** The first step of Lotus joining calls itself: a Recall.ai notetaker records the call and the transcript comes back to Lotus's machine. Region us-west-2 unless `RECALL_REGION` says otherwise.
   - **By hand:** paste a meeting link (Zoom, Meet, Teams, Webex, GoTo) on LotusOS's **Calls** page (`/calls`), optionally with a join time, or run `python3 recall.py join <url> [--at ISO]`. The intent is saved to `logs/recall/bots.json` before Recall is asked and the bot's id after; the same link for the same time twice is one bot, and a Create Bot that got no answer is found again by its metadata, never sent twice. The bot joins as "Lotus (<your company>)", a visible participant, and says in the chat that it's recording.
   - **From the calendar (Recall Calendar V2, Google):** Recall syncs a connected calendar and sends `calendar.sync_events`; every call gets a bot, like an AI notetaker. A call is what `calls.py` calls one: a timed event with a Meet, Zoom or Teams link, not declined, not at a physical address, that hasn't started. **#nolotus** in the title or description keeps one out. Bots join a minute early and one meeting gets one bot however many calendars it's on. Adding #nolotus, declining or moving the meeting somewhere physical unschedules its bot; a deleted event Recall unschedules itself. Each bot's metadata carries its calendar event, for when a call gets its own Lotus session.
   - **What comes back:** Recall's webhooks reach `POST /recall/webhook` on the board's public service (`board.py`, port 7860), are verified against the raw body with the workspace verification secret, written to `logs/recall/inbox/` under their webhook id (a redelivery is dropped) and answered 200 at once. `recall.py work` (run by `machine/start.sh`, `logs/recall.log`) then keeps each bot's status (waiting room, recording, done, `fatal (<sub_code>)`), asks for Recall.ai's own post-meeting transcript when the recording is done (billed by Recall, no other provider), and saves it to `logs/recall/transcripts/<bot>.json` and a readable `.txt`, shown on the Calls page. Not yet: the transcript in the transcript store, and Lotus itself in the call (a `join_call` tool next to `quiet_for_call`).
   - **Calendar setup:** Google's OAuth redirect comes to `GET /recall/calendar/callback`, which forwards `state` and one of `code`, `error` or `recall_calendar_setup_probe` to Recall's regional callback (`RECALL_CALENDAR_CALLBACK_URI`, or `logs/recall/calendar-callback.txt`; only a URL on the region's host), nothing else.
   - **Connecting another partner's calendar:** send them `https://<your Lotus host>/recall/calendar/connect`. It never expires: they sign in with Google (accounts on your Workspace domain only, when the OAuth client is Internal), approve read-only calendar access, and Lotus finishes the sign-in itself and gives Recall the calendar (`recall.connect_calendar`, `POST /api/v2/calendars/`). It needs one of that Google client's secrets on the server (`GOOGLE_CALENDAR_CLIENT_SECRET`); a calendar already connected isn't added twice. Recall's own setup link was one-time and lasted minutes.
   - **Lotus itself in the call (`call.py`, `RECALL_LIVE=1`, or `recall.py join <url> --live` by hand).** A live bot's camera is `call.py`'s page, which plays Lotus's voice, and the call's transcript streams to `call.py` as it's said (Recall's low-latency mode: a line about 0.7 s after the speaker stops). One process serves every live call on 127.0.0.1:7870; the board's public server passes `/call/*` to it, and every URL carries a per-bot token (`recall.live_token`), since the realtime events aren't signed. Each call is its own Opus session (`call_prompt.md`) with the room's voice, workers and guard; a restart resumes it (`logs/calls/<intent>.sid`) and keeps the call's lines. The meeting names each line, so calls need no voiceprints. Only a partner wakes it (their name said, or a follow-up within 45 s), and only a partner's request sets a worker going; a partner known only by display name must be on a calendar call's invite, and two people showing the same partner's name are neither. Words said over Lotus stop it; Meet's own "speaking" signal doesn't (on 2026-12-01 its own voice through a partner's laptop speakers set that off), nor do words that are mostly Lotus's own. At the end it wraps the call up and it's saved to the transcript store (`source = 'call'`). Logs: `logs/calls/<intent>.jsonl`, `logs/call.log`. Tested on Meet only: its voice reaches the call in 0.3 s and a cut-off is silent in 0.27 s.
   - **Its screen.** `show` puts a page of text on Lotus's screenshare (started only when needed, never over a person presenting). `browser` is its own Chrome, signed in to an account you choose, on an always-on Mac (its own data folder, kept running by launchd, reachable only from the hosts you allow, for example over your tailnet). Lotus reaches it at `LOTUS_BROWSER_CDP`; its frames stream to the share as people watch, and Lotus and its workers open, look, click, type and scroll it. Documents are found off screen by a worker (a Drive search on screen shows everyone other files' names); edits go through the Docs API as the partner who asked and land live. One call uses the browser at a time, and at a call's end its tab goes blank. If that Mac is down, Lotus has `show`.
   - **The room during a call its bot is in:** if the room went quiet for that call, it now ignores even "Lotus" (`listener.Room.bot_call`, from `logs/calls/live.json`), so one request doesn't set two workers going. A call the calendar doesn't have works the same way: when its bot gets in, Lotus is told (`Room.tick_bot`) and judges whether whoever is on it is near this device. If it hasn't gone quiet, each line heard here waits until 3 seconds after it was said for the same words in the call's own log (`Room.in_the_call`): those are the call's to answer and never reach the room's Lotus, which is told once that whoever is on the call is taking it near it, so it can go quiet. Words only the room heard are the room's, and so is a line about being recorded, even if the call heard it too. While the room is muted no line waits. If it goes quiet, a finished task's result is held too, and the room is back about 10 seconds after the bot is out. Going quiet still applies to the whole room (a known limitation).
   - Secrets: `RECALL_API_KEY` and `RECALL_WEBHOOK_VERIFICATION_SECRET` in Lotus's environment. `RECALL_REGION` defaults to us-west-2 and `PUBLIC_API_BASE_URL` to `https://<fly app>.fly.dev`. Without the secret the routes aren't mounted and Lotus runs as before. `python3 recall.py smoke` runs the routes and the worker on a loopback server with a stand-in for Recall.
7. **Wrap-up.**
   - Each finished conversation gets a title and summary, and Lotus decides whether it was work.
   - Work conversations are saved to the transcript store (`store.py`): a Supabase (Postgres) database, if you set one up, that can also hold your notetaker's meetings. Each is a `meetings` row (`source = 'office'`) with Lotus's title and summary, plus one `utterances` row per line, so agents search calls and office talk in one place. At wrap-up Lotus lists the Unknown lines whose speaker the conversation itself settled (`wrap_up`'s `speakers`), and the stored transcript names them; a line the voiceprints named keeps that name, a second with two Unknown lines in it takes none, and the lines log keeps Unknown, so `refresh.py` never learns a voice from an inferred name. Personal conversations aren't saved. With `LOTUS_TRANSCRIPTS=files` there's no database: each work conversation is a Markdown file in `transcripts/YYYY-MM/` (header, summary, then `HH:MM:SS Name: text` per line) that Lotus's workers grep; it stays on that machine. Lotus's own `recall` tool (`search_today.py`) searches both, beside the last 24 hours of its logs, in well under a second (about 0.2 s on a synthetic year of 2,700 lines a day): ranked passages, each under its date and the conversation's title, so "what did we decide about pricing last week" works without a worker. Only saved conversations are searched for earlier days (never older logs, which hold personal chat), and in Supabase only the office conversations and calls Lotus saved (the newest 60 that mention a word), not the notetaker's meetings.

| File | What it does |
|---|---|
| `listen.py` | Board capture, VAD, Whisper, conversations; writes `logs/lines-*.jsonl`, and `recordings/listen-*.wav` only with `LOTUS_KEEP_AUDIO=1` |
| `speaker.py` | Voiceprints: names each line or leaves it Unknown; tells unrecognised voices apart per visit (Guest 1, Guest 2), never keeping a guest's voice |
| `onboard.py` | Onboarding a company: everyone records a few minutes; that becomes its CLAUDE.md and Whisper's words |
| `voiceprints.py` | Builds a company's voiceprints from Fireflies, other notetakers' exports, or the onboarding recordings |
| `refresh.py` | On the company's machine, hourly: improves the voiceprints (v2, v3...) from confidently named board lines, swapping a rebuild in only if it does as well |
| `gate.py` | The Jev gate |
| `listener.py` | The day session: Room (when to wake Lotus), its tools, workers, voice |
| `worker_live.py` | A worker while it runs: messages that reach it mid-task, and its last few steps |
| `store.py` | Saves work conversations to the transcript store; run on its own, it resends `logs/unsent/` |
| `attendees.py` | Copies: each person's part of a conversation, sent through the relay to their own Lotus, where it's a transcript like any other |
| `listener_prompt.md` | Lotus's instructions |
| `mute.py` | Lotus's mute: `logs/mute.json`, its two levels and its 4 am limit |
| `calls.py` | Calls on the partners' calendars: the heads-up, Fireflies in or missing, the end |
| `recall.py` | Recall.ai meeting bots: send one to a link, schedule one for every call on the connected calendars, verify Recall's webhooks, save the transcript |
| `call.py` | Lotus itself in a call: the live bot's transcript in, its voice and screen out, the call's own Opus session |
| `browser.py` | Lotus's own Chrome (on an always-on Mac) over DevTools: what workers use, and what the call's screenshare shows |
| `call_prompt.md` | Lotus's instructions in a call |
| `archive.py` | Hourly, for an install that keeps its audio (`LOTUS_KEEP_AUDIO=1`): recordings deleted after 48 h or, with keys, sent to your R2 bucket as FLAC, a local copy going only once R2 has verified it. Otherwise it only deletes recordings left from before |
| `board.py` | The board over Wi-Fi: its WebSocket on port 7860, its mic in, Lotus's voice out |
| `dashboard.py` | LotusOS: a live page of every line heard and everything Lotus did (woke, said, cut off, workers, wrap-ups), read from `logs/` |
| `launchd/` | An always-on Mac's jobs and their installer; `restart.sh` restarts Lotus once no worker is running |
| `docs/` | The system map and the script that draws it |
| `firmware/` | The board's ESP32 firmware: Wi-Fi, the WebSocket to `board.py`, the sound chip's settings |

## Run

Setup is in the [install guide](install.md). By hand, on a Mac logged in to Claude Code, with ffmpeg:

```
uv venv --python 3.12 .venv && uv pip install --python .venv -r requirements.txt
launchd/lotus.sh
```

Tests (no model, board or network): `.venv/bin/python tests/run.py`.

After changing `listener_prompt.md`, move the day's `logs/session-YYYYMMDD.txt` aside before restarting. The resumed history otherwise outweighs the new rule.

### Onboarding a company

**The team** is configured in one file, `private/team.json` (or the path in `LOTUS_TEAM`), which `team.py` reads; every key
is optional and `team.py`'s docstring lists them all. The main ones: `company`, `people` (each with `name`, `email`,
`partner: true` for the people Lotus works for, and `say_as` for how Lotus should pronounce a name), `vocabulary`
(Whisper's hint, names first), `folder` (the knowledge-base folder Lotus and its workers start in), `domain` (your email
domain, so calendar guests are told apart), and `alert_channel` / `alert_token_env` (Slack alerts). Keep `private/` out of
any repository you publish: it holds your team's names and emails. When `LOTUS_HOME/company/config.json` exists (the
installer's company config), its company name and people take precedence, and `team.json` adds to each person what it
knows about them (`say_as`, `color`, `email`).

Each company gets a folder that Lotus's session starts in (`LOTUS_KB=<folder>` in `lotus.env`), with its people,
its CLAUDE.md, Whisper's word list and, in `spk/`, their voiceprints.
1. **Record** (`onboard.py record <folder>`, at the board): one person after another gives their name, email and role,
   then answers five questions on screen (role, what the company does, who they work with, what they're working on,
   what they'd want from Lotus), 2-4 minutes each. It records the board's ASR beam when the board is on USB, else
   this computer's mic. Someone remote records on their phone: `onboard.py record <folder> --file x.m4a --name Priya`.
   Anyone who doesn't record: `onboard.py add <folder> Priya --email ...`.
2. **Context** (`onboard.py context <folder> --company Acme`): Whisper transcribes the recordings, and one Opus call
   turns them (plus any `notes/*.md`) into `CLAUDE.md` (what the company does, people and roles, outside companies,
   projects, vocabulary) and `whisper-words.txt`, which `listen.py` uses instead of its built-in names. The list puts
   first names first and stops at 450 characters: Whisper keeps only the prompt's last ~223 tokens.
3. **Voiceprints** (`voiceprints.py build <folder>`): each person's labelled speech, best source first:
   - **Fireflies**: their meetings by email, with Fireflies' audio and speaker names (audio needs Fireflies' Pro plan
     or above). Up to 6 meetings a person, most speech per person first, until they have 300 rows. Two ways in:
     any Fireflies MCP URL and token (`FIREFLIES_MCP_URL`, `FIREFLIES_MCP_TOKEN`); or an API
     key (`FIREFLIES_API_KEY`, GraphQL). Fireflies' MCP gives sentence times in whole seconds only, so each speaker's
     run is trimmed to the part that is surely theirs; on the 700 labelled lines that cost nothing (337 right / 12
     wrong vs 336 / 12 with exact times). Built this way for one office on 2026-11-11 (2 meetings, 2,009 rows):
     338 / 14, against the board-built voiceprints' 353 / 14.
   - **Another notetaker**: `notetaker/<x>.vtt|srt|json` beside `<x>.mp3` (or .m4a, .mp4, .wav...): Zoom, Teams,
     Otter, Fathom and Fireflies exports all carry speaker names.
   - **The onboarding recordings**, always added (they're the board's mic).
   Labels are matched to people by name, full name, aliases or email ("anaruiz" is Ana); "Speaker 2" is
   nobody's. Every 3 s window of their speech becomes a row in speaker.py's format (with the people's names, so
   speaker.py needs no list of its own), after dropping windows that don't sound like the rest of that person's or
   sound more like someone else. The old file is kept beside it; restart Lotus to load the new one.

**After onboarding: v2, v3... from the board (`refresh.py`).** The Fireflies voiceprints are v1. On the company's
machine, `refresh.py` runs hourly: it re-scores the new lines from the voice vectors `listen.py` saved for them (`spk/line-vectors/`, only lines named as
an enrolled person; it never reads audio, and deletes each day's vectors once read), keeps those named far above the bar (`STRICT`), and rebuilds from v1 plus that pool. Guards
against a wrong name feeding on itself: the pool's rows per person are capped at their v1 rows, a person's pool is left
out if its voice drifts from their v1 voice, every rebuild starts from v1 (never from the last rebuild), and it goes live
only if it does as well on v1's check set: windows Fireflies labelled that `voiceprints.py` held back, the meetings'
outsiders among them. `speaker.py` reloads the file within a minute. Files are in `$LOTUS_HOME/company/spk/`:
`voiceprints-v1.npz` (the first build; refresh never writes it), `voiceprints.npz` (what Lotus reads: v1,
then each rebuild that passes), `pool.npz`, `refresh.json`. A new v1 goes live at once and is rebuilt from; the pool stays. On the machine it runs hourly beside Lotus (`machine/start.sh`).

Measured 2026-11-14, on 63 hand-labelled partner clips (Oct 28-29) and 37 non-partner, plus a check slice of 4 other
Fireflies meetings (580 partner windows, 180 outsiders'):
- Self-training on board audio: on two days (Oct 31, Nov 2) it added 64 windows and the clips stayed at 36 right / 2
  wrong. Simulated on 579 board lines with bars 0.85-1.15 over three rounds: 33-37 right. No measurable gain from a few
  days' audio; the strict bar is the one that didn't lose. It's built because labelled board audio does help (the
  board-built voiceprints beat Fireflies-only by ~4% of 700 lines), and a machine collects weeks of it.
- Bigger embedding models (WeSpeaker ResNet221/293, 3D-Speaker ERes2Net, from the same model repo), each enrolled from
  the same Fireflies calls: on the board clips, today's pair names 38 right at 0 wrong (separation AUC 0.935),
  ResNet34 + ResNet221 45 (0.944), adding ERes2Net 44 (0.951). On the Fireflies slice today's pair is as good as any
  (AUC 0.985 vs 0.983-0.984). Within noise on 63 clips, and ResNet221 is 7x slower a line: not switched.

**Who said it, beyond the voiceprints (2026-11-18).** Does showing Opus the scores help it work out who spoke? 238 lines
with a known speaker: 74 hand-labelled clips from Oct 28-30 (the ones surely on the line they label) and 164 lines of the Nov 10
session, where each partner's phone recorded them (the phone louder by 4 dB is the speaker; the names the voiceprints
gave agree with it on 148 of 149). Of them 24 partner lines and 20 outsiders' are shown as Unknown. Each stretch was
replayed to Lotus's model at its effort with the question "who said these lines, and are you sure (4 to 1)?", two runs
per way of writing a line:

| What Opus sees | Sure: right / wrong | Best guess: right / wrong | Outsiders named, best guess |
|---|---|---|---|
| Name or Unknown (before) | 2-4 / 0-1 | 12-14 / 7-9 | 0 |
| Scores on Unknown lines, with typical values in the prompt | 9-10 / 0 | 17-18 / 4-5 | 0 |
| **Scores on Unknown lines, no numbers in the prompt (what Lotus had until named lines got theirs in December)** | 9 / 0 | 17 / 5 | 2 of 20 |
| Scores on every line | 6-8 / 0 | 16-17 / 5-6 | 0 |
| A worded hint ("sounds most like Ana") | 6-8 / 0 | 14-18 / 4-7 | 0-2 |

No outsider was named by a sure answer in any run. With nothing said after the line, as Lotus meets it live (one run):
10 sure and right with the scores and typical values, 7 without the values, 3 before, none wrong. The typical values were read off
these same lines, so the paragraph without them is the one in the prompt; it also carries to other companies.

Then the built change with Lotus's real prompt: each stretch as Lotus gets it, the conversation ending, and the
`speakers` it passes to `wrap_up` checked against every label (three runs a wording, the 24 Unknown partner lines):

| `speakers` asks for | Named right | Named wrong | Named, no label to check |
|---|---|---|---|
| lines it is sure of (4 to 1) | 6, 5, 4 | 1, 2, 0 | 9, 13, 9 |
| **lines the conversation itself settles; scores never alone (what Lotus has)** | 7, 6, 3 | 0, 0, 0 | 9, 8, 7 |

The wrong ones were one partner's lines given to another in fast three-way talk on Nov 10. Limits: small sets, one
company of three, a who-said-it question rather than live behaviour, and nothing yet on whether the scores change when
Lotus speaks. Guests' names in `speakers` are untested. Jev as the one to relabel wasn't tried.

**Guest voices.** On hosted Lotuses Dec 6–8, 75–78% of guest labels covered only one or two lines. Now a guest label
needs two agreeing lines by default. The creating line logs `guest_new` with its best scores against existing guest
and partner voices in that conversation and the score against the pending voice it confirmed. Conversation close logs
a `guests` event with line counts by label, the number of candidates that never became guests (including ones dropped
when the pending list filled), and how many short lines stayed Unknown. These diagnostics carry no words or vectors.

**Original tuning (2026-11-18).** `speaker.Guests` labels the voices no voiceprint names, per conversation. Its numbers
come from 3,419 board lines of Nov 17-18 on one office's cloud machine (71 conversations), each embedded from the hourly
recording with the same two models. There is no labelled guest audio, so the partners stand in for guests: their 1,481
lines the voiceprints named, clustered with the names hidden. "Merged" is a line under a label that's mostly another
person's; "labels a person" is how many labels one person gets in one conversation (1.00 would be perfect).

| Cosine to join (`LOTUS_GUEST_SIM`) | Merged | Labels a person, per conversation |
|---|---|---|
| 0.20 | 7.8% | 1.24 |
| 0.25 | 5.5% | 1.36 |
| 0.30 | 2.4% | 1.61 |
| **0.35 (the default)** | **1.6%** | **1.91** |
| 0.40 | 0.9% | 2.47 |

A split costs less than a merge: two labels for one guest can both be given their name, a label shared by two people
can't be undone, and is how a guest gets someone else's name; hence 0.35 and not 0.30. Lines of 1-1.5 s that joined a voice joined the wrong one a third of the time (2 of 6), so a line under
1.5 s (`LOTUS_GUEST_MIN_S`) stays Unknown and is left out. On the 1,938 lines the voiceprints left Unknown, at 0.30
and the other settings at the time, including one-line guests: 842 got a guest label, 621 stayed Unknown for nearly clearing the bar (value 0.55 or more: likely a partner),
335 landed on a partner's own voice in that conversation or came after the 8-guest cap, 140 were short. Conversations
had a median of 2 guests; 14 of 71 hit the cap of 8, mostly a TV or a call with many voices.

Read on one conversation: a video playing in the room came out as two voices, the
conference operator and the CEO, each under one label across 30 lines, apart from the partners. Partners' lines the
voiceprints missed mostly stayed Unknown (near the bar), but some (value 0.38-0.47) still became a guest of their own.
Limits: the partners' named lines are the clear ones, so real guests (quieter, further from the mic) may split more; the
line audio was cut from the recording by its time to the second, noisier than what listen.py embeds; no real guest was
in the set; and two labels never merge once made. Whether Opus uses the labels well (and names guests rightly with
`name_speaker`, which names a whole voice at once) isn't measured yet: the check above ("Who said it, beyond the
voiceprints") ran without labels, and every wrong name in it was one partner's line given to another in fast three-way talk.

A second set, for what the board lines can't show: 19 older office recordings (Oct 28 - Nov 2, over USB; 1,159 lines
replayed through the live front end, `logs/eval/spk/corpus`), the voiceprints' own confident names as the truth (500
lines), and `speaker.Guests` run as the machine would run it, the names and the near-the-bar value coming from
`identify`'s own rules for whoever is enrolled. The others' clear lines are the strangers:

| Enrolled | Strangers' clear lines | Under a label that's mostly someone else's | Without a label | Labels for strangers-in-a-recording |
|---|---|---|---|---|
| one partner (each in turn) | 1,000 | 0 (1 at 0.30) | 148 (41 of them the voiceprints called the partner; most of the rest under 1.5 s) | 66 for 55 |
| two (each pair) | 500 | 0 | 89 (33) | 33 for 27 |
| nobody | 500 | 0 (1 at 0.30) | 48 | 34 for 28 |

*Small offices.* Under three people enrolled the naming rule has no near-the-bar value: with one person the spread is
the score itself, so 2.6 x score called nearly every voice "nearly them". Passed to `Guests` anyway it left 941 of the
1,000 strangers' lines without a label with one enrolled, and 202 of 500 with two; `identify` now gives the value only
with three or more. That leaves a small office with no such guard: of the enrolled partners' own clear lines of 1.5 s
or more that the 0.45 rule missed, 16 of 23 became a guest with one enrolled and 20 of 49 with two. A guard on the top
score alone was tried and costs more than it saves: at 0.40 those fall to 2 and 3, but 183 of 904 strangers' lines lose
their label with one enrolled (52 without it) and 163 of 452 with two (41).

*The near-the-bar rule, with three enrolled.* On the 238 lines with a known speaker from the check above, taking the
Unknown lines of 1.5 s or more: 14 of the partners' 19 are at 0.55 or more, so never a guest, and 22 of the 25 from
outsiders and two-at-once clips are under it, so can be one.

Tested on 100 hand-labelled board clips (2026-10-30), with speaker.py's old flat 0.45 floor:

| Voiceprints | Partners named right | Wrong names | Partners left Unknown | Best guess right |
|---|---|---|---|---|
| Today's (board meetings + live enrolment) | 33 | 0 | 30 | 57 of 63 |
| Fireflies call audio only, 2 meetings | 35 | 1 | 28 | 61 of 63 |
| 2.5 min each of another Fireflies meeting, through the recordings path | 31 | 0 | 32 | 60 of 63 |
| 2.5 min each from their own phone (2026-11-10 session) | 33 | 0 | 30 | 59 of 63 |
| 3.5-7 min each from their own phone | 39 | 0 | 24 | 59 of 63 |

So Fireflies' own call audio is enough: the voice models don't need the board's mic. Neither does a phone: the last
two rows are each partner's speech from the phone in front of them while the three talked on Nov 10 (windows where
their phone was loudest by 6 dB), scored on clips from Oct 28-29, so across days. That's what a remote person's
`onboard.py record --file` gives. Nobody has yet recorded through `onboard.py record` at the board.

The fuller test is the Nov 10 session itself: its board audio replayed through `listen.py` (395 lines), with the
loudest phone as the truth (307 lines with a clear speaker). Phone voiceprints were built from the other half of the
session, so no line was scored by voiceprints made from it:

| Voiceprints | Right | Unknown | Wrong | Best guess right |
|---|---|---|---|---|
| Today's | 262 | 41 | 4 | 296 |
| Fireflies call audio only | 251 | 52 | 4 | 299 |
| Phone only (3-7 min each) | 251 | 52 | 4 | 299 |
| Today's plus phone | 268 | 35 | 4 | 296 |

So a company's first voiceprints, from its notetaker or a phone, name about 4% fewer lines than ones tuned over weeks
on the board, with no more wrong names, and adding more audio of each person helps. A short recording works, but
only because its windows overlap (every 0.5 s): cut every 3 s it named 14, since speaker.py averages a person's 20
closest rows and a few dozen rows pull that down. The same clips scored the Fireflies prints cut to 45 rows a person
at 22. Not yet tried on a second company or with more than three people: more people means more near-misses.

### The board on Wi-Fi

The board's own ESP32 carries its audio over Wi-Fi, so it needs no computer beside it, and through Tailscale Funnel (or
any public https address) it reaches Lotus from any network (home, a phone hotspot in the car). Its firmware is in
`firmware/`: the XVF3800 audio code from `Kyzcreig/pipecat-esp32-xvf3800` (MIT, built on `pipecat-ai/pipecat-esp32`)
with its WebRTC swapped for one WebSocket (`firmware/src/ws.cpp`).
- Lotus: `LOTUS_BOARD=wifi` and `LOTUS_BOARD_KEY` in `lotus.env`; `board.py` takes the board on port 7860 at
  `/board?key=...`. Each message is one 20 ms Opus frame: the board's mic up (one channel, the echo-cancelled ASR beam,
  used for both listening and voiceprints), Lotus's voice down, sent up to 1 s ahead so internet hiccups don't chop
  it. Talking over Lotus sends `flush`, and the board drops what's queued.
- The host: `tailscale funnel --bg 7860` puts that port on `https://<machine>.<tailnet>.ts.net`.
- Build and flash (ESP-IDF v5.5.4 in `~/esp/esp-idf-v5.5.4`, board on the XIAO's USB port): copy
  `firmware/.env.example` to `firmware/.env` (Wi-Fi, the URL with the key) and `devices.example.json` to
  `devices.json` (`{"lotus-01": "02:00:00:00:00:01"}`, your board's MAC address), then in `firmware/`:
  ```
  export IDF_PATH=$HOME/esp/esp-idf-v5.5.4; . $IDF_PATH/export.sh; set -a; . ./.env; set +a
  idf.py build && scripts/flash.sh flash
  ```
  After changing `.env`, run `idf.py reconfigure` first (`idf.py fullclean` if the build still uses old values).
- Memory: the ESP32's internal RAM is what runs out. The Wi-Fi driver and lwIP need it for every packet; with the mic
  task's 30 KB stack in it, the connection stalled and hung up every 20-80 s. Big buffers and stacks go in PSRAM.
- The sound chip has to run Seeed's I2S firmware (`respeaker_xvf3800_i2s_master_dfu_firmware_v1.0.5_48k.bin`), which
  ends USB audio until it's switched back (`dfu-util -R -e -a 1 -D respeaker_xvf3800_usb_dfu_firmware_v2.1.1_16k6ch.bin`,
  board in safe mode: hold Mute while plugging in the port by the headphone jack).
- Echo: the sound chip's `AUDIO_MGR_SYS_DELAY` must be -32 on this image. At the firmware's old 12 the board heard
  Lotus's own voice as loud as a person's. After the board is moved, its echo canceller re-learns the room from
  ~8-40 s of Lotus talking. It used to look stuck until a power cycle because each echo counted as someone talking
  over Lotus, which cut the reply off and starved it. Now a line that's Lotus's own words (no voiceprint, mostly
  words Lotus just said) is dropped and turns talk-over off for 20 s, restarted by each echo line (`listener.Room.echo`, `ECHO_S`).
  That's a board's: a phone or browser knows Lotus's voice by its sound ([room.md](room.md), "Its own voice").

### Plugged in or standalone

`launchd/board-mode.sh usb` or `wifi` (on the Mac running Lotus) switches the board: it flashes the sound chip's
firmware for that mode (`firmware/xmos/`), sets `LOTUS_BOARD` in `lotus.env` and restarts Lotus once no worker is
running. The board's ESP32 needs the matching program too, flashed through the XIAO's USB-C port:
- USB: Seeed's factory program. Ours silenced the board's speaker over USB (silent on a laptop too; tested 2026-11-02).
  Back up your board's own program before flashing ours (`esptool --chip esp32s3 --port /dev/cu.usbmodem* read-flash 0x0 0x800000 factory.bin`)
  and write it back the same way (`write-flash 0x0 factory.bin`).
- Wi-Fi: ours, built with the Wi-Fi details and the key, so only from a machine with `firmware/.env` (`scripts/flash.sh flash`).
  `WIFI_SSID_2`/`_3` add more networks (the office, a phone hotspot); it tries them in turn. Plugged in, the Mac uses the board as a sound card (6 channels in, so ch0 and ch1 are the conference and ASR
beams). Going from Wi-Fi to USB needs safe mode first: unplug the board, hold **BUT A** (Mute; not RST), plug the port
next to the headphone jack into the Mac, keep holding ~10 s (a steady red light means it missed).
Lotus speaks through the board's own speaker. `LOTUS_SPEAKER` (an output's name in `lotus.env`) also plays it on
another speaker while the board still gets the audio as its echo reference, but on 2026-11-02 the Studio Display's
speakers leaked enough echo to cut Lotus off: the echo canceller is tuned for the board's speaker next to its mics.
If the board is unplugged while Lotus runs, its audio can come back at 3x speed (lines late, everyone Unknown):
restart Lotus.

### Speed, turn-taking and a missing board

- **Timing.** Every turn Lotus takes on the room's lines leaves a `timing` event in `logs/listener-*.jsonl`. It gives ms
  from the end of the last line heard: Whisper after the pause, the gate, hand-off, sent to Opus, its first token, its first
  `say`, the turn-taking wait and the first audio, plus the outcome (`said`, `held`, `stopped`, `quiet`) and the turn's API
  time. Each spoken reply also prints a `(timing, ...)` line in `logs/lotus.log`.
- **Saying less.** We labelled the 61 replies Lotus held back on 2026-11-05: 52 were held because people were talking (9
  for the TV), and 20 of them were better never said. Since Dec 3 Lotus answers only what is plainly said to it (an office
  still steps in: docs/managed.md, "When Lotus speaks"). It says each result once. When someone asks it something, it
  acknowledges at once in a few words.
- **Turn-taking.** Lotus speaks once the room has been quiet for 0.4 s (it was the 0.8 s that ends an utterance), waiting
  at most 2 s, and not if a partner said more since what it's answering. For the 34 held replies that should have been said, a 0.4 s
  pause came within 2 s for 24 of them, against 16 at 0.8 s. A held reply isn't offered again: Lotus hears what they say
  next and decides.
- **First words.** The first spoken piece no longer waits for 20 characters: "On it." plays as soon as it's written.
- **Who's speaking.** A voice no voiceprint knows opens a conversation if it says "Lotus". What Lotus says aloud is saved
  with each conversation in the transcript store, as speaker "Lotus".
- **A missing board.** If the board isn't on USB, `listen.py` waits for it, looking again every 5 s and backing off to
  once a minute, instead of exiting into a restart every ~10 s (~15,000 restarts, Nov 3 to 5). While it waits,
  `logs/board.json` says since when. The watchdog, run every minute, posts to the alert channel once the board has
  been gone 4 minutes.

### On an always-on Mac

`launchd/install.sh` installs four jobs for the logged-in user (`launchd/install.sh <label>` installs just that one): Lotus, Archive, Dashboard and the service (`service.py`: the setup page, the bridge to phone and browser rooms, and the voiceprint sync). The watchdog and the knowledge base pull are optional: schedule them yourself, or from a `private/launchd-jobs.sh`.
- **Lotus** runs `launchd/lotus.sh` and restarts it if it stops. It runs in the GUI session, because macOS only grants the microphone there; the first start needs someone at the Mac to click Allow.
- **Archive** runs `archive.py` every hour. By default Lotus keeps no audio, so it only deletes recordings left from before. With `LOTUS_KEEP_AUDIO=1` and no R2 keys, recordings are deleted after 48 h (`LOTUS_RECORDINGS_KEEP_H`, which the setup wizard writes). With R2 keys too, each finished hour of recording becomes a lossless FLAC in `audio/YYYYMMDD/` (about half the size), is uploaded under `jarvis/` and verified, and local days are deleted after 3 days only once they re-verify. To restore a day, download `jarvis/YYYYMMDD/` from the bucket (dashboard or any S3 client); each object carries its sha256 in metadata.
- **Watchdog** runs `launchd/watchdog.py` every minute. It posts to the alert channel (Slack) when no audio has reached Lotus for 10 minutes (`listen.py` touches `logs/alive` every 10 s while it does, whether or not recordings are kept; a Wi-Fi board that's away doesn't count), a work conversation couldn't be saved to the transcript store, the archive is stuck, or disk runs low. It posts again when the problem clears. Add checks of your own in `private/watchdog_checks.py`. It also pages when Lotus has had no answer from Opus for 5 minutes (`logs/turn.json`), which means restarting the stuck session didn't help. `install.sh` looks for your secrets tool on the jobs' own PATH: when that path is wrong, the job can't start, so check `launchctl list` after installing over SSH.
- **Knowledge base pull** fast-forwards the Mac's copy of the knowledge base (`LOTUS_KB`) every hour, so workers read current pages.
- **Dashboard** keeps `dashboard.py` (LotusOS) running on `127.0.0.1:7861`. Keep it off the public internet (see [SECURITY.md](../SECURITY.md)); Tailscale Serve, not Funnel, puts it on your tailnet only (`tailscale serve --bg --https=8443 http://127.0.0.1:7861`, once). It only reads the logs, so it can be restarted any time without touching Lotus.

Run Lotus in the account that is logged in at the screen, so macOS lets it use the microphone, and keep the checkout out of `~/Documents`: macOS won't let launchd jobs read it. Lotus's Claude usage goes to whichever account Claude Code is logged in to; a dedicated account keeps its limits apart from yours.

To restart Lotus by hand, use `launchd/restart.sh`: a restart kills Lotus's workers mid-task, so it waits until none is running. Lotus keeps the ones it's running in `logs/workers.json`; `--check` only says whether it's free, `--now` skips the wait. `board-mode.sh` uses the same check.

Per-machine settings go in `lotus.env` (for example `LOTUS_KB=~/my-kb`). Logs are in `logs/lotus.log`, `logs/archive.log` and `logs/watchdog.log`. `launchd/install.sh remove` takes the jobs out.

**Not in git:**
- `spk/`: voiceprints (biometric data: see [privacy and consent](privacy-and-consent.md)), made with `voiceprints.py`; the speaker models from `csukuangfj/speaker-embedding-models`; and `silero_vad.onnx`. Perhaps also `spk/guests.npz`: guests' voices saved before Dec 7, no longer used.
- The voice: on a self-hosted Lotus, Pocket TTS (Kyutai) downloads its weights from Hugging Face on first start (`kyutai/pocket-tts-without-voice-cloning`, CC BY 4.0: credit Kyutai). Hosted Lotus uses Lotus ID speech or the `LOTUS_TTS` provider. If speech fails, the room page shows the owed answer and Lotus tries it again at a pause.
- Optional keys (see `.env.example`): `TYPESAFE_API_KEY` (the gate), `TRANSCRIPTS_SUPABASE_URL` / `TRANSCRIPTS_SUPABASE_KEY` (the transcript store's service key), `FIREFLIES_API_KEY` (an admin key sees every member's live meetings), `GOOGLE_APPLICATION_CREDENTIALS` (a service account that reads the partners' calendars) and a Slack bot token for alerts. Without them Lotus still runs; it just doesn't know about calls.

**Settings:** `LOTUS_KB`, where the knowledge base lives. `LOTUS_BOARD=wifi` takes the board over Wi-Fi instead of USB (`board.py`). `LOTUS_GUESTS`, `LOTUS_GUEST_SIM`, `LOTUS_GUEST_MIN_S`, `LOTUS_GUEST_NEAR`, `LOTUS_GUEST_MAX`, `LOTUS_GUEST_AGREE` tune guest voices (`speaker.py`). Everything else is a constant at the top of its file.

### Recordings on a cloud machine (Fly)

By default there are none: audio is held in memory until it's transcribed, and nothing is written. R2 keys alone don't change that. With `LOTUS_KEEP_AUDIO=1` Lotus writes an hourly WAV, and the rest of this section applies.

`machine/start.sh` runs `archive.py` every hour beside Lotus, at the lowest priority (`logs/archive.log`). Nothing else deletes recordings. With the setting off and no R2 keys, it deletes any left from before.

- **With R2 keys** (your own bucket keeps all audio). Each finished hour in `/data/recordings` is packed to FLAC (a temporary file off the volume, so a full volume can still upload), checked by sample count, and uploaded to `jarvis/fly/YYYYMMDD/HHMMSS.flac` in the R2 bucket; the object's metadata carries its MD5, sha256 and the WAV's sample count. The WAV stays on the volume for 48 h (`LOTUS_RECORDINGS_KEEP_H`). After that, or sooner when under 1.5 GB is free (`LOTUS_RECORDINGS_FREE_MB`), it is deleted only if R2 answers, at that moment, that it holds a whole object with that WAV's sample count. A recording that isn't in R2 is never deleted, whatever its age and however full the volume. A Mac's own archive stays under `jarvis/YYYYMMDD/`.
- **Without them** (audio stays on the machine). The same two rules delete recordings and nothing is uploaded.

The keys are four secrets: `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `CLOUDFLARE_ACCOUNT_ID`. `start.sh` hands them to the archive loop and unsets them before Lotus starts, so they aren't in Lotus's or its workers' environment (a root process on the machine could still read them from `/proc/1/environ`, as with any Fly secret). A machine that has archived before and then finds no keys stops and deletes nothing.

`logs/archive.json` holds when the last run finished and which finished recordings R2 doesn't hold. The watchdog (`machine/fly_watchdog.py`) alarms when no run has finished for 3 hours or a finished recording has waited that long. To see what a run would upload and delete without doing either: `fly ssh console --app APP -C "python3 /app/archive.py --dry-run"`. To restore an hour, download its object from the bucket (dashboard or any S3 client) and decode the FLAC; it is the WAV's audio, sample for sample.

## Evidence

Every session leaves evidence:
- `recordings/listen-*.wav`, only with `LOTUS_KEEP_AUDIO=1`: the board's two processed channels, sample-aligned. A new file starts each hour; on an always-on Mac with R2 keys they move to `audio/` as FLAC and then to R2. On a cloud machine with R2 keys each finished hour is uploaded to R2 as FLAC and the WAV stays 48 h (see above).
- `logs/lines-*.jsonl`: every line, with its voiceprint scores and, when the voiceprints came from Lotus ID, the person id of who said it (`pid`). On a machine paired with Lotus ID, only the lines its owner was there for, each with when it was `written`: that can be late, so they aren't in order.
- `logs/listener-*.jsonl`: every gate score (on a paired machine with the line's words only when it's the owner's), Lotus turn, tool call, mute and wrap-up.
- The transcript store: every work conversation, with Lotus's title and summary.
