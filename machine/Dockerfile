# A company's Lotus on Fly: the ears (board socket, VAD, voiceprints; Whisper on Groq), the day session and its
# workers, the voice (Pocket TTS on this CPU) and the portal's machine agent. Built from the repo root:
#   fly deploy --config machine/fly.toml --dockerfile machine/Dockerfile .
FROM python:3.12-slim

# ffmpeg: Opus for the board's audio (av), FLAC for archive.py. libportaudio2: sounddevice imports even with no sound card. git: workers.
# openssh-client, rsync: workers reach the company's own devices over Tailscale (start.sh); iptables for tailscaled.
# procps: ps, which the dashboard uses to find listen.py (without it the live view's event stream fails).
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libportaudio2 git curl jq ca-certificates tzdata xz-utils openssh-client rsync iptables procps \
    && rm -rf /var/lib/apt/lists/*

# The workers' CLIs (partner.py): each fetches the person's one-hour token from the portal, then runs the tool.
# gws: Google's Workspace CLI (Google goes through it, not MCP). gh: GitHub. doppler: a company's Doppler. Pinned
# releases, each checked against its release's own checksum file.
ARG GWS=0.22.5 GH=2.103.3 DOPPLER=3.77.1
RUN set -e; cd /tmp \
    && G=google-workspace-cli-x86_64-unknown-linux-gnu.tar.gz \
    && curl -fsSLO https://github.com/googleworkspace/cli/releases/download/v$GWS/$G \
    && curl -fsSL https://github.com/googleworkspace/cli/releases/download/v$GWS/$G.sha256 | awk '{print $1"  '$G'"}' | sha256sum -c - \
    && mkdir gws && tar -xzf $G -C gws && install "$(find gws -type f -name gws | head -1)" /usr/local/bin/gws \
    && curl -fsSLO https://github.com/cli/cli/releases/download/v$GH/gh_${GH}_linux_amd64.tar.gz \
    && curl -fsSL https://github.com/cli/cli/releases/download/v$GH/gh_${GH}_checksums.txt | grep " gh_${GH}_linux_amd64.tar.gz$" | sha256sum -c - \
    && tar -xzf gh_${GH}_linux_amd64.tar.gz && install gh_${GH}_linux_amd64/bin/gh /usr/local/bin/gh \
    && curl -fsSLO https://github.com/DopplerHQ/cli/releases/download/$DOPPLER/doppler_${DOPPLER}_linux_amd64.tar.gz \
    && curl -fsSL https://github.com/DopplerHQ/cli/releases/download/$DOPPLER/checksums.txt | grep " doppler_${DOPPLER}_linux_amd64.tar.gz$" | sha256sum -c - \
    && mkdir dop && tar -xzf doppler_${DOPPLER}_linux_amd64.tar.gz -C dop && install dop/doppler /usr/local/bin/doppler \
    && rm -rf /tmp/* && gws --version && gh --version | head -1 && doppler --version

# Tailscale: puts the machine on the company's tailnet when it has a TS_AUTHKEY secret (start.sh). Fly machines are
# small VMs with /dev/net/tun, so it runs normally. Pinned, checked against Tailscale's own checksum.
ARG TAILSCALE=1.90.9
RUN set -e; cd /tmp && T=tailscale_${TAILSCALE}_amd64.tgz \
    && curl -fsSLO https://pkgs.tailscale.com/stable/$T \
    && echo "$(curl -fsSL https://pkgs.tailscale.com/stable/$T.sha256)  $T" | sha256sum -c - \
    && tar -xzf $T && install tailscale_${TAILSCALE}_amd64/tailscale tailscale_${TAILSCALE}_amd64/tailscaled /usr/local/bin/ \
    && rm -rf /tmp/* && tailscale version | head -1

# Node, for the tools workers add themselves (start.sh: npm installs go to the volume's tools folder, so they survive a
# new image). Most CLIs and local MCP servers ship through npm. Pinned, checked against nodejs.org's checksum file.
ARG NODE=22.11.0
RUN set -e; cd /tmp && N=node-v$NODE-linux-x64.tar.xz \
    && curl -fsSLO https://nodejs.org/dist/v$NODE/$N \
    && curl -fsSL https://nodejs.org/dist/v$NODE/SHASUMS256.txt | grep " $N$" | sha256sum -c - \
    && tar -xJf $N -C /usr/local --strip-components=1 \
    && rm -rf /tmp/* && node --version && npm --version

# Codex, for LOTUS_BRAIN=codex (codex_brain.py: GPT as the listener's brain, signed in with `codex login --device-auth`
# into the volume). Unused while the brain is Opus. Pinned; npm checks the package against the registry's hash.
# OpenAI offers its newest models only to recent Codex versions: on 0.153.1 the same Pro account got no gpt-6.2-sol
# (so no Ultrafast) on 2026-11-19, while 0.170.0 did. Raise this when a model goes missing.
ARG CODEX=0.170.0
RUN npm install -g @openai/codex@$CODEX && codex --version

WORKDIR /app
# mlx-whisper is Apple-silicon only: Whisper runs on Groq here. Torch from the CPU index (the default pulls CUDA).
COPY requirements.txt .
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && grep -v -E '^(mlx-whisper)' requirements.txt > /tmp/req.txt \
    && pip install --no-cache-dir -r /tmp/req.txt

# The speech models (not in git): the same files as the mini's spk/models, checked by SHA-256.
# The Hugging Face files are pinned to a revision: the repo's main replaced the CAM++ model on 2026-11-19, so its
# checksum stopped matching and the build failed.
RUN mkdir -p /opt/spk-models && cd /opt/spk-models \
    && curl -fsSL -o silero_vad.onnx https://github.com/snakers4/silero-vad/raw/v5.1.2/src/silero_vad/data/silero_vad.onnx \
    && curl -fsSL -o wespeaker_en_voxceleb_resnet34_LM.onnx https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/0743f301363dec56491a490f6d6cbc9d67f9a3bf/wespeaker_en_voxceleb_resnet34_LM.onnx \
    && curl -fsSL -o "wespeaker_en_voxceleb_CAM++_LM.onnx" "https://huggingface.co/csukuangfj/speaker-embedding-models/resolve/0743f301363dec56491a490f6d6cbc9d67f9a3bf/wespeaker_en_voxceleb_CAM%2B%2B_LM.onnx" \
    && printf '%s\n' \
       "2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f  silero_vad.onnx" \
       "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012  wespeaker_en_voxceleb_resnet34_LM.onnx" \
       "e197af7e9d473030cf486b3124149a19bf37014d0e4485e4c70c483b0ec10cb2  wespeaker_en_voxceleb_CAM++_LM.onnx" \
       | sha256sum -c -

# Pocket TTS's weights and the "alba" voice, baked in so a restart doesn't download them (~27 s load on 2 shared CPUs).
ENV HF_HOME=/opt/hf
RUN python -c "from pocket_tts import TTSModel; m = TTSModel.load_model(); m.get_state_for_audio_prompt('alba')"

COPY . .
# listen.py's VAD reads spk/models from the repo; the company's voiceprints live in the company folder on the volume.
# `claude` on the PATH for machine/cloud_session.py: the CLI the Agent SDK bundles.
RUN mkdir -p spk && ln -sfn /opt/spk-models spk/models \
    && ln -sf "$(python -c 'import claude_agent_sdk, os; print(os.path.join(os.path.dirname(claude_agent_sdk.__file__), "_bundled", "claude"))')" /usr/local/bin/claude \
    && claude --version
ENV PYTHONUNBUFFERED=1 HF_HUB_DISABLE_PROGRESS_BARS=1 LOTUS_BOARD=wifi LOTUS_WHISPER=groq LOTUS_TRANSCRIPTS=files \
    LOTUS_HOME=/data TZ=America/Los_Angeles
EXPOSE 7860
CMD ["sh", "machine/start.sh"]
