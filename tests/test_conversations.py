"""Tests for the conversation list and menu. Run: python3 -m unittest discover tests
Everything happens in temp dirs (TALK_DATA_DIR, CLAUDE_CONFIG_DIR); no claude calls."""
import importlib, json, os, pty, select, shutil, signal, subprocess, sys, tempfile, time, unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
SID = ["11111111-1111-4111-8111-11111111111%d" % i for i in range(10)]

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="talk-test-")
        self.env = {"TALK_DATA_DIR": os.path.join(self.tmp, "data"),
                    "CLAUDE_CONFIG_DIR": os.path.join(self.tmp, "claude")}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        import conversations; self.c = importlib.reload(conversations)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
        shutil.rmtree(self.tmp)

    def fake_transcript(self, sid, cwd, messages=(), subdir=True):
        d = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "projects", self.c.slug(cwd))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, sid + ".jsonl")
        with open(p, "w") as f:
            f.write(json.dumps({"type": "queue-operation", "sessionId": sid}) + "\n")
            for m in messages:
                f.write(json.dumps({"type": "user", "message": {"role": "user", "content": m}}) + "\n")
        if subdir:
            os.makedirs(os.path.join(d, sid, "subagents"))
            open(os.path.join(d, sid, "subagents", "agent-x.jsonl"), "w").close()
        return p

class IndexTests(Base):
    def test_slug_matches_claude(self):
        self.assertEqual(self.c.slug("/home/a/Documents/GitHub/hypershell-gitops/.claude/worktrees/x_1"),
                         "-home-a-Documents-GitHub-hypershell-gitops--claude-worktrees-x-1")

    def test_add_update_order_pin_archive(self):
        c = self.c
        c.touch(SID[0], "/p/a"); time.sleep(0.01)
        c.touch(SID[1], "/p/b"); time.sleep(0.01)
        c.touch(SID[2], "/p/c")
        self.assertEqual([e["sid"] for e in c.ordered(c.load())], [SID[2], SID[1], SID[0]])
        time.sleep(0.01); c.touch(SID[0], "/p/a")  # newest activity moves up
        self.assertEqual([e["sid"] for e in c.ordered(c.load())], [SID[0], SID[2], SID[1]])
        c.update(SID[1], pinned=True)             # pinned goes to the top
        self.assertEqual([e["sid"] for e in c.ordered(c.load())], [SID[1], SID[0], SID[2]])
        c.update(SID[0], archived=True)
        self.assertEqual([e["sid"] for e in c.ordered(c.load())], [SID[1], SID[2]])
        self.assertEqual([e["sid"] for e in c.ordered(c.load(), archived=True)], [SID[0]])
        e = c.find(c.load(), SID[2])
        self.assertEqual(set(e), {"sid", "cwd", "title", "created", "updated", "pinned", "archived"})

    def test_sid_change_follows_events(self):
        c = self.c
        c.touch(SID[0], "/p/a"); c.set_title(SID[0], "Keep me")
        c.touch(SID[1], "/p/a", old=SID[0])
        self.assertEqual([(e["sid"], e["title"]) for e in c.load()], [(SID[1], "Keep me")])

    def test_titles(self):
        c = self.c
        self.assertEqual(c.fallback_title("what is the OpenShift cluster logging operator? And also"),
                         "what is the OpenShift cluster logging…")
        self.assertEqual(c.real_text("I'm back on voice. In one sentence, remind me where we left off."), "")
        self.assertEqual(c.real_text("I'm now talking to you by voice about HyperShell"), "")
        self.assertEqual(c.real_text("<task-notification>x"), "")
        c.touch(SID[0], "/p/a")
        c.set_title(SID[0], "Quick"); c.set_title(SID[0], "Renamed")
        c.set_title(SID[0], "From haiku", only_if="Quick")  # a user rename wins over a late title
        self.assertEqual(c.load()[0]["title"], "Renamed")

    def test_delete_removes_entry_transcript_and_dir_only(self):
        c = self.c
        p = self.fake_transcript(SID[0], "/p/a")
        other = self.fake_transcript(SID[1], "/p/a")
        c.touch(SID[0], "/p/a"); c.touch(SID[1], "/p/a")
        gone = c.delete(SID[0], "/p/a")
        self.assertEqual(gone, [p, p[:-6]])
        self.assertFalse(os.path.exists(p)); self.assertFalse(os.path.exists(p[:-6]))
        self.assertTrue(os.path.exists(other)); self.assertTrue(os.path.isdir(other[:-6]))
        self.assertEqual([e["sid"] for e in c.load()], [SID[1]])

    def test_delete_finds_transcript_under_other_slug_and_refuses_odd_ids(self):
        c = self.c
        p = self.fake_transcript(SID[0], "/somewhere/else", subdir=False)
        c.touch(SID[0], "/moved")
        self.assertEqual(c.delete(SID[0], "/moved"), [p])
        c.touch("../../x", "/p"); self.assertEqual(c.delete("../../x", "/p"), [])

    def test_seed_once_from_last_session(self):
        c = self.c
        self.fake_transcript(SID[0], "/p/gitops", ["I'm talking to you by voice, say hello",
                                                   [{"type": "text", "text": "Explain the hub clusters to me please, one by one"}]])
        os.makedirs(c.DIR); last = os.path.join(c.DIR, "last-session")
        open(last, "w").write(f"{SID[0]}\n/p/gitops\n")
        c.seed(last)
        e = c.load()[0]
        self.assertEqual((e["sid"], e["cwd"], e["title"]), (SID[0], "/p/gitops", "Explain the hub clusters to me…"))
        c.delete(SID[0], "/p/gitops"); c.seed(last)   # once: a deleted one does not come back
        self.assertEqual(c.load(), [])

    def test_corrupt_index_and_reltime(self):
        c = self.c
        os.makedirs(c.DIR); open(c.INDEX, "w").write("{not json")
        self.assertEqual(c.load(), [])
        now = time.mktime((2026, 12, 17, 15, 0, 0, 0, 0, -1))
        self.assertEqual(c.reltime(now - 30, now), "just now")
        self.assertEqual(c.reltime(now - 7200, now), "2h ago")
        self.assertEqual(c.reltime(now - 86400 - 3600, now), "yesterday")
        self.assertEqual(c.reltime(time.mktime((2026, 12, 15, 9, 0, 0, 0, 0, -1)), now), "Dec 15")
        self.assertEqual(c.reltime(time.mktime((2025, 3, 2, 9, 0, 0, 0, 0, -1)), now), "Mar 2 2025")

class MenuTests(Base):
    """Drive the real menu through a pty with scripted keys."""
    def run_menu(self, keys, cmd=None):
        cmd = cmd or [sys.executable, "-c", "import conversations as c; r = c.menu(); "
                      "print('RESULT', r and r[0], r and r[1] and r[1]['sid'])"]
        env = dict(os.environ, COLUMNS="100", LINES="30")
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(REPO); os.execvpe(cmd[0], cmd, env)
        out = b""
        def read(t):
            nonlocal out
            end = time.time() + t
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.05)
                if r:
                    try: out += os.read(fd, 65536)
                    except OSError: return
        read(0.8)
        for k in keys: os.write(fd, k); read(0.3)
        read(1.0)
        _, status = os.waitpid(pid, 0)
        return out.decode("utf-8", "replace"), status

    def test_pick_by_arrow_pin_archive_delete(self):
        c = self.c
        for i in range(3):
            self.fake_transcript(SID[i], "/p/proj%d" % i); c.touch(SID[i], "/p/proj%d" % i)
            c.set_title(SID[i], "Talk %d" % i); time.sleep(0.01)
        # order: Talk 2, Talk 1, Talk 0. Pin Talk 0 (row 3; the cursor follows it to row 1),
        # archive Talk 1 (now row 3), delete Talk 2, then open Talk 0
        out, st = self.run_menu([b"3", b"p", b"\x1b[B", b"\x1b[B", b"a", b"2", b"d", b"y", b"\x1b[A", b"\x1b[B", b"\r"])
        self.assertIn("Voice conversations", out); self.assertIn("★", out); self.assertIn("proj0", out)
        self.assertIn("RESULT open " + SID[0], out)
        self.assertIn("\x1b[?1049l", out)  # left the alternate screen
        es = {e["sid"]: e for e in c.load()}
        self.assertTrue(es[SID[0]]["pinned"]); self.assertTrue(es[SID[1]]["archived"])
        self.assertNotIn(SID[2], es)
        self.assertIsNone(c.transcript(SID[2], "/p/proj2"))
        self.assertTrue(os.path.exists(c.transcript(SID[1], "/p/proj1")))

    def test_new_quit_and_archived_view(self):
        c = self.c
        c.touch(SID[0], "/p/a"); c.update(SID[0], archived=True, title="Old one")
        out, _ = self.run_menu([b"n"]); self.assertIn("RESULT new None", out)
        out, _ = self.run_menu([b"\r"]); self.assertIn("RESULT new None", out)
        out, _ = self.run_menu([b"v", b"1", b"a", b"q"]); self.assertIn("RESULT None None", out)
        self.assertIn("Old one", out)
        self.assertFalse(c.load()[0]["archived"])

    def test_delete_needs_yes_and_ctrl_c_restores_terminal(self):
        c = self.c
        c.touch(SID[0], "/p/a"); c.set_title(SID[0], "Stay")
        out, _ = self.run_menu([b"1", b"d", b"n", b"q"])
        self.assertIn("not deleted", out); self.assertEqual(len(c.load()), 1)
        out, _ = self.run_menu([b"1", b"r", b"Renamed talk\n", b"q"])
        self.assertEqual(c.load()[0]["title"], "Renamed talk")
        out, st = self.run_menu([b"\x03"])
        self.assertIn("\x1b[?25h\x1b[?1049l", out)  # cursor shown, normal screen back
        self.assertIn("KeyboardInterrupt", out)

    def test_talk_py_quit_from_menu(self):
        """talk.py shows the menu before loading any model, and q exits cleanly."""
        venv = os.path.join(os.path.expanduser("~/.local/share/dictate/.venv/bin/python"))
        py = venv if os.path.exists(venv) else sys.executable
        t0 = time.time()
        out, st = self.run_menu([b"q"], cmd=[py, os.path.join(REPO, "talk.py")])
        self.assertIn("Voice conversations", out); self.assertNotIn("Loading Whisper", out)
        self.assertEqual(os.waitstatus_to_exitcode(st), 0)
        self.assertLess(time.time() - t0, 6)

if __name__ == "__main__":
    unittest.main()
