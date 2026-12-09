# Lotus in your online calls

Lotus can join a Zoom, Google Meet, Microsoft Teams, Webex or GoTo call as a participant (a [Recall.ai](https://www.recall.ai)
bot). The point is that it is *there*: you talk to it in the call the way you do in the room ("Lotus, pull up last
quarter's numbers"), it hands the work to its workers while the call goes on, and it answers out loud. It can also put
a short page on a shared screen (`show`: notes, a summary, a table) when something is better seen than heard.

How it behaves in a call (`call.py`, `call_prompt.md`):
- **Only you wake it, and it knows it's you.** Your words with "Lotus" in them, and your next words for a little while
  after, go to it. Guests' words are context: a guest can't set your tools going. No meeting platform tells Lotus who
  someone is: it gets the name they typed, on Zoom, Meet and Teams alike (Recall's `email` is guessed from that name). So a
  name is never enough:

  | Who | What shows it | What Lotus does for them |
  |---|---|---|
  | You | Your first name, and your voice matches your voiceprint, or you tapped **That's me** on your Lotus page (the room page or your account page; `dashboard.py`'s Calls page on a Lotus with neither). On a call from your calendar you must be on the invite too | Everything, with your accounts |
  | A partner of yours (a Lotus for a team, `team.json`) | The same, against their own voiceprint | Everything |
  | Someone on your People list, at their own laptop or at someone else's | Their name and their voice, or at another's laptop their voice alone | Hands what they ask to their own Lotus (`teammate_task`), never yours |
  | Someone who goes by your name, and nothing shows it's you | | A guest, marked `[unconfirmed]`. Their words are in the notes and set nothing going |
  | Anyone else | | A guest |

  Your voice does it by itself, mostly in your first few sentences: the lines that sound like your voiceprint, taken
  together, must score `MIC_SURE` on it (`speaker.py`). If you ask for something before that, Lotus says "Is that you, Ana?
  Say a little more and I'll know", and does it once you have. A friend with a Lotus of their own is asked the same, and what they
  asked then goes to theirs; they have no button yet. Only if your voice doesn't settle it (no voiceprint, no
  audio from the bot, a bad line) does it ask for the tap, once. A tap is for the one participant who asked, counts only while nobody
  else there goes by that name, and covers what they asked in the last two minutes, nothing older and nobody else's. Both
  end when that participant leaves or changes their name. With the voice check off (`LOTUS_MIC_VOICES=0`) only the tap is left.
- **Words said over it stop it**, as a person would stop. "Yeah" and "mm" don't, and neither does its own voice coming
  back through someone's laptop.
- **A finished job's result is kept until it's heard.** It waits for whoever is talking to finish, not for a gap in their words, lets
  answers go first, and is said again at the next pause if someone talks over it. "Lotus, stop" or "not now" ends it. Cut off
  three times, with the call over, or once the person it's for has left, Lotus is told to have it sent in Slack.
- **It takes its turn when the words stop.** A reply goes into its own speaking line, so `say` returns at once and
  Lotus keeps hearing the call (and can start a worker) while the reply waits for a pause. It speaks once nobody is
  marked as talking for half a second, or, for a reply someone is waiting on, once no words have arrived for 0.7 s
  (`LOTUS_WORDS_S`, 0 turns that off): a meeting's "someone is talking" marker stays lit for cars and open mics. A
  newer reply to the same person replaces one still waiting; Lotus is told when a reply wasn't heard. When the gate is
  unsure whether a line is for Lotus (`addressed` at 0.15 or more), Lotus gets it.
- **It can see a shared screen.** When someone shares, Lotus is told, and `look_at_shared_screen` gives it the latest
  picture of the share (Recall sends each participant's video on a socket of its own, so it never delays the lines;
  only shares are decoded, with PyAV, and nothing is read while nobody shares). A bot scheduled with the older setup
  still sends video on the transcript's socket, and `call.py` still reads it there while someone shares; scheduling it
  again moves it (`recall.py resync` does that for this install's calendars).
- **Two people at one microphone are told apart.** Each line is named by whose audio stream it came on; but
  Recall also sends each participant's audio (its own socket, `/audio`), and each line of someone with a voiceprint is
  checked against the voices that may be at their mic: theirs, and the people on your People list. A clear second voice
  is renamed: someone known is "Theo (with Maya)", and if they have a Lotus of their own, and their voice is sure
  (`MIC_SURE`), their requests go there (`teammate_task`), never to yours; someone unknown is "Guest 1 (with Maya)" for this call only, never remembered. A
  weak score alone never renames (call audio is compressed), and a line that may be someone else's but isn't clear yet
  keeps the participant's name but can't wake Lotus. The thresholds were tuned on real call audio (`speaker.py`,
  "a second voice at one call participant's mic"); `LOTUS_MIC_VOICES=0` turns the check off. Nothing of a voice is kept
  after the call.
- **Anyone can stop its notes.** "Lotus, off the record", from you or any guest, as in a room (`mute.py`), and for a while
  if they say how long. From then on nothing said is kept: no transcript, log or summary, nothing to the model, no look at
  a shared screen. A room that is quiet for the same call keeps nothing of it either. If Recall stores your calls, it deletes that
  recording once the call is over, and its transcript isn't saved here (`recall.py work`). Lotus says it
  has stopped, aloud and in the chat, its tile says "Off the record", and saying its name brings it back, which it
  says too. In other words than those the model decides (`off_record`). Its message as it joins tells people how; the words
  are in `recall.py`. A notetaker that isn't live can't hear you: there, put `#nolotus` in the event.
- **It wraps up when it leaves**: a title and summary of the call, saved with your transcripts (unless it was clearly
  personal), and anything you asked it for is handed to a worker first.
- **Its brain is the same as the room's** (`listener.brain()`): your own Claude sign-in drives Anthropic's `claude`
  program, a ChatGPT sign-in drives `codex`, and only an API key (or a company portal) uses the Agent SDK. Workers run
  with your own sign-in and connectors.

Ways to get it into a call:
- **Ask it**: "Lotus, join my 3pm", or paste a meeting link to it. Its `join_call` tool sends the bot.
  "Don't join my 3:30 after all" cancels a join that hasn't happened yet (`cancel_join`, hosted only); the meeting stays.
- **From your calendar**: two minutes before each call Lotus hears what's coming. With calendar bots on, every call
  on the connected calendars gets a bot; put `#nolotus` in an event's title or description to keep it out of that one.
- **By hand**: `python3 recall.py join <meeting link> --live` (add `--at 2026-12-07T15:00:00-08:00` for later).

## A hosted Lotus

If someone hosts your Lotus for you, calls are set up there: you share your calendar once with the address your
account page shows, choose which calls Lotus joins (only when you ask, calls you invite it to, or every call), and the
host runs the bots and counts the hours. When several people in a meeting have Lotus join every
call, only the first one's joins by itself (if it drops out before the start, another's comes); asking for yours, or inviting it, always brings it. Each goes
by its owner's name ("Ana's Lotus"). Recall's bots reach your Lotus through the relay
(`relay/relay.py`, "The wire" in [room.md](room.md)), so your Lotus needs no public address.

## Self-hosted: your own Recall key

You need a Recall.ai workspace (billed by Recall: roughly $0.50 an hour of bot, plus $0.10 an hour for the 4-core bot
that shows Lotus's page and $0.15 an hour for the live transcript) and an https address where Recall can reach this
Lotus.

1. **Keys**, in `lotus.env` (`python3 wizard.py` asks for them under the advanced keys):
   - `RECALL_API_KEY`: from your Recall dashboard.
   - `RECALL_WEBHOOK_VERIFICATION_SECRET`: the workspace's webhook verification secret (`whsec_...`).
   - `RECALL_REGION`: your workspace's region (default `us-west-2`).
   - `PUBLIC_API_BASE_URL`: the https address that reaches this Lotus's port 7860 (the board server, `board.py`,
     which serves `/recall/webhook` and passes `/call/*` to `call.py`). Any tunnel works (Cloudflare Tunnel, Tailscale
     Funnel, ngrok). On Fly it defaults to `https://<app>.fly.dev`.
   - `LOTUS_CALL_KEY` (optional): the secret in each bot's URLs; without it the webhook secret is used.
   - `RECALL_LIVE=1`: calendar bots are Lotus itself, not only a notetaker. A bot you ask for is always Lotus itself.
2. **Recall's dashboard**: add a webhook endpoint at `<PUBLIC_API_BASE_URL>/recall/webhook` with the bot, recording,
   transcript and calendar events (`recall.EVENTS` lists them).
3. **Run** these beside `listen.py` (on Fly, `machine/start.sh` does it):
   ```bash
   python3 recall.py work
   ```
   ```bash
   python3 call.py serve
   ```
   Check with `python3 recall.py smoke` (no network: a signed and an unsigned webhook through the real routes).
4. **Calendars** (optional): `<PUBLIC_API_BASE_URL>/recall/calendar/connect` connects a Google calendar to Recall's
   calendar sync, with your own Google OAuth client (`GOOGLE_CALENDAR_CLIENT_ID`, `GOOGLE_CALENDAR_CLIENT_SECRET`).
   Without it, ask Lotus to join, or use `recall.py join`.

Nothing caps your hours on a self-hosted Lotus: Recall bills your workspace. Recall's own `automatic_leave` settings
(waiting room, nobody joined, everyone left) end bots that are idle.

## The screen

`show` puts a titled page of markdown on Lotus's shared screen in the call; calling it again replaces the page. It
doesn't share over a person who is presenting. A self-hosted Lotus with a Chrome it can drive (`browser.py`, a CDP
address) can also show and work a live browser in the call through the `browser` tool (Agent SDK brain only for now).
