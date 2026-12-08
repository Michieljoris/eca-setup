# AGENTS.md — notes for coding agents working on llmhub

## Layout

- `llmhub.py` — the entire server. Single file, Python stdlib only
  (target 3.12+, developed and tested on 3.14). No pip dependencies;
  keep it that way.
- `dashboard.html` — the web UI, loaded at startup (`--html` overrides;
  otherwise read from the directory next to `llmhub.py`).
- `fake-backend.py` — minimal OpenAI-compatible SSE server for testing
  without a GPU (`python3 fake-backend.py 9100`).
- `../systemd/llmhub.service` — the systemd user unit, tracked one directory
  up in the eca-setup repo; `~/.config/systemd/user/llmhub.service` is a
  symlink to it, and its `ExecStart` names
  `~/src/clojure/eca-setup/llmhub/llmhub.py` directly, so edits here take
  effect on restart with no path indirection.
- Config: `~/.config/llmhub/config.toml` (port, metrics, `[[backend]]`
  list). `config-example.toml` in the repo mirrors the live config;
  `config-test.toml` is a port-8378 copy for side-by-side runs.

## Architecture

1. `Sampler` — daemon thread, 1 Hz, reads sysfs/hwmon//proc directly
   (no shelling out; `rocm-smi` is deprecated). GPU card auto-detected as
   the drm card with the largest VRAM. Results land in a shared dict with
   bounded history deques (`HISTORY = 120`).
2. `probe_backends` — daemon thread; every 5 s GETs each backend's
   `/v1/models` (health, served models, context window) and scrapes
   vllm `/metrics` for KV-cache usage.
3. `handle_client` — asyncio HTTP server, hand-rolled request parsing
   (no aiohttp). Routes: `/` and `/api/stats` for the dashboard,
   everything else under `/v1/` goes to `proxy_openai`.
4. `proxy_openai` — forces `stream: true` + `stream_options.include_usage`
   upstream, decodes chunked SSE, timestamps tokens, reassembles a JSON
   response for non-streaming clients, records a row in `RequestLog`.
5. Routing (`pick_backend`): request `"backend"` field, then `name/model`
   alias in the model string, then model-name match, then first online
   backend. Backends are matched by name from config, not URL.

## Python 3.14 gotchas (already hit once each)

1. `StreamReader.read(n)` semantics differ from expectations: it can
   return buffered data plus socket data in one call, and there is no
   `readexactly`-friendly buffering guarantee. Body reading in
   `handle_client` splits the head buffer manually — do not "simplify" it
   back to `readexactly`.
2. `asyncio.open_connection(host, port)` takes two args; passing a tuple
   fails with a confusing `inet_pton` TypeError.
3. `StreamReader` has no `.close()`; close the writer side.

## Metrics quirks

1. GPU metrics come from `/sys/class/drm/cardN/` (vram, busy, hwmon temp,
   power) plus a 120-byte binary `gpu_metrics` file parsed with struct at
   fixed offsets (see `read_gpu_metrics_bin`). Offsets follow
   `rsmi_gpu_metrics_t` v1; the PCIe bandwidth fields are unpopulated on
   ROCm 10 — the PCIe tile was replaced by CPU temp because of this.
2. tok/s in the table is output/total-duration (end-to-end). DECODE is
   (output-1)/(last-first token); PREFILL is prompt/TTFT and is only
   meaningful on multi-K prompts.
3. `speed` tile history is appended client-side (the server does not
   store live speed in the sampler).

## Testing

1. Run a second instance without touching the service:
   `python3 llmhub.py --config ~/.config/llmhub/config-test.toml`
   (port 8378).
2. Round trip: start `fake-backend.py`, post a chat completion with
   `"model": "fake"` or `"backend": "fake-test"`, then check the row in
   `/api/stats` (`requests`).
3. The installed service on 8377 does not hot-reload: after editing
   `llmhub.py` or `dashboard.html`, run
   `systemctl --user restart llmhub` (the ECA sandbox usually has no
   access to the user bus; ask the user or use the 8378 instance).

## Conventions

1. Keep the single-file, stdlib-only design.
2. Dashboard styling: dark `#0b0b0b` bg, teal `#3fe0a5` accent, orange
   `#f2b04c` for temperature/tx overlays, ui-monospace font.
3. New sampler fields: add to `Sampler.sample()` only; history keys flow
   into `/api/stats` automatically, but the dashboard's `histKey` map in
   `dashboard.html` needs a matching entry for sparklines.
4. Backend additions are config-only (`[[backend]]` blocks); avoid
   hardcoding names other than in docs/tests.