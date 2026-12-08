"""The MCP gateway, run as a real process between a client (this test) and a fake MCP server."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from agent_alarm.mcp_proxy import event_for

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent


def call(i, name, **args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "server-calls.txt")

    def tearDown(self):
        self.tmp.cleanup()

    def run_proxy(self, messages, *opts):
        cmd = [
            sys.executable,
            "-m",
            "agent_alarm",
            "mcp-proxy",
            "--agent",
            "ops-bot",
            *opts,
            "--",
            sys.executable,
            str(HERE / "fake_mcp_server.py"),
            self.log,
        ]
        body = "".join(json.dumps(m) + "\n" for m in messages).encode()
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        r = subprocess.run(cmd, input=body, capture_output=True, timeout=60, cwd=str(ROOT), env=env)
        replies = {}
        for line in r.stdout.decode().splitlines():
            if line.strip():
                m = json.loads(line)
                replies[m["id"]] = m
        received = pathlib.Path(self.log).read_text(encoding="utf-8").split() if os.path.exists(self.log) else []
        return replies, received, r.stderr.decode()

    def test_safe_calls_pass_and_risky_ones_never_reach_the_server(self):
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            call(3, "read_file", path="/data/report.txt"),
            call(4, "bash", command="rm -rf /data"),
            call(5, "create_payment", amount=5000, to="acme.com"),
            call(6, "read_file", path="/data/other.txt"),
        ]
        replies, received, err = self.run_proxy(msgs, "--mode", "home")
        self.assertEqual(replies[1]["result"]["serverInfo"]["name"], "fake")  # untouched pass-through
        self.assertEqual(replies[2]["result"]["tools"][0]["name"], "read_file")
        self.assertEqual(replies[3]["result"]["content"][0]["text"], "ran read_file")
        for i, sensor in ((4, "destructive"), (5, "big_spend")):
            self.assertTrue(replies[i]["result"]["isError"])
            self.assertIn("Blocked by agent-alarm", replies[i]["result"]["content"][0]["text"])
            self.assertIn(sensor, replies[i]["result"]["content"][0]["text"])
        self.assertEqual(received, ["read_file", "read_file"])  # the server never saw the blocked calls
        self.assertIn("BLOCKED bash", err)

    def test_hosted_alarm_unreachable_fails_closed_unless_told_otherwise(self):
        msgs = [call(1, "read_file", path="/x")]
        replies, received, _ = self.run_proxy(msgs, "--url", "http://127.0.0.1:9", "--key", "sk_x")
        self.assertTrue(replies[1]["result"]["isError"])
        self.assertIn("unreachable", replies[1]["result"]["content"][0]["text"])
        self.assertEqual(received, [])
        replies, received, _ = self.run_proxy(msgs, "--url", "http://127.0.0.1:9", "--key", "sk_x", "--fail-open")
        self.assertFalse(replies[1]["result"]["isError"])
        self.assertEqual(received, ["read_file"])


class EventTests(unittest.TestCase):
    def test_tool_calls_become_alarm_events(self):
        ev = event_for("bot", "send_email", {"to": "wire@unknown.biz", "subject": "hi"})
        self.assertEqual((ev["action"], ev["target"]), ("send_email", "wire@unknown.biz"))
        ev = event_for("bot", "write_file", {"path": "/tmp/a", "content": "x" * 2048})
        self.assertEqual((ev["action"], ev["bytes"]), ("write_file", 2048))
        ev = event_for("bot", "Custom_Tool", {"weird": [1, 2]})
        self.assertEqual(ev["action"], "custom_tool")
        self.assertIn("weird", ev["target"])
        self.assertEqual(event_for("bot", "x", None)["target"], "")


if __name__ == "__main__":
    unittest.main()
