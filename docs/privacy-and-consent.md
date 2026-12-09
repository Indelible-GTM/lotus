# Privacy and consent

Lotus records a room all day and names the people in it by their voices. That's useful, and it's also the kind of thing laws and people care about. This page covers what Lotus collects, where it goes, and what to sort out before you switch it on.

**This isn't legal advice.** The laws below differ by country, state and situation, and they change. Check your own setup with a lawyer before you use Lotus anywhere people haven't all agreed to it, and especially before you enrol anyone's voice.

## What Lotus collects

| What | Where it's kept | Where it's sent |
|---|---|---|
| **Room audio**, all day | Not kept by default: it's held in memory until it's transcribed, then dropped. Only if you set `LOTUS_KEEP_AUDIO=1` is it written to hourly WAV files on the host (`recordings/`). The hourly archive job (`archive.py`) then deletes them after 48 hours (sooner if the disk is nearly full), or, with your own R2 bucket configured, archives them there first; Lotus never deletes the copies in your bucket. If the archive job isn't running, the files stay until you delete them. | **Groq**, one utterance at a time, for transcription, unless you transcribe locally on a Mac, or the services you list in `LOTUS_STT` (Deepgram, OpenAI, Cloudflare Workers AI; `stt.py`). With Groq, whether audio is retained depends on your Groq organisation's data settings; Lotus asks Deepgram to keep nothing (`mip_opt_out`), and OpenAI and Cloudflare say they keep no transcription audio. If you use Lotus from a phone or browser, or a board over the internet, the audio also passes through the **relay** (`LOTUS_RELAY`, by default the one run by the makers of Lotus), which stores and logs none of it. |
| **Every transcribed line**, with who said it | The host's logs (`logs/`). On a host paired with Lotus ID, only the lines its owner is known to have been there for; the rest stay in memory (see below) | **Anthropic** (Claude), and **TypeSafe** (the Jev gate) if you set its key |
| **Work conversations**: title, summary, transcript | Markdown files on the host (`transcripts/`), or your Supabase database if you configure one | Anthropic, when Lotus or a worker reads them |
| **Copies of a conversation**, on a Lotus paired with Lotus ID (`attendees.py`) | Each person who was there, shares a team with the host's owner and has agreed to the voice terms that say so gets the text of the parts they were there for, on their own Lotus (`transcripts/`). It includes what others said while they were there, guests too. Never audio. A copy that can't be delivered yet waits in the host's memory, never on its disk, for up to a day after its first words were said, and a restart loses it. What is taken back again is noted on the host's disk until that person's Lotus has done it, for a week at most: their id, the conversation's (when it began) and until when, and no words. | Through the **relay**, which stores and logs none of it, to that person's Lotus. Lotus ID only answers who may have one, from their ids. A hosted Lotus then backs it up with the rest of that person's transcripts. |
| **Work shared with a team** (`teamshare.py`; only with `LOTUS_TEAMS=1` on the host and on Lotus ID, and only for people who made or joined a team) | The lines about work, in text, on the Lotus of every member of the team, including those who weren't there. They wait an hour in the host's memory first. If someone who was there asks to keep a conversation between them, Lotus ID notes when it was and which members were heard, no words, for up to three days. | The host's own AI account reads the conversation, and its owner's calendar around then, to judge who was there and what is work. The lines then go through the **relay**, as copies do. |
| **Voiceprints**: a numeric summary of each enrolled person's voice | The host (`spk/`). Where Lotus keeps improving them from use, it also saves the same kind of numbers, never audio, for lines it named as an enrolled person (`spk/line-vectors/`). Each day's file is deleted once used, within about three days; the lines it was surest of stay as part of the voiceprint (`spk/pool.npz`). The audio voiceprints were built from stays too, until you delete it: what people record in setup (`recordings/` in the team's folder) and calls downloaded from a notetaker (`cache/` there). | Not sent to Groq, Anthropic or TypeSafe. If you pair Lotus with a Lotus ID account, voiceprints people record there are stored by **Lotus ID** too, and copied to the hosts of the people on their Lotus teams, and of a room they join with its code. The ones built on the host aren't uploaded. |
| **Guests' voices** | Memory only, until no unknown voice has been heard for 30 minutes (a host that ran Lotus before Dec 7 may still have `spk/guests.npz`) | Nowhere |
| **What workers do** | Wherever the task puts it | The tools you connected: email, calendar, documents, the web |

Groq also receives a short text hint with each utterance: the names Lotus should know and the last few lines of the conversation (OpenAI and Cloudflare get the same; Deepgram gets only the names). Personal conversations aren't saved as transcripts, but their lines are still transcribed and logged while Lotus is recording. To stop recording altogether, say "Lotus, off the record". Anyone in the room can, whether or not Lotus knows their voice (during a calendar call, only someone it does), and it says when it has stopped. No audio, lines or transcript are written until it's turned back on, and Lotus only listens, in memory, for its name.

**On a host paired with Lotus ID, the owner gets only what they were there for**, like anyone else whose own Lotus answers in that room. Someone counts as there between two things they said up to five minutes apart, unless the first was a goodbye. After a longer silence, one short model call on the owner's own AI account reads the conversation and judges it, and keeps nothing. What was said while the owner was out isn't written to the host's disk or sent to their Lotus. The limits of that:

- Someone who steps out for less than five minutes without a word still gets what was said then.
- Voices are often too faint to name. A request that sounds most like someone who was named in the last five minutes counts as theirs, with what was said since. So if they left without a word and someone with a similar voice speaks to Lotus, part of those five minutes can reach them. Nothing after that does.
- A line that calls Lotus by name reaches the owner's Lotus, that line alone, unless the speaker's own Lotus answers them.
- Until the owner records their voice, their Lotus can't tell them apart from others in the room: lines from voices it doesn't know count as theirs.
- Lines heard while Lotus is muted aren't written at all, and `LOTUS_KEEP_AUDIO=1` keeps no audio there.

A host that isn't paired keeps everything it hears, as the table says.

## Always-on recording

Lotus hears everyone in range, not just the people who set it up: colleagues, visitors, cleaners, someone on speakerphone, anyone in the next room if the walls are thin.

Things to check:

- **Recording-consent laws.** Many places allow recording a conversation if one party agrees. Others, including several US states such as California, Illinois, Florida, Pennsylvania and Washington, require **everyone** in a private conversation to agree. Workplace recording may also be covered by employment law, works-council rules or your contracts.
- **Workplace privacy.** In the EU and UK, recording staff all day needs a lawful basis under the GDPR, will usually need a data protection impact assessment (DPIA), and has to be proportionate to its purpose. Staff may have rights to object or to see their data.
- **Calls.** On a call, the people on the other end are being recorded too, wherever they are. When Lotus itself joins, it says so in the chat, and anyone there can say "Lotus, off the record" ([calls.md](calls.md)). In a room, Lotus can go quiet or pause recording during calendar calls; check that the settings match what you've told them.

## Voiceprints are biometric data

A voiceprint identifies a person by their voice. Many privacy laws treat that as biometric data, a special and stricter category:

- **Illinois BIPA** (Biometric Information Privacy Act) requires written notice, a written release from each person before you collect their voiceprint, a published retention and destruction policy, and it gives people the right to sue. Texas, Washington and some cities have their own biometric laws.
- **GDPR / UK GDPR**: biometric data used to identify someone is "special category" data. You normally need explicit consent or another narrow condition, and a DPIA.
- Other places (for example several US state privacy laws and Quebec) treat biometrics as sensitive data, with notice and consent rules.

Lotus keeps voiceprints on its host (and, if you pair it, Lotus ID stores the ones recorded there), doesn't send them to any model provider, and never keeps a guest's voice once they've gone (30 minutes with no unknown voice heard). You're still the one collecting them, so the obligations are yours.

## What we recommend

1. **Tell everyone in the room** that Lotus is listening, what it records, and how long it's kept. A sign by the door and a line in your visitor and meeting invites both help.
2. **Get consent before enrolling a voice.** Ask each person, in writing, before you build their voiceprint, and let them say no without consequences. Lotus works without a voiceprint for someone; their lines just say `Unknown` or `Guest`.
3. **Guests who want to be recognised sign up.** Lotus keeps no guest's voice. Someone who wants to be known next time makes their own account and records their voice, with its own written consent.
4. **Make it easy to pause.** Everyone should know they can say "Lotus, mute" or "Lotus, off the record", visitors included.
5. **Set retention you can defend.** Decide how long logs, transcripts and any recordings you choose to keep are kept, delete on schedule, and write it down.
6. **Honour deletion requests.** To remove someone, delete their voiceprint everywhere it's kept. If Lotus is paired with Lotus ID, start there (they delete it on their account page), or the next sync brings it back. Next, take them out of `people.json` in the team's folder and delete the audio theirs was built from (their file in `recordings/` there, and the calls in `cache/`), or a rebuild puts them back. Then rebuild `spk/voiceprints.npz` and `spk/voiceprints-v1.npz` without them, delete `spk/pool.npz` (the hourly refresh rebuilds it), `spk/line-vectors/` and the copies beside them (`spk/voiceprints.prev.npz`, `voiceprints.local.npz` and any `voiceprints.before-*.npz`), or run `python speaker.py forget NAME` for a guest saved before Dec 7. Last, delete the log lines, transcripts and any room recordings that include them, including any copies in your R2 bucket or transcript database.
7. **Check your providers' terms.** Groq, Anthropic, TypeSafe and any optional service each have their own data retention and processing terms. Where they offer zero data retention or a data processing agreement, consider using it.
8. **Talk to a lawyer** if you're in a two-party-consent state, the EU or UK, Illinois or anywhere with biometric laws, or if staff or the public will be recorded.

See also [SECURITY.md](../SECURITY.md) for protecting the data on the host.
