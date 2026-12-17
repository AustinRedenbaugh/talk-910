"""Codex app-server transport for the voice terminal."""

from collections import deque
import json
import os
import queue
import subprocess
import sys
import threading
import time


DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_EFFORT = "high"


class CodexError(RuntimeError):
    pass


class AppServer:
    def __init__(self, cwd, model, effort):
        env = os.environ.copy()
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
            env.pop(key, None)
        self.process = subprocess.Popen(
            ["codex", "app-server", "--listen", "stdio://",
             "-c", 'forced_login_method="chatgpt"', "-c", 'model_provider="openai"',
             "-c", f"model={json.dumps(model)}", "-c", f"model_reasoning_effort={json.dumps(effort)}"],
            cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, start_new_session=True,
        )
        self.incoming = queue.Queue()
        self.notifications = deque()
        self.next_id = 0
        threading.Thread(target=self._read, daemon=True).start()
        try:
            self.request("initialize", {"clientInfo": {"name": "talk-910", "version": "0.1.0"}})
            self.send({"method": "initialized"})
            account = self.request("account/read", {"refreshToken": False}).get("account") or {}
            if account.get("type") != "chatgpt":
                raise CodexError("Sign in to Codex with ChatGPT before starting talk-910. Run codex login.")
            self.plan = account.get("planType")
        except BaseException:
            self.close()
            raise

    def _read(self):
        for line in self.process.stdout:
            try:
                self.incoming.put(json.loads(line))
            except ValueError:
                continue
        self.incoming.put(None)

    def send(self, message):
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except OSError as exc:
            raise CodexError("The Codex app server stopped.") from exc

    def _receive(self, timeout=None):
        message = self.incoming.get(timeout=timeout)
        if message is None:
            raise CodexError("The Codex app server stopped.")
        return message

    def request(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self.send({"method": method, "id": request_id, "params": params})
        deadline = time.monotonic() + 45
        try:
            while (remaining := deadline - time.monotonic()) > 0:
                message = self._receive(timeout=remaining)
                if "method" in message:
                    if "id" in message:
                        self.answer_request(message)
                    else:
                        self.notifications.append(message)
                elif message.get("id") == request_id:
                    if "error" in message:
                        raise CodexError(message["error"].get("message", method))
                    return message.get("result", {})
        except queue.Empty:
            pass
        raise CodexError(f"Codex timed out during {method}.")

    def event(self, timeout=None):
        if self.notifications:
            return self.notifications.popleft()
        return self._receive(timeout)

    def answer_request(self, message):
        method, params = message["method"], message.get("params", {})
        reply = {"id": message["id"]}
        if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            detail = params.get("command") or params.get("grantRoot") or params.get("reason") or method
            print(f"\nCodex needs approval\n{detail}", flush=True)
            answer = self.terminal_input("Allow once? [y/N] ").lower()
            reply["result"] = {"decision": "accept" if answer in ("y", "yes") else "decline"}
        elif method == "item/tool/requestUserInput":
            answers = {}
            if sys.stdin.isatty():
                for question in params.get("questions", []):
                    print(f"\n{question['question']}", flush=True)
                    options = question.get("options") or []
                    for i, option in enumerate(options, 1):
                        print(f"  {i}. {option['label']}  {option['description']}")
                    answer = self.terminal_input("> ")
                    if answer.isdecimal() and 1 <= int(answer) <= len(options):
                        answer = options[int(answer) - 1]["label"]
                    answers[question["id"]] = {"answers": [answer] if answer else []}
            reply["result"] = {"answers": answers}
        elif method == "item/permissions/requestApproval":
            reply["result"] = {"permissions": {}, "scope": "turn"}
        elif method == "mcpServer/elicitation/request":
            print("\nCodex needs additional input from an MCP server. Complete the request in Codex.", flush=True)
            reply["result"] = {"action": "decline"}
        else:
            reply["error"] = {"code": -32601, "message": f"Unsupported server request: {method}"}
        self.send(reply)

    @staticmethod
    def terminal_input(prompt):
        if sys.stdin.isatty():
            try: return input(prompt).strip()
            except EOFError: pass
        return ""

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdin.close()
