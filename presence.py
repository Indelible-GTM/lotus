"""Who was there: which parts of a room's record a person's Lotus may read (docs/managed.md, "Rooms and people"). Pure: no
files and no model here; visits.Notebook keeps the record on disk.

A conversation is kept by the people who were there for it, whichever device heard it and whoever owns that device. A
Record is what happened in the room, in order, and the evidence of who was there:

- a mark: a line a voiceprint named as theirs (the entry itself: a LINE that is theirs), or their joining with the room's
  code (CAME). Being in through the code is no more than that: their page can stay open for hours after they walk off;
- a goodbye of theirs, or their phone leaving (LEFT): they may be out from then on;
- a judge's word, for a stretch the rest can't settle (judge.py reads it, visits.Judging asks).

view(record, person) is the only way anyone's Lotus reads a record. More evidence of them only adds to it. A goodbye that a model
recognises a moment late ("bye") takes back what it made doubtful, if that hasn't been sent. Where the evidence runs
out (stretches) they go without: a mistake here must never give someone words that were said while they weren't there.
"""
import re, typing

NEAR_S = 300   # between two of a person's lines this close together, in one conversation, they didn't leave the room...
BYE_S = 60     # ...unless the first was a goodbye, or a few more words this soon after one ("Bye, all." "Have a good one.")...
STAYS = 3      # ...but not this many in a back-and-forth: whoever they said bye to, they've stayed
QUICK = 2      # lines of others', at most, between two of theirs in a back-and-forth...
QUICK_S = 20   # ...which begin this close together: nobody goes out and comes back in that
# The goodbyes that are plain. gate.leaving knows more of them. It may be wrong (a story, someone else's): that only has it judged.
GOODBYE = re.compile(
    r"\b(?:(?:good ?)?bye|good ?night|brb|cheerio|toodle[- ]?(?:oo|pip)"
    r"|(?:that|there|here)(?:['\u2019]s| is) my (?:lift|ride|taxi|cab|uber|bus|train)"
    r"|my (?:lift|ride|taxi|cab|uber)(?:['\u2019]s| is| has) (?:here|outside|arrived|waiting|come|downstairs)"
    r"|leave you (?:(?:two|three|both|all|guys|lot) )?to it"
    r"|(?:^|(?<=[.,!?:] ))(?:okay,? |ok,? |right,? |alright,? )?later(?:s\b|,? (?:guys|all|everyone|everybody|folks)\b)"
    r"|(?:i|we)['\u2019]?(?:m|re| am| are) (?:just )?(?:going|running|walking|driving) (?:over |down |up )?to (?:the |my |a )?"
    r"(?:store|shops?|supermarket|office|gym|airport|station|bank|pharmacy|doctor|dentist|bathroom|toilet|loo|kitchen|car|school|park|pub|bed)\b"
    r"|(?:gonna|going to|i['\u2019]ll|let me) (?:just )?(?:go )?(?:and )?(?:grab|get|have) (?:some |a |my )?(?:lunch|dinner|breakfast|food|coffee|tea)\b"
    r"|see (?:you|ya)(?=\W*$|[.,!]| (?:later|soon|around|then|tomorrow|tonight|next|on|at|in|all|both|everyone|guys)\b)"
    r"|(?:catch|talk to|speak to) you (?:later|soon|tomorrow|then)"
    r"|(?:i|we)['\u2019]?(?:m|re| am| are) (?:just )?(?:off|out|gone|leaving)\b(?! (?:by|of)\b)"
    r"|(?:head|stepp?|popp?|nipp?)(?:ing)? (?:out|off|outside|home|away)"
    r"|go(?:ing)? (?:home|outside|downstairs|upstairs|(?:out )?(?:to|for) (?:lunch|dinner|(?:a )?(?:coffee|walk|run|smoke|call)))"
    r"|be (?:right )?back|back (?:soon|shortly|in (?:an?|half|one|two|five|ten|\d{1,3}))"
    r"|take (?:this|it|that)(?: call| one)? (?:outside|next door|in the (?:hall|hallway|kitchen|other room))"
    r"|(?:gotta|got to|have to|need to|must|should|better) (?:go|run|leave|dash|head|jump)(?=\W*$|[.,!?]| (?:now|guys|home)\b))(?!\w)", re.I)
TO_LOTUS = re.compile(r"\blotus\b", re.I)
# ...and asking it for something, not thanking it on the way out. What isn't plain counts as no request: the goodbye stands.
ASKS = re.compile(r"\?|\b(?:what|who|when|where|why|how|which|can|could|would|will|do|does|did|is|are|should|set|add|remind|tell|play|send|call|find|check|look|read"
                  r"|turn|open|book|make|give|show|start|stop|put|write|text|email|order|search|cancel|move|draft|schedule|save)\b", re.I)
THANKS = re.compile(r"\b(?:thanks?(?: you)?|cheers)\b(?: (?:so|very) much| a lot)?(?: for [^.,!?]*)?", re.I)
LINE, SAID, JOB = "line", "said", "job"   # an entry's kind: words heard, Lotus's own, a worker started or finished
CAME, LEFT = "came", "left"               # ...and someone in through the room's code: they joined, their phone left


class Record:
    """`entries`, in order, each a dict: "seq", "at" (when it began, epoch), "conv" (its conversation; None between two), "kind",
    "whose" (a person id or None: whose words, whom Lotus said them for, whom the job is for, who came or left), "text", "bye"
    (whether a model says it's a goodbye; None: it hasn't) and whatever else its keeper adds. `vouched`: person -> the seqs of
    entries a judge says they were there for."""
    def __init__(self): self.entries, self.vouched = [], {}

    def add(self, e):
        e = {"seq": self.entries[-1]["seq"] + 1 if self.entries else 1, **e}
        self.entries.append(e)
        return e

    def vouch(self, person, seqs): self.vouched.setdefault(person, set()).update(seqs)


def words(e):
    """What was said, without who said it: someone may be called Will, or Lotus Chen."""
    return re.sub(r"^\d\d:\d\d:\d\d [^:]*: ", "", e["text"])


def goodbye(e):
    """A line that says its speaker is leaving: as a model says, or, until it has, the pattern."""
    return e["kind"] == LINE and bool(GOODBYE.search(words(e)) if e.get("bye") is None else e["bye"])


def request(e):
    said = words(e)
    return bool(TO_LOTUS.search(said) and ASKS.search(THANKS.sub("", said)))


def talks(record, person, conv=None):
    """Where each conversation's entries are (or only `conv`'s): conv -> [index, ...]. With this person's coming and going through the
    code since the one before it: they may have joined just before it began, and left again."""
    convs, door = {}, []
    for i, e in enumerate(record.entries):
        if e["conv"] is None:
            if e["whose"] == person and e["kind"] in (CAME, LEFT): door.append(i)
        else:
            if e["conv"] not in convs: convs[e["conv"]] = [d for d in door if e["at"] - record.entries[d]["at"] <= NEAR_S or record.entries[d]["kind"] == LEFT]
            convs[e["conv"]].append(i); door = []
    return convs if conv is None else {conv: convs.get(conv, [])}


class Stretch(typing.NamedTuple):
    mark: int      # where their line (or their joining) is that it follows
    after: list    # where its entries are
    back: int      # where their next one in that conversation is; None: they weren't heard in it again
    sure: bool     # they were there for it
    bye: bool      # they'd said goodbye by then, or their phone left during it


def stretches(record, person, conv=None):
    """What came after each of their marks (in one conversation, with `conv`), up to their next in that conversation or to
    its end. They were surely there for it when the next is a line of theirs at most NEAR_S later, the first was no goodbye
    and their phone didn't leave in between. Otherwise it's undecided: a judge's to say (vouch). What began before the mark
    isn't in it: a reply half said as they walked in. Joining counts for someone not heard yet, or gone since.

    A goodbye holds through a few more words within BYE_S. What undoes it: a line after that, or asking Lotus for something. And a
    back-and-forth: the STAYS-th line of theirs since, each within QUICK_S of the one before and with a line or two of someone else's
    in between, shows that they never left ("Bye, Cy, drive safe" to somebody else), so they were there for that. It never fills a
    longer silence: that's undecided."""
    entries, out = record.entries, []
    for where in talks(record, person, conv).values():
        mark, after, left = None, [], None   # `left`: when their phone did, until they're heard again
        bye, since = None, []                # when their goodbye was, while it holds; the stretches since, in `out`, of a back-and-forth
        for i in [*where, None]:
            e = None if i is None else entries[i]
            mine = e and e["whose"] == person
            if e and not (mine and (e["kind"] == LINE or e["kind"] == CAME and (mark is None or left is not None))):
                if mark is not None and e["at"] >= entries[mark]["at"]: after.append(i)
                if mine and e["kind"] == LEFT: left = e["at"]
                continue
            if mark is not None:
                near = bool(e) and e["kind"] == LINE and 0 <= e["at"] - entries[mark]["at"] <= NEAR_S and left is None
                out.append(Stretch(mark, after, i, near and bye is None, bye is not None or left is not None))
                others = sum(entries[j]["kind"] == LINE for j in after)
                if not near or others > QUICK or e["at"] - entries[mark]["at"] > QUICK_S: since = []
                elif others: since = [*since, len(out) - 1]
            if not e: break
            if goodbye(e): bye, since = e["at"], []
            elif bye is not None:
                if len(since) >= STAYS:
                    for k in range(since[0], len(out)): out[k] = out[k]._replace(sure=True, bye=False)
                    bye = None
                elif e["kind"] == CAME or e["at"] - bye > BYE_S or request(e): bye = None
            if left is not None and e["at"] >= left: left = None   # a line begun before it can be written down after it
            mark, after = i, []
    return out


def view(record, person, conv=None):
    """The entries `person` was there for (of one conversation, with `conv`), in order: their own words, and Lotus's for them;
    the stretches between their marks that they were surely there for; and what a judge vouched for. A job, only their own."""
    entries, vouched = record.entries, record.vouched.get(person, ())
    there = {i for i, e in enumerate(entries) if e["whose"] == person or e["seq"] in vouched}
    for s in stretches(record, person, conv):
        if s.sure: there.update(s.after)
    return [e for e in map(entries.__getitem__, sorted(there)) if (conv is None or e["conv"] == conv)
            and (e["kind"] in (LINE, SAID) or e["kind"] == JOB and e["whose"] == person)]
