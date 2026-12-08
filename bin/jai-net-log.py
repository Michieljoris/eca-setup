import json, time
from mitmproxy import http
from mitmproxy.proxy import server_hooks  # type only

LOG = "/home/mj/jai-net/audit.jsonl"

# scripts/check-services.sh health-checks the proxy through this host, and the
# llmhub dashboard runs that script every 15 s. The proxy answers the host
# itself (see request below), so the probe needs no DNS lookup and no outbound
# connection, and it stays out of the audit log — logged, the poll buries the
# traffic the log exists to show.
PROBE_HOST = "healthcheck.jai-net"

def _write(**rec):
    rec["ts"] = time.time()
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")

def _is_probe(flow: http.HTTPFlow) -> bool:
    return flow.request.host == PROBE_HOST

def http_connect(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    _write(src="connect", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host)
    # return None to let it through;
    # flow.response = http.Response.make(403) to abort

def request(flow: http.HTTPFlow):
    # Answer the health check locally: a 200 with no upstream hop. Fires only
    # for PROBE_HOST, so real traffic still goes out to the network.
    if _is_probe(flow):
        flow.response = http.Response.make(
            200, b"ok\n", {"Content-Type": "text/plain"})

def server_connect(data):
    _write(src="server", addr=str(data.server.address),
           sni=data.server.sni)

def requestheaders(flow: http.HTTPFlow):
    if _is_probe(flow):
        return
    # Metadata only: never log request bodies, headers, or query strings.
    path = flow.request.path.split("?", 1)[0]
    # OpenAI-style completions calls are not interesting to log; host and
    # port may change, but the path suffix is the stable marker.
    if path.endswith("/v1/chat/completions"):
        return
    _write(src="http", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           method=flow.request.method, path=path)
