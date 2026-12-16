# llmhub

Thin OpenAI-compatible proxy plus web dashboard for local LLM servers
(vllm, llama.cpp, paiton, strata, ...). Stdlib Python 3.12+ only, no
dependencies.

## Run

```
python3 ~/src/clojure/eca-setup/llmhub/llmhub.py            # config: ~/.config/llmhub/config.toml
python3 ~/src/clojure/eca-setup/llmhub/llmhub.py --config other.toml
```

- Dashboard: http://localhost:8377/
- OpenAI API for agents (constant port): http://localhost:8377/v1

## Systemd service

`../systemd/llmhub.service` (in the eca-setup repo) is the user-service
definition; the installed copy at `~/.config/systemd/user/llmhub.service` is a
symlink to it. Install or update:

```
ln -s ~/src/clojure/eca-setup/systemd/llmhub.service ~/.config/systemd/user/llmhub.service
systemctl --user daemon-reload
systemctl --user enable --now llmhub
```

The service runs `llmhub.py` against the default config; config edits need
`systemctl --user restart llmhub`. Logs go to the user journal
(`journalctl --user -u llmhub`).

## Configure backends

Edit `~/.config/llmhub/config.toml`, one `[[backend]]` per server, then
restart. Routing: request `model` matches a backend's `models` list or the
models the backend reports on `/v1/models`; otherwise the first online
backend wins (fine when one server runs at a time).

## What it does

- Proxies `/v1/*` to the selected backend, forcing SSE streaming upstream.
  Non-streaming clients get a reassembled JSON response.
- Per request it records: time, status, backend, prompt tokens, cached
  (reused) tokens, output tokens, tok/s (output / total duration), duration.
  Token counts come from the backend's `usage` when available
  (`stream_options.include_usage`), otherwise from chunk counting.
- Samples at 1 Hz from sysfs: GPU busy %, VRAM used/total, temps, power W
  and cap, CPU % and temp, CPU package power (RAPL), system temperature
  (Nuvoton NCT6687 "System" sensor, else acpitz), disk MB/s, free space for /home, /root and the
  second disk (override the mount list with `metrics.disks = ["/home",
  "/root"]`), system RAM, network rx/tx MB/s plus cumulative totals
  (loopback excluded), uptime, OS name, codename nickname, kernel and
  installed ROCm version, plus the top 10 processes by CPU and by resident
  memory. The GPU card is auto-detected (largest
  VRAM); override with `metrics.gpu_card`.
- Process CPU reads `/proc/<pid>/stat` utime+stime deltas between samples and
  divides by the thread count, so a column sums to about the system CPU %
  rather than to nproc x 100 %; resident memory is statm pages.
- Threshold colors are one palette everywhere: white while normal, orange at
  the warn mark, red at the critical mark. The marks are percent of capacity
  50/90 (CPU load, RAM, context fill), storage used 85/95 (disk space bars and
  the SMART USED column), and sensor temperature 60/85 C. The I/O tile keeps
  its server-side EWMA flags, which use the same orange/red pair against 0.6x
  and 1x of its own thresholds; the power tile uses the idle draw and the cap.
- The Speed tile leads with decode speed (pure generation tok/s), live while a
  request streams, and lists prefill, end-to-end tok/s and TTFT underneath;
  TTFT reads in milliseconds below a second and in seconds from a second up.
  Its labelled graph traces the decode speed of completed requests. The
  requests table carries the same figures per request, prefill before decode.
- Every metric tile except Disk space carries labelled graphs (swatch plus
  sensor name above each curve): Speed traces decode tok/s, GPU Power traces
  watts, Temp traces CPU (orange) and GPU (green) temperature, Load traces CPU
  and GPU percent in those same sensor colors, I/O traces the disk and net
  read/write pairs.
- Probes backends every 5 s on `/v1/models` and scrapes vllm
  `/metrics` for KV-cache usage, shown as the Context fill readout at the top
  right of the Speed tile. Each provider box carries the max context after its
  name, taken from the model it was last used with (green in the model line),
  or from its only model when it has never served a request; a provider
  serving several models with no recorded use shows none. Sources are the
  `/v1/models` card fields (`max_model_len`, `context_length`,
  `max_context_length`) with vllm's `cache_config` label as fallback, folded
  into one card per model. The name line reads `local  context limit: 32K
  probe round trip: 12ms`; the probe figure is the time llmhub's own
  `/v1/models` request to that backend took, not a generation speed. The model
  line carries the url and the model names only.
- A two-panel row sits under the Disks box: a CPU load slider over the top 10
  processes by CPU, and a System RAM slider over the top 10 processes by
  memory. The CPU slider shows the mean of the last 30 s of samples
  (`[metrics] cpu_window`), named "CPU load (30 s avg)" the way the I/O tile
  names its averaging window; the Load tile keeps the instantaneous percent.
- The Disks box reads SMART wear counters per physical disk (power-on
  hours, TB written, percentage used, available spare, media errors,
  temp) via `sudo -n smartctl -j -a` on an interval (default 300 s,
  `[disk_health] interval`). It needs the passwordless sudoers rule
  `../scripts/llmhub-smartctl.sudoers` installed to
  `/etc/sudoers.d/llmhub-smartctl`; without it the panel shows the
  install hint. SATA disks report power-on hours only.
- The Services box runs `../scripts/check-services.sh` on an interval
  (default 15 s) and shows one row per repo-managed unit: green when the unit
  is active and enabled and its probe answers 2xx/3xx, orange when the enabled
  state is wrong or the port answers 4xx/5xx, red when the unit is not active
  or the probe never answered, grey when the systemd state is unreadable and
  only the probe verdict carries information. The panel border and title turn
  red while at least one unit is down and return to normal on the next run
  that reports none. It sits beside the provider boxes, above the requests
  table, which is the last block on the page. Configure with
  `[services] script` and `[services] interval`.
- The `jai-net` probe goes through the proxy (`http://healthcheck.jai-net/ via
  http://127.0.0.1:3128`), because an origin-form GET to a forward-proxy port
  answers 502 "Request destination unknown" even when the proxy is healthy. The
  addon (`bin/jai-net-log.py`) answers that host itself, so the 15 s poll needs
  no outbound connection and writes nothing into the audit log it would
  otherwise fill with probe rows.

## Notes / gaps

- PCIe tile shows link generation and width only; instantaneous PCIe MB/s
  is not exposed by this ROCm's gpu_metrics (fields unpopulated).
- "Experts in VRAM" row is a placeholder; no current backend exposes it.
- `fake-backend.py` is a tiny test server (`python3 fake-backend.py 9100`);
  it is tracked here and runnable straight from `llmhub/`.