#!/usr/bin/env python3
"""The MCP server that gives tasks their tools. None of them can compute
anything, so tasks can test tool calls interleaved with output without any
code execution.

    tick  takes nothing, returns "ok"
    draw  takes nothing, returns the next number of the task's sequence

Each task says which tools it offers (--tools), so a task that only needs
`tick` shows the model only `tick`. `draw` never fails: the sequence holds
spare numbers and wraps around, so a run that draws too often keeps getting
numbers and is scored on having drawn them.

Standard library only; this file is copied into the task image. It speaks MCP
over stdio: one JSON-RPC 2.0 message per line. Every call and what it returned
is also appended to a log file, a record of calls that does not depend on any
harness's transcript.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

NO_ARGUMENTS = {"type": "object", "properties": {}, "additionalProperties": False}
TOOLS = {
    "tick": {
        "name": "tick",
        "description": "Registers one tick. Takes no arguments and returns ok.",
        "inputSchema": NO_ARGUMENTS,
    },
    "draw": {
        "name": "draw",
        "description": "Returns the next number. Takes no arguments.",
        "inputSchema": NO_ARGUMENTS,
    },
}
LOG_PATH = os.environ.get("TOOL_LOG", "/logs/agent/tool-calls.jsonl")
PROTOCOL_VERSION = "2025-06-18"


class Server:
    def __init__(self, tools: list[str], draws: list[int]) -> None:
        self.tools = [TOOLS[name] for name in tools]
        self.draws = draws
        self.drawn = 0

    def call(self, name: str) -> str:
        if name == "draw":
            value = str(self.draws[self.drawn % len(self.draws)])
            self.drawn += 1
            return value
        return "ok"

    def handle(self, method: str, params: dict) -> dict:
        """Return the JSON-RPC result for a request, or raise LookupError."""
        if method == "initialize":
            return {
                "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bench", "version": "1.0.0"},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tools}
        if method == "tools/call":
            name = params.get("name")
            if name not in [tool["name"] for tool in self.tools]:
                return {
                    "content": [{"type": "text", "text": f"unknown tool: {name}"}],
                    "isError": True,
                }
            returned = self.call(name)
            log_call(name, returned)
            return {"content": [{"type": "text", "text": returned}], "isError": False}
        raise LookupError(method)


def log_call(name: str, returned: str) -> None:
    try:
        with open(LOG_PATH, "a") as log:
            log.write(json.dumps({"t": time.time(), "tool": name, "returned": returned}) + "\n")
    except OSError:
        pass  # the log is an extra record, never a reason to fail a call


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tools", default="tick", help="comma-separated tools to offer")
    parser.add_argument("--draws", default="", help="comma-separated numbers `draw` returns")
    args = parser.parse_args()

    draws = [int(n) for n in args.draws.split(",") if n]
    server = Server(args.tools.split(","), draws)

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(message, dict) or "id" not in message:
            continue  # notifications get no reply
        reply: dict = {"jsonrpc": "2.0", "id": message["id"]}
        try:
            reply["result"] = server.handle(message.get("method", ""), message.get("params") or {})
        except LookupError as unknown:
            reply["error"] = {"code": -32601, "message": f"method not found: {unknown}"}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
