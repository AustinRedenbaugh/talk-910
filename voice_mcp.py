"""MCP tools for a regular Codex Desktop chat to use a paired voice terminal."""

import asyncio
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from voice_channel import request


data_dir = os.environ.get("TALK_910_DATA_DIR", str(Path.home() / ".local/share/talk-910"))
mcp = FastMCP("talk-910 voice terminal")


@mcp.tool()
async def listen(session: str) -> dict:
    """Wait for the next message dictated or typed by the user in the paired local voice terminal. Waiting means no message yet; call again while in a voice session. Closed means stop listening. The session ID must come from the user's pairing message."""
    return await asyncio.to_thread(request, data_dir, session, "listen")


@mcp.tool()
def speak(session: str, text: str) -> dict:
    """Display and read a reply out loud using the paired terminal's local text-to-speech. Include exact commands or URLs in fenced blocks if they should only be displayed. Queued means the terminal received it."""
    return request(data_dir, session, "speak", text=text)


if __name__ == "__main__":
    mcp.run(transport="stdio")
