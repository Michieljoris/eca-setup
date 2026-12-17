import json, os, time
from mitmproxy import http, tcp
from mitmproxy.proxy import server_hooks  # type only

# systemd/jai-net.service logs the jail proxy here by default; the second proxy
# for the host MCP bridges (systemd/jai-net-mcp.service) sets JAI_NET_AUDIT_LOG
# so the two logs stay separate and audit-view can label each row's source.
LOG = os.environ.get("JAI_NET_AUDIT_LOG", "/home/mj/jai-net/audit.jsonl")

# scripts/check-services.sh health-checks the proxy through this host, and the
# llmhub dashboard runs that script every 15 s. The proxy answers the host
# itself (see request below), so the probe needs no DNS lookup and no outbound
# connection, and it stays out of the audit log — logged, the poll buries the
# traffic the log exists to show.
PROBE_HOST = "healthcheck.jai-net"

# TCP is a stream, so protocol prefixes can be fragmented. Keep only enough
# bytes in memory to classify SSH and native Git, never in the audit log.
PREFIX_LIMIT = 64
_TUNNELS = {}


def _write(**rec):
    rec["ts"] = time.time()
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")


def _ids(flow):
    # A CONNECT HTTPFlow and its child TCPFlow have different flow IDs, but
    # mitmproxy preserves the client connection ID across that transition.
    return {"flow_id": flow.id, "connection_id": flow.client_conn.id}


def _destination(address):
    if not address:
        return {"host": None, "port": None}
    return {"host": address[0], "port": address[1]}


def _is_probe(flow: http.HTTPFlow) -> bool:
    return flow.request.host == PROBE_HOST


def http_connect(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    _write(src="connect", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           **_ids(flow))
    # return None to let it through;
    # flow.response = http.Response.make(403) to abort


def http_connected(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    _write(src="connect_result", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           status=flow.response.status_code if flow.response else None,
           **_ids(flow))


def http_connect_error(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    _write(src="connect_error", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           status=flow.response.status_code if flow.response else None,
           error=str(flow.error) if flow.error else None,
           **_ids(flow))


def request(flow: http.HTTPFlow):
    # Answer the health check locally: a 200 with no upstream hop. Fires only
    # for PROBE_HOST, so real traffic still goes out to the network.
    if _is_probe(flow):
        flow.response = http.Response.make(
            200, b"ok\n", {"Content-Type": "text/plain"})


def server_connect(data):
    _write(src="server", addr=str(data.server.address),
           sni=data.server.sni, server_id=data.server.id)


def requestheaders(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    # Metadata only: never log request bodies, headers. The query string IS
    # logged (full flow.request.path); it may carry ids or short tokens.
    path = flow.request.path
    # OpenAI-style completions calls are not interesting to log; host and
    # port may change, but the path suffix is the stable marker.
    if path.split("?", 1)[0].endswith("/v1/chat/completions"):
        return
    _write(src="http", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           method=flow.request.method, path=path, **_ids(flow))


def response(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    # Status code only, for incident triage: no sizes, no bodies.
    _write(src="response", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           method=flow.request.method, path=flow.request.path,
           status=flow.response.status_code, **_ids(flow))


def _classify_prefix(prefix):
    data = bytes(prefix)
    if data.startswith((b"SSH-2.0-", b"SSH-1.99-")):
        return {"protocol": "ssh", "evidence": "banner"}

    # Native Git starts with a four-byte pkt-line length followed by the
    # service name. Accept a direct service prefix as a defensive fallback.
    for offset in (0, 4):
        if offset and (len(data) < 5 or not all(
                b in b"0123456789abcdefABCDEF" for b in data[:4])):
            continue
        for operation in ("git-upload-pack", "git-receive-pack"):
            if data[offset:].startswith(operation.encode("ascii")):
                return {
                    "protocol": "git",
                    "operation": operation,
                    "evidence": "pkt-line" if offset else "service-prefix",
                }
    return None


def _tunnel_state(flow):
    return _TUNNELS.setdefault(flow.id, {
        "prefixes": {"client": bytearray(), "server": bytearray()},
        "bytes": {"client": 0, "server": 0},
        "protocol": None,
    })


def tcp_start(flow: tcp.TCPFlow):
    _tunnel_state(flow)


def tcp_message(flow: tcp.TCPFlow):
    message = flow.messages[-1]
    direction = "client" if message.from_client else "server"
    state = _tunnel_state(flow)
    state["bytes"][direction] += len(message.content)
    if state["protocol"]:
        return

    prefix = state["prefixes"][direction]
    if len(prefix) < PREFIX_LIMIT:
        prefix.extend(message.content[:PREFIX_LIMIT - len(prefix)])
    detected = _classify_prefix(prefix)
    if not detected:
        return

    state["protocol"] = detected["protocol"]
    _write(src="tunnel", direction=direction,
           **_destination(flow.server_conn.address), **_ids(flow), **detected)


def _tunnel_done(flow: tcp.TCPFlow, src):
    state = _TUNNELS.pop(flow.id, None)
    if state is None:
        return
    rec = {
        "src": src,
        "protocol": state["protocol"] or "unknown",
        "client_bytes": state["bytes"]["client"],
        "server_bytes": state["bytes"]["server"],
        "duration_ms": max(0, round((time.time() - flow.timestamp_created) * 1000)),
        **_destination(flow.server_conn.address),
        **_ids(flow),
    }
    if src == "tunnel_error" and flow.error:
        rec["error"] = str(flow.error)
    _write(**rec)


def tcp_end(flow: tcp.TCPFlow):
    _tunnel_done(flow, "tunnel_end")


def tcp_error(flow: tcp.TCPFlow):
    _tunnel_done(flow, "tunnel_error")
