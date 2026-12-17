"""The list of voice conversations (DIR/conversations.json) and the menu shown at start.

Each entry: {sid, cwd, title, created, updated, pinned, archived}. Times are epoch seconds.
Claude Code keeps the transcripts: CLAUDE_CONFIG_DIR/projects/<cwd slug>/<sid>.jsonl, plus a
<sid>/ directory next to it for sub-agent transcripts and large tool results.
"""
import datetime, fcntl, json, os, re, shutil, subprocess, sys, threading, time
from contextlib import contextmanager

HOME = os.path.expanduser("~")
DIR = os.environ.get("TALK_DATA_DIR", os.path.join(HOME, ".local/share/dictate"))
INDEX = os.path.join(DIR, "conversations.json")
PROJECTS = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", os.path.join(HOME, ".claude")), "projects")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The automatic first messages of talk-hyp and of resuming: never a conversation's title.
GREET = re.compile(r"I'm (now |back )?(talking to you )?(by|on) voice\b")

C = {"dim": "\033[2m", "b": "\033[1m", "cy": "\033[36m", "gr": "\033[32m", "yl": "\033[33m",
     "rv": "\033[7m", "r": "\033[0m"}

# ---------- the index ----------
def load():
    try:
        with open(INDEX) as f: data = json.load(f)
        return [e for e in data if isinstance(e, dict) and e.get("sid")]
    except (OSError, ValueError): return []

def _write(entries):
    tmp = f"{INDEX}.{os.getpid()}.tmp"
    with open(tmp, "w") as f: json.dump(entries, f, indent=1)
    os.replace(tmp, INDEX)  # atomic: a reader sees the old list or the new one

@contextmanager
def edit():
    """Load, let the caller change the list, write it back; locked against other talk windows."""
    os.makedirs(DIR, exist_ok=True)
    with open(INDEX + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        entries = load(); yield entries; _write(entries)

def find(entries, sid): return next((e for e in entries if e["sid"] == sid), None)

def touch(sid, cwd, old=None):
    """A turn finished in session sid. old: the id this conversation had before, if claude
    reported a new one. Creates the entry if needed. Returns a copy of it."""
    now = time.time()
    with edit() as entries:
        e = find(entries, sid)
        prev = find(entries, old) if old and old != sid else None
        if prev and e: entries.remove(prev)   # both exist: keep the newer id
        elif prev: e = prev; e["sid"] = sid
        if not e:
            e = {"sid": sid, "cwd": cwd, "title": "", "created": now, "pinned": False, "archived": False}
            entries.append(e)
        e["cwd"] = cwd; e["updated"] = now
        return dict(e)

def update(sid, **kw):
    with edit() as entries:
        e = find(entries, sid)
        if e: e.update(kw)

def set_title(sid, title, only_if=None):
    """only_if: change it only while it is still this (a rename by the user wins)."""
    with edit() as entries:
        e = find(entries, sid)
        if e and (only_if is None or e.get("title") == only_if): e["title"] = title

def ordered(entries, archived=False):
    """Pinned first, then newest activity first."""
    shown = [e for e in entries if bool(e.get("archived")) == archived]
    return sorted(shown, key=lambda e: (not e.get("pinned"), -e.get("updated", 0)))

# ---------- transcripts ----------
def slug(cwd): return re.sub(r"[^A-Za-z0-9]", "-", cwd)

def transcript(sid, cwd):
    """Path of the session's .jsonl, or None. Falls back to a search, because Claude Code
    shortens the slug of very long paths."""
    p = os.path.join(PROJECTS, slug(cwd), sid + ".jsonl")
    if os.path.isfile(p): return p
    try: dirs = os.listdir(PROJECTS)
    except OSError: return None
    return next((os.path.join(PROJECTS, d, sid + ".jsonl") for d in dirs
                 if os.path.isfile(os.path.join(PROJECTS, d, sid + ".jsonl"))), None)

def delete(sid, cwd):
    """Remove the entry, the transcript and its sibling <sid>/ directory. Nothing else."""
    with edit() as entries:
        entries[:] = [e for e in entries if e["sid"] != sid]
    if not UUID.fullmatch(sid): return []  # never build a path from anything but a session id
    gone, p = [], transcript(sid, cwd)
    if p:
        os.remove(p); gone.append(p)
        d = p[:-len(".jsonl")]
        if os.path.isdir(d) and not os.path.islink(d): shutil.rmtree(d); gone.append(d)
    return gone

def real_text(text):
    """A message the user wrote, not a greeting, command or notification."""
    t = (text or "").strip()
    return t if t and not t.startswith("<") and not GREET.match(t) else ""

def first_user_text(path):
    try:
        with open(path) as f:
            for line in f:
                if '"user"' not in line: continue  # cheap skip of the many other lines
                try: d = json.loads(line)
                except ValueError: continue
                if d.get("type") != "user" or d.get("isMeta") or d.get("isSidechain"): continue
                c = d.get("message", {}).get("content")
                if isinstance(c, list): c = " ".join(x.get("text", "") for x in c if x.get("type") == "text")
                if real_text(c): return c.strip()
    except OSError: pass
    return ""

def seed(last_session):
    """First run: put the conversation from last-session in the list, so it shows up."""
    if os.path.exists(INDEX): return
    try: sid, cwd = open(last_session).read().split("\n")[:2]
    except (OSError, ValueError): sid = cwd = ""
    with edit() as entries:
        p = UUID.fullmatch(sid) and transcript(sid, cwd)
        if not p or find(entries, sid): return
        t = os.path.getmtime(p)
        entries.append({"sid": sid, "cwd": cwd, "title": fallback_title(first_user_text(p)),
                        "created": t, "updated": t, "pinned": False, "archived": False})

# ---------- titles ----------
TITLE_PROMPT = ("Write a 3 to 6 word title for a conversation that starts with the user's message "
                "below. Reply with the title only: no quotes, no trailing period.")

def fallback_title(text):
    words = re.sub(r"\s+", " ", text or "").strip().split(" ")
    t = " ".join(words[:6]).strip(" .,;:!?")
    return (t + "…" if len(words) > 6 else t)[:60]

def make_title(text, env=None, extra=()):
    """Ask haiku for a short title. No tools, no MCP, no session saved. "" on failure."""
    cmd = ["claude", "-p", "--model", "haiku", "--no-session-persistence", "--tools", "",
           "--strict-mcp-config", "--system-prompt", TITLE_PROMPT, *extra]
    try:
        r = subprocess.run(cmd, input=text[:2000], capture_output=True, text=True, timeout=60,
                           env=env, cwd=DIR, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired): return ""
    t = r.stdout.strip().splitlines()[0].strip(" \"'*#.") if r.returncode == 0 and r.stdout.strip() else ""
    return t[:60] if 0 < len(t.split()) <= 10 else ""

def title_async(sid, text, env=None, extra=()):
    """Write the first words as the title now, and a better one from haiku when it arrives."""
    quick = fallback_title(text); set_title(sid, quick)
    def run():
        t = make_title(text, env, extra)
        if t:
            try: set_title(sid, t, only_if=quick)
            except OSError: pass
    th = threading.Thread(target=run, daemon=True); th.start(); return th

# ---------- the menu ----------
def reltime(ts, now=None):
    now = now or time.time(); s = now - ts
    if s < 60: return "just now"
    if s < 3600: return f"{int(s // 60)}m ago"
    if s < 86400: return f"{int(s // 3600)}h ago"
    d, today = datetime.date.fromtimestamp(ts), datetime.date.fromtimestamp(now)
    if (today - d).days == 1: return "yesterday"
    return f"{d:%b} {d.day}" + (f" {d.year}" if d.year != today.year else "")

def _cut(s, n): return s if len(s) <= n else s[:max(0, n - 1)] + "…"

def render(entries, sel, archived, note="", top=0, size=None):
    """The screen as a string. Row 0 is "new conversation", row i is entries[i-1]."""
    cols, lines = size or shutil.get_terminal_size((100, 30))
    out = [f"{C['b']}Voice conversations{C['r']}" + (f"{C['yl']}  · archived{C['r']}" if archived else ""), ""]
    rows = [None] + entries
    room = max(3, lines - 6)
    tw = max(16, min(60, cols - 42))
    for i in range(top, min(len(rows), top + room)):
        e = rows[i]
        if e is None:
            text = "  +  New conversation" if not archived else "  ←  Back to conversations"
        else:
            title = e.get("title") or "(untitled)"
            pin = "★" if e.get("pinned") else " "
            proj = os.path.basename(e.get("cwd", "").rstrip("/")) or "/"
            text = f"{i:>3} {pin} {_cut(title, tw):<{tw}}  {reltime(e.get('updated', 0)):>9}  {_cut(proj, 18)}"
        text = _cut(text, cols - 2)
        out.append(f"{C['rv']}▶ {text}{C['r']}" if i == sel else f"  {text}")
    if not entries: out.append(f"{C['dim']}     (none yet){C['r']}" if not archived else f"{C['dim']}     (nothing archived){C['r']}")
    out.append("")
    out.append(f"{C['dim']}↑↓/number select · Enter open · n new · p pin · a {'unarchive' if archived else 'archive'} · "
               f"v {'back' if archived else 'archived'} · r rename · d delete · q quit{C['r']}")
    if note: out.append(note)
    return "\n".join(out)

KEYS = {b"\x1b[A": "up", b"\x1bOA": "up", b"k": "up", b"\x1b[B": "down", b"\x1bOB": "down", b"j": "down",
        b"\r": "enter", b"\n": "enter", b"\x1b[H": "home", b"\x1b[F": "end", b"\x1b": "quit", b"q": "quit",
        b"\x1b[5~": "pgup", b"\x1b[6~": "pgdn"}

def menu(fin=None, fout=None, *, index_only=False):
    """Show the menu until a choice. Returns ("new", None), ("open", entry) or None to quit."""
    import termios, tty
    fin = fin if fin is not None else sys.stdin.fileno()
    out = fout or sys.stdout
    saved = termios.tcgetattr(fin)
    archived, sel, top, note, digits, dt, follow = False, 0, 0, "", "", 0.0, None

    def show():
        nonlocal top
        room = max(3, shutil.get_terminal_size((100, 30)).lines - 6)
        top = min(max(top, sel - room + 1), sel)
        out.write("\x1b[H\x1b[2J" + render(view, sel, archived, note, top).replace("\n", "\r\n")); out.flush()

    def key():
        b = os.read(fin, 32)
        if not b: return "quit"
        if b == b"\x03": raise KeyboardInterrupt
        return KEYS.get(b, b.decode("utf-8", "replace") if len(b) == 1 else "")

    def ask_line(prompt):
        termios.tcsetattr(fin, termios.TCSADRAIN, saved)
        out.write(f"\x1b[?25h\r\n{prompt}"); out.flush()
        try: return os.read(fin, 1024).decode("utf-8", "replace").strip()
        finally: tty.setcbreak(fin); out.write("\x1b[?25l"); out.flush()

    try:
        tty.setcbreak(fin)
        out.write("\x1b[?1049h\x1b[?25l")  # alternate screen, hidden cursor
        while True:
            view = ordered(load(), archived)
            sids = [e["sid"] for e in view]
            if follow in sids: sel = sids.index(follow) + 1  # keep the cursor on a pinned/renamed one
            sel = min(sel, len(view)); follow = None
            show(); note = ""
            k = key()
            cur = view[sel - 1] if sel else None
            if k.isdigit():  # a number selects; a second digit within a second makes 10+
                both = digits + k if time.time() - dt < 1 else ""
                digits, dt = (both, time.time()) if both and int(both) <= len(view) else (k, time.time())
                if 0 < int(digits) <= len(view): sel = int(digits)
                continue
            if k == "up": sel = max(0, sel - 1)
            elif k == "down": sel = min(len(view), sel + 1)
            elif k == "home": sel = 0
            elif k == "end": sel = len(view)
            elif k == "pgup": sel = max(0, sel - 10)
            elif k == "pgdn": sel = min(len(view), sel + 10)
            elif k == "quit": return None
            elif k == "n": return ("new", None)
            elif k == "v": archived = not archived; sel = 0
            elif k == "enter":
                if cur: return ("open", cur)
                if archived: archived = False
                else: return ("new", None)
            elif cur and k == "p": update(cur["sid"], pinned=not cur.get("pinned")); follow = cur["sid"]
            elif cur and k == "a":
                update(cur["sid"], archived=not archived)
                note = f"{C['dim']}{'unarchived' if archived else 'archived (v shows archived)'}: {cur.get('title')}{C['r']}"
            elif cur and k == "r":
                t = ask_line(f"New title for \"{cur.get('title') or '(untitled)'}\" (empty keeps it): ")
                if t: set_title(cur["sid"], t[:80]); follow = cur["sid"]
            elif cur and k == "d" and index_only:
                out.write(f"\r\n{C['yl']}Remove this conversation from the voice menu? y/N {C['r']}")
                out.flush()
                if key() in ("y", "Y"):
                    with edit() as entries:
                        entries[:] = [e for e in entries if e["sid"] != cur["sid"]]
                    note = f"{C['dim']}Removed from voice menu. Its Codex thread is kept.{C['r']}"
            elif cur and k == "d":
                out.write(f"\r\n{C['yl']}Delete \"{cur.get('title') or '(untitled)'}\" and its Claude transcript? "
                          f"This cannot be undone. y/N {C['r']}"); out.flush()
                if key() in ("y", "Y"):
                    gone = delete(cur["sid"], cur.get("cwd", ""))
                    note = f"{C['dim']}deleted: {cur.get('title')} ({len(gone)} file{'s' if len(gone) != 1 else ''} removed){C['r']}"
                else: note = f"{C['dim']}(not deleted){C['r']}"
    finally:
        out.write("\x1b[?25h\x1b[?1049l"); out.flush()
        termios.tcsetattr(fin, termios.TCSADRAIN, saved)
