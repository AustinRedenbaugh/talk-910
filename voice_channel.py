"""A private local channel between the voice terminal and a Codex MCP server."""

import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import socketserver
import threading


MAX_MESSAGE = 1024 * 1024
WAIT_SECONDS = 35


def channel_path(directory, session):
    if not re.fullmatch(r"[0-9a-f]{24}", session):
        raise ValueError("Invalid voice channel ID")
    return Path(directory) / "channels" / (session + ".sock")


def request(directory, session, operation, **payload):
    address = channel_path(directory, session)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(WAIT_SECONDS + 5)
            conn.connect(str(address))
            conn.sendall(json.dumps({"operation": operation, **payload}).encode() + b"\n")
            with conn.makefile("rb") as f:
                line = f.readline(MAX_MESSAGE + 1)
            if not line:
                return {"status": "closed"}
            if len(line) > MAX_MESSAGE:
                raise ConnectionError("Invalid voice channel response")
            return json.loads(line)
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError):
        return {"status": "closed"}


class VoiceChannel:
    def __init__(self, directory):
        self.session = secrets.token_hex(12)
        self.path = channel_path(directory, self.session)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.parent.is_symlink() or self.path.parent.stat().st_uid != os.getuid():
            raise PermissionError("The voice channel directory must belong to the current user")
        if self.path.parent.stat().st_mode & 0o077:
            raise PermissionError("The voice channel directory must be private (chmod 700)")
        self.messages = queue.Queue()
        self.replies = queue.Queue()
        self.closed = threading.Event()
        self.waiting = threading.Lock()
        self.connected = threading.Event()
        self.server = socketserver.ThreadingUnixStreamServer(str(self.path), self._handler())
        self.server.daemon_threads = True
        self.path.chmod(0o600)
        threading.Thread(target=self.server.serve_forever, daemon=True, name="voice-channel").start()

    def _handler(self):
        channel = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                self.request.settimeout(WAIT_SECONDS + 5)
                try:
                    raw = self.rfile.readline(MAX_MESSAGE + 1)
                    if not raw or len(raw) > MAX_MESSAGE:
                        return
                    result = channel.dispatch(json.loads(raw))
                    self.wfile.write(json.dumps(result).encode() + b"\n")
                except (OSError, ValueError, UnicodeError):
                    return

        return Handler

    def dispatch(self, message):
        if self.closed.is_set():
            return {"status": "closed"}
        if not isinstance(message, dict):
            return {"status": "invalid", "message": "Expected a voice request."}
        operation = message.get("operation")
        if operation == "listen":
            if not self.waiting.acquire(blocking=False):
                return {"status": "busy"}
            try:
                self.connected.set()
                try:
                    text = self.messages.get(timeout=WAIT_SECONDS)
                except queue.Empty:
                    return {"status": "waiting"}
                if text is None or self.closed.is_set():
                    return {"status": "closed"}
                return {"status": "message", "text": text}
            finally:
                self.waiting.release()
        if operation == "speak":
            self.connected.set()
            text = message.get("text")
            if not isinstance(text, str) or not text.strip():
                return {"status": "invalid", "message": "Provide the reply to speak."}
            self.replies.put(text)
            return {"status": "queued"}
        return {"status": "invalid", "message": "Unknown voice operation."}

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        self.messages.put(None)
        self.server.shutdown()
        self.server.server_close()
        self.path.unlink(missing_ok=True)
