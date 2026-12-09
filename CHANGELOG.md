# Changelog

All notable changes to Lotus are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- Teams: make one or join one on your People page, and everyone in it can ask their own Lotus about the work any of you talked about near a Lotus (off unless `LOTUS_TEAMS=1`).
- What Lotus shows you is on a card under its words on the room page: text you can copy, steps, or a link.
- When a job ends with a link, the link opens on the room page by itself. The day's finished jobs are a list: ask Lotus for it, or tap the yellow light.
- The room page says who is here with you, as far as Lotus knows. Tap the blue light for the list.
- Give Lotus a link on the room page: drop it, paste it, or tap the yellow light, then **Give Lotus a link**. Then say what you want, or tap **Summarize it** or **Keep for later**.
- Invite Lotus to a meeting you organise without sharing your calendar: your own Lotus checks the calendar you connected to ChatGPT or Claude, and your Lotus page asks you when it can't tell.
- Adding someone by voice ("Lotus, add Ana"): the owner checks the address on their Lotus page and sends the invite from there.
- Copies: someone in a room on another person's Lotus, when the two have added each other or are in the same team, gets the text of the parts they were there for on their own Lotus, once they've agreed to the new voice terms.
- Anyone in the room, a guest included, can say "Lotus, off the record": nothing more is saved, and Lotus says so.
- The same on a call: anyone can stop Lotus's notes, its message in the chat says how, and saying its name starts them again.
- **Use this device instead**, on the room page while your board has the room: one tap moves Lotus to that phone or browser, and the board waits until you give it back or close the page.
- Change or add to a task while a worker is doing it: the message reaches it at its next step (Claude and ChatGPT sign-ins).
- Ask how a task is going: Lotus answers from the worker's last few steps.

### Changed

- Hosted Lotus uses Lotus ID speech or the configured `LOTUS_TTS` provider, removing the memory used by Pocket TTS in both the listener and calls.
- On a call, a name alone no longer makes anyone you: Lotus goes by your voice, or your tap on **That's me** on your Lotus page. Until then whoever uses your name is a guest.
- On a call, HTML in what Lotus shows on its screen appears as text.
- **Join a room** is a full-size button on the room page until the device's own room is live.
- Your tools: each app you can switch has **Off** and **On** side by side.
- After a new voiceprint, the room's welcome back stays until you unmute.
- Setting up on a phone, the tools step fits on one screen more often.
- Lotus sees how well the voice matched on named lines too, to help it notice a video or someone else under your name.

### Fixed

- Connecting a command-line tool on a hosted Lotus that uses ChatGPT: Lotus installs it, puts its sign-in link and code on your screen, and carries on once you approve. Before, it handed you commands to run. Sign-in codes are no longer read aloud.
- A meeting Lotus was booked for that moves by a few minutes still gets its Lotus, once, at the new time.
- On a phone that lets Lotus's voice back into its microphone, Lotus no longer stops itself or answers its own words. Talking over it still stops it.
- In a room, two people with the same name are told apart. Whose Lotus answers, whose request a task is and whether the owner asked go by each person's Lotus ID, not their name. Lotus asks when it isn't clear which is meant. On a call, a participant is still known by the name or email the call shows.
- Switching Lotus between Claude and ChatGPT no longer loses the day: the new model is handed what it missed, word for word.
- Joining a room says when Lotus can't be reached instead of doing nothing, and tapping **Join a room** while the browser asks for the microphone no longer starts the device's own room underneath.
- The relay tells browsers to check for a new room page each time, so an old copy isn't shown.
- A Lotus whose session restarts keeps its running workers instead of being told to start them again.
- Lotus gets its voice back in a call when the call's transcript connection was away for over 90 seconds and returned. Before, every reply in the rest of that call was silent.

## 0.1.0 - 2026-12-04

The first version, from before the code was public.

### Added

- Always-on listening: speech detection (Silero VAD) and Whisper transcription, on Groq or locally on Apple silicon.
- Speaker naming from voiceprints, with unknown voices told apart as `Guest 1`, `Guest 2`, and guests named for the conversation; no guest's voice is kept.
- A fast gate (TypeSafe's Jev) that decides when to wake Claude, and one Claude Opus session a day that answers the room and hands tasks to parallel background workers.
- A spoken voice (Pocket TTS) that waits for a pause, starts after its first sentence and stops when talked over.
- Mute and "off the record", and going quiet for calendar calls.
- Wrap-ups: a title and summary for each conversation, with work conversations saved as Markdown transcripts or to Supabase.
- Two ways to run it: MacBook taste mode, and the Seeed ReSpeaker XVF3800 board over USB or Wi-Fi, with its ESP32-S3 firmware.
- A one-command installer (`install.sh`).
- The LotusOS dashboard: a live page of everything Lotus heard and did.
- Optional: Recall.ai meeting bots for online calls, an R2 archive for recordings.
- Documentation: architecture, install, privacy and consent, security.

