#!/usr/bin/env bash
# Install talk-hyp / talk-claude / talk-pause into ~/.local/bin.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA="${TALK_DATA_DIR:-$HOME/.local/share/dictate}"
VOICE="${TALK_VOICE:-en_US-lessac-medium}"
mkdir -p "$DATA/voices" "$HOME/.local/bin"

for c in claude pw-record pw-play wl-copy; do
  command -v "$c" >/dev/null || echo "warning: '$c' not found on PATH (see README)" >&2
done

[[ -x "$DATA/.venv/bin/python" ]] || python3 -m venv "$DATA/.venv"
"$DATA/.venv/bin/pip" install -q -r "$REPO/requirements.txt"

if [[ ! -f "$DATA/voices/$VOICE.onnx" ]]; then
  (cd "$DATA/voices" && "$DATA/.venv/bin/python" -m piper.download_voices "$VOICE")
fi

[[ -f "$DATA/system-prompt.md" ]] || cp "$REPO/system-prompt.example.md" "$DATA/system-prompt.md"

for b in talk-claude talk-hyp talk-pause; do ln -sf "$REPO/bin/$b" "$HOME/.local/bin/$b"; done
echo "Installed. Run: talk-hyp   (edit $DATA/system-prompt.md to add your cluster inventory)"
