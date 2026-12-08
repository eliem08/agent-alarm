import argparse
import contextlib
import csv
import json
import os
import sys

from .core import MODES, SEVERITY_RANK, Alarm
from .notify import Notifier

COLORS = {"low": "", "medium": "", "high": "!", "critical": "!!!"}


def build_parser():
    ap = argparse.ArgumentParser(prog="agent-alarm")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch")
    w.add_argument("events", help="JSONL file, or - for stdin")
    w.add_argument("--mode", choices=sorted(MODES), default="home")
    w.add_argument("--known", nargs="*", default=["boss@acme.com"])
    w.add_argument("--allow-domain", nargs="*", default=[])
    w.add_argument(
        "--webhook",
        default=os.environ.get("AGENT_ALARM_WEBHOOK", ""),
        help="https Slack/Discord/any webhook to push alerts to (or set AGENT_ALARM_WEBHOOK)",
    )
    w.add_argument("--notify-min", choices=sorted(SEVERITY_RANK, key=SEVERITY_RANK.get), default="high")
    mp = sub.add_parser("mcp-proxy", help="sit between an agent and an MCP server; check every tool call")
    mp.add_argument("--agent", required=True, help="the agent's name in alerts")
    mp.add_argument("--mode", choices=sorted(MODES), default="home", help="local alarm mode (no --url)")
    mp.add_argument("--known", nargs="*", default=[])
    mp.add_argument("--allow-domain", nargs="*", default=[])
    mp.add_argument("--url", default=os.environ.get("AGENT_ALARM_URL", ""), help="hosted agent-alarm address")
    mp.add_argument("--key", default=os.environ.get("AGENT_ALARM_KEY", ""), help="its API key")
    mp.add_argument("--fail-open", action="store_true", help="allow calls when the hosted alarm is unreachable")
    mp.add_argument("upstream", nargs=argparse.REMAINDER, help="-- then the MCP server command")
    mp.set_defaults(web=False)  # a local process between an agent and its tools, not an API call
    al = sub.add_parser("alerts", help="alerts the hosted /events endpoint has raised")
    al.add_argument("--hours", type=float, default=24, help="how far back to look")
    al.add_argument("--min", choices=sorted(SEVERITY_RANK, key=SEVERITY_RANK.get), default="medium")
    al.add_argument("--store", default="alerts.jsonl", help="the event log (the hosted server pins its own)")
    al.add_argument("--json", action="store_true")
    return ap


def _run(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    if a.cmd == "alerts":
        return _alerts(a)
    if a.cmd == "mcp-proxy":
        from .mcp_proxy import Checker, serve

        upstream = a.upstream[1:] if a.upstream[:1] == ["--"] else a.upstream
        if not upstream:
            raise ValueError("give the MCP server command after --, e.g. -- npx -y some-mcp-server")
        checker = Checker(a.mode, a.known, a.allow_domain, a.url or None, a.key, a.fail_open)
        return serve(upstream, a.agent, checker)
    notify = Notifier(a.webhook, a.notify_min) if a.webhook else None
    alarm = Alarm(a.mode, a.known, a.allow_domain)
    with contextlib.ExitStack() as stack:
        fh = sys.stdin if a.events == "-" else stack.enter_context(open(a.events, encoding="utf-8-sig"))
        for line in fh:
            if not line.strip():
                continue
            decision = alarm.check(json.loads(line))
            for al in decision["alerts"]:
                print(
                    f"{COLORS[al.severity]:>3} [{al.severity.upper():<8}] {al.ts} {al.agent:<10} {al.sensor:<18} {al.detail}"
                    + ("  -> BLOCKED" if decision["block"] else "")
                )
                if notify:
                    notify(al, decision["block"])
    counts = {}
    for al in alarm.alerts:
        counts[al.severity] = counts.get(al.severity, 0) + 1
    print(f"\n{len(alarm.alerts)} alerts in {a.mode} mode: {counts}")
    if notify:
        print(f"webhook: {notify.sent} delivered, {notify.failed} failed")
    return 0


def _alerts(a) -> int:
    from datetime import datetime, timedelta, timezone

    if not 0 < a.hours <= 24 * 366:
        raise ValueError("--hours must be between 0 and 8784")
    since = datetime.now(timezone.utc) - timedelta(hours=a.hours)
    floor = SEVERITY_RANK[a.min]
    rows = []
    try:
        with open(a.store, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                rec = json.loads(line)
                if datetime.fromisoformat(rec["received"]) < since:
                    continue
                for al in rec["alerts"]:
                    if SEVERITY_RANK[al["severity"]] >= floor:
                        rows.append({**al, "blocked": rec["block"], "received": rec["received"]})
    except FileNotFoundError:
        pass
    if a.json:
        print(json.dumps(rows, indent=2))
        return 0
    for r in rows:
        print(
            f"{COLORS[r['severity']]:>3} [{r['severity'].upper():<8}] {r['received']} {r['agent']:<10} "
            f"{r['sensor']:<18} {r['detail']}" + ("  -> BLOCKED" if r["blocked"] else "")
        )
    print(f"{len(rows)} alert(s) at {a.min} or above in the last {a.hours:g} h")
    return 0


def main(argv=None):
    """Run the CLI; a bad input file or argument exits 2 with a one-line error instead of a traceback.

    Set AGENT_ECONOMY_DEBUG=1 to see the full traceback.
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        return _run(argv)
    except (OSError, ValueError, KeyError, csv.Error) as e:
        if os.environ.get("AGENT_ECONOMY_DEBUG"):
            raise
        msg = e.args[0] if isinstance(e, KeyError) and e.args else e
        print(f"error: {msg}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
