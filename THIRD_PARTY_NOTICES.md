# Third-party notices

Lotus is licensed under Apache-2.0 ([LICENSE](LICENSE), [NOTICE](NOTICE)). It includes, downloads or depends on the third-party work listed here, each under its own terms. The model and firmware licences were checked against each project's LICENSE file or model card, and the Python packages' against their package metadata, on 2026-12-01; if you update a component, check its terms again.

## Included in this repository

### Board firmware (`firmware/`)

The ESP32-S3 firmware is derived from [`pipecat-ai/pipecat-esp32`](https://github.com/pipecat-ai/pipecat-esp32), by way of [`Kyzcreig/pipecat-esp32-xvf3800`](https://github.com/Kyzcreig/pipecat-esp32-xvf3800), and stays under the **MIT License**: see [`firmware/LICENSE`](firmware/LICENSE) (Copyright (c) 2025 Daily, Copyright (c) 2024 OpenAI). Its vendored components (libpeer, the ESP-IDF SRTP port and libsrtp, esp-libopus) are listed with their revisions and licence files in [`firmware/THIRD_PARTY_NOTICES.md`](firmware/THIRD_PARTY_NOTICES.md). The build also pulls `espressif/esp_websocket_client` and ESP-IDF itself (Apache-2.0) through the ESP-IDF component manager (`firmware/dependencies.lock`).

### posthog-js (`lotusid/web/static/posthog-1.453.0.js`, hosted website only)

The hosted Lotus website (`lotusid/`, which the public repository leaves out) serves [posthog-js](https://github.com/PostHog/posthog-js) 1.453.0, the npm package's `dist/array.full.no-external.js` unchanged (sha384 `PM9bc4gq185+qamc7uay6A/+L2LK/t5WK25JGYBqbIGhSPYxiZMrciy8nY4wM5Bn`), for session replay on its setup pages. It is under the **Apache License 2.0**, with parts under MIT (Copyright 2020 Posthog / Hiberly, Inc.; Copyright 2015 Mixpanel, Inc.); the package's licence file is served beside it as `posthog-1.453.0.LICENSE.txt`.

### XMOS XVF3800 firmware (downloaded, not included)

The board's sound chip runs XMOS application firmware that Seeed publishes. Lotus doesn't include it: `launchd/board-mode.sh` downloads the image it needs from Seeed's repository at a pinned commit into `firmware/xmos/`, and won't flash it unless its sha256 matches.

| Image | What it is | Published by | sha256 |
|---|---|---|---|
| `respeaker_xvf3800_i2s_master_dfu_firmware_v1.0.5_48k.bin` | XVF3800 firmware for Wi-Fi (I2S) mode | Seeed, [respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY](https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/tree/ecc4309c3236c15d0862be249e59968e3debddaa/xmos_firmwares/i2s/old_firmwares) | `469d28a3c40fcf776be18c7e23c33deebbd4c86b5e63eab320c371132b3ee43b` |
| `respeaker_xvf3800_usb_dfu_firmware_v2.1.1_16k6ch.bin` | XVF3800 firmware for USB mode | Seeed, same repository ([`xmos_firmwares/usb`](https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/tree/ecc4309c3236c15d0862be249e59968e3debddaa/xmos_firmwares/usb)) | `5e81a961ff65734e59860a2f64dc29cbda7ab7e14d545441a09a4cf15a8c4999` |

These are **not** covered by Lotus's Apache-2.0 licence. Seeed's repository has no licence file. The XVF3800 images are XMOS application firmware, most likely governed by XMOS's [VocalFusion XVF3800 licence terms](https://www.xmos.com/vocalfusion-xvf3800-license-terms-and-conditions/), which limit use to XMOS devices. XMOS and VocalFusion are trademarks of XMOS Ltd.

The XIAO ESP32-S3's factory program isn't included either: back up your own board's before flashing Lotus's firmware (see `docs/architecture.md`).

### How Lotus drives the `claude` program (`claude_brain.py`, `claude_worker.py`, `signin.py`)

Lotus's Claude brain and workers run Anthropic's `claude` program as a subprocess and talk to it in its headless
stream-json mode. How to do that (the command-line flags, the stream-json messages and control requests, reading
`compact_boundary`, a local MCP server for the host's own tools) was learned from [OpenClaw](https://github.com/openclaw/openclaw)
(`extensions/anthropic/cli-runtime-args.ts`, `cli-output.ts`, `cli-transport.ts`, read at commit `0cbf2c110dd4`). Lotus's code is
its own Python, not a copy, but in case any of it counts as derived from OpenClaw, OpenClaw's licence is reproduced here:

```
MIT License

Copyright (c) 2026 OpenClaw Foundation

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Programs Lotus runs but doesn't include

- **Claude Code** (`claude`), Anthropic's program: installed by the person (or, on a hosted Lotus, from Anthropic's npm
  package `@anthropic-ai/claude-code`, unmodified), signed in by the person, under [Anthropic's terms](https://code.claude.com/docs/en/legal-and-compliance).
- **Codex** (`codex`), OpenAI's program, under OpenAI's terms.

## Downloaded at install time (not redistributed)

| Component | Used for | Licence | Attribution |
|---|---|---|---|
| [Silero VAD](https://github.com/snakers4/silero-vad) v5 (`silero_vad.onnx`) | Finding speech in the audio | MIT | Copyright (c) 2020-present Silero Team |
| [WeSpeaker](https://github.com/wenet-e2e/wespeaker) ResNet34-LM and CAM++-LM, VoxCeleb-trained, ONNX conversions from [csukuangfj/speaker-embedding-models](https://huggingface.co/csukuangfj/speaker-embedding-models) | Voiceprints | Code Apache-2.0. Pretrained models: **CC BY 4.0**, following the VoxCeleb dataset ([WeSpeaker's pretrained models page](https://github.com/wenet-e2e/wespeaker/blob/master/docs/pretrained.md)) | Models by the WeSpeaker project, trained on VoxCeleb (Nagrani et al., Chung et al.); converted to ONNX by csukuangfj. The Hugging Face repository of the conversions states no licence of its own. |
| [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) by Kyutai (`pocket-tts` package) | Lotus's voice | Code: MIT | Kyutai |
| Pocket TTS weights, [kyutai/pocket-tts-without-voice-cloning](https://huggingface.co/kyutai/pocket-tts-without-voice-cloning) | Lotus's voice | **CC BY 4.0**, with the model card's prohibited uses (for example, no voice cloning without consent) | Voice model by Kyutai |
| Pocket TTS voice "alba", [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices) | Lotus's default voice | **CC BY 4.0** | Voice by Alba MacKenna. Some other voices in that repository are non-commercial (CC BY-NC); check before switching. |
| Pocket TTS voices "jane", "mary", "eponine" and "george", [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices) (`vctk/`) | Free voices to choose from | **CC BY 4.0** | From the CSTR VCTK Corpus by Christophe Veaux, Junichi Yamagishi and Kirsten MacDonald, University of Edinburgh ([DataShare](https://datashare.ed.ac.uk/handle/10283/3443)); recordings enhanced with ai-coustics by Kyutai |
| Pocket TTS voice "stuart_bell", [kyutai/tts-voices](https://huggingface.co/kyutai/tts-voices) (`voice-zero/`) | A free voice to choose from | CC0 | From [voice-zero](https://github.com/OwenTyme/voice-zero) |
| [OpenAI Whisper](https://github.com/openai/whisper) large-v3-turbo (local: [mlx-community/whisper-large-v3-turbo](https://huggingface.co/mlx-community/whisper-large-v3-turbo)) | Transcription on a Mac | MIT | Copyright (c) 2022 OpenAI |
| [mlx-whisper](https://github.com/ml-explore/mlx-examples) | Running Whisper on Apple silicon | MIT | Copyright © 2023 Apple Inc. |

When Whisper runs on Groq (`whisper-large-v3-turbo`, `whisper-large-v3`), no weights are downloaded; Groq's terms of service apply. The same holds for the other transcription services `LOTUS_STT` can name (`stt.py`: Deepgram, OpenAI, Cloudflare Workers AI): each one's own terms apply.

## Python dependencies

Installed from PyPI by `requirements.txt`, each under its own licence, including: aiohttp (Apache-2.0 AND MIT), av / PyAV (BSD-3-Clause; bundles FFmpeg libraries, LGPL/GPL depending on the build), boto3 (Apache-2.0), claude-agent-sdk (MIT), mcp (MIT), numpy (BSD-3-Clause, with bundled parts under 0BSD, MIT, Zlib and CC0-1.0), onnxruntime (MIT), PyJWT (MIT), sounddevice (MIT), typesafe-sdk (MIT). `ffmpeg` is installed separately by the user and is LGPL/GPL.

## Hosted services

Lotus calls services that you sign up for separately and that have their own terms: Anthropic (Claude), Groq, TypeSafe, and optionally Deepgram, OpenAI or Cloudflare Workers AI (transcription, if you set `LOTUS_STT`), Recall.ai, Fireflies, Supabase, Cloudflare R2 and Slack. Nothing from them is redistributed here.
