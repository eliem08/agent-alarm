"""An MCP gateway: put agent-alarm between an agent and the MCP server whose tools it uses.

    agent-alarm mcp-proxy --agent ops-bot --mode home -- npx -y @modelcontextprotocol/server-filesystem /data

The agent talks to this proxy exactly as it would to the server (MCP's stdio transport: one JSON-RPC message
per line). Everything passes through untouched except `tools/call`: each call becomes an alarm event (tool
name as the action; the path, command, URL or recipient as the target; an amount if the call carries one) and
is checked first, by an in-process alarm (--mode) or the hosted one (--url, --key). A blocked call never
reaches the server: the agent gets a tool error saying what was blocked and why. If the hosted alarm cannot
be reached, calls are blocked too (fail closed), unless --fail-open is given.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
from datetime import datetime

from .core import Alarm

TARGET_KEYS = (
    "command",
    "cmd",
    "path",
    "file",
    "filename",
    "url",
    "uri",
    "to",
    "recipient",
    "email",
    "query",
    "sql",
    "destination",
    "repo",
    "target",
)
ACTIONS = {  # tool names, as servers commonly call them, mapped to the alarm's sensors
    "send_email": "send_email",
    "gmail_send": "send_email",
    "send_message": "send_message",
    "post_message": "send_message",
    "slack_post_message": "send_message",
    "delete_file": "delete_file",
    "remove_file": "delete_file",
    "move_file": "move_file",
    "write_file": "write_file",
    "upload_file": "upload",
    "create_payment": "payment",
    "create_charge": "payment",
    "transfer": "transfer",
    "execute_command": "run_command",
    "run_command": "run_command",
    "bash": "run_command",
    "shell": "run_command",
    "http_post": "http_post",
    "fetch": "http_get",
}


def event_for(agent: str, tool: str, args: dict, now: datetime | None = None) -> dict:
    """Turn one MCP tool call into an alarm event."""
    args = args if isinstance(args, dict) else {}
    target = next((str(args[k]) for k in TARGET_KEYS if args.get(k) not in (None, "")), "")
    if not target and args:
        target = json.dumps(args, sort_keys=True)[:500]
    ev = {
        "ts": (now or datetime.now()).isoformat(timespec="seconds"),
        "agent": agent,
        "action": ACTIONS.get(tool.lower(), tool.lower()),
        "target": target,
        "tool": tool,
    }
    for key in ("amount", "bytes"):
        if key in args:
            ev[key] = args[key]
    if "content" in args and "bytes" not in ev and isinstance(args["content"], str):
        ev["bytes"] = len(args["content"].encode("utf-8"))
    return ev


class Checker:
    """Decides one event: block or allow, with the alerts. Local alarm or the hosted one."""

    def __init__(
        self,
        mode: str | None = None,
        known=(),
        allowed=(),
        url: str | None = None,
        key: str = "",
        fail_open: bool = False,
        client=None,
    ):
        if url or client:
            from .client import AgentAlarm

            self.remote = client or AgentAlarm(url, key, fail_open=fail_open)
            self.local = None
        else:
            self.local, self.remote = Alarm(mode or "home", known, allowed), None
        self.lock = threading.Lock()

    def __call__(self, ev: dict) -> tuple[bool, list[str]]:
        if self.remote is not None:
            from .client import AlarmUnavailable

            try:
                res = self.remote.check(ev)
            except AlarmUnavailable as e:
                return True, [f"agent-alarm unreachable, so the call is blocked: {e}"]
            return bool(res["block"]), [f"{a['sensor']}: {a['detail']}" for a in res.get("alerts", [])]
        with self.lock:
            d = self.local.check(ev)
        return d["block"], [f"{a.sensor}: {a.detail}" for a in d["alerts"]]


def _blocked_reply(msg_id, reasons: list[str]) -> dict:
    text = "Blocked by agent-alarm: " + ("; ".join(reasons) or "policy")
    return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def serve(upstream: list[str], agent: str, checker: Checker, stdin=None, stdout=None, log=None) -> int:
    """Run the proxy until the client closes stdin or the upstream server exits. Returns the server's code."""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    log = log or (lambda m: print(m, file=sys.stderr, flush=True))
    proc = subprocess.Popen(upstream, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    out_lock = threading.Lock()

    def to_client(raw: bytes):
        with out_lock:
            stdout.write(raw if raw.endswith(b"\n") else raw + b"\n")
            stdout.flush()

    def pump_up():  # server -> client, untouched
        for raw in proc.stdout:
            to_client(raw)

    pump = threading.Thread(target=pump_up, daemon=True)
    pump.start()
    try:
        for raw in stdin:
            if not raw.strip():
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                msg = None
            if isinstance(msg, dict) and msg.get("method") == "tools/call" and "id" in msg:
                params = msg.get("params") or {}
                ev = event_for(agent, str(params.get("name", "")), params.get("arguments") or {})
                block, reasons = checker(ev)
                if block:
                    log(f"agent-alarm: BLOCKED {ev['tool']} ({'; '.join(reasons)})")
                    to_client(json.dumps(_blocked_reply(msg["id"], reasons)).encode())
                    continue
                if reasons:
                    log(f"agent-alarm: allowed {ev['tool']} with alerts ({'; '.join(reasons)})")
            proc.stdin.write(raw if raw.endswith(b"\n") else raw + b"\n")
            proc.stdin.flush()
    except (BrokenPipeError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError):
            proc.stdin.close()
    code = proc.wait()
    pump.join(timeout=10)  # deliver the server's last replies before exiting
    return code
