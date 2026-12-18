# talk-910

Talk with Codex using a local microphone and speaker. Whisper transcribes your
speech and Piper reads the answer back, both on your machine. Commands and links
can stay on screen in numbered blocks. Use `c1` to copy block 1.

## Run with Codex

Install Python 3 and [Codex CLI](https://developers.openai.com/codex/cli/).
On macOS, install FFmpeg with `brew install ffmpeg`. On Linux, install PipeWire
and `wl-clipboard` as below. Sign in to Codex with ChatGPT before installing.

```sh
git clone https://github.com/AustinRedenbaugh/talk-910.git
cd talk-910
./install.sh --codex /path/to/your/workspace
talk-910
```

## Desktop voice mode (default)

The installer registers the `talk_910_voice` MCP server with Codex. `talk-910`
opens a regular ChatGPT Desktop Codex chat with a prepared pairing message.
Send that message once, then return to the voice terminal. Select your preferred
model and reasoning in the normal Desktop picker (the app suggests GPT-6.2 Sol,
High). To pair with any existing Desktop chat, use `talk-910 --attach` and copy
the pairing prompt into that chat.

The Desktop agent listens to your messages and calls a local speech tool to
respond. It still owns the usual browser, computer-use, MCP, file, coding and
approval capabilities. Use Desktop for native approvals, reviewing work, and
chat history. The local channel only carries voice messages and replies and
exists while the terminal is running. Press `q` to end the voice conversation.
No additional microphone or browser permissions are granted by the voice tool.

The prepared message uses the official [Desktop chat deep link](https://learn.chatgpt.com/docs/app/commands#deep-links).

## Stand-alone terminal mode

Run `talk-910 --terminal` when you want the direct app-server streaming UI.
Its defaults are `gpt-6.2-sol` and high reasoning effort, and `--model` or
`--effort` can override them. It uses Codex's workspace sandbox and shows
approval prompts in the terminal. First-party computer and browser access
depend on the Desktop host. [Codex App Server](https://developers.openai.com/codex/app-server/)

## Voice controls

Press Enter to start recording and again to send. Type `t` to enter a message
with the keyboard. `talk-910 --text` skips audio and `talk-910-pause` toggles
speech from another terminal or a hotkey. In Desktop mode, `a` directs you to
live activity in the chat. In terminal mode, `a` shows recent tool activity;
the menu can resume, pin, rename or archive its conversations, and
`talk-910 --terminal --resume-last` bypasses the menu.

Piper is downloaded at install. Whisper downloads its model on first use. On
macOS, the terminal that launches the app needs Microphone access in System
Settings. To select a different input, list devices with
`ffmpeg -f avfoundation -list_devices true -i ''`, then set `TALK_AUDIO_DEVICE`
to the audio index. [FFmpeg AVFoundation docs](https://ffmpeg.org/ffmpeg-devices.html#avfoundation)

The app stores its workspace path, voice index, and standing context in
`~/.local/share/talk-910/`. Edit `system-prompt.md` there to change standing
context. Put internal links and operating notes in `~/.runbooks/talk-910/` and
point the prompt to them. Only the generic example belongs in the repo. The
Codex CLI keeps the transcripts. Removing a conversation from the voice menu
keeps its Codex thread available for `codex resume`.

## Original Claude Code launchers

Talk out loud with [Claude Code](https://docs.claude.com/en/docs/claude-code). You speak,
Whisper turns it into text on your machine, Claude Code answers, and Piper reads the answer
back, also on your machine. It is meant for learning and working hands-free: ask questions
about a codebase, have it explain things one idea at a time, or let it do the work while
you talk it through.

```
mic -> faster-whisper (local) -> claude -p (streamed) -> Piper (local) -> speakers
```

Speech starts as soon as the first sentence of the answer arrives, and the full text is
also shown on screen. Commands, paths and links go in numbered on-screen blocks that are
never read aloud; type `c1` to copy block 1.

There are two ways to run it:

- **`talk-claude`** works in any project. It starts in the current directory and is
  read-only unless you pass `--full-access`.
- **`talk-hyp`** is the flavor I use at work for the HyperShell fleet. It starts in the
  `hypershell-gitops` repo, knows how to say fleet names ("hyp0" is read as "hype zero"),
  and has full access. If you don't work on HyperShell, use `talk-claude`.

## Quick start

1. Install the system packages (Linux with PipeWire; Wayland for the clipboard):

   ```bash
   # Fedora
   sudo dnf install pipewire-utils wl-clipboard python3
   # Ubuntu / Debian
   sudo apt install pipewire-bin wl-clipboard python3-venv
   ```

2. Install Claude Code and log in once, so that `claude -p "hello"` answers in a terminal.
   Any backend Claude Code supports works (Claude subscription, Anthropic API key,
   Vertex AI or Bedrock).

3. Install talk-hyp:

   ```bash
   git clone https://github.com/aredenba-rh/talk-hyp.git
   cd talk-hyp && ./install.sh
   ```

   The installer creates a Python venv in `~/.local/share/dictate`, downloads the Piper
   voice (about 60 MB) and links the commands into `~/.local/bin`. Make sure
   `~/.local/bin` is on your `PATH`.

4. Run it in a project:

   ```bash
   cd ~/some/project
   talk-claude
   ```

   The first run downloads the Whisper `small.en` model (about 500 MB), so give it a
   minute. Pick **New conversation** in the menu, then press **Enter**, talk, and press
   **Enter** again.

## Your conversations

Started without a session option, `talk-claude` and `talk-hyp` first show your voice
conversations, pinned ones first, then the most recently active:

```
Voice conversations

▶   +  New conversation
    1 ★ Hype 2 gateway alert thread                   2h ago  hypershell-gitops
    2   Logging operator and Calico                yesterday  hypershell-gitops
    3   Planning a Yosemite camping trip              Dec 15  notes

↑↓/number select · Enter open · n new · p pin · a archive · v archived · r rename · d delete · q quit
```

| Key (in the menu) | What it does |
|---|---|
| **↑ ↓** or a number, then **Enter** | Continue that conversation; Claude reminds you in one sentence where you left off |
| **Enter** on the top row, or `n` | Start a new conversation |
| `p` | Pin or unpin |
| `a` | Archive (hidden from the list) or, in the archived view, unarchive |
| `v` | Show archived conversations, or go back |
| `r` | Rename |
| `d` | Delete, after a `y`: the list entry, the Claude Code transcript (`~/.claude/projects/<project>/<id>.jsonl`) and its sub-agent folder |
| `q`, **Esc** | Quit |

A new conversation joins the list once you have said something, with a short title that
Claude Haiku writes in the background from your first message (until then, its first
words). The list is `~/.local/share/dictate/conversations.json`.
`--new` starts a new conversation without the menu, as do `--session` and `--resume-last`,
so scripts keep working.

## Controls

| Key (in the talk terminal) | What it does |
|---|---|
| **Enter** | Start recording; **Enter** again sends |
| **Enter** while it speaks | Stop speaking and start recording |
| **Ctrl+\\** or `p` + Enter | Pause or resume speech mid-sentence |
| **Ctrl+C** | Cancel the current turn (does not quit; background tasks keep running) |
| `c3` + Enter | Copy on-screen block 3 to the clipboard (`c` alone copies the latest) |
| `t` + Enter | Type a message instead of speaking |
| `r` + Enter | Repeat the last answer |
| `a` + Enter | Show background tasks and their sub-agents' latest tool calls |
| `q` + Enter | Quit; prints a `claude --resume <id>` command to continue in text |

`talk-claude --resume-last` picks up the previous voice conversation without the menu.

### Background sub-agents

One `claude` process serves the whole conversation (stream-json input), so you can ask
Claude to send a sub-agent off on a long investigation and keep talking. While it works,
the prompt shows `(1 background task running · a = activity)`; its own commands stay off
the main screen. Follow them live from another terminal:

```bash
tail -f ~/.local/share/dictate/subagents.log
```

When a task finishes, the terminal rings, prints `🔔 Background task completed`, and
Claude reports the result out loud by itself. If you are recording at that moment, the
report waits until you send. Quitting while a task runs asks you to press `q` twice,
because quitting stops it.

### A pause hotkey that works from any window

`talk-pause` pauses or resumes the voice of the running session. Bind it to a key. On GNOME:

```bash
P=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/talk-pause/
gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "['$P']"
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$P name 'Pause Claude voice'
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$P command "$HOME/.local/bin/talk-pause"
gsettings set org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:$P binding 'Pause'
```

The first command replaces your list of custom shortcuts; if you already have some, add
`$P` to the existing list instead (`gsettings get ... custom-keybindings` shows it).
Or use Settings > Keyboard > Custom Shortcuts.

## Read-only and full access

By default `talk-claude` lets Claude read files and nothing else.

With `--full-access` (and always with `talk-hyp`), Claude can edit files, run commands,
push and open pull requests, like a normal Claude Code session started with
`--dangerously-skip-permissions`. Headless mode has no one to click permission prompts,
so this is the only way to let it act. The voice prompt tells it to repeat back anything
that might have been misheard, and to say out loud what it is about to do and wait for
your "yes" before anything irreversible or shared (pushes, PRs, deletions, changes to
live systems). These are instructions it follows, not hard blocks, so use full access in
projects where that is acceptable.

## Privacy

Your audio never leaves the machine: recording, transcription and speech all run
locally. The transcribed text goes to Claude through Claude Code, the same as typing it.

## Standing context

`~/.local/share/dictate/system-prompt.md` is added to every turn and re-read each time,
so edits take effect from the next question. Put things there that the agent should
always know: your project's vocabulary, how you like answers, facts it keeps getting
wrong. The agent may update it itself when you correct it. The installer starts it from
`system-prompt.example.md` (the HyperShell version); replace it with your own.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `TALK_RATE` | `0.9` | Speech speed (1.0 = normal). Writing a number to `~/.local/share/dictate/rate` changes it live |
| `DICTATE_MODEL` | `small.en` | Whisper model (`base.en` is faster, `medium.en` more accurate) |
| `TALK_VOICE` | `en_US-lessac-medium` | Piper voice ([list](https://rhasspy.github.io/piper-samples/)); run `install.sh` again after changing it |
| `TALK_VERTEX_PROJECT` | unset | Pin a Vertex AI project for every call, overriding `~/.claude/settings.json` |
| `TALK_VERTEX_REGION` | `global` | Vertex region, used with `TALK_VERTEX_PROJECT` |
| `TALK_GCP_CREDENTIALS` | unset | Service-account JSON for Vertex |
| `TALK_DATA_DIR` | `~/.local/share/dictate` | venv, voices, standing context, conversation list |
| `HYPERSHELL_GITOPS` | `~/Documents/GitHub/hypershell-gitops` | Where `talk-hyp` starts |
| `TALK_HYP_SESSION` | unset | Session for `talk-hyp` to fork, so it inherits that conversation's context |

Command-line options: `talk-claude --help`.

## Troubleshooting

- **"heard nothing"**: check the input device in your sound settings, and that
  `pw-record /tmp/t.wav` (Ctrl+C after a few seconds) followed by `pw-play /tmp/t.wav`
  plays your voice back.
- **An API error on the first answer** (for example "model not available" or a 403):
  `claude -p "hello"` fails the same way, so fix the Claude Code login or model access
  first. On Vertex, a project in `~/.claude/settings.json` that lacks the model is the
  usual cause; `TALK_VERTEX_PROJECT` overrides it.
- **`c1` does not copy**: copying uses `wl-copy`, which needs a Wayland session.
- **It talks too fast**: `echo 0.8 > ~/.local/share/dictate/rate` takes effect from the
  next sentence.

## Uninstall

```bash
rm ~/.local/bin/talk-claude ~/.local/bin/talk-hyp ~/.local/bin/talk-pause
rm -rf ~/.local/share/dictate   # venv, voice, standing context
```

The Whisper model is cached under `~/.cache/huggingface`.
