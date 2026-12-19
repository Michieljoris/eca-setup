# llmhub dashboard: candidate data for future additions

Assessment of what else the dashboard could show, made against this box
(Radeon AI Pro R9700, ROCm 10.2, i5-13600K, 92 GB RAM + 55 GB swap,
Ubuntu 26.04). Availability probes ran live on 2026-12-19. Four tiers,
cheapest first.

## Tier A: already sampled, not displayed (render-only)

The `gpu_metrics` binary parser (`read_gpu_metrics_bin` in `llmhub.py`)
already extracts fields no tile shows.

| Field | Live value | Where it fits |
|-------|-----------|---------------|
| `gfxclk` / `uclk` | 1124 MHz / 25 | Load tile sub-line, or the GPU VRAM panel headline |
| `temp_hotspot_c` | 55 | Temp tile already takes hwmon max; hotspot is the more meaningful junction number |
| `mem_activity` (umc) | 0 % | VRAM bandwidth busy; complements `gpu_pct` (compute busy). A decode-bound LLM shows high mem, low compute |
| `throttling` bit | reads True at idle | Risk: the offset-68 parse is unverified; the bit is likely a false positive (51 W idle, no cause to throttle). Verify the offset against `rsmi_gpu_metrics_t` v1 before surfacing it |

## Tier B: free sparklines

`vram_used_gb` already flows into the history deques, so the GPU VRAM
panel can carry a `vram (GB)` graph with one graphs-style addition: zero
sampler work, same pattern as the Load tile.

## Tier C: new sampler fields, same sysfs/proc design

| Item | Source | Value |
|------|--------|-------|
| Swap used/total | `/proc/meminfo` `SwapTotal`/`SwapFree` (55 GB present) | Early thrash signal before OOM; a slider beside System RAM mirrors it exactly |
| PSI pressure | `/proc/pressure/{cpu,memory,io}` `avg10` | The single best "is the machine stalling" number; one row in the Load tile |
| Fan RPM | `amdgpu/fan1_input` (1 fan), `nct6687` (8 chassis fans) | Pairs with the temp story; chassis fans need a pick-one policy or a small list |
| Load average | `/proc/loadavg` | Trivial; disambiguates "CPU % low but box feels slow" |

## Tier D: proxy-specific, derived from data already collected

1. Per-backend queue depth: `probe_backends` already scrapes vllm
   `/metrics` for `kv_usage`; the same fetch carries
   `vllm:num_requests_running` and `vllm:num_requests_waiting` gauges.
   Show on the provider chip ("2 run / 1 wait") — directly explains why a
   backend feels slow.
2. Prompt-cache hit rate: `RequestLog` rows already carry `prompt` and
   `reused`; a rolling reused/prompt percentage per provider shows whether
   prefix caching is paying off.
3. TTFT / decode percentiles (p50/p95) over the recent-request window:
   the columns exist per row; an aggregate line under Recent requests
   turns the table into a trend.
4. In-flight request count per backend: derivable from live request state
   already in `RequestLog`.

## Not worth it on this stack

1. Per-process GPU utilization: KFD sysfs exposes VRAM only; per-pid
   GPU % needs the deprecated `rocm-smi` path the project deliberately
   avoids.
2. PCIe link stats: the parsed fields come back None on ROCm 10 (the PCIe
   tile was already dropped for this reason).
3. Per-core CPU, per-mount IOPS, per-connection net: noise at this
   sampling rate; the existing averages and EWMA flags carry the signal.

## Suggested order

Tier B (trivial), then D1 (queue depth, highest operational value), then
C1/C2 (swap + PSI).