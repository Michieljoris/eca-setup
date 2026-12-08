import json, time
from mitmproxy import http
from mitmproxy.proxy import server_hooks  # type only

LOG = "/home/mj/jai-net/audit.jsonl"

def _write(**rec):
    rec["ts"] = time.time()
    with open(LOG, "a") as f:
        f.write(json.dumps(rec) + "\n")

def http_connect(flow: http.HTTPFlow):
    _write(src="connect", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host)
    # return None to let it through;
    # flow.response = http.Response.make(403) to abort

def server_connect(data):
    _write(src="server", addr=str(data.server.address),
           sni=data.server.sni)

def requestheaders(flow: http.HTTPFlow):
    # Metadata only: never log request bodies, headers, or query strings.
    path = flow.request.path.split("?", 1)[0]
    # OpenAI-style completions calls are not interesting to log; host and
    # port may change, but the path suffix is the stable marker.
    if path.endswith("/v1/chat/completions"):
        return
    _write(src="http", host=flow.request.host,
           port=flow.request.port, pretty=flow.request.pretty_host,
           method=flow.request.method, path=path)
