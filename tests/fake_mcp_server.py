"""A minimal MCP server over stdio for tests: answers initialize, tools/list and tools/call, and logs each
tool call it actually receives to the file named in argv[1]."""

import json
import sys

log_path = sys.argv[1]
for raw in sys.stdin:
    if not raw.strip():
        continue
    msg = json.loads(raw)
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        continue  # a notification: no reply
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "read_file", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(msg["params"]["name"] + "\n")
        result = {"content": [{"type": "text", "text": f"ran {msg['params']['name']}"}], "isError": False}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": result}) + "\n")
    sys.stdout.flush()
