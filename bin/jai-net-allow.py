"""jai-net-allow.py -- destination allowlist for the jail-facing proxy.

systemd/jai-net.service runs mitmproxy on 127.0.0.1:3128 for jail traffic. On
its own it is an open forward proxy: anything inside the jail can fetch any host
on the internet through it, which defeats the nft chain in jai/eca-netns.sh.
This addon closes that hole. Every CONNECT and every plain-HTTP request is
matched against bin/jai-net-allowlist.txt, and anything not listed gets a 403
plus a "deny" record in the audit log.

The host MCP bridges use a second proxy on 3129 with no allowlist, because the
fetch bridge has to reach arbitrary URLs by design.

Env:
  JAI_NET_ALLOWLIST      allowlist file
                         [default: /home/mj/.config/jai-net/allowlist.txt]
  JAI_NET_AUDIT_LOG      audit log denials are written to
                         [default: /home/mj/jai-net/audit.jsonl]
  JAI_NET_ALLOW_ENFORCE  0 to log denials without blocking (observe mode)
                         [default: enforce]

The allowlist is re-read when its mtime changes, so editing it needs no proxy
restart.
"""
import json
import os
import time

from mitmproxy import ctx, http

ALLOWLIST_PATH = os.environ.get(
    "JAI_NET_ALLOWLIST",
    "/home/mj/.config/jai-net/allowlist.txt",
)
LOG_PATH = os.environ.get(
    "JAI_NET_AUDIT_LOG",
    "/home/mj/jai-net/audit.jsonl",
)
ENFORCE = os.environ.get("JAI_NET_ALLOW_ENFORCE", "1") != "0"

# bin/jai-net-log.py answers this host locally, so it never leaves the proxy
# and must not be judged by the allowlist.
PROBE_HOST = "healthcheck.jai-net"

DENY_BODY = b"blocked by jai-net allowlist\n"


def _log(level, message):
    # This mitmproxy build takes one preformatted string per call: printf-style
    # arguments raise TypeError, and an exception inside a hook aborts it, which
    # would let the flow through unblocked. Logging must never be able to break
    # the deny, so the message is formatted here and any failure is swallowed.
    try:
        getattr(ctx.log, level)(message)
    except Exception:
        pass


def _read_rules(path):
    """Parse the allowlist into (exact hosts, suffixes, host:port pairs)."""
    exact, suffixes, pinned = set(), set(), set()
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        _log("error", f"allowlist unreadable: {path}: {exc}")
        return exact, suffixes, pinned
    for raw in lines:
        rule = raw.split("#", 1)[0].strip().lower()
        if not rule:
            continue
        host, _, port = rule.partition(":")
        if not host:
            continue
        if port:
            pinned.add((host, port.strip()))
        elif host.startswith("."):
            suffixes.add(host[1:])
        else:
            exact.add(host)
    return exact, suffixes, pinned


class Allowlist:
    def __init__(self):
        self._rules = None
        self._mtime = None

    def _current(self):
        try:
            mtime = os.stat(ALLOWLIST_PATH).st_mtime
        except OSError:
            mtime = None
        if self._rules is None or mtime != self._mtime:
            self._rules = _read_rules(ALLOWLIST_PATH)
            self._mtime = mtime
            _log("info", f"allowlist reloaded from {ALLOWLIST_PATH}")
        return self._rules

    @staticmethod
    def _allowed(host, port, rules):
        exact, suffixes, pinned = rules
        host = (host or "").lower()
        if (host, str(port)) in pinned:
            return True
        if host in exact:
            return True
        return any(host == base or host.endswith("." + base) for base in suffixes)

    def _deny(self, flow, host, port):
        # The record is written before anything else: it is the evidence that
        # the deny happened, and it must survive a logging failure.
        record = {
            "src": "deny",
            "host": host,
            "port": port,
            "pretty": flow.request.pretty_host,
            "flow_id": flow.id,
            "connection_id": flow.client_conn.id,
            "ts": time.time(),
        }
        try:
            with open(LOG_PATH, "a") as handle:
                handle.write(json.dumps(record) + "\n")
        except OSError as exc:
            _log("error", f"cannot write deny record: {exc}")
        _log("warn", f"deny {host}:{port}")
        if ENFORCE:
            flow.response = http.Response.make(
                403, DENY_BODY, {"Content-Type": "text/plain"}
            )

    def _check(self, flow):
        host = flow.request.host
        port = flow.request.port
        if host == PROBE_HOST:
            return
        if self._allowed(host, port, self._current()):
            return
        self._deny(flow, host, port)

    def http_connect(self, flow: http.HTTPFlow):
        self._check(flow)

    def request(self, flow: http.HTTPFlow):
        # Plain HTTP reaches the proxy in absolute form; bin/jai-net-log.py
        # answers PROBE_HOST here too, so both hooks skip it.
        self._check(flow)


addons = [Allowlist()]