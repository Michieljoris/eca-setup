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
  installed ROCm version. The GPU card is auto-detected (largest
  VRAM); override with `metrics.gpu_card`.
- The Speed tile leads with decode speed (pure generation tok/s), live while a
  request streams, and lists prefill, end-to-end tok/s and TTFT underneath;
  TTFT reads in milliseconds below a second and in seconds from a second up.
  The sparkline traces the decode speed of completed requests. The requests
  table carries the same figures per request, prefill before decode.
- Probes backends every 5 s on `/v1/models` and scrapes vllm
  `/metrics` for KV-cache usage, shown as the Context fill bar.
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
  only the probe verdict carries information. Configure with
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