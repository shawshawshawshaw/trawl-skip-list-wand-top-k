"""Stdio MCP server exposing one tool: run a bash command inside a given container.

The model CLI stays on the host (credentials never enter the container) and has
no other tool, so everything it reads or changes is inside the task container.
Usage: container_mcp.py CONTAINER TRAJECTORY_JSONL
"""

import json
import subprocess
import sys
import time

LIMIT = 30000
TOOL = {
    "name": "bash",
    "description": (
        "Run a bash command in the task container (working directory /app). State such as "
        "cd or variables does not persist between calls. Use heredocs or python to edit files."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_sec": {"type": "integer", "default": 120, "maximum": 600},
        },
        "required": ["command"],
    },
}


def run(container, args):
    limit = min(int(args.get("timeout_sec") or 120), 600)
    cmd = ["docker", "exec", "-i", "-w", "/app", container]
    cmd += ["timeout", "-k", "5", str(limit), "bash", "-c", args["command"]]
    done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=limit + 60)
    out = (done.stdout + done.stderr).decode("utf-8", "replace")
    if len(out) > LIMIT:
        out = out[: LIMIT // 2] + "\n...[truncated]...\n" + out[-LIMIT // 2 :]
    return f"{out}\n[exit code {done.returncode}]"


def main():
    container, log_path = sys.argv[1:3]
    for line in sys.stdin:
        msg = json.loads(line)
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            continue
        if method == "initialize":
            result = {
                "protocolVersion": msg["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "container", "version": "1"},
            }
        elif method == "tools/list":
            result = {"tools": [TOOL]}
        elif method == "tools/call":
            args = msg["params"]["arguments"]
            started = time.time()
            try:
                text, failed = run(container, args), False
            except Exception as exc:
                text, failed = f"tool error: {exc}", True
            with open(log_path, "a", encoding="utf-8") as log:
                entry = {"t": started, "sec": round(time.time() - started, 2)}
                log.write(json.dumps({**entry, "args": args, "output": text}) + "\n")
            result = {"content": [{"type": "text", "text": text}], "isError": failed}
        elif method == "ping":
            result = {}
        else:
            err = {"code": -32601, "message": "unknown method"}
            print(json.dumps({"jsonrpc": "2.0", "id": mid, "error": err}), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}), flush=True)


if __name__ == "__main__":
    main()
