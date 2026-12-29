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

The tracked master config is `llmhub/config.toml` in this directory; the
live path `~/.config/llmhub/config.toml` is a symlink to it
(`scripts/install.sh` wires it, `--force` backs up a stray live copy).
Edit the repo copy, one `[[backend]]` per server, then restart. Backends
themselves come from the ECA `config.json` providers (see `[eca] config`),
so model lists are not duplicated. The file is tracked: `api_key` values
stay `${cmd:...}` / `${ENV_VAR}` substitutions, never literals.

### Provider preference order

Backends are kept in a preference order, local first and the paid internet
provider last: `paiton`, `unsloth`, `strata`, `moonshot`, `openrouter`
(`BACKEND_ORDER` in `llmhub.py`). Override it with `[routing] order = [...]`;
names not listed keep their config order after the listed ones. The ECA
config.json provider order is not a preference (openrouter sits first there),
so without this the fallback would send every unqualified request to the
internet provider while a local server idled.

The order decides three things:

1. Fallback. A request whose `model` matches no backend goes to the highest
   preference **online** backend. An explicit `"backend"` field, a
   `name/model` alias, or a model-name match still wins first, and those
   steps also walk the backends in preference order, so a model declared on
   two providers resolves to the preferred one.
2. `/v1/models`. Only online backends are listed, in preference order. A
   configured provider that stops answering its probe (strata down, a vllm box
   rebooted) advertises nothing, so a client cannot pick a model the proxy
   cannot serve and have it land somewhere else. When no backend is online the
   list is empty.

   Every id is numbered with its provider's rank: `01/paiton/qwen4`,
   `05/openrouter/deepseek/deepseek-v4.1-flash-1214`. The rank comes from
   `BACKEND_ORDER`, not from how many models a server happens to list, so it
   never moves: paiton 01, unsloth 02, strata 03, moonshot 04, openrouter 05,
   whatever those servers serve today or next week. A dead provider simply
   leaves its block out of the answer. Sorting ids alphabetically keeps
   provider blocks contiguous and in rank order, so a model selector shows
   provider order whichever way it sorts; inside one block the order stays the
   declared or served order. Each entry repeats the numbers as fields,
   `provider_index` (rank) and `index` (position in this answer), for consumers
   that would rather read them than parse the id.
3. Dashboard. The backends strip and the footer list render in this order,
   preferred first. Offline providers stay listed with their error line, so a
   dead server is visible rather than missing.

### Mirroring the rank in the ECA config

The model keys declared under the `llmhub` provider in ECA's `config.json`
carry the same rank prefix, which is how their per-model settings attach:
`limit` (context and output), `extraPayload` and `variants` are keyed by the
exact model id, so a declared `paiton/qwen4` sitting next to a fetched
`01/paiton/qwen4` is a duplicate the settings never reach. Current keys:
`01/paiton/qwen4` and the three `05/openrouter/...` deepseek entries, with
`defaultModel: "llmhub/01/paiton/qwen4"`.

Change `BACKEND_ORDER` or `[routing] order` and those keys go stale: renumber
them to match, or the settings detach and the selector shows both forms.

The number never decides routing. `strip_rank()` removes the `NN/` prefix and
an `llmhub/` provider key, in either order, before matching, so `01/paiton/qwen4`,
a stale rank, the bare `paiton/qwen4` and `llmhub/paiton/qwen4` all reach the
same backend, and only the bare name is sent upstream.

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
  memory, and VRAM per compute client from the KFD sysfs table
  (`/sys/class/kfd/kfd/proc/<pid>/vram_*`, summed per pid) for the top 3 by
  VRAM. The GPU card is auto-detected (largest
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
  into one card per model. The figure uses the same decimal-K rounding as the
  rest of the dashboard, so it agrees with the limit a client reports for that
  backend (vllm's 499712-token window reads "500K" here and in ECA); hovering
  the label gives the exact token count. The name line reads
  `local  context limit: 500K  probe round trip: 12ms`; the probe figure is the time llmhub's own
  `/v1/models` request to that backend took, not a generation speed. The model
  line carries the url and the model names only.
- A two-panel row sits under the Disks box: the CPU load panel on the left
  (top 10 processes by CPU, empty space below it), and on the right a stacked
  column of two panels: the System RAM slider over the top 10 processes by
  memory, then the GPU VRAM slider over the top 3 processes by VRAM. The CPU
  slider shows the mean of the last 30 s of samples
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
- The Repls box sits above the Services box: `[[repl]]` config blocks
  (`name` + `dir`) list a project's dev JVM sandbox (`clj-<project>`, the
  `eca-clj-repl` box) even when it was never started, plus rows for the
  other sandboxes the msb poller sees. Rows are name-only; clicking one
  opens the log dialog, which carries the controls. For rows whose src dir
  is known the dialog offers three start/stop pairs — repl
  (`eca-clj-repl start|stop --dir`), reveal (`eca-reveal --dir`, stop kills
  the host GUI process) and flowstorm (`eca-flowstorm --dir`, same kill) —
  plus sandbox-level `msb start|stop|remove`. Reveal/flowstorm running states come
  from `pgrep -f` on the java command line, matched per project port from
  `.eca-ports.edn`, so hand-started GUIs are detected and killed too. Their
  start buttons stay greyed while the repl sandbox is stopped, since both
  GUIs need the dev JVM. Rows for sandboxes llmhub did not configure get
  their src dir guessed by stripping the `eca-`/`clj-` prefix and looking
  for the project under `[repls] roots` (default `~/src/clojure`); no guess
  means no buttons. The endpoint is `POST /api/repl?name=&kind=&action=`;
  the src dir always comes from config or the guess, never from the
  request. Note: llmhub launches the GUIs from the systemd user service, so
  the service environment needs `DISPLAY`/`WAYLAND_DISPLAY` for them to
  appear on the desktop.
- The Repls rows are fed by a poller that runs `msb list --running
  --format json` on an interval (default 15 s, `[msb] interval`; binary via
  `[msb] binary`, defaulting to PATH and then `~/.microsandbox/bin/msb`),
  merged with the configured `[[repl]]` entries. The log dialog captures
  `msb logs <name>` at click time, last 50 lines. `stop` keeps the sandbox:
  the poller remembers every name it
  has seen since startup, so a sandbox that drops out of `--running` stays
  listed with a grey dot and can be started again from its dialog. A start
  for a `clj-*` name goes through `eca-clj-repl start --dir` rather than
  `msb start`: the starter bakes the deps file into the boot job at create
  time and `msb start` takes no env, so the wrapper path is what lets
  `ECA_DEV_JVM_DEPS` reach a recreated box. llmhub points it at
  `<project>/.eca-dev-jvm.edn`, copied from the repo's
  `images/clojure/eca-dev-jvm.edn` on first use (never overwritten); a
  running box is left alone. The same env is set on the Repls-panel repl
  start. A sandbox
  removed outside llmhub is indistinguishable from a stopped one and lingers
  the same way until llmhub restarts. Names pass a strict allowlist regex
  before they reach an msb argv, and the endpoints are `/api/msb`,
  `/api/msb/logs`, `/api/msb/start`, `/api/msb/stop` and `/api/msb/rm`. A jailed llmhub cannot reach the msb storage root, so the
  rows stay empty with an error line there; the poller runs on the host.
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