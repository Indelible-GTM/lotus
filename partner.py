"""A company machine run from the portal: everything about the company comes from the portal's config.

machine/agent.py syncs the company's config and step-4 files into $LOTUS_HOME/company/ (config.json, CLAUDE.md,
whisper-words.txt, spk/voiceprints.npz). When config.json is there, Lotus runs in "partner mode":
- its session works in that folder (its CLAUDE.md is the company's context), not team.py's folder;
- each person gets their own worker, `worker-<person>`, holding only that person's tools through the portal's MCP proxy
  plus the company-wide ones; a plain `worker` holds only the company-wide ones, for a guest or the room;
- command-line tools (gws, Doppler, the Slack bot, GitHub) get a one-hour token from the portal right before they run;
- guard() stops a worker reaching another person's tokens, MCP servers or Claude Code profile.
Without config.json (a machine set up with team.json alone), nothing here is used: team.py has the company.

The machine key (LOTUS_PROXY_KEY) is only ever in the environment and in memory: config.json carries the placeholder
`${LOTUS_PROXY_KEY}`, filled in here for the MCP headers; shell commands use $LOTUS_PROXY_KEY from the environment.
"""
from __future__ import annotations

import json, os, re, shlex, urllib.parse
import team
from dataclasses import dataclass, field

HOME = os.environ.get("LOTUS_HOME")
DIR = os.path.join(HOME, "company") if HOME else None
HERE = os.path.dirname(os.path.abspath(__file__))
KEY_VAR = "${LOTUS_PROXY_KEY}"
OLD_KEY_VAR = "${JARVIS_PROXY_KEY}"   # what a portal from before the rename (Dec 2026) still writes into config.json

# How a worker gets each command-line tool's token, and what it then runs. `{url}` is that tool's token URL.
CLI = {
    "google": ("Gmail, Calendar, Drive, Docs and Sheets",
               'export GOOGLE_WORKSPACE_CLI_TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"',
               "then run `gws` (Google's Workspace CLI), e.g. `gws gmail users messages list --params '{{\"userId\":\"me\",\"q\":\"from:x\"}}'`; "
               "`gws --help` lists the rest"),
    "github": ("GitHub",
               'export GH_TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"',
               "then use `gh` (issues, pull requests, repos) or git over https with that token"),
    "doppler": ("the company's secrets in Doppler (read-only)",
                'export DOPPLER_TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"',
                "then `doppler secrets get NAME --plain`, or `doppler run -- <command>` to run something with them"),
    "slack-bot": ("Slack as Lotus's own bot (posting and DMs as Lotus)",
                  'export SLACK_BOT_TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"',
                  "then call Slack's Web API with it, e.g. `curl -s -H \"Authorization: Bearer $SLACK_BOT_TOKEN\" -d channel=… "
                  "-d text=… https://slack.com/api/chat.postMessage`. Reading Slack as a person goes through their own Slack tools"),
}



def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "person"


def seg(name):
    """A person's segment in the portal's URLs (the portal's runtime_config quotes the lowercased name)."""
    return urllib.parse.quote(name.lower(), safe="")


@dataclass
class Partner:
    cfg: dict
    key: str = field(default_factory=lambda: os.environ.get("LOTUS_PROXY_KEY", ""))

    dir = property(lambda self: DIR)
    name = property(lambda self: self.cfg.get("company_info", {}).get("name") or "the company")
    slug_ = property(lambda self: self.cfg.get("company_info", {}).get("slug") or os.environ.get("LOTUS_COMPANY", ""))
    people = property(lambda self: self.cfg.get("people") or [])
    partners = property(lambda self: [p["name"] for p in self.people if p.get("partner")])
    alert_channel = property(lambda self: self.cfg.get("company_info", {}).get("alert_channel") or "")

    def email(self, name):
        return next((p.get("email") for p in self.people if p["name"] == name), None)

    def mcp(self, tool):
        """A client for one of the company-wide MCP tools (e.g. Fireflies) through the portal, or None if not connected."""
        s = (self.cfg.get("company") or {}).get(tool)
        if not s: return None
        from mcp_client import Mcp
        return Mcp(s["url"], self.key)

    def token(self, tool, person=None):
        """A fresh one-hour token for a command-line tool (the company's own, or a person's), or None if not connected."""
        import urllib.request
        url = self.tools_of(person)[1].get(tool)
        if not url: return None
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.key})
        with urllib.request.urlopen(req, timeout=20) as r: return json.load(r)["access_token"]

    def fill(self, v):
        """The machine key in place of its placeholder, recursively (MCP headers, env)."""
        if isinstance(v, str): return v.replace(KEY_VAR, self.key).replace(OLD_KEY_VAR, self.key)
        if isinstance(v, dict): return {k: self.fill(x) for k, x in v.items()}
        if isinstance(v, list): return [self.fill(x) for x in v]
        return v

    def env(self):
        """Extra environment for the session: how it reaches Claude when the company gave an API key (through the portal)."""
        return {k: self.fill(v) for k, v in (self.cfg.get("env") or {}).items() if k.startswith("ANTHROPIC_")}

    def tools_of(self, person=None):
        """(mcp servers {name: config}, cli tools {key: token_url}, claude_code) for a person, or the company alone."""
        mcp = {k: self.fill(v) for k, v in (self.cfg.get("company") or {}).items()}
        cli = {k: v["token_url"] for k, v in (self.cfg.get("company_cli") or {}).items()}
        cc = False
        if person:
            w = (self.cfg.get("workers") or {}).get(person) or {}
            mcp.update({k: self.fill(v) for k, v in (w.get("mcp") or {}).items()})
            cli.update({k: v["token_url"] for k, v in (w.get("cli") or {}).items()})
            cc = bool(w.get("claude_code"))
        return mcp, cli, cc

    def keys_of(self, person=None):
        """{NAME: (token_url, what it's for)}: the company's pasted API keys, and the person's own (theirs win a clash)."""
        out = {k: (v["token_url"], v.get("about", "")) for k, v in (self.cfg.get("company_keys") or {}).items()}
        if person:
            w = (self.cfg.get("workers") or {}).get(person) or {}
            out.update({k: (v["token_url"], v.get("about", "")) for k, v in (w.get("keys") or {}).items()})
        return out

    def agent_names(self):
        """{agent name: person}, one per person (a number added if two names make the same slug), and "worker" for the room."""
        out = {}
        for p in self.people:
            base = f"worker-{slug(p['name'])}"; name, n = base, 2
            while name in out: name, n = f"{base}-{n}", n + 1
            out[name] = p["name"]
        return out | {"worker": None}

    def workers(self):
        from claude_agent_sdk import AgentDefinition
        out = {}
        for agent, person in self.agent_names().items():
            mcp, cli, cc = self.tools_of(person)
            out[agent] = AgentDefinition(
                description=(f"Does one task for {person}, with {person}'s own accounts." if person else
                             "Does one task for a guest or the room as a whole, with only the company's shared tools."),
                prompt=self.worker_prompt(person, mcp, cli, cc),
                mcpServers=[{k: v} for k, v in mcp.items()] or None,
                model="opus", effort="high", maxTurns=60, background=True)
        return out

    def worker_prompt(self, person, mcp, cli, cc):
        who = (f"You do one task for {person} at {self.name}, acting as {person}: with their own accounts, seeing only what they can "
               f"see. Never act as anyone else, and never use another person's accounts or tokens.") if person else (
               f"You do one task for {self.name}: for a guest, or for the room as a whole. You have only the company's shared tools; "
               f"anything that needs a person's own account (their email, calendar, files) can't be done here: say so in your report.")
        lines = [who, "",
                 "You work in the company's folder; its CLAUDE.md is the company's context (who's who, what they do, their words). "
                 "Read it first.", "", team.WORKER_RULES]
        if mcp:
            lines += ["", "Your connected tools (MCP servers, their tools load when you search for them): " + ", ".join(sorted(mcp)) + "."]
        for k, url in sorted(cli.items()):
            what, get, then = CLI.get(k, (k, 'export TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"', ""))
            lines += ["", f"{what}: in the same shell command, " + get.format(url=shlex.quote(url)) + (f", {then.format()}" if then else "") +
                      ". The token lasts an hour; fetch it again in each new command."]
        if cc and person:
            lines += ["", f"Claude Code sessions on {person}'s own Claude account: with a GitHub token as above in GITHUB_TOKEN, run "
                          f"`python3 {os.path.join(HERE, 'machine', 'cloud_session.py')} --as {shlex.quote(person)} --repo OWNER/NAME \"<the task>\"`. "
                          "It prints the session's link; the work runs in Anthropic's cloud and they pick it up in claude.ai/code."]
        keys = self.keys_of(person)
        if keys:
            lines += ["", "API keys saved on the portal, each with what it's for. Fetch one in the same shell command that uses it, never "
                          "write it to a file, and use it as an environment variable of that name (most tools read their own, e.g. "
                          "VERCEL_TOKEN): `export NAME=\"$(curl -sf -H \"Authorization: Bearer $LOTUS_PROXY_KEY\" <its URL> | jq -r .access_token)\"`."]
            lines += [f"- {k}: {about or 'no note'}. URL: {shlex.quote(url)}" for k, (url, about) in sorted(keys.items())]
        tr = os.environ.get("LOTUS_TRANSCRIPTS_DIR") or (os.path.join(DIR, "transcripts") if DIR else None)
        if tr:
            lines += ["", f"What was said in the office: every work conversation Lotus heard is a Markdown file in {tr}/YYYY-MM/ "
                          "(a header with `# <title>`, `- When:`, `- People:` and a `## Summary`, then `HH:MM:SS Name: text` lines). "
                          f"For \"what did we say about X last week\", search them: `grep -ril 'posthog' {tr}/2026-11/` lists the "
                          f"conversations, `grep -i -B3 -A3 'posthog' <file>` shows what was said around it, and `head -12 <file>` gives its "
                          "summary. Names come from voiceprints and the words from speech-to-text, so both can be wrong."]
        if os.environ.get("LOTUS_TAILNET"):
            home = os.environ.get("LOTUS_HOME") or "/data"
            mine = (f"A device that is a person's own (their laptop) is reached only when acting for that person: "
                    f"{person}'s, not anyone else's. ") if person else ("This worker acts for no one in particular, so it "
                    "reaches only shared devices (an office machine, a server), never a person's own laptop. ")
            lines += ["", "The company's devices, over Tailscale: this machine is on the company's tailnet, and the tailnet's access "
                          "rules decide what it can reach. `tailscale status` lists the devices (name, owner, address) and "
                          "`tailscale ping <name>` checks one is up. Reach them by their Tailscale address: `ssh <user>@<address> "
                          "'<command>'` to run something, `scp`/`rsync -a` to fetch or send files. This machine's SSH key is "
                          f"already set up; for a device that refuses it, say so in your report: its owner adds the key in "
                          f"{home}/ssh/id_ed25519.pub to that device's ~/.ssh/authorized_keys (and turns on Remote Login on a Mac). " +
                          mine + "Only do what the task asks there: no installing, deleting or changing settings on someone's "
                          "device unless they asked for exactly that. Note what you learn about a device (its user name, where "
                          "things are) in TOOLS.md.",
                      "", "Using a Mac's screen (computer use) is the last resort, for something no command, API or file can do "
                          "(a desktop app with no scripting, a page only they are signed in to, a setting they asked for). Try "
                          "the scripted way first: `ssh <user>@<address> 'open <url or app>'` opens a page or an app, and a web app "
                          "usually has an API you hold a token for. For the screen: "
                          f"`python3 {os.path.join(HERE, 'machine', 'mac.py')} <user>@<address> shot` saves a screenshot and "
                          "prints its path; read that file to see the screen. Then `click X Y` (pixels in that screenshot; "
                          "`--double`, `--right`), `type \"text\"`, `key cmd+t` (or return, escape, tab, down...) or `open "
                          "<url or app>`; each prints the path of a fresh screenshot to check what happened. Work in small "
                          "steps and look after each one. "
                          "The person may be using the Mac at the time: keep it short and leave windows as you found them "
                          "where you can. Never type a password, a code or card details, never approve a sign-in, payment, "
                          "purchase or permission prompt, and never send, post or delete anything unless the person asked for "
                          "exactly that: stop and say what's on screen instead. If the Mac shows its login window, it's locked: "
                          "say so. If a screenshot shows only the wallpaper or `shot` says the Mac won't share its screen, its "
                          "owner needs to allow sshd-keygen-wrapper under Screen & System Audio Recording (and Accessibility, "
                          "for clicks and keys) in System Settings > Privacy & Security."]
        tools = os.environ.get("LOTUS_TOOLS")
        if tools:
            lines += ["", f"Tools added to this machine: {tools}/TOOLS.md lists them and how to run each; read it when a task might need one. "
                          "You can add tools yourself when someone asks you to set one up, or when the task needs a well-known command-line "
                          f"tool that isn't here. Install only into {tools}: `npm install -g <package>` lands in {tools}/bin (on the PATH); a "
                          f"downloaded binary goes in {tools}/bin; a Python tool gets its own venv in {tools}/venvs/<name> with its command "
                          f"linked into {tools}/bin; a skill (instructions for a recurring job) is {tools}/skills/<name>/SKILL.md, and after "
                          f"adding one, `touch {DIR}/.changed` so Lotus loads it when it's next idle. Then add a section to TOOLS.md: what "
                          "it's for, the command, where its key comes from, who asked and when. The folder is shared by everyone's workers, so "
                          "never put a key, a token or anyone's login in it: a key is saved on the portal under API keys (the company's, or the "
                          "person's own) or in the company's Doppler, and fetched each time the tool runs. If it isn't there, ask the person to "
                          "add it on the portal, with the name the tool reads (e.g. VERCEL_TOKEN). The first time you work out how to use a "
                          "connected tool, key or API for a kind of task (the command or endpoint that worked, a gotcha), add a line or two "
                          "to its TOOLS.md section, so the next worker doesn't work it out again."]
        lines += ["", "If a tool you'd need isn't connected or installed, say which one in your report: the person connects it from their "
                      "portal page (an account, or an API key), or asks you to set it up. And record it, so Lotus can suggest what to connect: "
                      f"`python3 {os.path.join(HERE, 'machine', 'gap.py')}" + (f" --person {shlex.quote(person)}" if person else "") +
                      " --wanted '<what you were asked to do>' --missing '<the tool or access that would have done it>'`. Record it too "
                      "when you got there the long way round because something was missing.",
                  "Report back in a sentence or two that can be read aloud to the room."]
        return "\n".join(lines)

    def room(self):
        """The people, for the listener's prompt: 'Ana (CTO), Ben and Cleo, who work here'."""
        def one(p): return p["name"] + (f" ({p['role']})" if p.get("role") else "")
        ps = [one(p) for p in self.people if p.get("partner")]
        others = [one(p) for p in self.people if not p.get("partner")]
        s = (", ".join(ps[:-1]) + " and " + ps[-1] if len(ps) > 1 else "".join(ps)) + (", who work here" if ps else "")
        if others: s += f"; Lotus also acts for {', '.join(others)}"
        return s or "the people who work here"

    def routing(self):
        """The listener's extra instructions: which worker each person's task goes to."""
        ws = [f"`{a}` for {p}" for a, p in self.agent_names().items() if p]
        return ("## Whose worker\n\nEach person has their own worker, holding only their own accounts: " + ", ".join(ws) + ". "
                "Hand a task to the worker of the person who asked for it, or whose account it needs (\"send Ana's notes to Ben\" is "
                "Ana's). When a guest or someone you can't identify asks, or it's for the room as a whole, use `worker`, which has only "
                "the company's shared tools; if it needs someone's own account, ask whose.\n")

    def quick(self):
        """The listener's extra instructions for a quick read of its own (listener_prompt.md): the command-line tools its
        workers have, for whichever person the look is for. The listener acts for everyone, so guard() doesn't narrow
        whose account it uses; these instructions do."""
        shared = self.tools_of()[1]
        rows = {k: [("the company's", u)] for k, u in shared.items()}
        for p in self.people:
            for k, u in self.tools_of(p["name"])[1].items():
                if shared.get(k) != u: rows.setdefault(k, []).append((p["name"] + "'s", u))
        lines = ["## Doing a quick thing yourself", "",
                 "Your own commands use the same accounts your workers do, and only to read: a send, a share or any change goes to "
                 "a worker. Use the account of the person who asked, or whose account the look needs, and never anyone else's."]
        if rows:
            lines += ["", "Command-line tools take a one-hour token from the portal, fetched in the same shell command that uses it "
                          "(put the account's URL where it says URL):"]
        for k, who in sorted(rows.items()):
            what, get, then = CLI.get(k, (k, 'export TOKEN="$(curl -sf -H "Authorization: Bearer $LOTUS_PROXY_KEY" {url} | jq -r .access_token)"', ""))
            lines.append(f"- {what}: `{get.format(url='URL')}`" + (f", {then.format()}" if then else "") + ". URLs: " +
                         "; ".join(f"{w} {shlex.quote(u)}" for w, u in who) + ".")
        keys = {k: [("the company's", u, a)] for k, (u, a) in self.keys_of().items()}
        for p in self.people:
            for k, (u, a) in self.keys_of(p["name"]).items():
                if (self.keys_of().get(k) or ("",))[0] != u: keys.setdefault(k, []).append((p["name"] + "'s", u, a))
        if keys:
            lines += ["", "API keys saved on the portal are fetched the same way, into a variable of that name, never written to a file: " +
                          "; ".join(f"{k} ({w}{': ' + a if a else ''}) {shlex.quote(u)}" for k, who in sorted(keys.items()) for w, u, a in who) + "."]
        apps = {p["name"]: sorted(set(self.tools_of(p["name"])[0]) - set(self.tools_of()[0])) for p in self.people}
        if any(apps.values()):
            lines += ["", "Apps connected for one person only work from that person's worker, not from you: " +
                          "; ".join(f"{n}: {', '.join(a)}" for n, a in apps.items() if a) + "."]
        tr = os.environ.get("LOTUS_TRANSCRIPTS_DIR") or (os.path.join(DIR, "transcripts") if DIR else None)
        if tr:
            lines += ["", f"What was said in the office before today is in {tr}/YYYY-MM/, one Markdown file a conversation: "
                          f"`grep -ril '<word>' {tr}/` finds the ones that mention something, `head -12 <file>` gives a summary."]
        if os.environ.get("LOTUS_TAILNET"):
            lines += ["", "A person's Mac is on the company's tailnet: `tailscale status` lists the devices, and `ssh <user>@<address> "
                          "'<command>'` runs a command there to look something up. Only for the person whose Mac it is. Opening "
                          "anything on it, or anything that needs to see or click on the screen, goes to their worker."]
        tools = os.environ.get("LOTUS_TOOLS")
        if tools:
            lines += ["", f"{tools}/TOOLS.md lists what else is set up on this machine, and what workers learned about each tool and "
                          "device (user names, addresses, the command that worked). Read it the first time you need it today."]
        return "\n".join(lines) + "\n"

    def guard(self, inp):
        """A reason to deny a worker's tool call that reaches another person's tokens, MCP servers or Claude Code profile;
        None when it's fine. Hooks carry the calling worker's agent_type, so this holds even if the worker is talked into it."""
        if not inp.get("agent_id"): return None   # the listener itself acts for everyone (quick()): its prompt says whose account
        if inp.get("tool_name") != "Bash": return None
        person = self.agent_names().get(inp.get("agent_type") or "")   # any other agent type (one a worker spawned) is the room's
        cmd = str((inp.get("tool_input") or {}).get("command", ""))
        mine = {"company"} | ({seg(person)} if person else set())
        for who in re.findall(rf"/(?:token|mcp)/{re.escape(self.slug_)}/([^/\s'\"]+)/", cmd):
            if urllib.parse.unquote(who).lower() not in {urllib.parse.unquote(m) for m in mine}:
                return f"That's {urllib.parse.unquote(who)}'s account; this worker acts only for {person or 'the room'}."
        for who in re.findall(r"--as\s+(?:'([^']*)'|\"([^\"]*)\"|(\S+))", cmd):
            name = next(x for x in who if x)
            if not person or name.lower() != person.lower():
                return f"Claude Code sessions run only as the person this worker acts for ({person or 'nobody: this is the room’s worker'})."
        if "LOTUS_CLAUDE_PROFILES" in cmd or "claude-profiles" in cmd:
            return "Claude Code profiles are only used through cloud_session.py."
        return None


LINEAR = re.compile(r"\n\nWork only a person can do, or that will take longer than today, belongs in Linear.*?(?=\n\n)", re.S)


def listener_prompt(p, text):
    """listener_prompt.md filled in for this company (p), or from team.py on a machine without a portal config (p None)."""
    if not p:
        return (text.replace("{{ROOM}}", team.ROOM)
                    .replace("{{FOLDER}}", team.FOLDER_NAME).replace("{{FOLDER_CAP}}", team.FOLDER_NAME + "'s"))
    s = (text.replace("{{ROOM}}", f"{p.name} office: {p.room()}")
             .replace("{{FOLDER}}", "the company's folder").replace("{{FOLDER_CAP}}", "The company folder's"))
    if not any("linear" in p.tools_of(x["name"])[0] for x in p.people):   # no one connected Linear: no Linear issues
        s = LINEAR.sub("", s)
    return s.rstrip("\n") + "\n\n" + p.routing() + "\n" + p.quick()


def load():
    """The company's config when this machine is run from the portal, else None (no LOTUS_HOME: team.py has the company).
    A machine with LOTUS_HOME but no config yet must not start as some other company's Lotus: it raises, and start.sh retries."""
    if not DIR: return None
    path = os.path.join(DIR, "config.json")
    if not os.path.exists(path):
        raise SystemExit(f"{path} isn't there yet (machine/agent.py syncs it from the portal): not starting as anyone else's Lotus")
    with open(path) as f: return Partner(json.load(f))


def gate_assistant(p: Partner):
    ps = p.partners
    who = (", ".join(ps[:-1]) + " and " + ps[-1]) if len(ps) > 1 else "".join(ps)
    return (f"Lotus is an AI assistant listening in on the {p.name} office" + (f", where {who} work" if who else "") + ". "
            "Each line is `HH:MM:SS Name: text`; names come from voiceprints, and 'Unknown' is a voice that wasn't recognised: "
            "a guest, a TV or video, or people on a call. Lines from Lotus itself are what it said aloud. The transcript has errors. "
            "Lotus hands work to background workers: `working_on` lists the jobs it has running now.")
