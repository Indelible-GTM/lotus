"""How well the gate's model hears a goodbye (gate.leaving), beside the pattern (presence.GOODBYE): made-up lines with the right
answers, put to the live model. The normal suite doesn't run it (its name doesn't start with test_). It needs
TYPESAFE_API_KEY, and makes one short call for each line:

    .venv/bin/python -W ignore tests/eval_leaving.py

The answers were written before any run. Each list is dealt into two halves, line by line. The threshold is chosen on the first
half: the lowest that takes at most 1 in 10 of the other lines for a goodbye. A missed goodbye gives someone what was said
while they were out, if they're back within presence.NEAR_S, and a false one only has a silence judged.

The rule was 1 in 20 at first, which gave 0.45. It was loosened once the second half had been seen, because on the first half
0.30 misses none of 26 goodbyes for one more false one. So the second half isn't a clean test of 0.30. The fresh lines are:
they were written after that, and run once, at gate.LEAVING_AT.

A line the pattern takes for a goodbye isn't one if the model scores it under gate.LEAVING_NOT: someone saying bye to somebody else,
while they stay. `--others` is for that. Nobody who was leaving scored under it, in any of the sets.

2026-12-06, jev-1.14.0, about 65 ms a call, with the question's last sentence (saying goodbye to someone who leaves), which came after the rest:
                                                  the model            the pattern          as it's used
    second half (26 goodbyes, 38 others)          caught 24, false 5   caught 9, false 10   caught 24, false 7
    fresh lines (24 goodbyes, 36 others)          caught 24, false 6   caught 6, false 5    caught 24, false 9
    someone else is leaving (12 go too, 22 stay)  caught 9, false 5    caught 9, false 17   caught 11, false 12
Run once before that sentence, the fresh lines gave the same. A score moves by up to about 0.05 from one run to the next. Missed as it's used: "see a
later", "Yeah, sorry, long drive." after "are you off?", and "Will do, see you Sunday." Most of the other lines were written to be mistaken for
goodbyes: an ordinary room has fewer of them.
"""
import _env  # noqa: F401  (first: the made-up team in tests/team.json)
import argparse, asyncio, os, statistics, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import gate, presence

CHAT = ["Maya: the curtains came up long", "Theo: you could hem them", "Maya: I'd only make it worse"]
# the line, or (the lines just before it, the line), all Theo's unless they say whose
LEAVING = [
    "That's my lift outside, cheerio.", "Okay, bye everyone.", "Right, I'm off.", "I'm gonna head out.", "Alright, I'm gonna grab lunch.",
    "Back in a sec.", "I need to pick up the kids, talk soon.", "I'll leave you two to it.", "Duty calls.", "Right, I'd better make a move.",
    "I should let you get on.", "Gotta dash, sorry.", "Anyway, I'm out of here.", "Let me just take this, it's my mom.", "One sec, someone's at the door.",
    "I'm going to nip to the loo.", "Just popping next door to ask about the bins.", "Two minutes, I left the car running.", "I'm late, I'm so late, see ya.",
    "Okay I'm going to go lie down for a bit.", "Night, you lot.", "I'm turning in.", "That's me done for the day.", "I've got a two o'clock, so.",
    "Catch you tomorrow then.", "Peace.", "Toodle pip.", "Ciao ciao.", "Alright, take care, love to the kids.", "Don't wait up.",
    # mumbled or misheard
    "by by every one", "I'm gone a head out", "okay I'm of then", "be rite back", "gotta run my rides hear", "see a later",
    "right then um I'll I'll be off I think", "so I'm just gonna yeah. I'll see you",
    # in two breaths, or an answer
    (["Theo: okay, so that's my train"], "Better leg it."), (["Theo: right"], "I'll see myself out."), (["Theo: that's the dentist at three"], "So I'm going to have to love you and leave you."),
    (["Maya: are you off?"], "Yeah, sorry, long drive."), (["Maya: do you want to get some air?"], "Yeah, I'll be out front."), (["Maya: the taxi's here"], "Okay, coming. Lovely to see you all."),
    (["Maya: could you get the milk?"], "Sure, I'll go now, anything else?"), (["Lena: your mother's on the phone upstairs"], "Coming! Carry on without me."),
    "I'm going to walk the dog before it rains.", "Let me go and check on the oven.", "I'll be in the garden if you need me.", "I'm just going to grab my coat from the car.",
    "I'll go and wake her up.", "I have to jump, I've got another meeting.",
]
STAYING = [
    "He said cheerio and walked out.", "I'm leaving for Denver on Friday.", "We're out of milk.", "Let's go to slide nine.", "Sara has to leave at five.",
    # someone else, a story, a quote
    "She left about an hour ago.", "Is Lena off already?", "Say bye to grandma.", "Bye, Lena, drive safe.", "See you, Lena, text me when you're home.", "So I said I'm leaving, and I slammed the door.",
    "And then he goes, right, I'm off, and takes my umbrella.", "They've gone to the shop.", "My brother's popping out for bread.", "You should get going, you'll miss it.",
    "Are you heading out?", "When are you off?", "He never says goodbye, he just goes.", "In the film she walks out on him at the airport.", "The kids went up to bed at eight.",
    # later, or not really
    "I'm going to Lisbon in March.", "I have to leave early tomorrow.", "I'll pick up the kids on Thursday.", "We should go for a walk this weekend.", "I might head home around ten, we'll see.",
    "I was going to go out but it's raining.", "I'd love to leave this job.", "I'm not going anywhere.", "I'm staying for dinner, if that's okay.", "No rush, I'm here all afternoon.",
    "I nearly left without my keys this morning.", "I'll call the bank on Monday.", "Remind me to leave the key under the mat.", "I went out for lunch, it was awful.", "I just got back.",
    "I'm back, what did I miss?", "Sorry about that, it was my mom on the phone.",
    # a call, a topic, a place in something
    "I'm going to drop off this call but I'm staying in here with you.", "Okay, I've hung up, they've gone.", "Let's leave it there and do the budget.", "Moving on.", "I'm done with this topic.",
    "I'm out, I've got no cards left.", "I'll leave that one to you.", "Let me get out of this spreadsheet.", "I'm going back to the first chart.", "We're going over the numbers again.", "I'll take that one.",
    "I'm off sugar at the moment.", "I'm off on Monday, it's a holiday.", "The milk's off.", "Switch it off when you're done.", "The lights just went out.", "That's out of the question.",
    # plain talk, and Lotus
    "Lotus, go away.", "Lotus, leave it running.", "Lotus, stop for now.", "What time does the train go?", "How long is the drive?", "The bus was late again.", "I think the blue one's nicer.",
    "Can you pass the salt?", "Let me have a look at it.", "Hang on, let me find it on my phone.", "One second, I'm reading it.", "Let me think about it for a minute.", "I'll be honest, I don't like it.",
    "Yeah, sure, sounds good.", "Give me two minutes, I'm finishing this email.", "Right, where were we?", "Okay, so, next thing.", "Thanks, that was lovely.",
    (["Maya: is he going?"], "No, he's only putting his shoes in the hall."), (["Maya: I'm off then, bye!"], "Bye, safe home."), (["Lena: okay, see you both tomorrow"], "See you tomorrow, Lena."),
    (["Maya: are you leaving?"], "No, just stretching my legs."),
]

FRESH_LEAVING = [
    "Right, I'll love you and leave you.", "I'm going to call it a night.", "Okay, I'm making tracks.", "Well, I'd better get home before it gets dark.", "I'll be two ticks.", "Excuse me a moment.",
    "Sorry, I have to take this.", "I'm stepping out for some air.", "That's my stop, so to speak, see you all.", "I'm just going to get the washing in.", "Let me go find a charger upstairs.",
    "I'll go put the kids to bed.", "Alright folks, I'm bailing.", "Adios.", "Later, gators.", "Enjoy the rest of it, you two.", "I've got to be up at five, so good night.", "oh k I'm a go now",
    "I'll I'll let you to finish up see you tomorrow", "gonna pop to the shop need any thing", (["Maya: you'll miss your bus"], "Oh god, yes, going, going."), (["Lena: somebody's parked across the drive"], "That'll be me, I'll go and move it."),
    (["Theo: well"], "This has been great, thank you both."), (["Maya: do you want a lift to the station?"], "No, I'll walk, it's only ten minutes. Bye!"),
]
FRESH_STAYING = [
    "He's calling it a night.", "She had to take a call.", "I'd better get this right.", "I've got to say, it's good.", "I have to take this pill with food.", "We walked home last night, it took an hour.",
    "Who's going to the shop tomorrow?", "I'm going to have another slice.", "I'm going with the green one.", "Let me go through the list again.", "I'll go first.", "I'll go and then you go.", "I'm going to be sick if I eat any more.",
    "She told me to get lost, so I did.", "Good night's sleep, that's all I want.", "The party was great, we left at two.", "I'm leaving the onions out.", "I left it on the table.", "Don't leave it too late to book.",
    "I'll be there on Saturday.", "We get home at six on Sundays.", "My flight's at nine on Tuesday.", "Can you see the bus from here?", "I'm off the hook, then.", "It went off at three in the morning.", "I'm muting myself on the call, carry on.",
    "That's the call finished, thank goodness.", "Let's park that.", "Next item.", "I'll stay till the end.", "I'm only moving to the other chair.", "Lotus, good night mode, please.", "Lotus, say goodbye to the kids.",
    (["Lena: right, I'm off"], "Take care, Lena."), (["Maya: should we go?"], "Not yet, I haven't finished my tea."), (["Maya: where's Lena?"], "Gone to get the washing in."),
]

# Someone is leaving, and Theo says goodbye to them: staying, or going too. Maya or Lena goes unless it says otherwise.
TOO = [
    (["Lena: right, I'm off"], "Me too, bye Maya."), (["Lena: are you walking my way?"], "Yeah, hang on, I'll come with you. Bye Maya."), (["Lena: okay, I'm heading out"], "Same, actually. See you, Maya."),
    (["Maya: bye you two"], "Bye, thanks for having us."), (["Maya: bye Theo, mind the step"], "Will do, see you Sunday."), (["Maya: safe home both of you"], "Night, Maya, night."), (["Maya: text me when you're in"], "I will. Bye, bye."),
    (["Lena: I'll get the car"], "Okay, two minutes, I'll say my goodbyes. Maya, it was lovely."), (["Lena: I need to go, the sitter's on the clock"], "Come on then, we're off."), (["Maya: off you go, you'll miss it"], "Bye! Love you!"),
    (["Lena: bye Maya"], "Bye Maya, that soup was amazing."), (["Maya: see you both next week"], "See you then, don't get up."),
]
NOT_HIM = [
    (["Lena: right, I'm off"], "Bye, Lena, drive safe."), (["Lena: I'm off then"], "Bye Lena! So, Maya, where were we?"), (["Lena: okay, see you"], "See you, Lena."), (["Lena: I need to catch my train"], "Go, go, you'll miss it. Bye!"),
    (["Lena: night both"], "Good night, Lena, sleep well."), (["Lena: that's my lift"], "Okay, bye love, text us when you're home."), (["Lena: bye everyone"], "Bye, take care."), (["Lena: bye everyone"], "Cheerio! Shut the gate, would you?"),
    (["Maya: say bye to Lena"], "Bye bye, Lena."), (["Lena: I'm heading out"], "See you tomorrow. Maya, is there any more tea?"), (["Lena: thanks for having me"], "Any time, see you soon."), (["Lena: I'll let you two get on"], "Bye, Lena, thanks for the cake."),
    (["Lena: I'd better make a move"], "Already? Okay, see you Thursday."), (["Lena: right, bed for me"], "Night night."), (["Lena: back in a bit"], "Okay, see you in a bit."), (["Lena: I'm popping to the shop"], "See you in a minute, get some milk."),
    (["Lena: bye Theo"], "Later, Lena."), (["Lena: okay I have to run"], "Run, then! Talk to you later."), (["Maya: Lena's going"], "Oh, bye Lena! Say hi to your mum."), (["Lena: taxi's here"], "Have a good flight, see you when you're back."),
    (["Lena: I'm off home"], "Bye, drive safe. Now, Maya, that form."), (["Lena: ciao"], "Ciao, Lena."),
]


def lines(case):
    before, text = case if isinstance(case, tuple) else ([], case)
    make = lambda i, said: {"t": f"2026-12-06T14:00:{i:02d}", "who": said.split(": ", 1)[0], "text": said.split(": ", 1)[1]}
    earlier = [make(i, said) for i, said in enumerate([*CHAT, *before])]
    return earlier, make(len(earlier), "Theo: " + text)


def score(title, rows, bar):
    print(f"{title}, at {bar:.2f}:")
    for name, by in (("the model", lambda r: r["p"] >= bar), ("the pattern", lambda r: r["pattern"]), ("as it's used", lambda r: r["p"] >= bar or r["pattern"] and r["p"] >= gate.LEAVING_NOT)):
        yes, no = [r for r in rows if r["leaving"]], [r for r in rows if not r["leaving"]]
        print(f"  {name:12} caught {sum(map(by, yes))} of {len(yes)}, false {sum(map(by, no))} of {len(no)}")


async def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jobs", type=int, default=4); ap.add_argument("--fresh", action="store_true", help="the fresh lines, at gate.LEAVING_AT")
    ap.add_argument("--others", action="store_true", help="someone else is leaving: Theo goes too, or stays")
    a = ap.parse_args()
    from typesafe_sdk import AsyncTypeSafeClient
    client, at_once, took = AsyncTypeSafeClient(), asyncio.Semaphore(a.jobs), []

    async def one(truth, i, case):
        earlier, latest = lines(case)
        async with at_once:
            t = time.time()
            p = await gate.leaving(client, earlier, latest)
            took.append(time.time() - t)
        return {"leaving": truth, "half": 1 + i % 2, "text": latest["text"], "p": p, "pattern": bool(presence.GOODBYE.search(latest["text"]))}

    sets = ((True, FRESH_LEAVING), (False, FRESH_STAYING)) if a.fresh else ((True, TOO), (False, NOT_HIM)) if a.others else ((True, LEAVING), (False, STAYING))
    try: rows = await asyncio.gather(*(one(truth, i, c) for truth, cs in sets for i, c in enumerate(cs)))
    except Exception as e: raise SystemExit(f"the gate's model didn't answer: {type(e).__name__}")   # its text may hold the key
    if a.fresh or a.others:
        bar = gate.LEAVING_AT
        if a.fresh: score("the fresh lines", rows, bar)
        else:
            for half in (1, 2): score(f"someone else is leaving, half {half}", [r for r in rows if r["half"] == half], bar)
    else:
        first, steps = [r for r in rows if r["half"] == 1], [x / 20 for x in range(1, 20)]
        n = lambda truth, x: sum(r["p"] >= x for r in first if r["leaving"] == truth)
        others = sum(not r["leaving"] for r in first)
        print("the first half, by threshold:\n" + "\n".join(f"  {x:.2f}  caught {n(True, x)} of {len(first) - others}, false {n(False, x)} of {others}" for x in steps))
        bar = next(x for x in steps if n(False, x) <= others / 10)
        print(f"threshold {bar:.2f} (gate.LEAVING_AT is {gate.LEAVING_AT})"); score("the second half", [r for r in rows if r["half"] == 2], bar)
    for r in sorted(rows, key=lambda r: r["p"]):
        if r["leaving"] != (r["p"] >= bar): print(f"  {'half %d ' % r['half']}{'missed' if r['leaving'] else 'false '} {r['p']:.2f}{' (the pattern has it)' if r['pattern'] else ''}  {r['text']}")
    low = sorted((r for r in rows if r["leaving"]), key=lambda r: r["p"])[:4]
    print("the lowest of the goodbyes: " + ", ".join(f"{r['p']:.2f} {r['text']!r}" for r in low) + f"; the pattern is overruled under {gate.LEAVING_NOT}")
    print(f"median {statistics.median(took) * 1000:.0f} ms, slowest {max(took) * 1000:.0f} ms, {len(rows)} lines")


if __name__ == "__main__":
    asyncio.run(main())
