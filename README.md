# talk-hype

Talk out loud with a Claude Code agent about HyperShell. You speak, Whisper turns it into
text, `claude -p` answers with full Claude Code abilities, and Piper reads the answer back.
It is built for the HyperShell setup: it starts in `hypershell-gitops` with the `hypershell`
source repo next to it, and it knows how to say fleet names out loud (`hyp0` is read as
"hype zero", `hypc-ibm-107` as "H Y P C I B M 1 0 7", `PR #1492` as "PR 14 92").

```
speak -> faster-whisper (local) -> claude -p (stream-json) -> Piper (local) -> speakers
```

## Commands

| Command | What it does |
|---|---|
| `talk-hyp` | HyperShell voice agent with full access, started in `hypershell-gitops` |
| `talk-hyp --resume-last` | Pick up the previous voice conversation |
| `talk-claude` | Generic voice chat in the current directory (read-only unless `--full-access`) |
| `talk-pause` | Pause or resume speech from any window (bind it to a desktop hotkey) |

## Controls (in the talk terminal)

- **Enter** starts recording. Press **Enter** again to send.
- **Enter** while Claude is speaking interrupts it so you can talk.
- **Ctrl+\\** or **p** + Enter pauses or resumes speech. **Ctrl+C** cancels the current turn.
- **cN** copies code block N to the clipboard. Commands and paths go in numbered on-screen blocks and are never read aloud.
- **t** lets you type a message. **r** repeats the last answer. **q** quits.

## Safety in full-access mode

`talk-hyp` runs `claude` with `--dangerously-skip-permissions`, because headless mode has no
one to click on permission prompts. The voice system prompt tells the agent to say out loud
what it is about to do and wait for your "yes" before anything irreversible or shared:
`git push`, opening or merging PRs, `terraform apply/destroy`, `bin/tf-apply`,
`bin/teardown-cluster`, `oc`/`kubectl` changes to live clusters, and deletions. It also
repeats back any request that might have been mis-transcribed.

## Requirements

- Linux with PipeWire (`pw-record`, `pw-play`) and Wayland (`wl-copy`)
- [Claude Code](https://docs.claude.com/en/docs/claude-code) (`claude`) on PATH and logged in
- Python 3.10+

## Install

```bash
git clone https://github.com/aredenba-rh/talk-hype.git
cd talk-hype && ./install.sh
```

The installer creates a venv in `~/.local/share/dictate/.venv`, downloads the
`en_US-lessac-medium` Piper voice, copies `system-prompt.example.md` to
`~/.local/share/dictate/system-prompt.md`, and links the commands into `~/.local/bin`.

## Standing context

`~/.local/share/dictate/system-prompt.md` is added to the system prompt and re-read on
every turn, so edits take effect from the next question. Put your cluster inventory there
(which hubs and spokes are real, and which one is production). The agent is also told
it may update this file itself when you correct a fact. This file stays on your machine
and is never committed.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `HYPERSHELL_GITOPS` | `~/Documents/GitHub/hypershell-gitops` | Where `talk-hyp` starts |
| `TALK_HYP_SESSION` | unset | Fork an existing Claude Code session so the voice agent inherits its context |
| `TALK_VERTEX_PROJECT` | unset | Pin a Vertex AI project for every call (overrides settings.json) |
| `TALK_VERTEX_REGION` | `global` | Vertex region, used with `TALK_VERTEX_PROJECT` |
| `TALK_GCP_CREDENTIALS` | unset | Path to a service-account JSON for Vertex |
| `DICTATE_MODEL` | `small.en` | Whisper model (`base.en` is faster, `medium.en` is more accurate) |
| `TALK_RATE` | `0.9` | Speech speed. Writing a number to `~/.local/share/dictate/rate` changes it live |
| `TALK_VOICE` | `en_US-lessac-medium` | Piper voice name |
| `TALK_DATA_DIR` | `~/.local/share/dictate` | venv, voices, standing context, and last session |

When you quit, it prints the `claude --resume <id>` command so you can carry on the same
conversation in text.
