"""The minute after Lotus answers one person, when someone else with their own Lotus speaks: is it a follow-up, or talk between people?
Scores made-up lines with the real gate (Jev), to see whether a lower bar than listener.GATE tells the two apart there. The lines were
written and committed before any was scored. 2026-12-06: no bar does. 0.05 lets through all 36 follow-ups and 47 of 60 lines of talk;
0.08, 34 and 5, and "Same for me." (0.06) is one it loses. So every line of that minute still goes to its speaker's own Lotus, with a turn
that says they didn't call it (visits.turn_header), and the model judges. One call a line:

    set -a; . PATH_TO_KEY_FILE; set +a   # TYPESAFE_API_KEY
    .venv/bin/python tests/eval_minute.py [OUT.json]
"""
import asyncio, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# what came just before: (who, text), the last one Lotus's answer to the first person. Then what the other one says.
SCENES = {
    "calendar": ([("Maya", "Come in, sit anywhere."), ("Theo", "Thanks, it's warm in here."), ("Maya", "Lotus, am I free on Monday?"),
                  ("Lotus", "Maya, you're free on Monday after two.")], "Theo",
                 ["And what about Tuesday?", "Am I free then too?", "Same for me.", "What have I got on Monday?", "Can you put something in for both of us?", "And Wednesday morning?"],
                 ["We could do it at my place instead.", "Mondays are always a mess for me.", "I'd rather get it over with early.", "You always keep your afternoons clear.", "Let's say three, then.",
                  "My brother's in town on Monday.", "I think Priya said she'd come too.", "That gives us the whole morning.", "I'll bring the folding chairs.", "Shall I put the kettle on?"]),
    "travel": ([("Priya", "I should leave around five."), ("Maya", "It gets busy, though."), ("Priya", "Lotus, how long is the train to the coast?"),
                ("Lotus", "Priya, about an hour and forty minutes, with one change.")], "Maya",
               ["How much is it?", "How long does that take by car?", "When's the last one back?", "And from my place?", "Is there one at six?", "Could you book me on that too?"],
               ["I went there once as a child.", "The change is the annoying part.", "You'll want a coat, it's windy by the water.", "My aunt used to live near the station.", "I'd drive if I were you.",
                "We had the best chips of my life there.", "It rained the whole weekend we went.", "Take a book, then.", "The seats are never very comfortable.", "I can give you a lift to the station."]),
    "mail": ([("Theo", "I still haven't heard from the landlord."), ("Priya", "They're always slow."), ("Theo", "Lotus, did the landlord write back?"),
              ("Lotus", "Theo, yes, this morning. He can come on Thursday at ten.")], "Priya",
             ["Did mine write back?", "What did he say about the heating?", "Anything new for me?", "Tell him ten is fine.", "Have I got anything from the builder?", "Can you check mine as well?"],
             ["Finally.", "He said that last time too.", "Mine fixed the boiler within a day.", "Make sure somebody is in, then.", "Thursday is bin day as well.",
              "I wouldn't hold your breath.", "At least he answered you.", "My old flat had the same problem with damp.", "You could leave the key with the neighbour.", "I'm never renting again after this one."]),
    "notes": ([("Maya", "The party's getting close."), ("Priya", "I know, I haven't bought anything."), ("Maya", "Lotus, what did we say we'd cook?"),
               ("Lotus", "Maya, your notes say the lentil salad and two lemon cakes.")], "Priya",
              ["Who's making the cakes?", "How many people is that for?", "What did I say I'd bring?", "Add bread to that.", "Can you send me that list?", "What goes in the salad?"],
              ["I burnt the last cake I made.", "The new curtains came this morning, and they're a bit long.", "We could take them up by an inch at the weekend.", "Lemon is my favourite.", "I'll do the washing up.",
               "The neighbours are painting their fence again.", "There was a queue right round the corner at the bakery.", "My sister is learning the piano now.", "Your garden looks lovely this year.", "I hope the rain holds off."]),
    "fact": ([("Theo", "That tower must be the tallest one here."), ("Maya", "I don't think it is."), ("Theo", "Lotus, how tall is the old mill chimney?"),
              ("Lotus", "Theo, it's about sixty-one metres.")], "Maya",
             ["Is that taller than the church?", "When was it built?", "And the cathedral?", "How do you know that?", "Who owns it now?", "What's that in feet?"],
             ["Told you.", "It looks taller from the river.", "They used to light it up at Christmas.", "My grandfather worked in that mill.", "I get dizzy just looking at it.",
              "We climbed the hill behind it last spring.", "There's a nice café at the bottom now.", "I always thought it was ugly, honestly.", "You owe me a coffee.", "The view from the bridge is better."]),
    "waiting": ([("Priya", "Hello, I walked all the way along the river."), ("Theo", "You must be frozen."), ("Theo", "Lotus, look in my notes. What's the code for the bike shed?"),
                 ("Lotus", "Sure, Theo, your Lotus is checking your notes.")], "Priya",
                ["Is it in mine?", "Could you check my notes too?", "Find me the code for the front gate as well.", "Do I have that one?", "What's taking so long?", "And what time does it close?"],
                ["The new tyres came this morning.", "I left my bike at home today.", "It was a pale green fence, if you can believe it.", "They do say the sourdough is the best for miles.", "My gloves are still soaked.",
                 "There's a heron by the bridge again.", "I might get the bus back.", "Your hallway smells of paint.", "We should take the dog next time.", "I ran into your cousin at the market."]),
}


def lines(said, who, text):
    out = [{"t": f"2026-12-06T10:00:{i * 6:02d}", "who": w, "text": t, **({"lotus": True} if w == "Lotus" else {})} for i, (w, t) in enumerate([*said, (who, text)])]
    return out[:-1], out[-1]


async def main(path=None):
    import gate
    from typesafe_sdk import AsyncTypeSafeClient
    client, out = AsyncTypeSafeClient(), []
    for scene, (said, who, follow, chat) in SCENES.items():
        for kind, texts in (("follow", follow), ("chat", chat)):
            for text in texts:
                p = await gate.score(client, *lines(said, who, text))
                out.append({"scene": scene, "kind": kind, "text": text, **{k: round(v, 3) for k, v in p.items()}, "score": round(max(v for k, v in p.items() if k != "help"), 3)})
    if path:
        with open(path, "w") as f: json.dump(out, f, indent=1)
    by = {k: sorted(r["score"] for r in out if r["kind"] == k) for k in ("follow", "chat")}
    print(f"{len(by['follow'])} follow-ups, {len(by['chat'])} lines of talk. The bar: how many of each it lets through")
    for bar in (0.02, 0.05, 0.08, 0.1, 0.15, 0.2, 0.25, 0.3): print(f"  {bar:.2f}  " + "  ".join(f"{k} {sum(s >= bar for s in v)}/{len(v)}" for k, v in by.items()))
    for k in by: print(k + ":", *(f"\n  {r['score']:.3f}  {r['scene']:9} {r['text']}" for r in sorted((r for r in out if r["kind"] == k), key=lambda r: r["score"] * (1 if k == "follow" else -1))[:14]))


if __name__ == "__main__": asyncio.run(main(*sys.argv[1:2]))
