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
- Config: `~/.config/llmhub/config.toml` (port, metrics, `[services]`,
  `[[backend]]` list). `config-example.toml` in the repo mirrors the live
  config; `config-test.toml` is a port-8378 copy for side-by-side runs.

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
6. `check_services` — daemon thread running `../scripts/check-services.sh`
   via `subprocess.run` every `[services] interval` seconds (default 15,
   floored at 5). `parse_check_services` splits each line on the literal
   ` enabled=` marker (state fields hold free text, not single tokens) and
   classifies each unit `ok` / `warn` / `bad` / `unknown`. The payload is
   published with one dict assignment, so dashboard readers never see a
   half-updated set of rows.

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
   ROCm 10 — the PCIe tile was dropped because of this. System temp comes
   from the Nuvoton NCT chip (nct6687, `temp*_label` == "System"; acpitz as
   fallback); CPU power comes from Intel RAPL
   `energy_uj` deltas (`find_rapl_package`, wrap handled via
   `max_energy_range_uj`; the kernel exposes it 0400 root-only, so
   `scripts/60-powercap.rules` must be installed to `/etc/udev/rules.d` and
   triggered once — without it `cpu_power_w` stays None and the Power tile
   degrades to GPU-only). Dashboard-wise, CPU temp and system temp share
   the GPU temp tile (`Temp`: headline `Sys / CPU / GPU`, second line
   `SSDn ...` in the headline font and color via class `.sub.temp-line`),
   CPU power is added to the GPU power tile
   (`Power`, headline = total), and the GPU/CPU load tiles were merged into
   one `Load` tile (headline `CPU / GPU`, plus one labelled graph per sensor:
   `TILES[].graphs` = `[{histKey, label, color}]`, rendered as a `.graph`
   caption + canvas pair each; GPU keeps the green curve, CPU is orange).
   VRAM was folded into the GPU power tile
   (`GPU Power (VRAM)`); the VRAM tile and its sparkline were dropped. The
   tile is `subonly` (`TILES` flag): no total-watts headline, and the
   sub-line carries the headline font, color and placement via class
   `.sub.promoted`. The sub-line is built by `renderPowerSub` (not the
   generic loop): GPU watts turn orange (`.over`) when over the power cap,
   VRAM used/total follows in parens at title size (`.sm`, 13 px), no
   per-item GPU/VRAM words since the title carries them. The tile keeps the
   power sparkline.
2. tok/s in the table is output/total-duration (end-to-end). DECODE is
   (output-1)/(last-first token); PREFILL is prompt/TTFT and is only
   meaningful on multi-K prompts.
3. The Speed tile is rendered by `renderSpeedTile`, not by the generic tile
   loop: `TILES` carries only its key and label, and the tile is built at
   startup with a headline value, a unit span, and a `.statrow` figure row
   (`tileRefs.speed` exposes `unit` and `stat`). Its sparkline traces the
   decode speed of completed requests taken from `/api/stats` `requests`
   (newest-first, so reverse it), with the live estimate appended; the server
   stores no speed history in the sampler. Live rows carry `output`, `ttft`,
   and `since_first_tok`, which is what makes the live decode estimate
   `(output - 1) / since_first_tok` possible.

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
4. Services box: unit states need the systemd user bus, so inside the ECA
   sandbox every row lands in `unknown` and only the probe column carries
   meaning; on the host the same code yields `ok`/`warn`/`bad`. Render check
   without a browser session:
   `google-chrome --headless=new --no-sandbox --window-size=1400,1200 --screenshot=/tmp/dash.png --virtual-time-budget=8000 http://localhost:8378/`.

## Conventions

1. Keep the single-file, stdlib-only design.
2. Dashboard styling: dark `#0b0b0b` bg, teal `#3fe0a5` accent, orange
   `#f2b04c` for temperature/tx overlays, ui-monospace font.
3. New sampler fields: add to `Sampler.sample()` only; history keys flow
   into `/api/stats` automatically, but the dashboard's `histKey` map in
   `dashboard.html` needs a matching entry for sparklines.
4. Backend additions are config-only (`[[backend]]` blocks); avoid
   hardcoding names other than in docs/tests.
5. Periodic threads publish a whole payload dict in one assignment; never
   mutate the published structure in place, because `/api/stats` reads it
   from the event loop while the thread is filling it.