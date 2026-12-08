#!/usr/bin/env python3
"""fake-backend: minimal OpenAI-compatible SSE server for testing llmhub."""
import asyncio, json, sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9100

async def handle(r, w):
    head = b""
    while b"\r\n\r\n" not in head:
        c = await r.read(65536)
        if not c: return
        head += c
    hdr, rest = head.split(b"\r\n\r\n", 1)
    lines = hdr.split(b"\r\n")
    cl = 0
    for l in lines[1:]:
        if l.lower().startswith(b"content-length:"):
            cl = int(l.split(b":", 1)[1])
    body = rest
    while len(body) < cl:
        body += await r.read(cl - len(body))
    req = json.loads(body) if body else {}
    is_stream = req.get("stream")
    if req.get("path_is_models") or True:
        pass
    # crude routing: /v1/models handled by caller setting model="__models__"
    if is_stream:
        w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n")
        def chunk(b):
            return b"%x\r\n" % len(b) + b + b"\r\n"
        n = 20
        for i in range(n):
            obj = {"choices": [{"delta": {"content": f" tok{i}"}, "index": 0}]}
            data = chunk(b"data: " + json.dumps(obj).encode() + b"\n\n")
            w.write(data)
            await w.drain()
            await asyncio.sleep(0.05)
        usage = {"prompt_tokens": 123, "completion_tokens": n,
                 "total_tokens": 123 + n,
                 "prompt_tokens_details": {"cached_tokens": 40}}
        w.write(chunk(b"data: " + json.dumps({"choices": [], "usage": usage}).encode() + b"\n\n"))
        w.write(chunk(b"data: [DONE]\n\n"))
        w.write(b"0\r\n\r\n")
        await w.drain()
    else:
        obj = {"id": "x", "object": "chat.completion", "created": 0,
               "model": req.get("model", "fake"),
               "choices": [{"index": 0, "message": {"role": "assistant", "content": "hello from fake"}, "finish_reason": "stop"}],
               "usage": {"prompt_tokens": 123, "completion_tokens": 4, "total_tokens": 127}}
        payload = json.dumps(obj).encode()
        w.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(payload) + payload)
        await w.drain()
    w.close()

async def main():
    s = await asyncio.start_server(handle, "127.0.0.1", PORT)
    async with s:
        await s.serve_forever()

asyncio.run(main())