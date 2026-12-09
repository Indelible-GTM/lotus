# Contributing to Lotus

Thanks for helping. Lotus is a small project, so a clear issue or a focused pull request goes a long way.

## Ways to help

- **Try it and tell us what broke.** Install problems, a board that won't flash, a room where it names the wrong people: open an issue with the matching template.
- **Share measurements.** Most of Lotus's thresholds were tuned in one office ([docs/architecture.md](docs/architecture.md)). Numbers from other rooms, accents, team sizes and microphones are very welcome. Please share counts and settings, never other people's recordings or voiceprints.
- **Fix bugs and improve docs.**
- **New hardware.** If you get Lotus working on another microphone or board, open a hardware issue first so we can agree on the shape of it.

For a larger change (a new stage, a new service, a change to how Lotus decides when to speak) please open an issue to talk it through before you write it.

## Development setup

You need Python 3.12 and [uv](https://github.com/astral-sh/uv) (or plain `pip`). On a Mac:

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
```

Running Lotus for real needs keys and a microphone: follow [docs/install.md](docs/install.md), or [docs/macbook-mode.md](docs/macbook-mode.md) to try it on a laptop.

## Tests

The tests need no model, board, network or API key:

```bash
.venv/bin/python tests/run.py
```

CI runs the same command on Linux, without the Mac-only packages (`mlx-whisper`, `sounddevice`, `pocket-tts`), so keep imports of those inside the functions that use them. Add a test for a bug you fix or a behaviour you add. Tests must never touch real accounts, send messages or write outside a temporary folder.

## Pull requests

- One change per pull request, with a description of what it changes and why, and how you checked it.
- If you changed how Lotus behaves, update [docs/architecture.md](docs/architecture.md) in the same pull request, and say what you measured. If you changed the pipeline, update the map too (`docs/make_map.py`).
- If you changed Lotus's instructions (`listener_prompt.md`, `call_prompt.md`), say what you tried it on.
- Add a line to [CHANGELOG.md](CHANGELOG.md) under **Unreleased**.
- Run the tests and [gitleaks](https://github.com/gitleaks/gitleaks) (`gitleaks dir .`) before you push. CI runs both.

## Who reviews

- One maintainer reads every pull request and decides what gets merged, so it can take a few days. Nothing merges with a failing check.
- Changes to sign-in, privacy, what gets recorded, the sandbox around workers, or the installer get a closer look and take longer. Keep them small and separate.
- Lotus is developed in a private repository and copied here. An accepted pull request is applied there, then comes back in the next copy, so it can be closed rather than merged. The changelog credits you by name or handle.
- Comments that mention `docs/managed.md` point to our notes on the hosted service, which aren't in this repository.

## Data and privacy

Never commit recordings, transcripts, logs, voiceprints (`spk/`), `.env` files or keys. They're git-ignored; keep it that way. Test fixtures must use made-up names and text. See [docs/privacy-and-consent.md](docs/privacy-and-consent.md).

## Security issues

Please don't report security problems in public issues: see [SECURITY.md](SECURITY.md).

## Licence

By contributing, you agree that your contributions are licensed under the [Apache License 2.0](LICENSE), the project's licence (the firmware in `firmware/` is MIT; contributions there are MIT).

## Code of conduct

Everyone taking part is expected to follow our [Code of Conduct](CODE_OF_CONDUCT.md).
