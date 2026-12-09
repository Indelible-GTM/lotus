"""Jev gate: should Lotus (an Opus turn) wake for the latest line? Jev answers in ~75 ms for ~$0.0001 a line, so it can
read every line; Opus reads them all too, but only thinks when the gate says someone may need it.
The questions and the 0.3 threshold (listener.GATE) were tuned on labelled office conversations, one partner's marks winning,
with eval_gate.py (removed 2026-10-30; it's in git history if the gate is re-tuned). The gate knows what Lotus is
working on, since a follow-up to a running job otherwise looks like people talking to each other. Repeats are left to
Opus: telling one from "you didn't hear me" takes the whole context, and a wasted wake costs one "Quiet."."""
from typesafe_sdk import Noul
import team

MODEL = "jev-1.14.0"   # pinned: a threshold tuned on one version may not hold on the next
ASSISTANT = team.gate_assistant()   # whose office this is (listener.py swaps in partner.gate_assistant on a portal-run machine)
QUESTIONS = {
    "addressed": Noul(instructions="In `latest`, is someone speaking to Lotus, the assistant: calling it by name, asking it something, "
                      "or answering or replying to it? People talking to each other, or to someone on a call, are not speaking to Lotus."),
    # Scored and logged everywhere, but it wakes Lotus only in an office that wants it to step in (listener.STEP_IN): 76% of
    # the 296 wakes of 2026-10-30 were "help" alone, lines nobody said to Lotus, which elsewhere it no longer answers.
    "help": Noul(instructions="Read `latest` with `earlier`. Could Lotus usefully help right now, with nobody in the room already on it? "
                 "For example a question it could answer, something someone wonders about that it could look up, or something the room "
                 "wants done that it could do: research, a lookup, a draft, a message, a calendar, email or data check. Not when someone "
                 "in the room says they'll do it themselves, nor for ideas being explored, hypotheticals or work only a person can do."),
    "job": Noul(instructions="Is `latest` about one of the jobs in `working_on`: asking how it's going, adding to it, correcting it or "
                "calling it off? If `working_on` is empty, the answer is no."),
}


def line(l):
    return f"{l['t'][11:19]} {'Lotus' if l.get('lotus') or l.get('jarvis') else l['who'] or 'Unknown'}: {l['text']}"


async def score(client, earlier, latest, working_on=()):
    """Probabilities for each question, for the latest line given up to 20 lines before it and Lotus's running jobs."""
    r = await client.system_one(model=MODEL, questions=QUESTIONS, state={
        "assistant": ASSISTANT, "working_on": list(working_on),
        "earlier": [line(l) for l in earlier[-20:]], "latest": line(latest)})
    return {k: a.noul for k, a in r.answers.items()}


# Is the speaker leaving? For who was there for what's said next (presence.py), never for waking Lotus: its own call, so the
# questions above and their threshold stay as they were tuned. Measured by tests/eval_leaving.py.
LEAVING = {"leaving": Noul(instructions="In `latest`, is the speaker saying that they themselves are leaving the room or the conversation now "
                           "or in a moment, even for a short while? Not someone else leaving, not a story or a quote, and not a plan for later. "
                           "Saying goodbye to someone who is leaving, while the speaker stays, is not it.")}
LEAVING_AT = 0.30    # at or above this it's a goodbye; None: not asked
LEAVING_NOT = 0.10   # under this it isn't one, whatever the pattern says ("Bye, Cy, drive safe"); between the two, the pattern decides


async def leaving(client, earlier, latest):
    """The probability that whoever said the latest line is leaving, given a few lines before it."""
    r = await client.system_one(model=MODEL, questions=LEAVING, state={"earlier": [line(l) for l in earlier[-6:]], "latest": line(latest)})
    return r.answers["leaving"].noul
