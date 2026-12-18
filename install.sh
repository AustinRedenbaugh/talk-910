#!/usr/bin/env bash
# Install talk-910 or the original Claude launchers into ~/.local/bin.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ${1:-} == --codex ]]; then
  shift
  DATA="${TALK_910_DATA_DIR:-$HOME/.local/share/talk-910}"
  COMMANDS=(talk-910 talk-910-pause)
  DEPS=(codex)
  PROMPT=system-prompt.codex.example.md
  REQUIREMENTS=requirements-codex.txt
else
  DATA="${TALK_DATA_DIR:-$HOME/.local/share/dictate}"
  COMMANDS=(talk-claude talk-hyp talk-pause)
  DEPS=(claude)
  PROMPT=system-prompt.example.md
  REQUIREMENTS=requirements.txt
fi
if [[ $(uname -s) == Darwin ]]; then DEPS+=(ffmpeg afplay pbcopy)
else DEPS+=(pw-record pw-play wl-copy)
fi
umask 077
VOICE="${TALK_VOICE:-en_US-lessac-medium}"
mkdir -p "$DATA/voices" "$HOME/.local/bin"

for c in "${DEPS[@]}"; do
  command -v "$c" >/dev/null || echo "warning: '$c' not found on PATH (see README)" >&2
done

[[ -x "$DATA/.venv/bin/python" ]] || python3 -m venv "$DATA/.venv"
"$DATA/.venv/bin/pip" install -q -r "$REPO/$REQUIREMENTS"

if [[ ! -f "$DATA/voices/$VOICE.onnx" || ! -f "$DATA/voices/$VOICE.onnx.json" ]]; then
  (
    cd "$DATA/voices"
    if [[ $(uname -s) == Darwin && -r /etc/ssl/cert.pem ]]; then
      export SSL_CERT_FILE="${SSL_CERT_FILE:-/etc/ssl/cert.pem}"
    fi
    "$DATA/.venv/bin/python" -m piper.download_voices "$VOICE"
  )
fi

[[ -f "$DATA/system-prompt.md" ]] || cp "$REPO/$PROMPT" "$DATA/system-prompt.md"

if [[ ${COMMANDS[0]} == talk-910 && $# -gt 0 ]]; then
  WORKSPACE=$(cd "$1" && pwd)
  printf '%s\n' "$WORKSPACE" > "$DATA/workspace"
fi

if [[ ${COMMANDS[0]} == talk-910 ]]; then
  codex mcp add talk_910_voice --env "TALK_910_DATA_DIR=$DATA" -- \
    "$DATA/.venv/bin/python" "$REPO/voice_mcp.py"
fi

for b in "${COMMANDS[@]}"; do ln -sf "$REPO/bin/$b" "$HOME/.local/bin/$b"; done
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "warning: add ~/.local/bin to your PATH" >&2;; esac
echo "Installed: ${COMMANDS[*]}"
echo "Standing context the agent always sees: $DATA/system-prompt.md"
