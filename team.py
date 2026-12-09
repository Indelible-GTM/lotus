"""Everything about the team Lotus works for, in one place: who's in the room, their emails, the company's name and
domain, where alerts go, what the call bot is called. Code reads it from here instead of naming anyone.

Values come from a JSON file: $LOTUS_TEAM if set, else private/team.json beside the code (a deployment's own, kept out
of the public repo), else nothing, and then the neutral defaults below. On a company machine run from the portal
($LOTUS_HOME/company/config.json, partner.py) the company's name and people come from that config instead.

team.json, every key optional:
    company        "Acme"                                 the company's name
    room           "Acme office: Ana and Ben"             how the listener's prompt names the room
    folder         "~/acme"                               the folder Lotus's session and workers work in (its CLAUDE.md)
    folder_name    "acme"                                 how the prompt names that folder
    domain         "acme.com"                             email domain of the people Lotus works for (calendar guests are the rest)
    admin          "Ana"                                  who to tell when setup is missing ("Ask Ana.")
    people         [{"name": "Ana", "email": "ana@acme.com", "partner": true, "say_as": "Ahna", "color": "#5ccbd8"}]
    vocabulary     "Ana, Ben, Acme, Lotus."              Whisper's hint (names first)
    worker_prompt  "You do one task for ..."              the worker's instructions on a machine without a portal config
    google_via_kb  false                                  Google goes through the folder's lib/google_workspace.py
    alert_channel  "C0123456789"                          Slack channel id for alerts
    alert_token_env "SLACK_BOT_TOKEN"                     the environment variable holding that Slack bot token
    bot_name       "Lotus (Acme)"                        the call bot's name in Meet, Zoom or Teams
    brand          "Lotus · Acme"                        the small label on Lotus's pages
    mark           "path/to/logo.svg"                     an SVG whose first path is drawn on the call's share page
    browser_account "lotus@acme.com"                     the Google account Lotus's own browser is signed in to
    calendar_client_id "....apps.googleusercontent.com"   the Google OAuth client for /recall/calendar/connect
    portal         "https://portal.example.com"           the portal for company machines (machine/agent.py)
"""
from __future__ import annotations

import json, os
import roomy

# A launchd job installed before the rename (Dec 2026) passes its settings as JARVIS_*: each is read as its LOTUS_* name
for _k, _v in list(os.environ.items()):
    if _k.startswith("JARVIS_"): os.environ.setdefault("LOTUS_" + _k[7:], _v)

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.environ.get("LOTUS_TEAM") or os.path.join(HERE, "private", "team.json")
COLORS = ["#5ccbd8", "#f0b65e", "#b7a0f7", "#f07ab0", "#9ad06a", "#e8916a"]   # dashboard colours, in order of people


def _load(path):
    try:
        with open(path) as f: return json.load(f)
    except (OSError, ValueError): return {}


def _portal_config():
    """The company config a portal-run machine syncs ($LOTUS_HOME/company/config.json), or {}."""
    home = os.environ.get("LOTUS_HOME")
    return _load(os.path.join(home, "company", "config.json")) if home else {}


T = _load(FILE)
FILE_NAMES = [p["name"] for p in T.get("people") or [] if isinstance(p, dict) and p.get("name")]   # team.json's order
_cfg = _portal_config()
if _cfg:   # the portal's people win, each keeping what team.json adds for the same name (say_as, color, email)
    _extra = {p.get("name"): p for p in T.get("people") or [] if isinstance(p, dict)}
    _people = [{**_extra.get(p.get("name"), {}), **{k: v for k, v in p.items() if v not in (None, "")}}
               for p in _cfg.get("people") or [] if isinstance(p, dict)]
    T = {**T, "company": (_cfg.get("company_info") or {}).get("name") or T.get("company"),
         "people": _people or T.get("people") or []}

COMPANY = T.get("company") or "the team"
PEOPLE = [p for p in T.get("people") or [] if isinstance(p, dict) and p.get("name")]
NAMES = [p["name"] for p in PEOPLE]
PARTNERS = [p["name"] for p in PEOPLE if p.get("partner")]
EMAILS = {p["name"]: p["email"] for p in PEOPLE if p.get("email")}
PARTNER_EMAILS = tuple(EMAILS[n] for n in PARTNERS if n in EMAILS)
DOMAIN = (T.get("domain") or (next(iter(EMAILS.values())).split("@")[1] if EMAILS else "")).lower()
SAY_AS = {p["name"]: p["say_as"] for p in PEOPLE if p.get("say_as")}   # spelled for the voice only; picked by ear
# What the account pages say (Lotus ID's GET /device "speech", saved by service.py at each sync): {"names": the person's
# and their teams', "say_as": {name or word: spelling}, "words": [the person's own]}. Read again when it changes, so an
# edit there is heard from the next reply, with no restart.
SPEECH = os.path.join(HERE, "data", "speech.json")
_speech = (None, {})


def speech():
    """data/speech.json as saved, or {} without one."""
    global _speech
    try: at = os.stat(SPEECH).st_mtime_ns
    except OSError: return {}
    if _speech[0] != at:
        d = _load(SPEECH)
        _speech = (at, d if isinstance(d, dict) else {})
    return _speech[1]


def say_as():
    """{name or word: how the voice should say it}: team.json's, then the account pages' (newer, so theirs win)."""
    return {**SAY_AS, **(speech().get("say_as") or {})}
ADMIN = T.get("admin") or "whoever set Lotus up"
def renamed(new, old):
    """A folder's new path (after the Jarvis -> Lotus rename, Dec 2026), or its old one when only that exists."""
    new, old = os.path.expanduser(new), os.path.expanduser(old)
    return old if os.path.exists(old) and not os.path.exists(new) else new


FOLDER = os.path.expanduser(os.environ.get("LOTUS_KB") or T.get("folder") or renamed("~/lotus-workspace", "~/jarvis-workspace"))
FOLDER_NAME = T.get("folder_name") or os.path.basename(FOLDER.rstrip("/")) or "the workspace"


def _and(names):
    return (", ".join(names[:-1]) + " and " + names[-1]) if len(names) > 1 else "".join(names)


ROOM = T.get("room") or (f"{COMPANY} office: {_and(PARTNERS)}" if PARTNERS else f"{COMPANY} office")
VOCABULARY = T.get("vocabulary") or (", ".join(dict.fromkeys(NAMES + ([COMPANY] if T.get("company") else []) + ["Lotus"])) + ".")
# Every worker is told this, whatever runs it (WORKER_PROMPT below; a portal company's in partner.py). On 2026-11-19 two
# workers slept 161 s and 407 s in loops, each waiting for the other's edits to one Google Doc, and a text sent by
# screenshot and click took 18 model round trips where a one-line command would have done.
WORKER_RULES = ("Do it with a command, an API or a script whenever one can do the job; drive a screen (computer use) only "
                "when nothing else can, since it takes many times the steps. Never wait for another worker, or for someone "
                "else's edits, to finish: if what you need from them isn't there yet, do the rest and say so in your report. After you "
                "report you may get a follow-up message about the same work: carry on from what you already have, "
                "without reading it all again. Never print, echo or repeat a password, key or token you come across, and never "
                "put one in your report.")
WORKER_RULES += roomy.told(roomy.FOR_WORKERS)
WORKER_PROMPT = T.get("worker_prompt") or (
    f"You do one task for the people in the room, working in {FOLDER_NAME}; read its CLAUDE.md first and do it the way a "
    "normal Claude Code session in that folder would. Report back in a sentence or two that can be read aloud to the room.")
WORKER_PROMPT += " " + WORKER_RULES   # a team.json's own worker_prompt gets them too
GOOGLE_VIA_KB = bool(T.get("google_via_kb"))
ALERT_CHANNEL = os.environ.get("LOTUS_ALERT_CHANNEL") or T.get("alert_channel") or ""
ALERT_TOKEN_ENV = T.get("alert_token_env") or "SLACK_BOT_TOKEN"
BOT_NAME = T.get("bot_name") or (f"Lotus ({T['company']})" if T.get("company") else "Lotus")
BRAND = T.get("brand") or (f"Lotus · {T['company']}" if T.get("company") else "Lotus")
MARK = os.path.join(HERE, T["mark"]) if T.get("mark") else ""
BROWSER_ACCOUNT = T.get("browser_account") or ""
CALENDAR_CLIENT_ID = os.environ.get("GOOGLE_CALENDAR_CLIENT_ID") or T.get("calendar_client_id") or ""
PORTAL = (os.environ.get("LOTUS_PORTAL") or T.get("portal") or "").rstrip("/")


def gate_assistant():
    """How the Jev gate is told whose room this is."""
    where = f"the {COMPANY} office" if T.get("company") else "an office"
    who = f", where {'the partners ' if len(PARTNERS) > 1 else ''}{_and(PARTNERS)} work" if PARTNERS else ""
    return (f"Lotus is an AI assistant listening in on {where}{who}. "
            "Each line is `HH:MM:SS Name: text`; names come from voiceprints, and 'Unknown' is a voice that wasn't recognised: "
            "a guest, a TV or video, or people on a call. Lines from Lotus itself are what it said aloud. The transcript has errors. "
            "Lotus hands work to background workers: `working_on` lists the jobs it has running now.")


def colors():
    """{name: CSS colour} for the dashboard: each person's own, else the next from COLORS."""
    return {p["name"]: p.get("color") or COLORS[i % len(COLORS)] for i, p in enumerate(PEOPLE)}


def is_ours(email):
    """An address of the people Lotus works for (not a calendar guest)."""
    e = (email or "").lower()
    return bool(DOMAIN) and e.endswith("@" + DOMAIN) or e in {x.lower() for x in EMAILS.values()}


def email_of(name):
    """A person's email: theirs if known, else name@domain."""
    return EMAILS.get(name) or next((v for k, v in EMAILS.items() if k.lower() == (name or "").lower()), None) or \
        (f"{name.lower()}@{DOMAIN}" if DOMAIN and name else "")
