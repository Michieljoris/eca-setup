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
   response for non-streaming clients, records a row in `RequestLog`, and
   accumulates lifetime generated-token totals per provider group
   (`RequestLog.totals`, published as `/api/stats` `token_totals`). The group
   comes from `backend_group()`: loopback or private-LAN host => `local`
   (paiton, strata, radiance, ...), any other host => `internet` (openrouter,
   moonshot, ...). Address-based, not name-based, so a backend added in
   config lands in the right group without touching a list.
5. Routing (`pick_backend`): request `"backend"` field, then `name/model`
   alias in the model string, then model-name match, then the highest
   preference online backend. Backends are matched by name from config, not
   URL.
5a. Preference order: `BACKEND_ORDER` (`paiton`, `unsloth`, `strata`,
   `moonshot`, `openrouter`), overridable with `[routing] order`. `load_config`
   sorts `cfg["backends"]` by it once, unlisted names keeping their config
   order after the listed ones (sort is stable), so every downstream walk of
   that list (fallback pick, model match, `/v1/models`, `/api/stats`, the
   dashboard strip) is already preference-ordered and must not re-sort. The
   ECA config.json provider order is not a preference; openrouter is first
   there, which would make the paid internet provider the default fallback.
5b. `/v1/models` (`build_models`) lists online backends only: a provider whose
   probe fails advertises no models, so a client cannot select a model the
   proxy cannot serve. `/api/stats` keeps offline backends (the dashboard shows
   their error line), which is the one place the full list is still wanted.
5c. Model ids are numbered with the provider rank: `build_models` prefixes each
   id (`01/paiton/qwen4`, `05/openrouter/...`). The rank is `BACKEND_ORDER`
   position, deliberately not a listing index: an index moves whenever a server
   serves a different number of models, and these ids are mirrored in the ECA
   config. Sorting alphabetically keeps provider blocks in rank order, which is
   what a model selector needs; inside a block the order stays declared/served.
5d. The ECA `config.json` keys under the `llmhub` provider mirror that rank
   (`01/paiton/qwen4`, the `05/openrouter/...` deepseek entries,
   `defaultModel: "llmhub/01/paiton/qwen4"`), because ECA keys per-model
   `limit`, `extraPayload` and `variants` off the exact model id. Reorder
   `BACKEND_ORDER` or `[routing] order` and those keys must be renumbered with
   it, or the settings detach and the selector shows ranked and bare duplicates.
5e. The number is decoration, never a routing input: `strip_rank()` peels `NN/`
   and a leading `llmhub/` (in either order) before matching, so ranked,
   stale-ranked and bare model strings all route the same and only the bare
   name goes upstream. Keep that invariant; if a change ever makes the number
   load-bearing, the ECA config breaks with it.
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
   degrades to GPU-only). The CPU power slider's cap comes from the RAPL
   long_term constraint (`constraint_0_max_power_uw`, PL1 125 W here;
   `constraint_0_power_limit_uw` reports an effectively unlimited value and
   is not used). POC relief lines: the CPU power bar carries a thin
   `cpu_power_w` history line over the fill (cap scale, stretched if a
   spike exceeds it), and the GPU load row carries an inline `gpu_pct`
   history line between label and value; both use `reliefLine`. Dashboard-wise, CPU temp and system temp share
   the GPU temp tile (`Temp`: headline `Sys / CPU / GPU`, second line
   `SSDn ...` in the headline font via class `.sub.temp-line`, one labelled
   graph per sensor — CPU first in orange, then GPU in green, the same sensor
   colors the Load tile uses; `cpu_temp_c` is the CPU sensor, `temp_c` the
   GPU one),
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
   per-item GPU/VRAM words since the title carries them. The tile keeps its
   power curve, now a labelled graph (`power (W)`) built the same way as the
   Load tile's.
2. tok/s in the table is output/total-duration (end-to-end). DECODE is
   (output-1)/(last-first token); PREFILL is prompt/TTFT and is only
   meaningful on multi-K prompts.
3. The Speed tile is rendered by `renderSpeedTile`, not by the generic tile
   loop: `TILES` carries its key, label and one `graphs` entry, and the tile
   is built at startup with a `.tilehead` header row (tile label left, the
   Context fill readout right: `ctx` percent, prompt tokens over the window,
   and a 4 px bar), a headline value, a unit span, and a `.statrow` figure
   row (`tileRefs.speed` exposes `unit` and `stat`). Its graph traces the
   decode speed of completed requests taken from `/api/stats` `requests`
   (newest-first, so reverse it), with the live estimate appended, and the
   swatch follows the curve colour while streaming; the server stores no
   speed history in the sampler. Live rows carry `output`, `ttft`,
   and `since_first_tok`, which is what makes the live decode estimate
   `(output - 1) / since_first_tok` possible. The tile also carries the
   cumulative generated-token line (`.toktotals`, 11 px, just under the
   tile label): local vs internet group totals and their sum from
   `/api/stats` `token_totals`, printed through `fmtK` with the exact
   counts on the hover title. The totals are lifetime (process), kept in
   `RequestLog.totals`, not derived from the 60-row `recent` window.
4. Smoothed/sourced numbers are easy to re-break:
   - The CPU load slider shows `cpu_pct_avg`, a wall-clock mean over
     `[metrics] cpu_window` (default 30 s) kept in `Sampler._cpu_ring` with
     timestamps and pruned on read; `cpu_pct` itself stays instantaneous for
     the Load tile and its graph.
   - The CPU temp slider mirrors it: `cpu_temp_avg`, a plain mean over
     `[metrics] cpu_temp_window` (default 10 s) kept in
     `Sampler._cpu_temp_ring`; `cpu_temp_c` stays instantaneous for the Temp
     tile. Both sliders share `Sampler._ring_mean`.
   - Provider context windows come from `b["ctx_window"]`, keyed by model id:
     `/v1/models` card fields first, then `backend_metrics()` reading
     `max_model_len` out of vllm's `cache_config` labels in the same single
     `/metrics` fetch that yields `kv_usage` (`kv_cache_usage` is now a thin
     wrapper over it). `ctxWindow()` in `dashboard.html` does a
     case-insensitive fallback lookup, and the figure prints through
     `fmtK()`, the dashboard's single decimal-K formatter. Decimal K is a
     compatibility requirement, not a style choice: a binary-K formatter here
     read vllm's 499712-token window as "488K" while ECA read the same window
     as "500K", so two screens disagreed about one backend. `fmtK(499712)`
     is "500K", which matches the client. The hover title carries the exact
     token count so the rounding stays auditable. The
     number sits after the provider name and follows the last-used model
     (single-model providers fall back to that model), because the window is a
     property of the model actually being served, not of the provider.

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
   Snap-wrapped browsers and Chrome crash inside the ECA jail
   (`generateSystemKey: cannot parse mountinfo`), so a JS-level render check
   is the fallback: load `dashboard.html` in jsdom with `beforeParse`
   stubbing `window.fetch` (a synthetic `/api/stats` payload),
   `HTMLCanvasElement.prototype.getContext` and `setInterval`, then assert on
   the built DOM.

## Conventions

1. Keep the single-file, stdlib-only design.
2. Dashboard styling: dark `#0b0b0b` bg, teal `#3fe0a5` accent, orange
   `#f2b04c` for temperature/tx overlays, ui-monospace font.
2a. Threshold highlighting is one palette: white normal, orange warn, red
   crit, chosen by `tier(kind, v)` against the `TIERS` table (load 50/90,
   store 85/95, temp 60/85 C) and applied as `.t-warn` / `.t-crit` on text and
   as background classes on `.bar` / `.dbar` fills via `setBar(id, pct)`.
   New percentage or temperature readouts MUST go through those helpers rather
   than inventing a threshold; the I/O tile's server EWMA flags and the power
   tile's idle/cap marks are the exceptions, already the same two colors.
3. New sampler fields: add to `Sampler.sample()` only; history keys flow
   into `/api/stats` automatically, and a tile shows one through its
   `TILES[].graphs` entry (`{histKey, label, color}`). Structured fields
   (lists of rows, like `top_procs` and `gpu_procs`) are skipped by
   `Sampler.run` when it fills the history deques, so they stay out of
   `/api/stats` `hist`.
4. Backend additions are config-only (`[[backend]]` blocks); avoid
   hardcoding names other than in docs/tests and `BACKEND_ORDER`, which is the
   one name list on purpose: it is a preference, not a backend definition, and
   `[routing] order` overrides it without a code change.
5. Periodic threads publish a whole payload dict in one assignment; never
   mutate the published structure in place, because `/api/stats` reads it
   from the event loop while the thread is filling it.