"""The tools a hosted person connects from their account page ("Connect your tools"), in grid order, each with the route
that works for it:

    app  connected in the person's own Claude or ChatGPT plan. `apps`: the names the plan lists it under, matched against
         the page's "Your tools"; `claude`: Claude's own page for it (None: Claude's settings page instead).
    cli  a browser sign-in run on the person's own machine (signin.py's tool-signin job). `bin` must be on the workers'
         PATH; `argv` and `env` run it. The website only ever names a tile: the machine looks its command up here.
    key  a key the person pastes, kept on their machine (keys.put): `connection`, `fields`, `where` to get one, `steps`.

Every tile has an `id`, a `name` and a brand `color` for its monogram (white letters on it).

Lotus ID imports this file and serves public() (lotusid/deploy.sh copies it), so it imports nothing from the repo.
Standard library only.
"""

CLAUDE_DIRECTORY = "https://claude.ai/directory/"
# Each plan's own page for connecting apps: codex_worker.SETTINGS, copied (Lotus ID can't import codex_worker)
SETTINGS = {"chatgpt": "https://chatgpt.com/#settings/Connectors", "claude": "https://claude.ai/settings/connectors"}


def _app(id, name, color, apps, claude):
    return {"id": id, "name": name, "color": color, "via": "app", "apps": apps,
            "claude": CLAUDE_DIRECTORY + claude if claude else None}


TILES = [
    _app("gmail", "Gmail", "#EA4335", ["Gmail"], "2701e52f-b826-4aaf-8b25-11f2a97c98b0"),
    _app("google-calendar", "Google Calendar", "#1A73E8", ["Google Calendar"], "2a838eaa-f7b4-4bc2-bd47-c326f3c813c5"),
    _app("google-drive", "Google Drive", "#188038", ["Google Drive"], "b89f7865-a755-4f86-8062-c3bd651740ce"),
    _app("slack", "Slack", "#4A154B", ["Slack"], "597f662f-36de-437e-836e-5a81013cbfbe"),
    _app("notion", "Notion", "#191919", ["Notion"], "69f3a300-cc60-48c4-b237-dfac56530dbf"),
    _app("microsoft-365", "Microsoft 365", "#D83B01",
         ["Microsoft 365", "Microsoft Outlook Email", "Outlook Email", "Microsoft Outlook Calendar", "Outlook Calendar",
          "Microsoft Teams", "Microsoft SharePoint", "Microsoft OneDrive", "OneDrive"], "ce0c9cda-5ea5-44c5-9cf2-40810dfa6582"),
    _app("hubspot", "HubSpot", "#E8532F", ["HubSpot"], "875dee50-9b3f-452b-af8c-fbc839966273"),
    _app("attio", "Attio", "#1F2328", ["Attio"], "ae5afdb9-e3c6-4b64-a13a-420e7a8d8124"),
    _app("linear", "Linear", "#5E6AD2", ["Linear"], "fa50c30c-9f62-4f94-b851-217868185db6"),
    _app("asana", "Asana", "#E8384F", ["Asana"], "41aefcf3-a829-45eb-8cee-d90b93912f57"),
    _app("atlassian", "Jira and Confluence", "#0052CC", ["Atlassian", "Jira", "Confluence"], "11ba10d9-477b-4988-bd1c-90a7fa680dc1"),
    _app("granola", "Granola", "#3D7A3A", ["Granola"], "4d608ca4-1664-4ddd-be1c-c88c0ea2ec7e"),
    _app("fireflies", "Fireflies", "#6B3FA0", ["Fireflies", "Fireflies.ai"], "839a0ae2-0c0f-4c27-9f85-726ed6515536"),
    _app("fathom", "Fathom", "#5B4BDB", ["Fathom"], "954b8c86-38d8-431b-bdaf-85b14336989c"),
    _app("figma", "Figma", "#F24E1E", ["Figma"], "c758d038-d8eb-4421-b426-9dd68dc7f84a"),
    _app("canva", "Canva", "#7D2AE8", ["Canva"], "eb9240f2-e1c1-43c1-828f-0fda40c22e4c"),
    _app("calendly", "Calendly", "#006BFF", ["Calendly"], "d778b2f9-25f4-42a2-87ab-dbaa896deb1b"),
    _app("dropbox", "Dropbox", "#0061FF", ["Dropbox"], "1e4280cc-037c-47f0-9873-56bea1871bdb"),
    _app("vercel", "Vercel", "#111111", ["Vercel"], "7eb42afe-0087-4493-a105-da2b021d5c03"),
    _app("supabase", "Supabase", "#1C7F56", ["Supabase"], "11ca66fc-1e98-49d5-ab9b-7cb4672a8f10"),
    # Without GH_PROMPT_DISABLED, gh stops at "Authenticate Git with your GitHub credentials? (Y/n)" and no link shows.
    # A GH_TOKEN or GITHUB_TOKEN the person saved as a key makes gh refuse to sign in at all; blank is unset to gh.
    {"id": "github", "name": "GitHub", "color": "#24292F", "via": "cli", "bin": "gh",
     "argv": ["gh", "auth", "login", "--web", "-h", "github.com", "-p", "https"],
     "env": {"GH_PROMPT_DISABLED": "1", "GH_TOKEN": "", "GITHUB_TOKEN": ""}},
    {"id": "openai", "name": "OpenAI", "color": "#10A37F", "via": "key", "connection": "openai",
     "fields": [{"env": "OPENAI_API_KEY", "label": "Your OpenAI key", "secret": True}],
     "where": "https://platform.openai.com/api-keys",
     "steps": ["Sign in, then press Create new secret key", "Copy the key it shows and paste it below"]},
    {"id": "gemini", "name": "Gemini", "color": "#6F5BD3", "via": "key", "connection": "gemini",
     "fields": [{"env": "GEMINI_API_KEY", "label": "Your Gemini key", "secret": True}],
     "where": "https://aistudio.google.com/apikey",
     "steps": ["Sign in with your Google account", "Press the button to create a key", "Copy the key it shows and paste it below"]},
]
BY_ID = {t["id"]: t for t in TILES}
PRIVATE = ("argv", "env")   # how the machine runs a sign-in: never sent to a page (bin is only the program's name)


def public():
    """The tiles as the account page gets them (GET /tools/catalog): every tile without PRIVATE."""
    return [{k: v for k, v in t.items() if k not in PRIVATE} for t in TILES]


def signin(tile_id):
    """(argv, env) that start a cli tile's sign-in, or None for any other id."""
    t = BY_ID.get(tile_id)
    return (list(t["argv"]), dict(t["env"])) if t and t["via"] == "cli" else None
