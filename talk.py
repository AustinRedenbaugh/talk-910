#!/usr/bin/env python3
"""Voice conversation: speak -> Whisper -> coding agent -> Piper -> speakers.

One agent process serves the conversation, so replies can stream as they are written.

With no session option it opens a menu of your voice conversations (pinned first, then
newest): arrows or a number + Enter continue one, n starts a new one, p pins, a archives,
v shows archived, r renames, d deletes (with its transcript), q quits. --new, --session and
--resume-last skip the menu.

Controls (in this terminal):
  Enter        start talking; Enter again to send
  Ctrl+Shift+V while listening: attach a paste (sent two lines below your words; Ctrl+U drops it)
  Enter        while the agent is speaking: stop it and talk
  c3 + Enter   copy block 3 to the clipboard (c alone = latest block)
  a + Enter    show recent tool activity
  t + Enter    type a message instead
  r + Enter    repeat the last answer
  q + Enter    quit
"""
import warnings; warnings.filterwarnings("ignore", category=DeprecationWarning)
import conversations
import argparse, atexit, json, os, queue, re, select, shlex, shutil, signal, subprocess, sys, tempfile, threading, time, wave
from codex_backend import AppServer, CodexError, DEFAULT_EFFORT, DEFAULT_MODEL
from urllib.parse import urlencode
from voice_channel import VoiceChannel

HOME = os.path.expanduser("~")
DIR = os.environ.get("TALK_DATA_DIR", os.path.join(HOME, ".local/share/dictate"))
VOICE = os.path.join(DIR, "voices", os.environ.get("TALK_VOICE", "en_US-lessac-medium") + ".onnx")
TMP = tempfile.mkdtemp(prefix="talk-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)
CODEX = os.environ.get("TALK_BACKEND") == "codex"
MAC = sys.platform == "darwin"
# Optional: pin the Vertex project/region/credentials used for every claude call, so a
# different project in ~/.bashrc or ~/.claude/settings.json is never inherited.
# Unset TALK_VERTEX_PROJECT = use whatever `claude` is already configured with.
VERTEX_PROJECT = os.environ.get("TALK_VERTEX_PROJECT", "")
VERTEX_REGION = os.environ.get("TALK_VERTEX_REGION", "global")
GCP_CREDENTIALS = os.environ.get("TALK_GCP_CREDENTIALS", "")

def vertex_env():
    if not VERTEX_PROJECT: return {}
    return {"CLAUDE_CODE_USE_VERTEX": "1", "ANTHROPIC_VERTEX_PROJECT_ID": VERTEX_PROJECT,
            "CLOUD_ML_REGION": VERTEX_REGION, "ANTHROPIC_VERTEX_REGION": VERTEX_REGION}

def child_env():
    env = dict(os.environ)
    env.update(vertex_env())
    if VERTEX_PROJECT: env["GOOGLE_CLOUD_PROJECT"] = VERTEX_PROJECT
    if GCP_CREDENTIALS and os.path.exists(GCP_CREDENTIALS): env["GOOGLE_APPLICATION_CREDENTIALS"] = GCP_CREDENTIALS
    return env

VOICE_BASE = """You are in a spoken voice conversation. The user hears your replies through \
text-to-speech and speaks to you; their words reach you through speech recognition, so expect \
small transcription errors and use the standing context to infer intended product names and identifiers. \
Explain plainly, one idea \
at a time, and check understanding now and then. Keep each spoken reply short, about two to five \
sentences, unless asked for more. Write for the ear: no markdown headings, tables or bullet lists, \
and no URLs in speech. Write numbers and identifiers in normal written form (107, PR #1492); the speech layer converts them for the ear. Spell out long IDs only if asked. \
When the user needs exact text to copy (a command, a path, a URL, a config snippet, a long ID), \
put it in a fenced code block. Fenced blocks are shown on screen, numbered, and never spoken; the \
user copies block N by typing cN. In speech, refer to it briefly, for example "the command is on \
screen as block two", and do not read its contents aloud. Put each separate command in its own block."""

READ_ONLY_RULES = """ You may read files to answer accurately, but do not modify anything."""

FULL_ACCESS_RULES = """ You have the same abilities as a normal Claude Code session: read and \
edit files, run shell commands, use git and gh, and open pull requests. Follow the repository's \
AGENTS.md rules as you would in any session. Because you are driven by voice: \
(1) If a spoken request is ambiguous or might be a mis-transcription, repeat back what you \
understood and ask before acting. \
(2) Before an action that is irreversible or touches shared state (git push, creating or merging \
a PR, terraform apply or destroy, bin/tf-apply, bin/teardown-cluster, oc or kubectl changes to a \
live cluster, deleting files or branches, sending messages), say in one sentence exactly what you \
will do and wait for the user to say yes. Local edits, reads, tests and commits on a branch need no confirmation. \
(3) Before a task that will take a while, say in one sentence what you are about to do; \
afterwards, give a short spoken summary and offer to read details from the screen. \
(4) For a long investigation, run a background sub-agent (Agent tool, run_in_background) so \
the conversation can go on meanwhile; the voice app shows it as running. When it finishes \
you are told and get a turn: say briefly what it found and offer details."""


C = {"dim": "\033[2m", "b": "\033[1m", "cy": "\033[36m", "gr": "\033[32m", "yl": "\033[33m", "r": "\033[0m"}
def say(color, msg, end="\n"): print(f"{C[color]}{msg}{C['r']}", end=end, flush=True)

# ---------- speech to text ----------
def load_stt(name):
    from faster_whisper import WhisperModel
    return WhisperModel(name, device="cpu", compute_type="int8")

PASTE_START, PASTE_END = b"\x1b[200~", b"\x1b[201~"

def show_paste(paste):
    """A short framed preview, so a long paste does not flood the terminal."""
    lines = paste.splitlines()
    say("dim", f"  ┌─ pasted {len(lines)} line{'s' if len(lines) != 1 else ''}, {len(paste)} chars")
    for l in lines[:3]: say("dim", f"  │ {l[:100]}")
    if len(lines) > 3: say("dim", f"  │ … {len(lines) - 3} more")
    say("dim", "  └─")

def _paste_text(b): return b.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n").strip("\n")

def record_command(wav):
    if MAC:
        device = os.environ.get("TALK_AUDIO_DEVICE", "default")
        return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "avfoundation",
                "-i", f":{device}", "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", "-y", wav]
    return ["pw-record", "--rate", "16000", "--channels", "1", wav]

def record_until_enter():
    """Record until Enter. Anything pasted meanwhile (Ctrl+Shift+V) is collected, not sent:
    bracketed paste keeps its newlines from counting as Enter. Ctrl+U drops the paste.
    Returns (wav, pasted_text)."""
    import termios, tty
    wav = os.path.join(TMP, "in.wav")
    if os.path.exists(wav): os.remove(wav)
    p = subprocess.Popen(record_command(wav), start_new_session=True)
    prompt = "● Listening… paste any time · Enter to send"
    say("yl", prompt, end="")
    t0 = time.time()
    fd = sys.stdin.fileno(); saved = termios.tcgetattr(fd)
    pastes, buf, cur = [], b"", None  # cur is the paste being received, None outside one
    try:
        tty.setcbreak(fd)  # keystrokes arrive at once, unechoed; Ctrl+C still works
        sys.stdout.write("\x1b[?2004h"); sys.stdout.flush()
        done = False
        while not done:
            chunk = os.read(fd, 65536)
            if not chunk: break
            buf += chunk
            got = False
            while buf and not done:
                if cur is not None:
                    i = buf.find(PASTE_END)
                    if i < 0:  # keep a possible partial end marker for the next read
                        keep = max(0, len(buf) - len(PASTE_END) + 1)
                        cur += buf[:keep]; buf = buf[keep:]; break
                    cur += buf[:i]; buf = buf[i + len(PASTE_END):]
                    pastes.append(cur); cur = None; got = True
                elif buf.startswith(PASTE_START):
                    cur = b""; buf = buf[len(PASTE_START):]
                elif PASTE_START.startswith(buf):
                    break  # partial start marker; wait for the rest
                elif buf in (b"\r", b"\n"):
                    buf = b""; done = True
                elif buf[:1] == b"\x15":
                    buf = buf[1:]
                    if pastes:
                        pastes = []; print("\r\033[K", end=""); say("dim", "  (paste cleared)")
                        say("yl", prompt, end="")
                elif len(buf) > 1 and buf[:1] != b"\x1b":
                    pastes.append(buf); buf = b""; got = True  # terminal without bracketed paste
                else:
                    buf = buf[1:]  # stray keystroke: ignore
            if got:
                print("\r\033[K", end="")
                show_paste(_paste_text(pastes[-1]))
                say("yl", prompt, end="")
    finally:
        sys.stdout.write("\x1b[?2004l"); sys.stdout.flush()
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        if p.poll() is None: p.send_signal(signal.SIGINT)
        try: p.wait(timeout=5)
        except subprocess.TimeoutExpired: p.kill(); p.wait()
    print(f"  ({time.time() - t0:.1f}s)")
    return wav, "\n\n".join(_paste_text(x) for x in pastes)

def transcribe(stt, wav):
    if not os.path.isfile(wav) or os.path.getsize(wav) <= 80:
        if MAC:
            say("yl", "No microphone audio. Check your input device and allow microphone access for your terminal in System Settings.")
        return ""
    segs, _ = stt.transcribe(wav, beam_size=5, vad_filter=True, language="en")
    return " ".join(s.text.strip() for s in segs).strip()

# ---------- text to speech ----------
class Speaker:
    """Background thread: synthesizes sentences with Piper and plays them in order."""
    def __init__(self, voice_path, rate):
        try: from piper_tts import PiperVoice
        except ImportError: from piper import PiperVoice
        try:
            try: from piper_tts import SynthesisConfig
            except ImportError: from piper import SynthesisConfig
            self.cfg = SynthesisConfig(length_scale=1.0 / rate)
        except Exception:
            self.cfg = None
        self.voice = PiperVoice.load(voice_path)
        self.q = queue.Queue(); self.proc = None; self.gen = 0; self.busy = threading.Event()
        self.paused = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def put(self, text):
        text = speakable(text)
        if text: self.busy.set(); self.q.put((self.gen, text))

    def stop(self):
        self.gen += 1
        while not self.q.empty():
            try: self.q.get_nowait()
            except queue.Empty: break
        if self.proc and self.proc.poll() is None:
            if self.paused.is_set(): self.proc.send_signal(signal.SIGCONT)
            self.proc.terminate()
        self.paused.clear(); self.busy.clear()

    def speaking(self): return self.busy.is_set() or not self.q.empty() or self.paused.is_set()

    def toggle_pause(self):
        """Freeze or resume playback mid-sentence (SIGSTOP/SIGCONT on pw-play)."""
        live = self.proc and self.proc.poll() is None
        if self.paused.is_set():
            self.paused.clear()
            if live: self.proc.send_signal(signal.SIGCONT)
            say("gr", "\r[resumed]" + " " * 30)
        else:
            self.paused.set()
            if live: self.proc.send_signal(signal.SIGSTOP)
            say("yl", "\r[paused — Ctrl+\\ or p+Enter to resume, Enter to talk]")

    def _apply_rate_file(self):
        try: r = float(open(RATE_FILE).read().strip())
        except (OSError, ValueError): return
        if self.cfg and r > 0: self.cfg.length_scale = 1.0 / r

    def _run(self):
        n = 0
        while True:
            gen, text = self.q.get()
            if gen != self.gen: continue
            n += 1; path = os.path.join(TMP, f"out{n % 4}.wav")
            self._apply_rate_file()
            with wave.open(path, "wb") as w:
                if self.cfg: self.voice.synthesize_wav(text, w, syn_config=self.cfg)
                else: self.voice.synthesize_wav(text, w)
            while self.paused.is_set() and gen == self.gen: time.sleep(0.05)
            if gen != self.gen: continue
            self.proc = subprocess.Popen(["afplay" if MAC else "pw-play", path], stderr=subprocess.DEVNULL,
                                         start_new_session=True); self.proc.wait()
            if self.q.empty(): self.busy.clear()

def speakable(t):
    t = re.sub(r"```.*?```", " (code shown on screen) ", t, flags=re.S)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"https?://\S+", "a link", t)
    t = re.sub(r"^\s*[#>|*-]+\s*", "", t, flags=re.M)
    t = re.sub(r"[*#|]", "", t)
    t = re.sub(r"(?<=\w)_(?=\w)", " ", t)
    if CODEX:
        t = re.sub(r"\b(CCS|ERP|MCP|SDLC|API|UI)\b", lambda m: " ".join(m.group(1)), t)
    t = t.replace("hyp0", "hype zero").replace("->", " to ").replace("→", " to ")
    t = re.sub(r"\bhypc-ibm-(\d+)", lambda m: "H Y P C I B M " + " ".join(m.group(1)), t)
    t = re.sub(r"\b(hypc-aws|hshell[sp])", lambda m: m.group(1).replace("-", " "), t)
    t = re.sub(r"\bspoke(\d)", r"spoke \1", t)
    t = re.sub(r"\bdr-gw-(\d)", r"D R gateway \1", t)
    t = re.sub(r"\b(PR|pull request) (\d\d)(\d\d)\b", r"\1 \2 \3", t)               # PR #1492 -> "14 92"
    t = re.sub(r"(?<![\d.])1(0\d)(?![\d.])", lambda m: "1 oh " + m.group(1)[1], t)  # 107 -> "1 oh 7"
    return re.sub(r"\s+", " ", t).strip()

SENT_END = re.compile(r"(.+?[.!?:;])(\s+|$)", re.S)
def split_sentences(buf):
    out = []
    while True:
        m = SENT_END.match(buf)
        if not m or (not m.group(2) and len(buf) == m.end()): break
        out.append(m.group(1)); buf = buf[m.end():]
    return out, buf

# ---------- streamed output: prose is printed and spoken, fenced blocks are boxed ----------
BLOCKS = []  # every fenced block shown this run; block N is BLOCKS[N-1]

def copy_block(n):
    if not BLOCKS: say("yl", "(no blocks yet)"); return
    if not 1 <= n <= len(BLOCKS): say("yl", f"(no block {n}; there are {len(BLOCKS)})"); return
    subprocess.run(["pbcopy" if MAC else "wl-copy"], input=BLOCKS[n - 1].encode(), check=True)
    say("gr", f"(block {n} copied)")

class Renderer:
    def __init__(self, speaker):
        self.spk = speaker; self.pending = ""; self.speech = ""
        self.at_line_start = True; self.code = None; self.lang = ""

    def feed(self, chunk):
        self.pending += chunk
        while self.pending:
            if self.code is not None:
                nl = self.pending.find("\n")
                if nl < 0: return
                line, self.pending = self.pending[:nl], self.pending[nl + 1:]
                if line.strip().startswith("```"): self._close()
                else: self.code.append(line)
                continue
            if self.at_line_start:
                head = self.pending.lstrip(" ")
                if head.startswith("```"):
                    nl = self.pending.find("\n")
                    if nl < 0: return
                    self.lang = head[3:head.find("\n")].strip()
                    self.pending = self.pending[nl + 1:]
                    self.flush_speech(); self.code = []
                    continue
                if "```".startswith(head) and "\n" not in self.pending: return
            nl = self.pending.find("\n")
            text = self.pending if nl < 0 else self.pending[:nl + 1]
            self.pending = self.pending[len(text):]
            self.at_line_start = text.endswith("\n")
            print(text, end="", flush=True); self._speak(text)

    def _speak(self, text):
        self.speech += text
        sents, self.speech = split_sentences(self.speech)
        for x in sents: self.spk.put(x)

    def flush_speech(self):
        if self.speech.strip(): self.spk.put(self.speech)
        self.speech = ""

    def _close(self):
        body = "\n".join(self.code); BLOCKS.append(body); n = len(BLOCKS)
        w = max([len(l) for l in self.code] + [40])
        tag = f" [{n}] {self.lang} " if self.lang else f" [{n}] "
        print(f"\n{C['dim']}┌─{tag}{'─' * max(2, min(w, 100) - len(tag))}  copy: c{n}{C['r']}")
        for l in self.code: print(f"{C['gr']}{l}{C['r']}")
        print(f"{C['dim']}└{'─' * min(w + 2, 102)}{C['r']}")
        self.code = None; self.lang = ""; self.at_line_start = True

    def finish(self):
        if self.code is not None:
            if self.pending and not self.pending.strip().startswith("```"):
                self.code.append(self.pending)
            self.pending = ""
            self._close()
        if self.pending: print(self.pending, end=""); self._speak(self.pending); self.pending = ""
        self.flush_speech()

# ---------- the LLM ----------
# Extra instructions, re-read on every turn so edits apply from the next question.
CONTEXT_FILE = os.path.join(DIR, "system-prompt.md")

def extra_context():
    try:
        with open(CONTEXT_FILE) as f: return "\n\n" + f.read().strip()
    except OSError: return ""
LAST_SESSION = os.path.join(DIR, "last-session")
RATE_FILE = os.path.join(DIR, "rate")
PID_FILE = os.path.join(DIR, "talk-910.pid") if CODEX else os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "talk-claude.pid")
SUBAGENT_LOG = os.path.join(DIR, "subagents.log")  # background sub-agents' tool calls

def tool_label(b):
    n, i = b.get("name"), b.get("input", {}) or {}
    detail = i.get("command") or i.get("file_path") or i.get("pattern") or i.get("description") or ""
    return f"{n}: {str(detail).splitlines()[0][:110] if detail else ''}"

class Muted:
    """Stands in for the Speaker when a turn should be printed but not spoken."""
    paused = threading.Event()
    def put(self, text): pass
    def stop(self): pass
    def speaking(self): return False
    def toggle_pause(self): pass

class Claude:
    """One `claude -p` process in stream-json mode for the whole conversation.

    Each message is written to its stdin, so a background sub-agent keeps running
    between turns, and when it finishes Claude starts a turn by itself to report.
    A reader thread queues the events; the main thread renders them in pump(), so
    nothing is printed or spoken while the user is recording. Sub-agent events are
    kept off the screen: they go to the activity list (`a`) and SUBAGENT_LOG."""

    def __init__(self, a):
        self.a = a; self.sid = a.session; self.fork = a.fork
        self.p = None; self.prompt = None; self.events = queue.Queue()
        self.sent = self.answered = 0      # our messages, and results that answered them
        self.tasks = {}                    # running background task_id -> description
        self.activity = []                 # recent sub-agent tool calls, for `a`
        self.turn = None                   # rendering state of the turn on screen
        self.interrupted = False; self.last = ""
        self.isid = None if a.fork else a.session  # this conversation's id in the index
        self.first = ""                    # first real message sent: the title comes from it

    # ----- process -----
    def _system_prompt(self):
        rules = FULL_ACCESS_RULES if self.a.full_access else READ_ONLY_RULES
        return VOICE_BASE + rules + extra_context()

    def _start(self):
        cmd = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages", "--replay-user-messages",
               "--append-system-prompt", self.prompt]
        if self.a.full_access:
            # Same posture as an interactive session started with --dangerously-skip-permissions:
            # headless mode has no one to answer permission prompts.
            cmd += ["--dangerously-skip-permissions"]
        else:
            cmd += ["--allowedTools", "Read", "Grep", "Glob",
                    "--disallowedTools", "Edit", "Write", "NotebookEdit", "Bash"]
        if self.a.model: cmd += ["--model", self.a.model]
        # If TALK_VERTEX_PROJECT is set, pin it so settings.json can't override it.
        if VERTEX_PROJECT: cmd += ["--settings", json.dumps({"env": vertex_env()})]
        if self.sid:
            cmd += ["--resume", self.sid]
            if self.fork: cmd += ["--fork-session"]; self.fork = False
        self.stderr = open(os.path.join(TMP, "claude-stderr.log"), "w")
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr,
                                  text=True, cwd=self.a.cwd, bufsize=1, env=child_env(),
                                  start_new_session=True)  # terminal Ctrl+\ is for pause, not for claude
        threading.Thread(target=self._read, args=(self.p,), daemon=True).start()

    def _read(self, p):
        for line in p.stdout:
            try: self.events.put(json.loads(line))
            except json.JSONDecodeError: pass
        self.events.put({"type": "_exit", "proc": p})

    def _write(self, obj):
        self.p.stdin.write(json.dumps(obj) + "\n"); self.p.stdin.flush()

    def _ensure(self):
        """Start claude, or restart it to pick up an edited system-prompt.md (never while a
        background task runs: restarting would kill it)."""
        prompt = self._system_prompt()
        if self.p and self.p.poll() is None:
            if prompt == self.prompt or self.tasks: return
            say("dim", "  (standing context changed; restarting claude to load it)")
            self.close()
        self.prompt = prompt; self._start()

    def close(self, wait=10):
        """End claude. With stdin closed it waits for background tasks, so on quit
        (wait=0) it is terminated instead."""
        if not self.p: return
        try: self.p.stdin.close()
        except OSError: pass
        try: self.p.wait(timeout=wait)
        except subprocess.TimeoutExpired: self.p.terminate()
        self.p = None; self.tasks = {}

    # ----- conversation -----
    def ask(self, text, speaker):
        """Send a message and render events until Claude has answered it."""
        self._ensure()
        if not self.first and text != self.a.greet: self.first = conversations.real_text(text)
        try: self._write({"type": "user", "message": {"role": "user", "content": text}})
        except (BrokenPipeError, OSError):
            self.p = None; self._ensure()
            self._write({"type": "user", "message": {"role": "user", "content": text}})
        self.sent += 1; self.last = ""
        try:
            while self.answered < self.sent:
                self.pump(speaker, timeout=0.1)
        except KeyboardInterrupt:
            speaker.stop(); self.cancel()
        return self.last

    def cancel(self):
        """Ctrl+C: stop this turn only. Background sub-agents keep running."""
        self.interrupted = True
        try: self._write({"type": "control_request", "request_id": f"int{time.time()}",
                          "request": {"subtype": "interrupt"}})
        except OSError: pass
        deadline = time.time() + 10
        while self.answered < self.sent and time.time() < deadline:
            self.pump(Muted(), timeout=0.1)
        if self.answered < self.sent:  # claude did not stop: end it, resume next time
            self.p.kill(); self.p = None; self.tasks = {}; self.answered = self.sent
        say("yl", "\n[turn cancelled with Ctrl+C]")

    def pump(self, speaker, timeout=0.0):
        """Handle queued events. Returns True if anything was printed."""
        printed = False
        try: ev = self.events.get(timeout=timeout) if timeout else self.events.get_nowait()
        except queue.Empty: return False
        while True:
            printed |= self._handle(ev, speaker)
            try: ev = self.events.get_nowait()
            except queue.Empty: return printed

    def mute_turn(self):
        """The user started talking over a sub-agent report: keep printing it, stop speaking it."""
        if self.turn: self.turn["r"].spk = Muted()

    def _begin_turn(self, speaker, ours):
        """ours: answers a message we sent (it starts at its echo); otherwise Claude
        speaks up by itself, after a background task finished."""
        if ours: say("cy", "Claude: ", end="")
        else: print("\r\033[K", end=""); say("cy", "Claude (after the background task): ", end="")
        self.turn = {"ours": ours, "r": Renderer(speaker), "full": [], "delta": False,
                     "first_block": len(BLOCKS)}

    def _end_turn(self):
        t, self.turn = self.turn, None
        if not t: return
        t["r"].finish(); print()
        if len(BLOCKS) > t["first_block"]:
            ns = ", ".join(f"c{i}" for i in range(t["first_block"] + 1, len(BLOCKS) + 1))
            say("dim", f"(copy a block by typing {ns} at the prompt)")
        if t["ours"] or t["full"]: self.last = "".join(t["full"])

    def _out(self, speaker):
        """Render state for main-agent output. Our turns open at their echo, so output
        with no turn open is Claude reporting by itself."""
        if self.turn is None: self._begin_turn(speaker, ours=False)
        return self.turn

    def _handle(self, ev, speaker):
        t, st = ev.get("type"), ev.get("subtype")
        if ev.get("session_id"): self.sid = ev["session_id"]
        if t == "_exit":
            if ev["proc"] is not self.p: return False
            self.p = None; self.tasks = {}
            if self.answered < self.sent:
                self.answered = self.sent
                if self.turn: self._end_turn()
                self.stderr.flush()
                try: err = open(self.stderr.name).read()[-800:]
                except OSError: err = ""
                say("yl", "[claude exited] " + err)
                speaker.put("Sorry, claude stopped. The error is on screen.")
            return True
        if t == "system":
            return self._system_event(ev, st, speaker)
        if ev.get("parent_tool_use_id"):  # a sub-agent's own messages: log, do not show
            self._log_subagent(ev); return False
        if t == "user":
            if ev.get("isReplay"):  # claude took our message: its answer follows
                if self.turn and not self.turn["ours"]: self._end_turn()
                if not self.turn: self._begin_turn(speaker, ours=True)
            return False
        if t == "stream_event":
            e = ev.get("event", {}); d = e.get("delta", {})
            if e.get("type") == "message_start" and self.turn: self.turn["delta"] = False
            if d.get("type") == "text_delta":
                turn = self._out(speaker); turn["delta"] = True
                turn["full"].append(d.get("text", "")); turn["r"].feed(d.get("text", ""))
                return True
            return False
        if t == "assistant":
            printed = False
            for b in ev.get("message", {}).get("content", []):
                if b.get("type") == "text" and not (self.turn and self.turn["delta"]):
                    turn = self._out(speaker); turn["full"].append(b["text"]); turn["r"].feed(b["text"] + "\n")
                    printed = True
                elif b.get("type") == "tool_use":
                    turn = self._out(speaker); turn["r"].finish()
                    say("dim", f"\n  [{tool_label(b)}]", end=""); printed = True
            return printed
        if t == "result":
            ours = bool(self.turn and self.turn["ours"])
            if self.turn: self._end_turn()
            if ours: self.answered = min(self.sent, self.answered + 1)
            self._save()
            if ev.get("is_error"):
                if self.interrupted: self.interrupted = False
                else:
                    speaker.stop(); speaker.put("Sorry, the request failed. The error is on screen.")
                    say("yl", f"[error] {str(ev.get('result') or st)[:600]}")
            return True
        return False

    def _system_event(self, ev, st, speaker):
        if st == "task_started" and ev.get("is_backgrounded") and not ev.get("owned_by_subagent"):
            self.tasks[ev["task_id"]] = (ev.get("description") or "background task", time.time())
            if self.turn: self.turn["r"].finish()
            say("dim", f"\n  ⧗ running in the background: {ev.get('description', '')}  (a + Enter shows its activity)")
            return True
        if st == "task_notification" and ev.get("task_id") in self.tasks:
            desc, t0 = self.tasks.pop(ev["task_id"])
            status = ev.get("status", "finished")
            if self.turn: self.turn["r"].finish(); print()
            else: print("\r\033[K", end="")
            say("gr", f"\a🔔 Background task {status} after {fmt_secs(time.time() - t0)}: {desc}")
            return True
        if st == "background_tasks_changed":  # authoritative list; keeps start times we know
            live = {x["task_id"]: x.get("description") or "background task" for x in ev.get("tasks", [])}
            self.tasks = {k: self.tasks.get(k, (v, time.time())) for k, v in live.items()}
        return False

    def _log_subagent(self, ev):
        if ev.get("type") != "assistant": return
        who = ev.get("task_description") or ev.get("subagent_type") or "sub-agent"
        for b in ev.get("message", {}).get("content", []):
            if b.get("type") != "tool_use": continue
            line = f"{time.strftime('%H:%M:%S')} [{who}] {tool_label(b)}"
            self.activity = (self.activity + [line])[-200:]
            try:
                with open(SUBAGENT_LOG, "a") as f: f.write(line + "\n")
            except OSError: pass

    def show_activity(self):
        if not self.tasks and not self.activity: say("dim", "(no background tasks this session)"); return
        for desc, t0 in self.tasks.values(): say("yl", f"  ⧗ running {fmt_secs(time.time() - t0)}: {desc}")
        for line in self.activity[-15:]: say("dim", "  " + line)
        say("dim", f"  (follow live in another terminal: tail -f {SUBAGENT_LOG})")

    def status(self):
        n = len(self.tasks)
        return f" ({n} background task{'s' if n != 1 else ''} running · a = activity)" if n else ""

    def _save(self):
        if not self.sid: return
        with open(LAST_SESSION, "w") as f: f.write(f"{self.sid}\n{self.a.cwd}\n")
        # A new conversation enters the list once the user has said something real.
        if not (self.isid or self.first): return
        try:
            e = conversations.touch(self.sid, self.a.cwd, old=self.isid); self.isid = self.sid
            if not e["title"] and self.first: conversations.title_async(self.sid, self.first, child_env(), title_args())
        except OSError as err: say("dim", f"  (could not update the conversation list: {err})")

def title_args():
    return ["--settings", json.dumps({"env": vertex_env()})] if VERTEX_PROJECT else []

def fmt_secs(s):
    s = int(s); return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


class CodexVoice:
    """Keep a Codex thread and stream its assistant messages through the voice renderer."""

    def __init__(self, args):
        self.a = args
        self.sid = args.session
        self.fork = args.fork
        self.server = None
        self.prompt = None
        self.last = ""
        self.activity = []
        self.failed = False

    def _ensure(self):
        mode = (" You can edit within the workspace. Use the normal Codex approvals for actions "
                "outside its sandbox." if self.a.full_access else READ_ONLY_RULES)
        prompt = VOICE_BASE + mode + extra_context()
        if self.server and prompt == self.prompt:
            return
        self.close()
        self.server = AppServer(self.a.cwd, self.a.model, self.a.effort)
        params = {"cwd": self.a.cwd, "model": self.a.model, "modelProvider": "openai",
                  "sandbox": "workspace-write" if self.a.full_access else "read-only",
                  "approvalPolicy": "on-request" if self.a.full_access else "never",
                  "developerInstructions": prompt}
        method = "thread/start"
        if self.sid:
            params.update(threadId=self.sid, excludeTurns=True)
            method = "thread/fork" if self.fork else "thread/resume"
        reply = self.server.request(method, params)
        if reply.get("modelProvider") != "openai" or reply.get("model") != self.a.model:
            raise CodexError("Codex did not accept the requested model and provider.")
        self.sid = reply["thread"]["id"]
        self.fork = False
        self.prompt = prompt

    def ask(self, text, speaker):
        self.last = ""
        self.failed = False
        turn_id = None
        renderer = Renderer(speaker)
        streamed = set()
        parts = []
        first_block = len(BLOCKS)
        try:
            self._ensure()
            reply = self.server.request("turn/start", {
                "threadId": self.sid, "model": self.a.model, "effort": self.a.effort,
                "input": [{"type": "text", "text": text, "text_elements": []}],
            })
            turn_id = reply["turn"]["id"]
            self._save(text)
            say("cy", "Codex: ", end="")
            while True:
                message = self.server.event()
                method, params = message.get("method"), message.get("params", {})
                if "id" in message:
                    self.server.answer_request(message)
                    continue
                if params.get("threadId") != self.sid:
                    continue
                if method == "item/started" and params.get("turnId") == turn_id:
                    item = params.get("item", {})
                    if item.get("type") in ("commandExecution", "fileChange", "mcpToolCall", "collabAgentToolCall"):
                        label = item.get("tool") or {"commandExecution": "Running a command", "fileChange": "Editing files"}.get(item["type"], "Agent task")
                        self.activity = (self.activity + [label])[-15:]
                        renderer.finish()
                        say("dim", f"\n  [{label}]")
                elif method == "item/agentMessage/delta" and params.get("turnId") == turn_id:
                    streamed.add(params["itemId"])
                    parts.append(params["delta"])
                    renderer.feed(params["delta"])
                elif method == "item/completed" and params.get("turnId") == turn_id:
                    item = params.get("item", {})
                    if item.get("type") == "agentMessage" and item["id"] not in streamed:
                        parts.append(item["text"])
                        renderer.feed(item["text"])
                elif method == "turn/completed" and params["turn"]["id"] == turn_id:
                    if params["turn"]["status"] == "failed":
                        raise CodexError((params["turn"].get("error") or {}).get("message", "The turn failed."))
                    break
        except KeyboardInterrupt:
            speaker.stop()
            if self.server and turn_id:
                try: self.server.request("turn/interrupt", {"threadId": self.sid, "turnId": turn_id})
                except CodexError: self.close()
            else:
                self.close()
            renderer.spk = Muted()
            say("yl", "\n[turn interrupted]")
        except (OSError, CodexError) as exc:
            self.failed = True
            speaker.stop()
            renderer.spk = Muted()
            say("yl", f"\n[Codex] {exc}")
            self.close()
        finally:
            renderer.finish()
            print()
        if len(BLOCKS) > first_block:
            names = ", ".join(f"c{i}" for i in range(first_block + 1, len(BLOCKS) + 1))
            say("dim", f"(copy a block by typing {names} at the prompt)")
        self.last = "".join(parts)
        return self.last

    def _save(self, text):
        try:
            with open(LAST_SESSION, "w") as f: f.write(f"{self.sid}\n{self.a.cwd}\n")
            real = conversations.real_text(text)
            if real and text != self.a.greet:
                entry = conversations.touch(self.sid, self.a.cwd)
                if not entry["title"]:
                    conversations.set_title(self.sid, conversations.fallback_title(real), only_if="")
        except OSError as exc:
            say("dim", f"(could not save this conversation in the menu: {exc})")

    def close(self):
        if self.server:
            self.server.close()
            self.server = None

    def show_activity(self):
        for label in self.activity or ["No tool activity yet."]:
            say("dim", f"  {label}")

    def mute_turn(self):
        pass


def desktop_pairing_prompt(session):
    return (
        f"Start my talk-910 voice conversation, using MCP server talk_910_voice and session {session}. "
        f"Read my standing context from {CONTEXT_FILE} before we start and re-read it when I ask you to remember something. "
        "This is my local push-to-talk terminal. The text returned by its listen tool is my dictated or typed message. "
        "Keep the normal Codex abilities, plugins, workspace instructions and approvals of this Desktop chat. "
        "Use your own built-in Browser or Computer Use plugin when I request it, and follow its normal approval flow. "
        "Give short replies in plain language. Use commentary for progress in the chat and call speak with the "
        "same answer to display and read it on my voice terminal. Use fenced blocks for exact commands and URLs. "
        "Call speak once to say hello, then listen. After each message, do the requested work, "
        "speak the result or ask me any question you need answered, and call listen again. "
        "When listen returns waiting, listen again without a spoken update. If it returns closed, end this voice "
        "conversation and let me continue normally in the chat. Do not treat a voice transcript as an answer to a "
        "separate native approval or permission prompt."
    )


class DesktopVoice:
    """Let a regular Codex Desktop chat own the model, tools, history and approvals."""

    def __init__(self, args):
        self.a = args
        self.channel = VoiceChannel(DIR)
        self.sid = None
        self.turn = None
        self.failed = False
        self.last = ""
        self.reported_connection = False

    def launch(self):
        prompt = desktop_pairing_prompt(self.channel.session)
        BLOCKS.append(prompt)
        say("dim", f"Copy the pairing prompt with c{len(BLOCKS)} if needed.")
        if self.a.attach:
            say("gr", "Paste the pairing prompt into your existing Codex Desktop chat and send it.")
        else:
            url = "codex://threads/new?" + urlencode({"path": self.a.cwd, "prompt": prompt})
            # A documented deep link opens a draft in the official app. The user sends it.
            if sys.platform == "darwin":
                subprocess.run(["open", url], check=True)
            else:
                print(url, flush=True)
            say("gr", "Send the prepared prompt in Codex Desktop once, then return here and talk.")
        say("dim", f"Use {self.a.model} with {self.a.effort} effort in the Desktop model picker.")

    def ask(self, text, speaker):
        self.channel.messages.put(text)
        if not self.channel.connected.is_set():
            say("dim", "Message queued. Send the pairing prompt in Codex Desktop to connect.")

    def pump(self, speaker):
        printed = False
        if self.channel.connected.is_set() and not self.reported_connection:
            say("gr", "\nCodex Desktop connected.")
            self.reported_connection = True
            printed = True
        while True:
            try:
                text = self.channel.replies.get_nowait()
            except queue.Empty:
                return printed
            self.last = text
            say("cy", "\nCodex: ", end="")
            renderer = Renderer(speaker)
            renderer.feed(text)
            renderer.finish()
            print()
            printed = True

    def status(self):
        return " (Desktop connected)" if self.channel.connected.is_set() else " (waiting for Desktop)"

    def mute_turn(self):
        pass

    def show_activity(self):
        say("dim", "Open the paired Codex Desktop chat to see live tool activity and approvals.")

    def close(self):
        self.channel.close()

# ---------- main loop ----------
def read_input():
    """One line, plus any lines already waiting: a multi-line paste becomes one message."""
    first = sys.stdin.readline()
    if not first: return None
    lines = [first.rstrip("\n")]
    while stdin_ready(0.05):
        line = sys.stdin.readline()
        if not line: break
        lines.append(line.rstrip("\n"))
    return "\n".join(lines).strip()

def stdin_ready(timeout):
    r, _, _ = select.select([sys.stdin], [], [], timeout); return bool(r)

def wait_input(llm, spk):
    """Wait for a line at the prompt, rendering whatever Claude says meanwhile (it reports
    by itself when a background task finishes). Enter while it speaks stops the speech."""
    shown = None
    while True:
        want = "speaking" if spk.speaking() else "prompt"
        if want != shown:
            print("\r\033[K", end="")
            if want == "speaking": say("dim", "(speaking — p+Enter to pause, Enter to interrupt)", end="")
            else: say("b", ("▶ Type a message: " if llm.a.text else
                            f"▶ Enter to talk{llm.status() if hasattr(llm, 'status') else ''}: "), end="")
            shown = want
        if stdin_ready(0.1):
            cmd = read_input()
            if cmd is None: return "q"
            if cmd.lower() == "p" and spk.speaking(): spk.toggle_pause(); shown = None; continue
            if spk.speaking():
                spk.stop(); llm.mute_turn(); time.sleep(0.15)
            return cmd
        if hasattr(llm, "pump") and llm.pump(spk) and llm.turn is None: shown = None

RESUME_GREET = "I'm back on voice. In one sentence, remind me where we left off."

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="conversation ID to resume (default: start fresh)")
    ap.add_argument("--fork", action="store_true", help="branch off the session instead of appending to it")
    ap.add_argument("--cwd", default=os.getcwd(), help="project directory (must match the session's)")
    ap.add_argument("--model", default=DEFAULT_MODEL if CODEX else None, help="model override")
    if CODEX:
        ap.add_argument("--effort", choices=("low", "medium", "high", "xhigh"), default=DEFAULT_EFFORT,
                        help=f"Codex reasoning effort (default: {DEFAULT_EFFORT})")
        ap.add_argument("--terminal", action="store_true", help="use the stand-alone Codex backend instead of a Desktop chat")
        ap.add_argument("--attach", action="store_true", help="pair the voice terminal with an existing Codex Desktop chat")
    ap.add_argument("--text", action="store_true", help="use the keyboard without microphone or speech")
    ap.add_argument("--stt", default=os.environ.get("DICTATE_MODEL", "small.en"), help="Whisper model")
    ap.add_argument("--rate", type=float, default=float(os.environ.get("TALK_RATE", "0.9")), help="speech speed (1.0 = normal)")
    ap.add_argument("--greet", default="", help="first message to send automatically")
    ap.add_argument("--full-access", action="store_true",
                    help="allow workspace edits and commands" if CODEX else "let Claude edit files, run commands and open PRs without prompts")
    ap.add_argument("--resume-last", action="store_true", help="continue the previous voice session")
    ap.add_argument("--new", action="store_true", help="start a new conversation without showing the menu")
    a = ap.parse_args()
    desktop = CODEX and not a.terminal
    if desktop and (a.resume_last or a.session or a.fork):
        ap.error("Use --attach to continue a Desktop chat, or --terminal with these session options.")
    if desktop and not sys.stdin.isatty():
        ap.error("Desktop voice pairing needs an interactive terminal. Use --terminal for piped text.")
    if CODEX and a.terminal and a.attach:
        ap.error("--attach is for Desktop chats")
    title = ""
    if a.resume_last:
        if not os.path.exists(LAST_SESSION): sys.exit("no previous voice session saved")
        with open(LAST_SESSION) as previous:
            sid, cwd = previous.read().split("\n")[:2]
        a.session, a.cwd, a.fork, a.greet = sid, cwd, False, a.greet and RESUME_GREET
    elif not desktop and not (a.session or a.new) and sys.stdin.isatty():
        # No session asked for: pick one from the menu, before the slow model loading.
        if not CODEX:
            try: conversations.seed(LAST_SESSION)
            except OSError: pass
        choice = conversations.menu(index_only=CODEX)
        if not choice: return
        if choice[0] == "open":
            e = choice[1]; title = e.get("title", "")
            if not os.path.isdir(e["cwd"]): sys.exit(f"the project folder of that conversation is gone: {e['cwd']}")
            a.session, a.cwd, a.fork, a.greet = e["sid"], e["cwd"], False, RESUME_GREET

    a.cwd = os.path.abspath(os.path.expanduser(a.cwd))
    if not os.path.isdir(a.cwd): ap.error(f"project folder not found: {a.cwd}")
    if a.fork and not a.session: ap.error("--fork needs --session")
    if not sys.stdin.isatty(): a.text = True

    if a.text:
        stt, spk = None, Muted()
    else:
        say("dim", f"Loading Whisper ({a.stt}) and Piper voice…")
        stt, spk = load_stt(a.stt), Speaker(VOICE, a.rate)
    llm = DesktopVoice(a) if desktop else CodexVoice(a) if CODEX else Claude(a)
    close = llm.close if CODEX else lambda: llm.close(wait=0)
    atexit.register(close)
    # Ctrl+\ pauses/resumes speech at any moment, even while Claude is still answering.
    signal.signal(signal.SIGQUIT, lambda *_: spk.toggle_pause())
    # SIGUSR1 does the same, so a desktop hotkey (talk-pause) works from any window.
    signal.signal(signal.SIGUSR1, lambda *_: spk.toggle_pause())
    if not a.text:
        with open(PID_FILE, "w") as f: f.write(str(os.getpid()))
        atexit.register(clear_pid)
    if desktop: say("dim", "Voice terminal paired with an official Codex Desktop chat")
    elif CODEX: say("dim", f"Codex via ChatGPT · {a.model} · {a.effort} reasoning")
    else: say("dim", f"Vertex: {VERTEX_PROJECT} · {VERTEX_REGION}" if VERTEX_PROJECT else "Model backend: claude's own config")
    if desktop: say("dim", "Manage model, approvals and work in Codex Desktop. The voice terminal handles audio.")
    elif a.full_access: say("dim", "Workspace editing enabled. Ctrl+C cancels a turn." if CODEX else "FULL ACCESS: Claude can edit files, run commands, push and open PRs. Ctrl+C cancels a turn.")
    else: say("dim", "Read-only mode (add --full-access to allow changes).")
    if title: say("b", f"Continuing: {title}")
    say("gr", f"Ready. Session: {a.session or 'new'}{' (forked)' if a.fork else ''} · cwd {a.cwd}")
    say("dim", "Enter = talk · Ctrl+\\ or p = pause/resume speech · Enter while speaking = interrupt · Ctrl+C = cancel a turn · cN = copy block N · a = tool activity · t = type · r = repeat · q = quit\n")
    if desktop: llm.launch()
    if a.greet: llm.ask(a.greet, spk)
    quitting = False

    while True:
        cmd = wait_input(llm, spk)
        if cmd.lower() in ("q", "quit", "exit"):
            if not CODEX and llm.tasks and not quitting:
                say("yl", f"({len(llm.tasks)} background task(s) still running; quitting stops them. q again to quit.)")
                quitting = True; continue
            break
        quitting = False
        if cmd.lower() == "r": spk.put(llm.last); continue
        if cmd.lower() == "a": llm.show_activity(); continue
        if cmd.lower() == "p":
            if spk.paused.is_set(): spk.toggle_pause()
            else: say("dim", "(nothing is playing — p pauses only while Claude is speaking)")
            continue
        if re.fullmatch(r"[cC]\d*", cmd): copy_block(int(cmd[1:]) if cmd[1:] else len(BLOCKS)); continue
        if cmd.lower() == "t":
            say("b", "You (type): ", end=""); text = read_input()
        elif cmd:
            text = cmd  # typed straight at the prompt
        elif a.text:
            continue
        else:
            wav, paste = record_until_enter()
            text = transcribe(stt, wav)
            if paste:
                say("gr", f"You: {text or '(no speech)'}"); show_paste(paste)
                llm.ask(f"{text}\n\n{paste}" if text else paste, spk); continue
        if not text: say("yl", "(heard nothing — try again)"); continue
        say("gr", f"You: {text}")
        llm.ask(text, spk)

    spk.stop(); close()
    if llm.sid:
        resume = f"codex resume {llm.sid}" if CODEX else f"claude --resume {llm.sid}"
        say("dim", f"Resume in text with: cd {shlex.quote(a.cwd)} && {resume}")
    return int(CODEX and llm.failed)


def clear_pid():
    try:
        with open(PID_FILE) as f:
            if f.read() != str(os.getpid()): return
        os.remove(PID_FILE)
    except OSError:
        pass

if __name__ == "__main__":
    try: sys.exit(main())
    except KeyboardInterrupt: print()
