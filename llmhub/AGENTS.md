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
- Config: `config.toml` in this directory is the tracked master
  (port, metrics, `[services]`, `[msb]`, `[repls]`/`[[repl]]`,
  `[[backend]]` list); `~/.config/llmhub/config.toml` is a symlink to it
  (`scripts/install.sh` wires it). Never put a literal `api_key` in it.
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
   response for non-streaming clients, records a row in `RequestLog`, and
   accumulates lifetime generated-token totals per provider group
   (`RequestLog.totals`, published as `/api/stats` `token_totals`). The totals
   survive restarts: `RequestLog(persist_path)` restores them from
   `llmhub-tokens.json` next to the config file at startup and saves
   atomically (tmp + rename) at most every `TOKEN_SAVE_INTERVAL_S` (30 s)
   after a change, plus once on shutdown; a corrupt or missing file starts
   from zero. Removing the file resets the totals. The group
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
4. A close-delimited upstream body (HTTP/1.0, or HTTP/1.1 `Connection:
   close` with no `Transfer-Encoding: chunked`; strata frames its SSE this
   way) ends at EOF, not at a zero-length chunk. The stream loop in
   `proxy_openai` must `break` on that EOF: an empty read with an empty
   buffer otherwise repeats forever at 100% CPU, starving the event loop so
   `/api/stats` stops answering and the client never receives its
   terminating `0\r\n\r\n` chunk even though every token was already
   forwarded. The chunked branch has no such trap because its zero-size
   chunk is an explicit `break`.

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
   is not used). Relief lines: EVERY slider bar carries one, drawn by
      `reliefLine` as a single black 1px stepped line over a light track
      (CSS `.bar.light` track, #d8d8d8): CPU temp, CPU load, CPU power, RAM,
      GPU load, GPU power, GPU VRAM, Disk I/O, Net I/O, CPU fan, Fans avg
      and GPU fan. The disk storage capacity bars (`.dbar`) are the one
      exception and carry no line. Each traces its own raw per-second
      history on the scale its bar reads: percent-of-capacity series on
      0-100 (`cpu_temp_c`, `cpu_pct`, `ram_pct`, `gpu_pct`, `vram_pct`,
      `io_disk_util`, `io_net_util`), the power series on its cap
      (`cpu_power_w` on `cpu_power_cap_w`, `power_w` on `power_cap_w`,
      stretched if a spike exceeds it), and the fan series on
      `fan_max_rpm`. The GPU load row's inline minigraph between label and
      value is gone: the bar relief carries the same `gpu_pct` series. The
      GPU temp slider traces `temp_c` on the 0-100 °C scale like the CPU
      temp slider. The
      percent scale
      takes 5 bands (0-30, 31-50, 51-70, 71-90, 91-100; a spike above full
      scale clamps into the top band): the bottom band hovers 1px above the
      slider bottom, clear of the black border, the top band 2px below the
      top, clear of the panel behind the slider, and the 4 intervals
      between put the middle band exactly at the slider's middle. `ram_pct` and `vram_pct` exist as sampler fields
      only to feed these lines; `run()` carries them into `hist`
      automatically.
      The CPU power slider value and displayed watts are the plain mean over
      `[metrics] cpu_power_window` (default 10 s), and its percent reads
      against an idle baseline `[metrics] cpu_power_base_w` (default 12 W):
      (w - base) / (cap - base), with the banded relief line tracing the raw
      `cpu_power_w` history on the same baseline scale. Dashboard-wise, the top
   row carries three panels left to right: the Speed tile (generated at
   startup and inserted ahead of the static panels via
   `tilesDiv.insertBefore`), the GPU + inference panel (see quirk 5) and
   the Disk space panel (the storage capacity bars alone, `renderDiskTile`
   into `#disk-bars`, no relief line). The Temp, Load, I/O and GPU Power
   tiles were dropped and their readouts moved into the process
   row — CPU temp, load and power sliders, the GPU temp, load and power
   sliders, an I/O box holding the Disk I/O and Net I/O percent sliders
   together, and a Sensors box whose sys and first-two-SSD temps are now
   sliders too (`tempSlider`, 0-100 °C scale with the temp tier colors,
   tracing `sys_temp_c` / `ssd1_temp_c` / `ssd2_temp_c`; the scalar SSD
   twins exist because `ssd_temp_c` is a list of readings, not a series,
   and only scalars make clean history). Below them the CPU fan, the
   average of the remaining fans and the GPU fan are sliders (fill = rpm /
   `[metrics] fan_max_rpm`, default 2500; no tier colors, fan speed has no
   warn/crit meaning on that scale).
   `cpu_temp_c` is the CPU sensor, `temp_c` the GPU one; fan RPMs come from
   `fan*_input` across hwmons (`Sampler.fan_rpms` returns
   (cpu, avg-of-rest, gpu): the fan labeled "cpu" is the CPU fan, every
   other input — chassis, pump, GPU — averages into the second figure,
   zeros included, and the GPU fan is the first input whose hwmon name
   matches the card's hwmon name file).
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
   - The CPU power slider mirrors it too: `cpu_power_avg` over
     `[metrics] cpu_power_window` (default 10 s) in
     `Sampler._cpu_power_ring`; the displayed watts and the bar read that
     mean, the relief line over the bar keeps the raw `cpu_power_w`
     history, and the bar percent maps the idle baseline
     `[metrics] cpu_power_base_w` (default 12 W) to 0% and the RAPL cap to
     100%.
5. The "GPU + inference" panel sits beside the Speed tile inside the tiles
   grid (static markup in `#tiles`, the Speed tile appended at startup). It
   gathers, read-only: recent-window inference aggregates over the request
   log (ttft/decode p50/p95 via `pctile`, prompt-cache hit via `cacheHit`,
   in flight) and the two GPU facts no other box shows (`mem_activity`,
   `gfxclk`/`uclk`). The panel deliberately omits anything the Speed tile
   or the boxes below already show: decode/e2e/prefill/ttft and token
   totals live in the Speed tile, provider rows in the backends box, GPU
   compute/temp/power/VRAM (with the top-3 table) in the gpu-box. Queue
   depth is still published per backend from the vllm
   `num_requests_running`/`num_requests_waiting` gauges in
   `backend_metrics`, but nothing on the dashboard reads it since the
   infrow Providers block was dropped. The `throttling` bit stays
   unsurfaced: its offset-68 parse is unverified and reads True at idle.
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
   crit, chosen by `tier(kind, v)` against the live bands in `tierBands`
   (defaults load 50/90, store 85/95, temp 60/85 C; the server's `[tiers]`
   config overrides them and rides along in the stats payload as `tiers`,
   applied each tick). Marks apply as `.t-warn` / `.t-crit` on text and
   as background classes on `.bar` / `.dbar` fills via `setBar(id, pct)`.
       New percentage or temperature readouts MUST go through those helpers rather
       than inventing a threshold; the I/O sliders' server EWMA flags are the
       exception, already the same two colors.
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