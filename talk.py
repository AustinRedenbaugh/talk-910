#!/usr/bin/env python3
"""Voice conversation with Claude Code: speak -> Whisper -> claude -p -> Piper -> speakers.

Controls (in this terminal):
  Enter        start talking; Enter again to send
  Ctrl+Shift+V while listening: attach a paste (sent two lines below your words; Ctrl+U drops it)
  Enter        while Claude is speaking: stop it and talk
  c3 + Enter   copy block 3 to the clipboard (c alone = latest block)
  t + Enter    type a message instead
  r + Enter    repeat the last answer
  q + Enter    quit
"""
import warnings; warnings.filterwarnings("ignore", category=DeprecationWarning)
import argparse, json, os, queue, re, select, signal, subprocess, sys, tempfile, threading, time, wave

HOME = os.path.expanduser("~")
DIR = os.environ.get("TALK_DATA_DIR", os.path.join(HOME, ".local/share/dictate"))
VOICE = os.path.join(DIR, "voices", os.environ.get("TALK_VOICE", "en_US-lessac-medium") + ".onnx")
TMP = tempfile.mkdtemp(prefix="talk-")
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
small transcription errors and infer the intended words (for example "hype zero" means hyp0, \
"one oh seven" means hypc-ibm-107). The user is learning, so teach: explain plainly, one idea \
at a time, and check understanding now and then. Keep each spoken reply short, about two to five \
sentences, unless asked for more. Write for the ear: no markdown headings, tables or bullet lists, \
and no URLs in speech. Write numbers and identifiers in normal written form (107, hyp0, PR #1492); the speech layer converts them for the ear. Spell out long IDs only if asked. \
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
afterwards, give a short spoken summary and offer to read details from the screen."""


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

def record_until_enter():
    """Record until Enter. Anything pasted meanwhile (Ctrl+Shift+V) is collected, not sent:
    bracketed paste keeps its newlines from counting as Enter. Ctrl+U drops the paste.
    Returns (wav, pasted_text)."""
    import termios, tty
    wav = os.path.join(TMP, "in.wav")
    if os.path.exists(wav): os.remove(wav)
    p = subprocess.Popen(["pw-record", "--rate", "16000", "--channels", "1", wav], start_new_session=True,
                         stderr=subprocess.DEVNULL)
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
        p.send_signal(signal.SIGINT); p.wait(timeout=5)
    print(f"  ({time.time() - t0:.1f}s)")
    return wav, "\n\n".join(_paste_text(x) for x in pastes)

def transcribe(stt, wav):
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
            self.proc = subprocess.Popen(["pw-play", path], stderr=subprocess.DEVNULL,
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
    subprocess.run(["wl-copy"], input=BLOCKS[n - 1].encode())
    say("gr", f"(block {n} copied — paste with Ctrl+Shift+V)")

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
        if self.code is not None: self._close()
        if self.pending: print(self.pending, end=""); self._speak(self.pending); self.pending = ""
        self.flush_speech()

# ---------- the LLM ----------
# Extra instructions, re-read on every turn so edits apply from the next question.
CONTEXT_FILE = os.path.join(DIR, "system-prompt.md")

def extra_context():
    try: return "\n\n" + open(CONTEXT_FILE).read().strip()
    except OSError: return ""
LAST_SESSION = os.path.join(DIR, "last-session")
RATE_FILE = os.path.join(DIR, "rate")
PID_FILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "talk-claude.pid")

def tool_label(b):
    n, i = b.get("name"), b.get("input", {}) or {}
    detail = i.get("command") or i.get("file_path") or i.get("pattern") or i.get("description") or ""
    return f"{n}: {str(detail).splitlines()[0][:110] if detail else ''}"
class Claude:
    def __init__(self, a):
        self.a = a; self.sid = a.session; self.forked = not a.fork

    def ask(self, text, speaker):
        cmd = ["claude", "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if self.a.full_access:
            # Same posture as an interactive session started with --dangerously-skip-permissions:
            # headless mode has no one to answer permission prompts.
            cmd += ["--append-system-prompt", VOICE_BASE + FULL_ACCESS_RULES + extra_context(),
                    "--dangerously-skip-permissions"]
        else:
            cmd += ["--append-system-prompt", VOICE_BASE + READ_ONLY_RULES + extra_context(),
                    "--allowedTools", "Read", "Grep", "Glob",
                    "--disallowedTools", "Edit", "Write", "NotebookEdit", "Bash"]
        if self.a.model: cmd += ["--model", self.a.model]
        # If TALK_VERTEX_PROJECT is set, pin it so settings.json can't override it.
        if VERTEX_PROJECT: cmd += ["--settings", json.dumps({"env": vertex_env()})]
        if self.sid:
            cmd += ["--resume", self.sid]
            if not self.forked: cmd += ["--fork-session"]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, cwd=self.a.cwd, bufsize=1, env=child_env(),
                             start_new_session=True)  # terminal Ctrl+\ is for pause, not for claude
        p.stdin.write(text); p.stdin.close()
        full, buf, got_delta = [], "", False
        say("cy", "Claude: ", end="")
        try:
            self._stream(p, speaker, full)
        except KeyboardInterrupt:
            p.terminate(); speaker.stop()
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill()
            say("yl", "\n[turn cancelled with Ctrl+C]")
        self._save()
        self.forked = True
        return "".join(full)

    def _save(self):
        if self.sid:
            with open(LAST_SESSION, "w") as f: f.write(f"{self.sid}\n{self.a.cwd}\n")

    def _stream(self, p, speaker, full):
        r, got_delta, first_block = Renderer(speaker), False, len(BLOCKS)
        for line in p.stdout:
            try: ev = json.loads(line)
            except json.JSONDecodeError: continue
            t = ev.get("type")
            if ev.get("session_id"): self.sid = ev["session_id"]
            if t == "stream_event":
                e = ev.get("event", {})
                if e.get("type") == "message_start": got_delta = False
                d = e.get("delta", {})
                if d.get("type") == "text_delta":
                    got_delta = True; chunk = d.get("text", "")
                    full.append(chunk); r.feed(chunk)
            elif t == "assistant":
                for b in ev.get("message", {}).get("content", []):
                    if b.get("type") == "text" and not got_delta:
                        full.append(b["text"]); r.feed(b["text"] + "\n")
                    elif b.get("type") == "tool_use":
                        r.finish(); say("dim", f"\n  [{tool_label(b)}]", end="")
            elif t == "result" and ev.get("is_error"):
                speaker.stop(); speaker.put("Sorry, the request failed. The error is on screen.")
                say("yl", f"\n[error] {str(ev.get('result') or ev.get('subtype'))[:600]}")
        r.finish()
        p.wait(); print()
        if len(BLOCKS) > first_block:
            ns = ", ".join(f"c{i}" for i in range(first_block + 1, len(BLOCKS) + 1))
            say("dim", f"(copy a block by typing {ns} at the prompt)")
        if p.returncode != 0 and not full:
            say("yl", "[claude failed] " + p.stderr.read()[-800:])

# ---------- main loop ----------
def read_input():
    """One line, plus any lines already waiting: a multi-line paste becomes one message."""
    lines = [sys.stdin.readline().rstrip("\n")]
    while stdin_ready(0.05):
        line = sys.stdin.readline()
        if not line: break
        lines.append(line.rstrip("\n"))
    return "\n".join(lines).strip()

def stdin_ready(timeout):
    r, _, _ = select.select([sys.stdin], [], [], timeout); return bool(r)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="Claude Code session ID to resume (default: start fresh)")
    ap.add_argument("--fork", action="store_true", help="branch off the session instead of appending to it")
    ap.add_argument("--cwd", default=os.getcwd(), help="project directory (must match the session's)")
    ap.add_argument("--model", help="Claude model override")
    ap.add_argument("--stt", default=os.environ.get("DICTATE_MODEL", "small.en"), help="Whisper model")
    ap.add_argument("--rate", type=float, default=float(os.environ.get("TALK_RATE", "0.9")), help="speech speed (1.0 = normal)")
    ap.add_argument("--greet", default="", help="first message to send automatically")
    ap.add_argument("--full-access", action="store_true",
                    help="let Claude edit files, run commands and open PRs without prompts")
    ap.add_argument("--resume-last", action="store_true", help="continue the previous voice session")
    a = ap.parse_args()
    if a.resume_last:
        if not os.path.exists(LAST_SESSION): sys.exit("no previous voice session saved")
        sid, cwd = open(LAST_SESSION).read().split("\n")[:2]
        a.session, a.cwd, a.fork, a.greet = sid, cwd, False, a.greet and "I'm back on voice. In one sentence, remind me where we left off."

    say("dim", f"Loading Whisper ({a.stt}) and Piper voice…")
    stt = load_stt(a.stt); spk = Speaker(VOICE, a.rate); llm = Claude(a)
    # Ctrl+\ pauses/resumes speech at any moment, even while Claude is still answering.
    signal.signal(signal.SIGQUIT, lambda *_: spk.toggle_pause())
    # SIGUSR1 does the same, so a desktop hotkey (talk-pause) works from any window.
    signal.signal(signal.SIGUSR1, lambda *_: spk.toggle_pause())
    with open(PID_FILE, "w") as f: f.write(str(os.getpid()))
    say("dim", f"Vertex: {VERTEX_PROJECT} · {VERTEX_REGION}" if VERTEX_PROJECT else "Model backend: claude's own config")
    if a.full_access: say("yl", "FULL ACCESS: Claude can edit files, run commands, push and open PRs (it confirms out loud first for irreversible steps). Ctrl+C cancels a turn.")
    else: say("dim", "Read-only mode (add --full-access to allow changes).")
    say("gr", f"Ready. Session: {a.session or 'new'}{' (forked)' if a.fork else ''} · cwd {a.cwd}")
    say("dim", "Enter = talk · Ctrl+\\ or p = pause/resume speech · Enter while speaking = interrupt · Ctrl+C = cancel a turn · cN = copy block N · t = type · r = repeat · q = quit\n")
    last = ""
    if a.greet: last = llm.ask(a.greet, spk)

    while True:
        if spk.speaking():
            say("dim", "(speaking — p+Enter to pause, Enter to interrupt)", end="\r")
            while spk.speaking():
                if stdin_ready(0.1):
                    cmd = read_input()
                    if cmd.lower() == "p": spk.toggle_pause(); continue
                    spk.stop(); time.sleep(0.15)
                    print(" " * 60, end="\r")
                    break
            else:
                cmd = None
            if cmd is None:
                print(" " * 40, end="\r"); say("b", "▶ Enter to talk: ", end=""); cmd = read_input()
        else:
            say("b", "▶ Enter to talk: ", end=""); cmd = read_input()

        if cmd.lower() in ("q", "quit", "exit"): break
        if cmd.lower() == "r": spk.put(last); continue
        if cmd.lower() == "p":
            if spk.paused.is_set(): spk.toggle_pause()
            else: say("dim", "(nothing is playing — p pauses only while Claude is speaking)")
            continue
        if re.fullmatch(r"[cC]\d*", cmd): copy_block(int(cmd[1:]) if cmd[1:] else len(BLOCKS)); continue
        if cmd.lower() == "t":
            say("b", "You (type): ", end=""); text = read_input()
        elif cmd:
            text = cmd  # typed straight at the prompt
        else:
            wav, paste = record_until_enter()
            text = transcribe(stt, wav)
            if paste:
                say("gr", f"You: {text or '(no speech)'}"); show_paste(paste)
                last = llm.ask(f"{text}\n\n{paste}" if text else paste, spk); continue
        if not text: say("yl", "(heard nothing — try again)"); continue
        say("gr", f"You: {text}")
        last = llm.ask(text, spk)

    spk.stop(); say("dim", f"Bye. Resume this conversation in text with:  cd {a.cwd} && claude --resume {llm.sid}")

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: print()
