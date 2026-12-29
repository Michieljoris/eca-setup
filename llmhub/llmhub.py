#!/usr/bin/env python3
"""llmhub: thin OpenAI-compatible proxy + web dashboard for local LLM servers.

- One fixed port for agents; backends (vllm, llama.cpp, paiton, strata, ...)
  are declared in ~/.config/llmhub/config.toml.
- Routes /v1/* by model name; streams SSE passthrough; measures TTFT, tok/s,
  token counts and keeps a recent-request log.
- Samples GPU (sysfs), CPU, disk and RAM at 1 Hz for a dark dashboard that
  mirrors the paiton dashboard screenshot.

Stdlib only. Run: python3 llmhub.py [--config path]
"""

import argparse
import asyncio
import collections
import glob
import ipaddress
import json
import os
import re
import shutil
import signal
import tempfile
import threading
import ssl
import stat as statmod
import struct
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

HISTORY = 120  # samples kept per metric for sparklines

_HERE = os.path.dirname(os.path.abspath(__file__))
# Provider preference order, local first and the paid internet fallback last.
# It decides three things: which online backend an unqualified request lands
# on, which backend wins when two declare the same model, and the order the
# backends appear in on the dashboard and in the /v1/models listing. Backend
# lists are derived from the ECA config.json, whose provider order is not a
# preference (openrouter happens to sit first there), so the order lives here
# instead. Override with [routing] order in the config; names not listed keep
# their config order after these.
BACKEND_ORDER = ["paiton", "unsloth", "strata", "moonshot", "openrouter"]
# Default source of the service-status box: the repo's own health gate, one
# directory up. Override with [services] script in the config.
SERVICES_SCRIPT = os.path.normpath(
    os.path.join(_HERE, "..", "scripts", "check-services.sh"))
SERVICES_INTERVAL = 15.0  # seconds between check-services.sh runs
MSB_INTERVAL = 15.0  # seconds between `msb list --running` polls
MSB_LOG_LINES = 50  # log lines shown when a sandbox row is clicked
# Sandbox names come back from the dashboard query string and reach the msb
# argv, so they are validated strictly: msb names are `[A-Za-z0-9][A-Za-z0-9_.-]*`
# in practice (eca-msb builds them as "eca-<project>"), anything else is a 400.
MSB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# [[repl]] rows (repl name + src dir) and the roots probed when guessing a
# sandbox's src dir from its name. The wrappers (eca-clj-repl, eca-reveal,
# eca-flowstorm) name their sandboxes clj-<project> / eca-<project> after
# basename(src dir), so the guess is: strip the prefix, look for the project
# name under each root. Override with [repls] roots.
REPL_ROOTS = [os.path.expanduser("~/src/clojure")]
REPL_STATE_TTL = 3.0  # seconds a pgrep verdict is cached (ticks run at 1 Hz)
# Host GUI detection: the wrappers exec clojure, whose java command line
# carries the -X main and the :port/:ws-port args from .eca-ports.edn, so a
# per-project pgrep -f distinguishes one project's reveal/flowstorm from
# another's (and catches ones started by hand in a terminal too).
REVEAL_PGREP = r"vlaaad\.reveal/remote-prepl.*:port %d"
FLOW_PGREP = r"flow-storm\.debugger\.main/start-debugger.*:ws-port %d"
SMART_INTERVAL = 300.0  # seconds between smartctl SMART health reads
# I/O tile thresholds ([io_alerts] in the config): EWMA of the 1 Hz
# percent-of-capacity utils (disk busy time, network share of link speed);
# "over" above 0.6x the threshold, "crit" once the threshold is held
# IO_HOT_K samples in a row, clearing below 0.9x.
IO_WINDOW_S = 10.0
# Smoothing window for the CPU load slider ([metrics] cpu_window): a plain
# mean of the 1 Hz cpu_pct samples whose timestamps fall inside the window,
# so a single busy second cannot spike the bar.
CPU_WINDOW_S = 30.0
# Smoothing window for the CPU temp slider ([metrics] cpu_temp_window): the
# same ring-style plain mean applied to the 1 Hz cpu_temp_c samples.
CPU_TEMP_WINDOW_S = 10.0
# Smoothing window for the CPU power slider ([metrics] cpu_power_window):
# the same ring-style plain mean applied to the 1 Hz cpu_power_w samples;
# the slider value and the displayed watts both read this mean.
CPU_POWER_WINDOW_S = 10.0
# Idle baseline of the CPU power scale ([metrics] cpu_power_base_w): the
# watts the package draws at rest. The slider percent and its relief graph
# read (w - base) / (cap - base), so idle sits at 0% instead of a fraction
# of the cap; default is the i5-13600K's rest draw, tune per machine.
CPU_POWER_BASE_W = 12.0
IO_DISK_THRESHOLD_PCT = 80.0
IO_NET_THRESHOLD_PCT = 80.0
IO_HOT_K = 3
# Tier bands for the slider green/yellow/red marks ([tiers] in the config):
# the same warn/crit pair the dashboard's tier() applies per metric family.
# load is percent of capacity (cpu, ram, gpu load, ctx fill), store is
# percent of storage used, temp is sensor degrees C on the 0-100 scale.
TIERS_DEFAULT = {
    "load":  {"warn": 50, "crit": 90},
    "store": {"warn": 85, "crit": 95},
    "temp":  {"warn": 60, "crit": 85},
}
# Full scales of the fan sliders ([metrics] fan_max_cpu_rpm /
# fan_max_system / fan_max_gpu_rpm): each bar fill is rpm against its
# own ceiling. Defaults are this machine's hardware specs: CPU fan 1250,
# the system fans average 1850, GPU fan 3000 (R9700).
FAN_MAX_CPU_RPM = 1250.0
FAN_MAX_SYSTEM_RPM = 1850.0
FAN_MAX_GPU_RPM = 3000.0
# Full scale of the Speed tile's Clocks slider ([metrics] gfx_max_mhz /
# mem_max_mhz): the gfx fill is gfxclk / gfx_max_mhz and the mem fill is
# uclk / mem_max_mhz, both against the card's known clocks instead of the
# recent-window maximum. Defaults are the Radeon AI PRO R9700 spec: 2920
# MHz boost and a 1280 MHz memory-controller clock (the raw uclk the
# driver publishes; the 2518 MHz "memory clock" in marketing tables is the
# effective data rate, not the controller frequency).
GPU_CLK_MAX_MHZ = 2920.0
GPU_MEM_CLK_MAX_MHZ = 1280.0
# Trend arrows on the I/O tile: "up"/"down" when the windowed EWMA moved
# more than this many percentage points since the window started, "flat"
# otherwise; no arrow until the window is full.
IO_TREND_STEP_PP = 1.0
# Internet speed ceiling (Mb/s) for the network utilization: the link speed
# is capped at this, so local traffic past the internet pipe still reads as
# "over capacity" (config: [io_alerts] net_link_mbps).
IO_NET_LINK_MBPS = 100.0
# Nominal disk capacity (MB/s) for the tile's derived speed line: the disk
# percent is busy time, so the speed shown is percent x this capacity
# (config: [io_alerts] disk_max_mbs). Used only when the disk's model is
# not in DISK_SPEED_MBS below.
IO_DISK_MAX_MBS = 500.0
# Reference sequential READ speeds (MB/s) by disk model substring, so the
# I/O tile's disk speed line uses the identified disk's spec instead of a
# single nominal constant. Matched case-insensitively against the model
# string from /sys/block/<dev>/device/model; extend as new disks appear.
DISK_SPEED_MBS = {
    "snv2s": 3500,          # Kingston NV2 (SNV2S1000G: 3500/2100 spec)
    "970 evo plus": 3500,
    "980 pro": 7000,
    "990 pro": 7450,
    "sn850x": 7300,
}
_MODEL_CACHE = {}


def disk_model(dev):
    """Model string for a block device ("" when unavailable), cached."""
    if dev in _MODEL_CACHE:
        return _MODEL_CACHE[dev]
    model = ""
    base = "/sys/block/" + dev
    for path in (base + "/device/model", base + "/model"):
        try:
            with open(path) as f:
                model = f.read().strip()
            if model:
                break
        except OSError:
            continue
    _MODEL_CACHE[dev] = model
    return model


def disk_capacity_mbs(dev):
    """Spec read speed (MB/s) for a block device's model, None unknown."""
    model = disk_model(dev).lower()
    for key, speed in DISK_SPEED_MBS.items():
        if key in model:
            return speed
    return None


# ---------------------------------------------------------------- config ----

def resolve_secret(value):
    """Expand a config secret: "${cmd:<shell>}" runs the shell command and
    uses its stdout; "${ENV_VAR}" reads the environment; otherwise literal."""
    if not value:
        return ""
    m = re.fullmatch(r"\$\{cmd:(.*)\}", value, re.S)
    if m:
        try:
            out = subprocess.run(["/bin/bash", "-c", m.group(1)],
                                 capture_output=True, text=True, timeout=5)
            return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    if value.startswith("${") and value.endswith("}"):
        return os.environ.get(value[2:-1], "")
    return value


def eca_backends(eca_path):
    """Derive llmhub backends from an ECA config.json's providers, so the
    model list is not duplicated between the two configs.

    - every provider except "llmhub" itself becomes a backend; the trailing
      "/v1" of its url is stripped (llmhub prepends the url path to the
      client's /v1/... request path);
    - declared models are the provider's model keys verbatim (a leading
      "~" is significant, e.g. openrouter "~deepseek/x" IDs);
      providers with "fetchModels": true may later expand to the full
      served list, others report declared models only;
    - the "llmhub" provider's "<backend>/<model>" alias entries are mapped
      onto the matching backend (openrouter/deepseek/... -> openrouter);
    - the provider "key" is resolved with resolve_secret (${cmd:...}).
    """
    with open(os.path.expanduser(eca_path)) as f:
        eca = json.load(f)
    providers = eca.get("providers") or {}
    backends = {}
    order = []
    for name, p in providers.items():
        if name == "llmhub" or not isinstance(p, dict):
            continue
        url = (p.get("url") or "").rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3].rstrip("/")
        if not url:
            continue
        models = [m for m in (p.get("models") or {})]
        backends[name] = {
            "name": name,
            "url": url,
            "models": models,
            "api_key": resolve_secret(p.get("key", "")),
            "fetch_served": p.get("fetchModels", True) is not False,
            "online": False,
            "latency_ms": None,
            "error": None,
            "served": [],      # models reported by the backend itself
            "ctx_window": {},  # model -> max_context_length (vllm /v1/models)
        }
        order.append(name)
    # alias entries under the "llmhub" provider: "<backend>/<model>".
    # "~" is significant (openrouter floating IDs like "~deepseek/x"
    # require it), so model names are kept verbatim.
    for m in ((providers.get("llmhub") or {}).get("models") or {}):
        prefix, sep, rest = m.partition("/")
        b = backends.get(prefix.lower())
        if sep and b and rest and rest not in b["models"]:
            b["models"].append(rest)
    return [backends[n] for n in order]


def load_config(path):
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    proxy = cfg.get("proxy", {})
    metrics = cfg.get("metrics", {})
    services = cfg.get("services", {})
    msb = cfg.get("msb", {})
    disk_health = cfg.get("disk_health", {})
    io_alerts = cfg.get("io_alerts", {})
    routing = cfg.get("routing", {})
    tiers = cfg.get("tiers", {})
    # Tier bands: defaults from TIERS_DEFAULT, per-family overrides from
    # [tiers] (warn/crit as numbers or per-family tables). warn is clamped
    # below crit so a misconfigured band cannot invert the marks.
    tiers_out = {k: dict(v) for k, v in TIERS_DEFAULT.items()}
    for kind, spec in tiers.items():
        if kind not in tiers_out or not isinstance(spec, dict):
            continue
        warn = spec.get("warn")
        crit = spec.get("crit")
        if warn is not None:
            tiers_out[kind]["warn"] = float(warn)
        if crit is not None:
            tiers_out[kind]["crit"] = float(crit)
        if tiers_out[kind]["warn"] >= tiers_out[kind]["crit"]:
            tiers_out[kind]["warn"] = tiers_out[kind]["crit"] * 0.5
    order = [str(n).lower() for n in (routing.get("order") or BACKEND_ORDER)]
    backends = []
    eca_path = (cfg.get("eca") or {}).get("config", "")
    if eca_path:
        try:
            backends.extend(eca_backends(os.path.expanduser(eca_path)))
        except (OSError, ValueError) as e:
            print(f"llmhub: cannot read eca config {eca_path}: {e}",
                  file=sys.stderr)
    for b in cfg.get("backend", []):
        entry = {
            "name": b.get("name", b.get("url", "?")),
            "url": b["url"].rstrip("/"),
            "models": list(b.get("models", [])),
            "api_key": resolve_secret(b.get("api_key", "")),
            "fetch_served": True,
            "online": False,
            "latency_ms": None,
            "error": None,
            "served": [],      # models reported by the backend itself
            "ctx_window": {},  # model -> max_context_length (vllm /v1/models)
        }
        prev = next((x for x in backends if x["name"] == entry["name"]), None)
        if prev:  # merge legacy block over the eca-derived one
            if b.get("api_key"):
                prev["api_key"] = entry["api_key"]
            prev["models"] = list({*prev["models"], *entry["models"]})
            continue
        backends.append(entry)
    # Preference order, not config order: the ECA config.json lists providers
    # alphabetically-ish (openrouter first), which would send every
    # unqualified request to the paid internet fallback while a local server
    # sits idle. Sort by BACKEND_ORDER (or [routing] order); unlisted names,
    # extra [[backend]] blocks for instance, keep their config order after the
    # listed ones, since sort() is stable.
    rank = {name: i for i, name in enumerate(order)}
    backends.sort(key=lambda b: rank.get(b["name"].lower(), len(rank)))
    return {
        "host": proxy.get("host", "0.0.0.0"),
        "port": int(proxy.get("port", 8377)),
        "interval": float(metrics.get("interval", 1.0)),
        "cpu_window": float(metrics.get("cpu_window", CPU_WINDOW_S)),
        "cpu_temp_window": float(metrics.get("cpu_temp_window", CPU_TEMP_WINDOW_S)),
        "cpu_power_window": float(metrics.get("cpu_power_window", CPU_POWER_WINDOW_S)),
        "cpu_power_base_w": float(metrics.get("cpu_power_base_w", CPU_POWER_BASE_W)),
        "gpu_card": metrics.get("gpu_card", ""),
        "fan_max_cpu_rpm": float(metrics.get("fan_max_cpu_rpm", FAN_MAX_CPU_RPM)),
        "fan_max_system": float(metrics.get("fan_max_system", FAN_MAX_SYSTEM_RPM)),
        "fan_max_gpu_rpm": float(metrics.get("fan_max_gpu_rpm", FAN_MAX_GPU_RPM)),
        "gfx_max_mhz": float(metrics.get("gfx_max_mhz", GPU_CLK_MAX_MHZ)),
        "mem_max_mhz": float(metrics.get("mem_max_mhz", GPU_MEM_CLK_MAX_MHZ)),
        "disks": list(metrics.get("disks", ["/home", "/root"])),
        "svc_script": services.get("script") or SERVICES_SCRIPT,
        "svc_interval": float(services.get("interval", SERVICES_INTERVAL)),
        "msb_binary": msb.get("binary") or shutil.which("msb")
        or (os.path.expanduser("~/.microsandbox/bin/msb")
            if os.path.exists(os.path.expanduser("~/.microsandbox/bin/msb"))
            else "msb"),
        "msb_interval": float(msb.get("interval", MSB_INTERVAL)),
        # [[repl]] name+dir blocks; dir is expanded and made absolute so the
        # wrappers get a canonical path (they cd -P it anyway).
        "repls": [{"name": str(r.get("name") or r.get("dir", "?")),
                   "dir": os.path.abspath(os.path.expanduser(r["dir"]))}
                  for r in cfg.get("repl", []) if r.get("dir")],
        "repl_roots": [os.path.abspath(os.path.expanduser(p))
                       for p in (cfg.get("repls") or {}).get("roots", REPL_ROOTS)],
        "dh_interval": float(disk_health.get("interval", SMART_INTERVAL)),
        "dh_smartctl": disk_health.get("smartctl", "smartctl"),
        "io_window": float(io_alerts.get("window_s", IO_WINDOW_S)),
        "io_disk_threshold_pct": float(
            io_alerts.get("disk_threshold_pct", IO_DISK_THRESHOLD_PCT)),
        "io_net_threshold_pct": float(
            io_alerts.get("net_threshold_pct", IO_NET_THRESHOLD_PCT)),
        "io_net_link_mbps": float(
            io_alerts.get("net_link_mbps", IO_NET_LINK_MBPS)),
        "io_disk_max_mbs": float(io_alerts.get("disk_max_mbs", IO_DISK_MAX_MBS)),
        "io_disk_exclude": [str(d) for d in io_alerts.get("disk_exclude", [])],
        "tiers": tiers_out,
        "backends": backends,
        "config_path": path,
    }


# ------------------------------------------------------------ gpu / sysfs ----

def find_gpu_card(explicit):
    if explicit:
        return explicit
    best, best_total = None, 0
    for entry in sorted(os.listdir("/sys/class/drm")):
        if not re.fullmatch(r"card\d+", entry):
            continue
        dev = f"/sys/class/drm/{entry}/device"
        try:
            with open(f"{dev}/mem_info_vram_total") as f:
                total = int(f.read())
        except OSError:
            continue
        if total > best_total:
            best, best_total = dev, total
    return best


def read_first_line(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def find_hwmon(dev):
    hwmons = os.path.join(dev, "hwmon")
    try:
        for h in sorted(os.listdir(hwmons)):
            if os.path.exists(os.path.join(hwmons, h, "temp1_input")):
                return os.path.join(hwmons, h)
    except OSError:
        pass
    return None


def find_fan_inputs():
    """(path, is_cpu, hwmon_name) triples for every fan*_input across
    hwmons; is_cpu is true when the fan's label contains "cpu" (the nct chip
    labels its CPU Fan) and hwmon_name is the hwmon's name file (amdgpu,
    nct6687, ...), which tells a GPU fan from a chassis fan. Empty on
    unreadable sysfs."""
    inputs = []
    try:
        for h in sorted(os.listdir("/sys/class/hwmon")):
            base = f"/sys/class/hwmon/{h}"
            name = read_first_line(f"{base}/name") or ""
            for f in sorted(os.listdir(base)):
                if f.startswith("fan") and f.endswith("_input"):
                    label = (read_first_line(
                        base + "/" + f[:-6] + "_label") or "").lower()
                    inputs.append((base + "/" + f, "cpu" in label, name))
    except OSError:
        pass
    return inputs


def find_ssd_hwmons():
    """hwmon dirs of NVMe SSD temperature sensors (one per drive)."""
    dirs = []
    try:
        for h in sorted(os.listdir("/sys/class/hwmon")):
            base = f"/sys/class/hwmon/{h}"
            if read_first_line(f"{base}/name") == "nvme":
                dirs.append(base)
    except OSError:
        pass
    return dirs


def ssd_nvme_controller(base):
    """NVMe controller name (nvme0, ...) an SSD hwmon's device symlink
    resolves to, so /proc/diskstats rows can be matched back to the same
    drive the hwmon reports temperature for."""
    try:
        return os.path.basename(os.path.realpath(base + "/device"))
    except OSError:
        return None


def find_cpu_hwmon():
    """Locate the CPU temperature sensor (coretemp / k10temp)."""
    try:
        for h in sorted(os.listdir("/sys/class/hwmon")):
            name = read_first_line(f"/sys/class/hwmon/{h}/name")
            if name in ("coretemp", "k10temp", "zenpower"):
                return f"/sys/class/hwmon/{h}"
    except OSError:
        pass
    return None


def find_sys_hwmon():
    """Locate a system/chassis temperature sensor (Nuvoton NCT, else acpitz)."""
    try:
        fallback = None
        for h in sorted(os.listdir("/sys/class/hwmon")):
            name = read_first_line(f"/sys/class/hwmon/{h}/name")
            if name and name.startswith(("nct6", "nct7")):
                return f"/sys/class/hwmon/{h}"
            if fallback is None and name == "acpitz":
                fallback = f"/sys/class/hwmon/{h}"
        return fallback
    except OSError:
        return None


def sys_temp_input(hwmon):
    """temp*_input path of the system sensor inside a hwmon dir.

    Nuvoton NCT6687 numbers its inputs by board header order and labels
    temp1 "CPU" (80 C at idle here); the chassis reading is the input whose
    label says "System". Fall back to the lowest-numbered input when no
    label matches, so acpitz (single unlabelled input) keeps working.
    """
    if not hwmon:
        return None
    default = None
    try:
        names = sorted(os.listdir(hwmon))
    except OSError:
        return None
    for f in names:
        if not f.endswith("_input") or not f.startswith("temp"):
            continue
        path = os.path.join(hwmon, f)
        label = (read_first_line(os.path.join(hwmon, f[:-6] + "_label")) or "").lower()
        if label in ("system", "sys", "system 1", "sys temp"):
            return path
        if default is None:
            default = path
    return default


def find_rapl_package():
    """Locate the RAPL CPU package powercap directory (intel-rapl:N)."""
    try:
        for d in sorted(os.listdir("/sys/class/powercap")):
            if d.startswith("intel-rapl:"):
                rest = d[len("intel-rapl:"):]
                if rest and ":" not in rest:  # package, not core/dram subdomain
                    return f"/sys/class/powercap/{d}"
    except OSError:
        pass
    return None


def read_gpu_metrics_bin(dev):
    """Parse gpu_metrics (struct rsmi_gpu_metrics_t prefix, base offset 4).

    Returns dict with activity, clocks, pcie link. Fields beyond the base
    section may be absent on some drivers.
    """
    out = {}
    try:
        with open(f"{dev}/gpu_metrics", "rb") as f:
            d = f.read()
    except OSError:
        return out
    if len(d) < 40:
        return out
    size, _fmt, _cont = struct.unpack("<HBB", d[:4])
    base = 4
    # temps (6 x u16), activity (3 x u16), avg power u16, energy u64
    te, th, tm, _vg, _vs, _vm, gfx_act, umc_act, mm_act, power = \
        struct.unpack("<HHHHHHHHHH", d[base:base + 20])
    out["temp_edge_c"] = te
    out["temp_hotspot_c"] = th
    out["activity"] = gfx_act
    out["mem_activity"] = umc_act
    out["power_w"] = power if power < 0xFFFE else None
    # walk forward for clocks / throttle / pcie link (v1 layout, 2-byte aligned)
    # base-relative offsets: current gfx clock 50, current mem clock 54,
    # throttle 66, pcie width 70, pcie speed 72. The old offsets (54/58)
    # landed one field late and reported the memory-clock minimums
    # (96/25 MHz) instead of the live clocks, so the readout never moved.
    if len(d) >= base + 74:
        cur_gfx, cur_uclk = struct.unpack("<HH", d[base + 50:base + 54])
        throttle = struct.unpack("<I", d[base + 66:base + 70])[0]
        pcie_w, pcie_s = struct.unpack("<HH", d[base + 70:base + 74])
        out["gfxclk"] = cur_gfx if cur_gfx < 0xFFFE else None
        # raw uclk is the memory-controller clock in real MHz: idle 417,
        # loaded 1280 (20.1 Gbps effective GDDR6 = 1280 x 4 transfers per
        # cycle / bus math aside, 1280 is the controller ceiling, not the
        # 2518 "effective" marketing figure). No scaling.
        out["uclk"] = cur_uclk if cur_uclk < 0xFFFE else None
        out["throttling"] = bool(throttle)
        out["pcie_width"] = pcie_w if pcie_w < 0xFFFE else None
        out["pcie_speed_gts"] = (pcie_s / 10.0) if pcie_s < 0xFFFE else None
    return out


DISK_FSTYPES = {"ext4", "xfs", "btrfs", "ext3", "ext2", "f2fs",
                "vfat", "exfat", "ntfs", "ntfs3"}


def real_mounts():
    """[(device, mountpoint)] for local disk mounts, one entry per device."""
    out, seen = [], set()
    try:
        with open("/proc/mounts") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mp, fstype = parts[0], parts[1], parts[2]
                if not dev.startswith("/dev/") or fstype not in DISK_FSTYPES:
                    continue
                if mp.startswith("/snap/") or mp == "/boot/efi" or dev in seen:
                    continue
                seen.add(dev)
                out.append((dev, mp))
    except OSError:
        pass
    return out


class Sampler:
    """1 Hz thread collecting system + GPU metrics into shared state."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.dev = find_gpu_card(cfg["gpu_card"])
        self.hwmon = find_hwmon(self.dev) if self.dev else None
        self.cpu_hwmon = find_cpu_hwmon()
        self.sys_temp_input = sys_temp_input(find_sys_hwmon())
        self.ssd_hwmons = find_ssd_hwmons()
        self.fan_inputs = find_fan_inputs()
        self.rapl_pkg = find_rapl_package()
        self.gpu_name = None
        if self.dev:
            u = read_first_line(f"{self.dev}/unique_id")
            self.gpu_name = "GPU" if u else "GPU"
            for cand in ("AMD Radeon", ):
                pass
        self.lock = asyncio.Lock()  # replaced in main; placeholder
        self.state = {}
        self._prev_cpu = None
        self._cpu_ring = collections.deque()   # [(time, cpu_pct)] for cpu_pct_avg
        self._cpu_temp_ring = collections.deque()  # [(time, cpu_temp_c)] for cpu_temp_avg
        self._cpu_power_ring = collections.deque()  # [(time, cpu_power_w)] for cpu_power_avg
        self._prev_rapl = None
        self._prev_disk = None
        self._prev_net = None
        self._prev_proc = None       # ({pid: (name, ticks, rss)}, time) for %CPU
        try:
            self._clk_tck = os.sysconf("SC_CLK_TCK")     # user ticks per second
            self._page_size = os.sysconf("SC_PAGE_SIZE")  # bytes per page
        except (ValueError, OSError, AttributeError):
            self._clk_tck, self._page_size = 100, 4096
        self._prev_gpu_bin = None
        self._prev_disk_util = None   # ({device: io_ms}, time) for util deltas
        self._prev_net_util = None    # ({iface: (rx, tx)}, time) for util deltas
        # I/O EWMA state per tracked key. "disk"/"net" are the top-line
        # percent-of-capacity series; "ssd1"/"ssd2" track the per-drive
        # utils of the Disk I/O slider's two bands. MB/s smoothing exists
        # for disk/net only.
        self._io_ewma = {"disk": None, "net": None,
                         "ssd1": None, "ssd2": None}  # smoothed utils, percent
        self._io_mbs_ewma = {"disk": None, "net": None}  # smoothed MB/s sums
        self._io_hot = {"disk": None, "net": None,   # None / "over" / "crit"
                        "ssd1": None, "ssd2": None}
        self._io_run = {"disk": 0, "net": 0,         # consecutive over-threshold
                        "ssd1": 0, "ssd2": 0}
        self._io_trend_ring = {                      # EWMA history for trends
            "disk": collections.deque(maxlen=int(self.cfg["io_window"]) + 1),
            "net": collections.deque(maxlen=int(self.cfg["io_window"]) + 1),
            "ssd1": collections.deque(maxlen=int(self.cfg["io_window"]) + 1),
            "ssd2": collections.deque(maxlen=int(self.cfg["io_window"]) + 1)}
        # NVMe controller each SSD hwmon maps to, aligned with ssd_hwmons,
        # so diskstats rows land on the same SSD1/SSD2 slots as the temps
        self.ssd_io_ctls = [ssd_nvme_controller(b) for b in self.ssd_hwmons]
        self._os_info = None
        self._rocm_checked = False
        self._rocm = None
        self._stop = False

    def gpu_label(self):
        # Try to name the card from unique_id via rocm, else generic.
        return self.gpu_name or "GPU"

    def cpu_pct(self):
        try:
            with open("/proc/stat") as f:
                line = f.readline()
        except OSError:
            return None
        parts = [int(x) for x in line.split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        if self._prev_cpu:
            pt, pi = self._prev_cpu
            dt, di = total - pt, idle - pi
            self._prev_cpu = (total, idle)
            return 0.0 if dt <= 0 else round(100.0 * (dt - di) / dt, 1)
        self._prev_cpu = (total, idle)
        return None

    def _ring_mean(self, ring, window_s, v):
        """Plain mean of the samples whose timestamps fall inside the last
        window_s seconds.

        Samples are kept with their timestamps and pruned on read, so the
        window stays wall-clock wide whatever the sampling interval is. The
        first samples average whatever has arrived, which keeps the slider
        moving instead of blank until the window fills.
        """
        now = time.time()
        if v is not None:
            ring.append((now, v))
        while ring and now - ring[0][0] > window_s:
            ring.popleft()
        vals = [x for _, x in ring if x is not None]
        if not vals:
            return None
        return round(sum(vals) / len(vals), 1)

    def cpu_pct_avg(self, pct):
        return self._ring_mean(self._cpu_ring, self.cfg["cpu_window"], pct)

    def cpu_temp_avg(self, temp):
        return self._ring_mean(self._cpu_temp_ring,
                               self.cfg["cpu_temp_window"], temp)

    def cpu_power_avg(self, power):
        return self._ring_mean(self._cpu_power_ring,
                               self.cfg["cpu_power_window"], power)

    def fan_rpms(self):
        """(CPU fan RPM, average RPM of the system fans, GPU fan RPM) for
        the Sensors box. The CPU fan is the fan input whose label contains
        "cpu". The GPU fan is the first fan input whose hwmon name matches
        the GPU card's hwmon (amdgpu), None when the card has no fan input;
        every input of the card's hwmon stays out of the average. The
        average — read out as "System fans avg" — covers the remaining fan
        inputs (chassis, pump) with 0 rpm excluded: stopped or empty
        headers would drag the mean down. Unreadable inputs are skipped.
        All None when no fan reports."""
        cpu, rest, gpu = None, [], None
        gpu_hwmon_name = None
        if self.hwmon:
            gpu_hwmon_name = read_first_line(f"{self.hwmon}/name")
        for path, is_cpu, hwmon_name in self.fan_inputs:
            v = read_first_line(path)
            if not (v and v.isdigit()):
                continue
            rpm = int(v)
            if is_cpu:
                if cpu is None:
                    cpu = rpm
                continue
            if gpu_hwmon_name and hwmon_name == gpu_hwmon_name:
                # the card's own fan inputs never join the average
                if gpu is None:
                    gpu = rpm
                continue
            if rpm > 0:
                rest.append(rpm)
        avg = round(sum(rest) / len(rest)) if rest else None
        return cpu, avg, gpu

    def nproc(self):
        try:
            return os.cpu_count()
        except OSError:
            return None

    def cpu_power_w(self):
        """CPU package power (W) from RAPL energy_uj delta; wraps at
        max_energy_range_uj. First sample returns None (baseline only)."""
        if not self.rapl_pkg:
            return None
        e = read_first_line(f"{self.rapl_pkg}/energy_uj")
        rng = read_first_line(f"{self.rapl_pkg}/max_energy_range_uj")
        if not (e and e.isdigit()):
            return None
        e = int(e)
        rng = int(rng) if rng and rng.isdigit() else 0
        if self._prev_rapl is None:
            self._prev_rapl = (e, rng)
            return None
        pe, prng = self._prev_rapl
        de = e - pe
        if de < 0 and (rng or prng):
            de += rng or prng
        self._prev_rapl = (e, rng)
        return round(max(0, de) / 1e6, 1)  # delta uJ per second of sampling

    def cpu_power_cap_w(self):
        """CPU package power cap (W) from the RAPL long_term constraint
        (constraint_0_max_power_uw, e.g. PL1 125 W on this i5); None when
        unreadable or unset (0). constraint_0_power_limit_uw is not used:
        the kernel reports an effectively unlimited value there."""
        if not self.rapl_pkg:
            return None
        v = read_first_line(f"{self.rapl_pkg}/constraint_0_max_power_uw")
        if not (v and v.isdigit()):
            return None
        w = int(v) / 1e6
        return round(w, 1) if w > 0 else None

    def disk_mbs(self):
        """Sum read/write deltas of real disks (nvme/sd/vd), MB/s. Devices
        listed in [io_alerts] disk_exclude, and names starting with such an
        entry (partitions), are skipped."""
        excl = self.cfg["io_disk_exclude"]
        try:
            with open("/proc/diskstats") as f:
                rows = [l.split() for l in f]
        except OSError:
            return None, None
        r = w = 0
        for p in rows:
            name = p[2]
            if any(name.startswith(d) for d in excl):
                continue
            if not (name.startswith("nvme") or name.startswith("sd")
                    or name.startswith("vd")):
                continue
            if re.fullmatch(r"\w+\d+", name) and not any(
                    name.endswith(s) for s in ("p1", "p2", "p3")):
                pass
            r += int(p[5]) * 512
            w += int(p[9]) * 512
        key = (r, w)
        if self._prev_disk:
            pr, pw = self._prev_disk
            self._prev_disk = key
            return (max(0, r - pr) / 1e6, max(0, w - pw) / 1e6)
        self._prev_disk = key
        return None, None

    def meminfo(self):
        try:
            with open("/proc/meminfo") as f:
                mi = dict(re.findall(r"^(\w+):\s+(\d+) kB", f.read(), re.M))
        except OSError:
            return None
        total = int(mi["MemTotal"]) / 1e6
        avail = int(mi.get("MemAvailable", 0)) / 1e6
        return total, total - avail

    def uptime(self):
        try:
            with open("/proc/uptime") as f:
                return float(f.read().split()[0])
        except OSError:
            return None

    def proc_snapshot(self):
        """{pid: (name, cpu_ticks, rss_bytes, io_bytes, ppid)} for every
        readable process.

        /proc/<pid>/stat fields start at index 3 after the ')' that closes
        comm, so utime/stime are fields[11]/[12], the parent pid is
        fields[1] and the resident page count comes from statm's second
        field. io_bytes is rchar+wchar from
        /proc/<pid>/io (bytes read/written over every channel: sockets,
        disks, pipes), None when the file is unreadable — only the service's
        own processes expose it, so the I/O ranking covers user processes.
        """
        out = {}
        try:
            pids = os.listdir("/proc")
        except OSError:
            return out
        for pid in pids:
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/stat") as f:
                    stat = f.read()
            except OSError:
                continue          # exited, or hidden by a restrictive proc mount
            lp, rp = stat.find("("), stat.rfind(")")
            if lp < 0 or rp <= lp:
                continue
            fields = stat[rp + 2:].split()
            if len(fields) < 22:
                continue
            try:
                ticks = int(fields[11]) + int(fields[12])
                rss = int(fields[21]) * self._page_size
                ppid = int(fields[1])
            except ValueError:
                continue
            io = None
            try:
                with open(f"/proc/{pid}/io") as f:
                    io_txt = f.read()
                rchar = wchar = 0
                for line in io_txt.splitlines():
                    key, _, val = line.partition(":")
                    if key == "rchar":
                        rchar = int(val)
                    elif key == "wchar":
                        wchar = int(val)
                io = rchar + wchar
            except (OSError, ValueError):
                io = None        # not our process, or it raced an exit
            out[pid] = (stat[lp + 1:rp], ticks, rss, io, ppid)
        return out

    def top_procs(self, limit=10):
        """Ranked lists over the process table: cpu_pct is each process's
        share of TOTAL cpu capacity (so the column sums to about s["cpu_pct"]
        rather than to nproc x 100 %), rss_mib is resident memory, and io_mbs
        is the per-process read+write byte rate in MB/s (rchar+wchar deltas
        from /proc/<pid>/io — mixed I/O: sockets, disks and pipes, not
        network-only, and only the service's own processes expose it). The
        first sample after start has no previous tick counts, so cpu_pct and
        io_mbs are None."""
        cur = self.proc_snapshot()
        prev, prev_at = self._prev_proc or ({}, None)
        at = time.time()
        dt = None if prev_at is None else at - prev_at
        self._prev_proc = (cur, at)
        n = self.nproc() or 1
        rows = []
        for pid, (name, ticks, rss, io, ppid) in cur.items():
            pct = None
            if dt and dt > 0 and pid in prev:
                pct = max(0.0, 100.0 * ((ticks - prev[pid][1]) / self._clk_tck)
                          / dt / n)
                pct = round(pct, 1)
            mbs = None
            if (dt and dt > 0 and pid in prev and io is not None
                    and prev[pid][3] is not None):
                mbs = round(max(0.0, (io - prev[pid][3]) / 1e6 / dt), 2)
            rows.append({"pid": int(pid), "name": name, "ppid": ppid,
                         "cpu_pct": pct, "rss_mib": round(rss / 1048576.0, 1),
                         "io_mbs": mbs})
        by_cpu = sorted((r for r in rows if r["cpu_pct"] is not None),
                        key=lambda r: -r["cpu_pct"])[:limit]
        by_ram = sorted(rows, key=lambda r: -r["rss_mib"])[:limit]
        # top 4 by byte rate for the Net I/O panel's table
        by_io = sorted((r for r in rows if r["io_mbs"] is not None),
                       key=lambda r: -r["io_mbs"])[:4]
        # identification fields for every ranked row: comm alone ("python")
        # says little, so each row also carries the full command line from
        # /proc/<pid>/cmdline (readable for own processes, None otherwise)
        # and the parent process name from the same snapshot; the I/O
        # tooltip and the snapshot dialogs show them
        def identify(r):
            try:
                with open(f"/proc/{r['pid']}/cmdline", "rb") as f:
                    raw = f.read()
                cmd = raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
                r["cmd"] = cmd[:200] or None
            except OSError:
                r["cmd"] = None
            parent = cur.get(str(r["ppid"]))
            r["parent"] = parent[0] if parent else None
        for r in by_cpu + by_ram + by_io:
            identify(r)
        return {"cpu": by_cpu, "ram": by_ram, "io": by_io,
                "procs": len(rows)}

    def kfd_gpu_procs(self):
        """VRAM per compute client from the KFD sysfs table, [(pid, vram_bytes)].

        /sys/class/kfd/kfd/proc/<pid>/ holds one directory per compute client
        with pasid, queues, and one suffixed counter file per queue group:
        vram_<gid> is the VRAM that client has mapped in bytes. A client can
        own several groups, so its total is the sum over vram_* files. Empty
        when no compute process is attached, or when the directory is not
        readable (the ECA sandbox cannot see the host's KFD table).
        """
        base = "/sys/class/kfd/kfd/proc"
        out = []
        try:
            pids = os.listdir(base)
        except OSError:
            return out
        for pid in pids:
            d = f"{base}/{pid}"
            try:
                names = os.listdir(d)
            except OSError:
                continue
            total = 0
            for n in names:
                if not n.startswith("vram"):
                    continue
                v = read_first_line(f"{d}/{n}")
                if v and v.isdigit():
                    total += int(v)
            if total:
                out.append((int(pid), total))
        return out

    def gpu_procs(self):
        """Top 3 processes by VRAM, attributed through the KFD client table.

        The KFD table gives pid and vram bytes but no process name, so each
        name is read back from /proc/<pid>/comm; a pid that already exited
        keeps its "pid <n>" placeholder. vram_mib follows the same MiB/GB
        rounding as the system-RAM rows, so one formatter renders both.
        """
        rows = []
        for pid, vram in self.kfd_gpu_procs():
            name = read_first_line(f"/proc/{pid}/comm") or f"pid {pid}"
            rows.append({"pid": pid, "name": name,
                         "vram_mib": round(vram / 1048576.0, 1)})
        rows.sort(key=lambda r: -r["vram_mib"])
        return rows[:3]

    def rocm_version(self):
        """Installed ROCm version, from the core package's version file."""
        for p in ("/opt/rocm/.info/version", "/opt/rocm/core/.info/version"):
            try:
                with open(p) as f:
                    return f.read().strip()
            except OSError:
                continue
        return None

    def os_release(self):
        """(display name, codename nickname, kernel version)."""
        pretty = nick = mascot = None
        try:
            with open("/etc/os-release") as f:
                txt = f.read()
            m = re.search(r'^PRETTY_NAME="([^"]+)"', txt, re.M)
            if m:
                pretty = m.group(1)
            m = re.search(r'^VERSION_CODENAME="?([\w.-]+)"?', txt, re.M)
            if m:
                nick = m.group(1)
            m = re.search(r'^VERSION="[^"]*\(([^)]+)\)"', txt, re.M)
            if m:
                mascot = m.group(1)
                if nick and mascot.lower().startswith(nick.lower()):
                    mascot = mascot[len(nick):].strip()
        except OSError:
            pass
        try:
            kernel = os.uname().release
        except OSError:
            kernel = None
        return pretty, nick, mascot, kernel

    def net_io(self):
        """(rx MB/s, tx MB/s, rx_total_bytes, tx_total_bytes), loopback
        excluded."""
        try:
            with open("/proc/net/dev") as f:
                lines = f.readlines()[2:]
        except OSError:
            return None, None, None, None
        rx = tx = 0
        for l in lines:
            name, _, rest = l.partition(":")
            name = name.strip()
            if name == "lo":
                continue
            fields = rest.split()
            if len(fields) >= 16:
                rx += int(fields[0])
                tx += int(fields[8])
        key = (rx, tx)
        if self._prev_net:
            prx, ptx = self._prev_net
            self._prev_net = key
            return (max(0, rx - prx) / 1e6, max(0, tx - ptx) / 1e6, rx, tx)
        self._prev_net = key
        return None, None, rx, tx

    def disk_utils(self):
        """{device: util}: busy-time percent per whole disk, delta of the
        io-ms counter (diskstats field 12) over the real elapsed time,
        capped at 100. Partitions are excluded (their io-ms double-counts
        the parent). Devices listed in [io_alerts] disk_exclude never enter
        the dict. Empty on the first sample or an unreadable source; the
        per-drive Disk I/O bands read this directly, the top-line disk
        number takes the max over the dict."""
        excl = self.cfg["io_disk_exclude"]
        try:
            with open("/proc/diskstats") as f:
                rows = [l.split() for l in f]
        except OSError:
            return {}
        now = time.time()
        cur = {}
        for p in rows:
            if len(p) <= 12:
                continue
            name = p[2]
            if any(name.startswith(d) for d in excl):
                continue
            if not re.fullmatch(r"(nvme\d+n\d+|sd[a-z]+|vd[a-z]+)", name):
                continue
            try:
                cur[name] = int(p[12])
            except ValueError:
                continue
        prev = self._prev_disk_util
        self._prev_disk_util = (cur, now)
        if prev is None:
            return {}
        pcs, pt = prev
        dt = (now - pt) * 1000.0
        if dt <= 0:
            return {}
        return {n: min(100.0, 100.0 * (io_ms - pcs.get(n, io_ms)) / dt)
                for n, io_ms in cur.items()}

    def net_util(self):
        """Percent-of-capacity network number: the busiest direction of the
        active interfaces with a known link speed, bytes delta * 8 over
        (speed Mb/s * elapsed s), capped at 100 (full duplex: rx and tx are
        separate lanes, so max not sum). Each link speed is capped at
        io_net_link_mbps (the internet pipe, default 100 Mb/s). None when no
        interface reports a usable speed (down, virtual, or -1)."""
        try:
            with open("/proc/net/dev") as f:
                lines = f.readlines()[2:]
        except OSError:
            return None
        now = time.time()
        cur = {}
        for l in lines:
            name, _, rest = l.partition(":")
            name = name.strip()
            if name == "lo":
                continue
            d = "/sys/class/net/" + name
            try:
                with open(d + "/operstate") as f:
                    if f.read().strip() != "up":
                        continue
                with open(d + "/speed") as f:
                    speed = int(f.read())
            except (OSError, ValueError):
                continue
            if speed <= 0:
                continue
            speed = min(speed, self.cfg["io_net_link_mbps"])
            fields = rest.split()
            if len(fields) >= 16:
                try:
                    cur[name] = (int(fields[0]), int(fields[8]), speed)
                except ValueError:
                    continue
        prev = self._prev_net_util
        self._prev_net_util = (cur, now)
        if prev is None:
            return None
        pcur, pt = prev
        dt = now - pt
        if dt <= 0:
            return None
        best = 0.0
        for name, (rx, tx, speed) in cur.items():
            prx, ptx = pcur.get(name, (rx, tx, speed))[:2]
            best = max(best,
                       100.0 * (rx - prx) * 8 / 1e6 / speed / dt,
                       100.0 * (tx - ptx) * 8 / 1e6 / speed / dt)
        return min(100.0, best)

    def _io_track(self, key, now, thr):
        """EWMA + hysteresis hot flag + window trend for one
        percent-of-capacity series. Returns (ewma, hot, trend); hot is
        "over" above 0.6x the threshold, "crit" once the threshold is held
        IO_HOT_K samples in a row, and clears below 0.9x so a single spike
        neither flickers red nor latches it on; trend is "up"/"down" when
        the EWMA moved more than IO_TREND_STEP_PP points since the window
        started, "flat" otherwise, None until the window is full. A None
        input (first sample, unreadable source) leaves the state untouched
        and returns (None, None, None)."""
        alpha = 2.0 / (self.cfg["io_window"] + 1.0)
        if now is None:
            return None, None, None
        ewma = self._io_ewma[key]
        ewma = now if ewma is None else ewma + alpha * (now - ewma)
        self._io_ewma[key] = ewma
        if ewma > thr:
            self._io_run[key] += 1
        else:
            self._io_run[key] = 0
        hot = self._io_hot[key]
        if hot == "crit":
            hot = "crit" if ewma >= 0.9 * thr else (
                "over" if ewma > 0.6 * thr else None)
        elif hot == "over" and ewma <= 0.6 * thr:
            hot = None
        if hot != "crit" and self._io_run[key] >= IO_HOT_K:
            hot = "crit"
            self._io_run[key] = 0
        elif hot != "crit" and ewma > 0.6 * thr:
            hot = "over"
        self._io_hot[key] = hot
        ring = self._io_trend_ring[key]
        ring.append(ewma)
        if len(ring) >= ring.maxlen:
            delta = ewma - ring[0]
            trend = ("up" if delta > IO_TREND_STEP_PP else
                     "down" if delta < -IO_TREND_STEP_PP else "flat")
        else:
            trend = None
        return ewma, hot, trend

    def io_watch(self, disk_now, net_now, disk_mbs=None, net_mbs=None):
        """EWMA of the percent-of-capacity utils and the MB/s sums over the
        io window, with hysteresis hot flags for the I/O tile. Returns
                    ((disk_avg, disk_hot, disk_mbs_avg, disk_trend),
                (net_avg, net_hot, net_mbs_avg, net_trend)); hot-flag and
            trend semantics live in _io_track. None inputs (first sample,
            unreadable source, unknown link speed) leave the corresponding
            state untouched."""
        alpha = 2.0 / (self.cfg["io_window"] + 1.0)
        out = []
        for key, now, thr, mbs in (
                ("disk", disk_now, self.cfg["io_disk_threshold_pct"], disk_mbs),
                ("net", net_now, self.cfg["io_net_threshold_pct"], net_mbs)):
            if mbs is not None:
                m_ewma = self._io_mbs_ewma[key]
                m_ewma = mbs if m_ewma is None else m_ewma + alpha * (mbs - m_ewma)
                self._io_mbs_ewma[key] = m_ewma
            else:
                m_ewma = self._io_mbs_ewma[key]
            ewma, hot, trend = self._io_track(key, now, thr)
            out.append((ewma, hot, m_ewma, trend))
        return out[0], out[1]

    def io_watch_ssd(self, ssd_utils):
        """Per-drive tracking for the Disk I/O slider's two bands:
        (avg, hot, trend) per slot of ssd_utils, in ssd_hwmons order (the
        same SSD1/SSD2 slots as the SSD temps), each on the disk busy
        threshold."""
        return [self._io_track(key, now, self.cfg["io_disk_threshold_pct"])
                for key, now in zip(("ssd1", "ssd2"), ssd_utils)]

    def disk_space(self):
        """Tracked mounts: config `disks` (default /home, /root) plus the
        second disk, the first real mount on a device other than /."""
        targets = list(self.cfg["disks"])
        try:
            root_dev = os.stat("/").st_dev
        except OSError:
            root_dev = None
        for dev, mp in real_mounts():
            if mp in targets:
                continue
            try:
                if root_dev is not None and os.stat(mp).st_dev == root_dev:
                    continue
            except OSError:
                continue
            targets.append(mp)
            break  # only one extra disk
        out = []
        for mp in targets:
            try:
                u = shutil.disk_usage(mp)
            except OSError:
                continue
            label = mp if len(mp) <= 16 else mp[:14] + "\u2026"
            out.append({"label": label,
                        "total_gb": round(u.total / 1e9, 1),
                        "free_gb": round(u.free / 1e9, 1)})
        return out

    def sample(self):
        s = {}
        dev = self.dev
        if dev:
            vram_used = read_first_line(f"{dev}/mem_info_vram_used")
            vram_total = read_first_line(f"{dev}/mem_info_vram_total")
            busy = read_first_line(f"{dev}/gpu_busy_percent")
            s["vram_used_gb"] = round(int(vram_used) / 1e9, 2) if vram_used else None
            s["vram_total_gb"] = round(int(vram_total) / 1e9, 2) if vram_total else None
            # percent of capacity for the VRAM slider's relief graph; run()
            # carries it into hist automatically
            s["vram_pct"] = (round(100.0 * int(vram_used) / int(vram_total), 1)
                             if vram_used and vram_total else None)
            s["gpu_pct"] = int(busy) if busy is not None else None
            gm = read_gpu_metrics_bin(dev)
            s.update({k: v for k, v in gm.items()})
            if self.hwmon:
                temps = []
                for h in sorted(os.listdir(self.hwmon)):
                    if h.startswith("temp") and h.endswith("_input"):
                        v = read_first_line(os.path.join(self.hwmon, h))
                        if v and v.isdigit():
                            temps.append(int(v) / 1000.0)
                if temps:
                    s["temp_c"] = round(max(temps), 1)
                pw = read_first_line(os.path.join(self.hwmon, "power1_average"))
                cap = read_first_line(os.path.join(self.hwmon, "power1_cap"))
                if pw:
                    s["power_w"] = round(int(pw) / 1e6, 1)
                if cap:
                    s["power_cap_w"] = round(int(cap) / 1e6, 1)
        s["cpu_pct"] = self.cpu_pct()
        # smoothed twin of cpu_pct: the load slider shows this one, the Load
        # tile keeps the instantaneous value
        s["cpu_pct_avg"] = self.cpu_pct_avg(s["cpu_pct"])
        s["cpu_window_s"] = int(self.cfg["cpu_window"])
        s["cpu_threads"] = self.nproc()
        if self.cpu_hwmon:
            v = read_first_line(f"{self.cpu_hwmon}/temp1_input")
            if v and v.isdigit():
                s["cpu_temp_c"] = round(int(v) / 1000.0, 1)
        # smoothed twin of cpu_temp_c: the CPU temp slider shows this one,
        # the Temp tile keeps the instantaneous value
        s["cpu_temp_avg"] = self.cpu_temp_avg(s.get("cpu_temp_c"))
        s["cpu_temp_window_s"] = int(self.cfg["cpu_temp_window"])
        if self.sys_temp_input:
            v = read_first_line(self.sys_temp_input)
            if v and v.isdigit():
                s["sys_temp_c"] = round(int(v) / 1000.0, 1)
        ssd_temps = []
        for h in self.ssd_hwmons:
            v = read_first_line(f"{h}/temp1_input")
            if v and v.isdigit():
                ssd_temps.append(round(int(v) / 1000.0, 1))
        if ssd_temps:
            s["ssd_temp_c"] = ssd_temps
            # scalar twins of the first two NVMe temps: the SSD1/SSD2 temp
            # sliders and their relief lines need a per-sample number, and
            # run() carries every scalar into hist while the list above is
            # structured (a list of readings, not a series)
            s["ssd1_temp_c"] = ssd_temps[0] if len(ssd_temps) > 0 else None
            s["ssd2_temp_c"] = ssd_temps[1] if len(ssd_temps) > 1 else None
        # Sensors box: CPU fan and the average of the remaining fans
        cpu_fan, fan_avg, gpu_fan = self.fan_rpms()
        s["cpu_fan_rpm"] = cpu_fan
        s["fan_avg_rpm"] = fan_avg
        s["gpu_fan_rpm"] = gpu_fan
        s["fan_max_cpu_rpm"] = self.cfg["fan_max_cpu_rpm"]
        s["fan_max_system"] = self.cfg["fan_max_system"]
        s["fan_max_gpu_rpm"] = self.cfg["fan_max_gpu_rpm"]
        # full scale of the Speed tile's Clocks slider: the card's known
        # clocks, the same constant-scale pattern as the fan maxima
        s["gfx_clk_max_mhz"] = self.cfg["gfx_max_mhz"]
        s["uclk_clk_max_mhz"] = self.cfg["mem_max_mhz"]
        s["cpu_power_w"] = self.cpu_power_w()
        s["cpu_power_cap_w"] = self.cpu_power_cap_w()
        # idle baseline of the slider's baseline scale (CPU_POWER_BASE_W)
        s["cpu_power_base_w"] = self.cfg["cpu_power_base_w"]
        # smoothed twin of cpu_power_w: the CPU power slider shows this one,
        # the relief graph keeps the raw per-second history
        s["cpu_power_avg"] = self.cpu_power_avg(s.get("cpu_power_w"))
        s["cpu_power_window_s"] = int(self.cfg["cpu_power_window"])
        r, w = self.disk_mbs()
        s["disk_read_mbs"] = round(r, 1) if r is not None else None
        s["disk_write_mbs"] = round(w, 1) if w is not None else None
        mi = self.meminfo()
        if mi:
            s["ram_total_gb"] = round(mi[0], 1)
            s["ram_used_gb"] = round(mi[1], 1)
            # percent of capacity for the RAM slider's relief graph (the
            # band scale is percent, like every other percent-of-capacity
            # slider); run() carries it into hist automatically
            if mi[0]:
                s["ram_pct"] = round(100.0 * mi[1] / mi[0], 1)
        # ranked process tables for the CPU / RAM row plus the top-3-by-I/O
        # table under the Net I/O slider; not a sparkline series,
        # so run() leaves it out of the history deques
        s["top_procs"] = self.top_procs()
        # VRAM per compute client, for the GPU half of the RAM box; same
        # structured-field rule as top_procs, so run() keeps it out of hist.
        s["gpu_procs"] = self.gpu_procs()
        up = self.uptime()
        if up is not None:
            s["uptime_s"] = round(up)
        if self._os_info is None:
            self._os_info = self.os_release()
        pretty, nick, mascot, kernel = self._os_info
        s["os_pretty"] = pretty
        s["os_nick"] = (nick + (" " + mascot if mascot and mascot != nick else "")).strip()
        s["kernel"] = kernel
        if not self._rocm_checked:
            self._rocm_checked = True
            self._rocm = self.rocm_version()
        if self._rocm:
            s["rocm"] = self._rocm
        rxb, txb, rxt, txt = self.net_io()
        s["net_rx_mbs"] = round(rxb, 2) if rxb is not None else None
        s["net_tx_mbs"] = round(txb, 2) if txb is not None else None
        s["net_rx_total"] = rxt
        s["net_tx_total"] = txt
        # I/O tile: percent-of-capacity numbers (disk busy time, share of
        # link speed) plus the smoothed EWMA and its hysteresis hot flags.
        # The MB/s sums ride along as dim context in the tile's sub-line.
        d_utils = self.disk_utils()
        d_dev, d_util = (max(d_utils.items(), key=lambda kv: kv[1])
                         if d_utils else (None, None))
        n_util = self.net_util()
        disk_now = None if r is None else r + w
        net_now = None if rxb is None else rxb + txb
        (d_avg, d_hot, d_mbs_avg, d_trend), (n_avg, n_hot, n_mbs_avg,
        n_trend) = self.io_watch(d_util, n_util, disk_now, net_now)
        s["io_disk_util"] = round(d_util, 1) if d_util is not None else None
        s["io_net_util"] = round(n_util, 1) if n_util is not None else None
        s["io_disk_mbs"] = round(disk_now, 1) if disk_now is not None else None
        s["io_net_mbs"] = round(net_now, 2) if net_now is not None else None
        s["io_disk_avg"] = round(d_avg, 1) if d_avg is not None else None
        s["io_net_avg"] = round(n_avg, 1) if n_avg is not None else None
        s["io_disk_mbs_avg"] = (round(d_mbs_avg, 1)
                                if d_mbs_avg is not None else None)
        s["io_net_mbs_avg"] = (round(n_mbs_avg, 2)
                               if n_mbs_avg is not None else None)
        s["io_disk_hot"] = d_hot
        s["io_net_hot"] = n_hot
        s["io_disk_trend"] = d_trend
        s["io_net_trend"] = n_trend
        # per-drive I/O for the Disk I/O slider's two bands (clocks-slider
        # design): each SSD hwmon, in the same order as the SSD temps, maps
        # to its NVMe controller; the drive's util is the max across its
        # namespaces. Scalars, so run() carries them into hist like the
        # ssd temp scalars.
        ssd_utils = []
        for ctl in self.ssd_io_ctls:
            if ctl is None:
                ssd_utils.append(None)
            else:
                devs = [u for n, u in d_utils.items()
                        if re.fullmatch(ctl + r"n\d+", n)]
                ssd_utils.append(max(devs) if devs else None)
        ssd_tracks = self.io_watch_ssd(ssd_utils)
        for i, (u, (avg, hot, trend)) in enumerate(
                zip(ssd_utils, ssd_tracks), 1):
            s[f"ssd{i}_io_util"] = round(u, 1) if u is not None else None
            s[f"ssd{i}_io_avg"] = round(avg, 1) if avg is not None else None
            s[f"ssd{i}_io_hot"] = hot
            s[f"ssd{i}_io_trend"] = trend
        s["io_window_s"] = int(self.cfg["io_window"])
        s["io_disk_threshold_pct"] = self.cfg["io_disk_threshold_pct"]
        s["io_net_threshold_pct"] = self.cfg["io_net_threshold_pct"]
        # capacities the tile's speed lines are derived from: the disk's is
        # its model's spec read speed (DISK_SPEED_MBS) when identified,
        # otherwise the configured nominal constant
        s["io_disk_max_mbs"] = round(self.cfg["io_disk_max_mbs"], 1)
        s["io_disk_capacity_mbs"] = (
            disk_capacity_mbs(d_dev) if d_dev else None)
        s["io_net_max_mbs"] = round(self.cfg["io_net_link_mbps"] / 8.0, 2)
        s["disks"] = self.disk_space()
        return s

    def run(self, shared):
        while not self._stop:
            s = self.sample()
            for k, v in s.items():
                if k == "top_procs":
                    continue        # structured rows, not a per-metric series
                shared["hist"][k].append(v)
                if len(shared["hist"][k]) > HISTORY:
                    shared["hist"][k].popleft()
            shared["sample"] = dict(s, t=time.time())
            time.sleep(self.cfg["interval"])


# ------------------------------------------------------------ requests ----

def backend_group(backend):
    """Provider group for the token totals: "local" when the backend host is
    a loopback or private-LAN address (paiton, strata, radiance, ...), else
    "internet" (openrouter, moonshot, ...). Classified from the URL host,
    not from a name list, so a backend added in config lands in the right
    group with no code change."""
    host = backend_hostport(backend)[1].lower()
    if host == "localhost":
        return "local"
    try:
        return "local" if ipaddress.ip_address(host).is_private else "internet"
    except ValueError:
        return "internet"


class RequestLog:
    """Tracks in-flight requests, a recent-request log, and lifetime token
    totals. The recent deque is a 60-row window; the totals never expire,
    they survive a restart through the state file and reset only when that
    file is removed."""

    # token totals are written to disk at most this often (seconds) after
    # the first write; the first finish after startup always saves (the
    # last-save clock starts at 0), so a short run still persists
    TOKEN_SAVE_INTERVAL_S = 30.0

    def __init__(self, persist_path=None):
        self.inflight = []          # list of dicts
        self.recent = collections.deque(maxlen=60)
        # cumulative generated (output) tokens per provider group, grouped
        # by backend_group(); published as /api/stats token_totals
        self.totals = {"local": 0, "internet": 0}
        self.lock = __import__("threading").Lock()
        self._seq = 0
        # persistence: the state file carrying the totals across restarts,
        # and the save bookkeeping (interval throttle + dirty flag)
        self.persist_path = persist_path
        self._last_save = 0.0
        self._dirty = False
        if persist_path:
            self._load_totals()

    def _load_totals(self):
        """Restore the totals from the state file; unreadable or corrupt
        files start from zero rather than failing the proxy."""
        try:
            with open(self.persist_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k in self.totals:
                v = data.get(k)
                if isinstance(v, int) and v >= 0:
                    self.totals[k] = v
        except (OSError, ValueError):
            pass

    def _save_totals(self):
        """Write the totals atomically (tmp + rename) so a crash mid-write
        never leaves a half file; failures are non-fatal, the run continues
        in memory only."""
        if not self.persist_path:
            return
        try:
            tmp = self.persist_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.totals, f)
            os.replace(tmp, self.persist_path)
            self._last_save = time.time()
            self._dirty = False
        except OSError as e:
            print(f"llmhub: cannot save token totals: {e}", file=sys.stderr)

    def maybe_save_totals(self):
        """Throttled save called after each finished request: writes when
        the interval has passed since the last save and the totals moved."""
        with self.lock:
            if (self._dirty and time.time() - self._last_save
                    >= self.TOKEN_SAVE_INTERVAL_S):
                self._save_totals()

    def start(self, backend, model, prompt_tokens=None):
        self._seq += 1
        rec = {
            "id": self._seq,
            "time": datetime.now().strftime("%H:%M:%S"),
            "backend": backend["name"], "model": model,
            "group": backend_group(backend),
            "status": "running", "prompt": prompt_tokens, "reused": 0,
            "output": None, "tok_s": None, "duration": None,
            "t0": time.time(), "first_tok": None,
        }
        with self.lock:
            self.inflight.append(rec)
        return rec

    def finish(self, rec, status, prompt=None, reused=0, output=None, tok_s=None,
               ttft=None, prefill=None, decode=None):
        rec.update(status=status, prompt=prompt, reused=reused,
                   output=output,
                   tok_s=round(tok_s, 1) if tok_s else tok_s,
                   ttft=round(ttft, 3) if ttft is not None else None,
                   prefill=round(prefill, 1) if prefill else None,
                   # decode may be the string sentinel "inf"; only
                   # numeric rates are rounded
                   decode=round(decode, 1)
                   if isinstance(decode, (int, float)) else decode,
                   duration=round(time.time() - rec["t0"], 1))
        with self.lock:
            if output:
                # tokens this request generated count toward its group's
                # lifetime total; error paths carry the partial output
                self.totals[rec["group"]] += output
                self._dirty = True
            if rec in self.inflight:
                self.inflight.remove(rec)
            self.recent.appendleft(rec)
        self.maybe_save_totals()

    def totals_snapshot(self):
        with self.lock:
            return dict(self.totals)

    def snapshot(self):
        with self.lock:
            rows = []
            for r in list(self.recent):
                rows.append({k: v for k, v in r.items() if k != "t0"})
            live = [{"backend": r["backend"], "model": r["model"],
                     "prompt": r["prompt"], "output": r["output"],
                     # ttft is known as soon as the first token lands;
                     # since_first_tok drives the live decode estimate.
                     "ttft": (r["first_tok"] - r["t0"]) if r["first_tok"] else None,
                     "since_first_tok": (time.time() - r["first_tok"])
                     if r["first_tok"] else None}
                    for r in self.inflight]
        return rows, live


# ------------------------------------------------------------- backends ----

def http_json(url, timeout=3.0, api_key=""):
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


# vllm reports the context window in the cache_config gauge labels:
# vllm:cache_config{name="...",max_model_len="32768",block_size="16"} 1.0
CACHE_MAX_LEN = re.compile(r'max_model_len="(\d+)"')


def backend_metrics(url, timeout=1.5):
    """Scrape vllm's prometheus /metrics once for all the backend facts the
    dashboard shows: kv-cache usage (fraction), the context window from the
    cache_config labels, and the queue depth gauges. One fetch, so extra
    metrics cost no extra request per probe cycle."""
    try:
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            txt = resp.read().decode(errors="replace")
    except Exception:
        return {"kv_usage": None, "max_model_len": None,
                "queue_running": None, "queue_waiting": None}
    usage, max_len = None, None
    queues = {"running": None, "waiting": None}
    for line in txt.splitlines():
        if line.startswith("#"):
            continue
        if "cache_usage" in line or "kv_cache" in line and "usage" in line:
            parts = line.rsplit(" ", 1)
            try:
                v = float(parts[-1])
            except (ValueError, IndexError):
                continue
            usage = v if usage is None else max(usage, v)
        if max_len is None:
            m = CACHE_MAX_LEN.search(line)
            if m:
                max_len = int(m.group(1))
        for key in queues:
            if line.startswith(f"vllm:num_requests_{key}"):
                parts = line.rsplit(" ", 1)
                try:
                    queues[key] = int(float(parts[-1]))
                except (ValueError, IndexError):
                    pass
    return {"kv_usage": usage, "max_model_len": max_len,
            "queue_running": queues["running"],
            "queue_waiting": queues["waiting"]}


def kv_cache_usage(url, timeout=1.5):
    """kv-cache usage fraction alone; kept for callers that only need it."""
    return backend_metrics(url, timeout=timeout)["kv_usage"]


def probe_backends(cfg, shared, log):
    """Update backend health, self-reported models and context windows."""
    interval = cfg["interval"]
    while True:
        for b in cfg["backends"]:
            t0 = time.time()
            try:
                data = http_json(f"{b['url']}/v1/models", timeout=4.0,
                                 api_key=b.get("api_key", ""))
                b["online"] = True
                b["error"] = None
                b["latency_ms"] = round((time.time() - t0) * 1000)
                # fetchModels: false -> report only the declared models;
                # keep the served list empty so nothing expands.
                if b.get("fetch_served", True):
                    served = []
                    for m in data.get("data", []):
                        mid = m.get("id", "")
                        served.append(mid)
                        card = {}
                        # vllm exposes context_length in the card fields
                        for key in ("max_model_len", "context_length",
                                    "max_context_length"):
                            if key in m:
                                card[key] = m[key]
                        if card:
                            b["ctx_window"][mid] = card
                    b["served"] = served
                else:
                    b["served"] = []
            except Exception as e:  # noqa: BLE001
                b["online"] = False
                b["error"] = str(e)[:120]
                b["latency_ms"] = None
            if b["online"]:
                met = backend_metrics(f"{b['url']}/metrics")
                b["kv_usage"] = met["kv_usage"]
                b["queue_running"] = met["queue_running"]
                b["queue_waiting"] = met["queue_waiting"]
                # context window fallback: /v1/models cards usually carry it,
                # vllm's cache_config labels do too, and either source fills
                # the card for models that reported nothing
                if met["max_model_len"] is not None:
                    for mid in (b["served"] or b["models"]):
                        card = b["ctx_window"].setdefault(mid, {})
                        card.setdefault("max_model_len", met["max_model_len"])
            else:
                b["kv_usage"] = None
                b["queue_running"] = None
                b["queue_waiting"] = None
        # kv-cache history for the dashboard's KV slider relief line: the
        # newest reading of this cycle (first backend that reports one,
        # else None), one entry per probe cycle
        kv_hist = shared.setdefault("kv_hist",
                                    collections.deque(maxlen=HISTORY))
        kv = next((b["kv_usage"] for b in cfg["backends"]
                   if b.get("kv_usage") is not None), None)
        kv_hist.append(kv)
        time.sleep(max(5.0, interval * 5))


SVC_LINE = re.compile(r"^(?P<name>\S+)\s+active=(?P<rest>.*)$")
# "<url> -> <code>", "<url> MCP initialize -> <code>" for mcp-mode units, or
# "<url> via <proxy> -> <code>" for forward-proxy units. The head matches
# lazily up to the first literal '->' and is post-split into URLs; labels like
# "MCP initialize" are dropped there.
SVC_PROBE = re.compile(r"(?P<head>https?://\S+.*?)\s*->\s*(?P<code>\d{3})")
# systemctl is-active / is-enabled vocabularies; anything else is an error
# string (a missing user bus prints a long "Failed to connect ..." message).
SVC_STATES = {"active", "activating", "deactivating", "inactive", "failed",
              "reloading", "enabled", "enabled-runtime", "disabled", "masked",
              "linked", "linked-runtime", "alias", "static", "generated",
              "transient", "indirect", "bad", "not-found"}


def parse_check_services(text):
    """Turn check-services.sh output into rows for the dashboard.

    Each data line looks like:
        <unit>  active=<state> enabled=<state>[  <url> -> <code>]
    The state fields hold free text (a missing user bus prints a long error),
    so they are split on the literal ' enabled=' marker rather than on
    whitespace. The trailing 'services: ...' line becomes the verdict.
    """
    units, verdict = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("services:"):
            verdict = line
            continue
        m = SVC_LINE.match(line)
        if not m:
            continue
        state, _, tail = m.group("rest").partition(" enabled=")
        probe = SVC_PROBE.search(tail)
        enabled = (tail[:probe.start()] if probe else tail).strip()
        url = via = None
        if probe:
            # Post-split: keep the URL tokens ("via" is a word, not a URL);
            # drops labels like "MCP initialize". One URL -> no proxy; two ->
            # url and proxy (the jai-net shape).
            toks = [t for t in probe.group("head").split() if t.startswith("http")]
            url = toks[0] if toks else None
            via = toks[1] if len(toks) > 1 else None
        u = {
            "name": m.group("name"),
            "active": state.strip(),
            "enabled": enabled,
            "url": url or None,
            "via": via or None,
            "code": int(probe.group("code")) if probe else None,
        }
        # ok: unit active and enabled, probe silent or answering 2xx/3xx.
        # warn: enabled state wrong, probe answering 4xx/5xx, or the probe
        #       never connected (curl writes 000).
        # bad: not active at all, or the state is unreadable and the probe
        #      failed with it.
        # unknown: neither state field is a systemd state (no user bus), so
        # only the probe verdict carries information.
        state_ok = u["active"] in SVC_STATES and u["enabled"] in SVC_STATES
        no_answer = u["code"] == 0
        probe_ok = u["code"] is None or 200 <= u["code"] < 400
        if not state_ok:
            u["status"] = "unknown" if probe_ok and not no_answer else "bad"
        elif u["active"] != "active":
            u["status"] = "bad"
        elif (u["enabled"] != "enabled" or no_answer
                or (u["code"] is not None and u["code"] >= 400)):
            u["status"] = "warn"
        else:
            u["status"] = "ok"
        units.append(u)
    return {"units": units, "verdict": verdict,
            "ok": verdict == "services: OK",
            "no_bus": any("user scope bus" in (u["active"] or "") for u in units)}


def check_services(cfg, shared):
    """Poll check-services.sh and publish the parsed rows into shared state.

    Failures degrade to an error string, never to an exception: a missing
    script, a timeout, or a non-zero exit all leave the box readable.
    """
    script = cfg["svc_script"]
    interval = max(5.0, cfg["svc_interval"])
    argv = ["bash", script] if script.endswith(".sh") else [script]
    while True:
        payload = {
            "at": time.time(), "script": script, "interval": interval,
            "units": [], "verdict": None, "ok": False, "rc": None,
            "error": None,
        }
        try:
            if not os.path.exists(script):
                raise FileNotFoundError(script)
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=interval)
            payload["rc"] = proc.returncode
            text = proc.stdout or ""
            if proc.stderr:
                text += "\n" + proc.stderr
            payload.update(parse_check_services(text))
        except FileNotFoundError:
            payload["error"] = "script not found: " + script
        except subprocess.TimeoutExpired:
            payload["error"] = "check-services.sh exceeded %ss" % int(interval)
        except Exception as e:  # noqa: BLE001
            payload["error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
        shared["services"] = payload  # single assignment: readers never see a mix
        time.sleep(interval)


def parse_msb_list(text):
    """Running-sandbox names from `msb list --running --format json`.

    The JSON schema is not pinned by docs, so the shape is probed
    defensively: a top-level list of sandbox objects, or an object with a
    "sandboxes" (or friends) key holding one; each entry contributes its
    "name" (falling back to "id" or "sandbox"), or the string itself.
    """
    try:
        data = json.loads(text)
    except ValueError:
        return []
    items = data if isinstance(data, list) else None
    if items is None and isinstance(data, dict):
        for key in ("sandboxes", "sandbox", "items", "data"):
            v = data.get(key)
            if isinstance(v, list):
                items = v
                break
    names = []
    for it in items or []:
        if isinstance(it, dict):
            n = it.get("name") or it.get("id") or it.get("sandbox")
            if isinstance(n, str) and n and n not in names:
                names.append(n)
        elif isinstance(it, str) and it and it not in names:
            names.append(it)
    return names


def check_msb(cfg, shared):
    """Poll `msb list --running` and publish sandbox names into shared state.

    Mirrors check_services: failures degrade to an error string inside the
    payload, never to an exception, so the box stays readable when msb is
    missing, times out, or refuses (a jailed llmhub cannot reach the msb
    storage root, for instance).
    """
    binary = cfg["msb_binary"]
    interval = max(5.0, cfg["msb_interval"])
    # Names seen since startup, in first-seen order. `msb list --running`
    # drops a stopped sandbox, but the box keeps it as a stopped row so the
    # dialog can start it again; a sandbox removed outside llmhub is
    # indistinguishable from a stopped one and lingers the same way until
    # the llmhub process restarts.
    known = []
    while True:
        payload = {"at": time.time(), "interval": interval, "binary": binary,
                   "sandboxes": [], "error": None}
        try:
            proc = subprocess.run([binary, "list", "--running",
                                   "--format", "json"],
                                  capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                raise RuntimeError(
                    (proc.stderr or proc.stdout or "msb list failed").strip()[:200])
            running = parse_msb_list(proc.stdout)
            for n in running:
                if n not in known:
                    known.append(n)
            payload["sandboxes"] = [
                {"name": n, "state": "running" if n in running else "stopped"}
                for n in known]
        except FileNotFoundError:
            payload["error"] = "msb executable not found: " + binary
        except subprocess.TimeoutExpired:
            payload["error"] = "msb list exceeded 10s"
        except Exception as e:  # noqa: BLE001
            payload["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
        shared["msb"] = payload  # single assignment: readers never see a mix
        time.sleep(interval)


def msb_logs(binary, name):
    """Last MSB_LOG_LINES lines of `msb logs <name>`, captured on click."""
    proc = subprocess.run([binary, "logs", name],
                          capture_output=True, text=True, timeout=15)
    text = proc.stdout or ""
    if proc.returncode != 0:
        text += ("\n" if text else "") + (proc.stderr or "")
    lines = text.splitlines()
    return {"name": name, "rc": proc.returncode,
            "logs": "\n".join(lines[-MSB_LOG_LINES:]),
            "total_lines": len(lines)}


def msb_action(binary, name, action):
    """`msb stop <name>` or `msb rm <name>`; the caller validates the name."""
    proc = subprocess.run([binary, action, name],
                          capture_output=True, text=True, timeout=15)
    return {"name": name, "action": action, "rc": proc.returncode,
            "output": ((proc.stdout or "") + (proc.stderr or "")).strip()[:2000]}


async def handle_msb_api(cfg, shared, writer, method, path):
    """/api/msb family: sandbox list, per-sandbox logs, start, stop, remove.

    Names arrive in the query string and are matched against MSB_NAME_RE
    before they reach an msb argv, so the subprocess list form never sees
    shell metacharacters or option-like tokens. msb calls are blocking, so
    they run in a worker thread and the event loop keeps serving.
    """
    base, _, query = path.partition("?")
    names = [v for v in urllib.parse.parse_qs(query).get("name", [])
             if MSB_NAME_RE.match(v)]
    binary = cfg["msb_binary"]
    if base == "/api/msb":
        if method != "GET":
            await send_json(writer, 405, {"error": "method not allowed"})
            return
        await send_json(writer, 200, shared.get("msb")
                        or {"at": None, "sandboxes": [], "error": None})
        return
    if not names:
        await send_json(writer, 400, {"error": "missing or invalid name"})
        return
    name = names[0]
    try:
        if base == "/api/msb/logs":
            if method != "GET":
                await send_json(writer, 405, {"error": "method not allowed"})
                return
            result = await asyncio.to_thread(msb_logs, binary, name)
        elif base in ("/api/msb/start", "/api/msb/stop", "/api/msb/rm"):
            if method != "POST":
                await send_json(writer, 405, {"error": "method not allowed"})
                return
            if base == "/api/msb/start" and name.startswith("clj-"):
                # clj-* boxes are dev-JVM sandboxes: `msb start` resumes
                # the box with the deps file baked into its boot job at
                # create time and takes no env, so it cannot fix a box
                # created without the override. Starting through
                # eca-clj-repl instead is idempotent (a running box is
                # left alone) and recreates a stopped one with
                # ECA_DEV_JVM_DEPS pointing at the repo deps copy under
                # the project. Falls back to plain msb start when the
                # project dir does not resolve.
                d = repl_dir_for(cfg, name)
                if d:
                    result = await asyncio.to_thread(
                        repl_action, cfg, name, "repl", "start")
                    result["via"] = "eca-clj-repl"
                else:
                    result = await asyncio.to_thread(msb_action, binary,
                                                     name, "start")
            else:
                result = await asyncio.to_thread(msb_action, binary, name,
                                                 base.rsplit("/", 1)[1])
        else:
            await send_json(writer, 404, {"error": "not found"})
            return
    except subprocess.TimeoutExpired:
        await send_json(writer, 504, {"error": "msb " + base.rsplit("/", 1)[1]
                                      + " exceeded 15s"})
        return
    except Exception as e:  # noqa: BLE001
        await send_json(writer, 502, {"error": "%s: %s" % (type(e).__name__,
                                                           str(e)[:160])})
        return
    await send_json(writer, 200, result)


# --- repl rows: eca-clj-repl sandboxes plus the host GUIs ---------------

def repo_bin(name):
    """Wrapper executable: PATH first, then the repo's own bin directory
    (the systemd user service has no ~/.local/bin guarantee)."""
    found = shutil.which(name)
    if found:
        return found
    repo = os.path.normpath(os.path.join(_HERE, "..", "bin", name))
    return repo if os.path.exists(repo) else name


def ports_of(dirpath):
    """(nrepl, reveal, flowstorm) host ports from .eca-ports.edn; the
    defaults mirror the wrappers' port_of."""
    defaults = {"nrepl": 7889, "reveal": 7890, "flowstorm": 7722}
    ports = dict(defaults)
    try:
        with open(os.path.join(dirpath, ".eca-ports.edn")) as f:
            text = f.read()
        for k in defaults:
            m = re.search(r":%s\s+(\d+)" % k, text)
            if m:
                ports[k] = int(m.group(1))
    except OSError:
        pass
    return ports

# Defaults mirror the wrappers' port_of (eca-clj-repl:116-127) and the
# documented focus/.eca-ports.edn example; guest ports are fixed, so only
# these host-side numbers belong in the file.
DEFAULT_PORTS_EDN = "{:nrepl 7889 :remontoire 7888 :portal 17777 " \
                    ":flowstorm 7722 :reveal 7890}\n"


def write_ports_file(dirpath):
    """Write .eca-ports.edn with the defaults, but only when it is not
    there yet. The exclusive create (O_EXCL) makes the check atomic, so
    two concurrent clicks cannot clobber an existing file. Returns
    (path, one-line message) for the dialog log."""
    path = os.path.join(dirpath, ".eca-ports.edn")
    try:
        with open(path, "x") as f:
            f.write(DEFAULT_PORTS_EDN)
    except FileExistsError:
        return path, "%s already exists; left untouched" % path
    return path, "wrote %s with default ports" % path


def deps_override_for(dirpath):
    """Path of the dev-JVM deps override for a project dir, or None.

    eca-clj-repl reads ECA_DEV_JVM_DEPS from its environment when set, and
    the file must live under a dir the sandbox mounts (the project root
    always does), so the shared repo file is copied to
    <project>/.eca-dev-jvm.edn once and reused after that — the same
    convention as .eca-ports.edn. The exclusive create makes the copy
    atomic; an existing file is never touched.
    """
    path = os.path.join(dirpath, ".eca-dev-jvm.edn")
    if os.path.exists(path):
        return path
    repo_deps = os.path.normpath(os.path.join(
        _HERE, "..", "images", "clojure", "eca-dev-jvm.edn"))
    if not os.path.isfile(repo_deps):
        return None
    try:
        with open(repo_deps) as src, open(path, "x") as dst:
            dst.write(src.read())
    except FileExistsError:
        return path  # a concurrent starter won; use its file
    except OSError:
        return None
    return path


def _pgrep(pattern):
    """Pids whose full command line matches (empty when pgrep is missing
    or nothing matches — a pattern miss reads as 'not running')."""
    try:
        proc = subprocess.run(["pgrep", "-f", pattern],
                              capture_output=True, text=True, timeout=5)
        return [int(p) for p in proc.stdout.split()]
    except Exception:  # noqa: BLE001
        return []


_PGREP_CACHE = {"at": 0.0, "data": {}}


def pgrep_cached(pattern):
    """Boolean pgrep verdict with a REPL_STATE_TTL cache: the dashboard
    ticks at 1 Hz and a row runs two patterns, so the raw poll is wasteful."""
    now = time.time()
    if now - _PGREP_CACHE["at"] > REPL_STATE_TTL:
        _PGREP_CACHE["data"].clear()
        _PGREP_CACHE["at"] = now
    if pattern not in _PGREP_CACHE["data"]:
        _PGREP_CACHE["data"][pattern] = bool(_pgrep(pattern))
    return _PGREP_CACHE["data"][pattern]


def repl_project(sandbox_name):
    """Project key of an msb sandbox name: the wrappers name sandboxes
    clj-<project> (eca-clj-repl) and eca-<project> (eca-msb), so both map
    onto one project row; foreign names return None."""
    for prefix in ("clj-", "eca-"):
        if sandbox_name.startswith(prefix) and len(sandbox_name) > len(prefix):
            return sandbox_name[len(prefix):]
    return None


def repl_dir_for(cfg, name):
    """Src dir for a row label: a configured [[repl]] wins (matched by its
    name or either sandbox name), else the project guess under the roots.
    Returns None when neither resolves — actions then refuse, so a dir
    never comes from the request itself."""
    proj_guess = repl_project(name)
    for r in cfg["repls"]:
        base = os.path.basename(r["dir"].rstrip("/"))
        if name == r["name"] or name in ("clj-" + base, "eca-" + base):
            return r["dir"]
    if proj_guess:
        for root in cfg["repl_roots"]:
            cand = os.path.join(root, proj_guess)
            if os.path.isdir(cand):
                return cand
    return None


def build_repls(cfg, shared):
    """One row per project for the dashboard.

    Configured [[repl]] rows are always listed, even with no sandbox yet;
    sandboxes seen by the msb poller add rows for the rest. Both sandbox
    kinds of one project (clj-<proj> dev JVM, eca-<proj> editor session)
    merge into a single row. The dot state tracks the repl sandbox: the
    clj-<proj> box when one exists (configured or observed), else the
    project's other sandbox. Reveal/flowstorm states come from pgrep on
    the java command line, per project port.
    """
    sandboxes = (shared.get("msb") or {}).get("sandboxes") or []
    rows = {}

    def ensure(proj, label, d, source, sandbox):
        row = rows.get(proj)
        if row is None:
            row = {"label": label, "project": proj, "dir": d,
                   "dir_source": source, "boxes": {}, "primary": sandbox}
            rows[proj] = row
        return row

    for r in cfg["repls"]:
        proj = os.path.basename(r["dir"].rstrip("/"))
        row = ensure(proj, r["name"], r["dir"], "config", "clj-" + proj)
        row["configured"] = True

    for sb in sandboxes:
        name, state = sb["name"], sb["state"]
        proj = repl_project(name)
        if proj is None:
            continue
        row = rows.get(proj)
        if row is None:
            d = None
            for root in cfg["repl_roots"]:
                cand = os.path.join(root, proj)
                if os.path.isdir(cand):
                    d = cand
                    break
            row = ensure(proj, name, d, "guess" if d else "none", name)
            row["configured"] = False
        row["boxes"][name] = state

    out = []
    for row in rows.values():
        proj = row["project"]
        boxes = row.get("boxes", {})
        clj = "clj-" + proj
        repl_running = boxes.get(clj) == "running"
        # dot: the primary sandbox — the configured repl's clj box when the
        # row is configured, else the sandbox that created the row (an
        # editor session row reads its own state); unobserved reads stopped
        primary = row.get("primary")
        row["sandbox"] = primary
        row["state"] = boxes.get(primary, "stopped")
        row["repl_running"] = repl_running
        row["can_manage"] = bool(row.get("dir"))
        # host GUI states, only when the src dir is known
        row["reveal_running"] = False
        row["flowstorm_running"] = False
        if row["can_manage"]:
            ports = ports_of(row["dir"])
            row["reveal_running"] = pgrep_cached(
                REVEAL_PGREP % ports["reveal"])
            row["flowstorm_running"] = pgrep_cached(
                FLOW_PGREP % ports["flowstorm"])
        row.pop("boxes", None)
        out.append(row)
    return out


# The graphical session environment for host GUI launches. A systemd user
# service starts without DISPLAY/WAYLAND_DISPLAY/XAUTHORITY, so GUIs spawned
# from llmhub would never reach the screen; `systemctl --user
# show-environment` carries the login session's values. Cached 60 s: the
# session env is stable, and a relogin shows up within the TTL.
_SESSION_ENV = {"env": None, "ts": 0.0}

_GUI_ENV_KEYS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
                 "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")

# Write ends of the stdin pipes handed to GUI children, kept open for the
# process lifetime. A GUI JVM with /dev/null stdin sees instant EOF, treats
# it as REPL shutdown, and kills itself (closing the prepl socket — the
# "Stream closed" trace); an open pipe blocks reads exactly like an idle
# tty. systemd gives services /dev/null stdin, so every launch needs this.
_GUI_STDIN_PIPES = []


def _parse_environ(raw, keys):
    """Parse a /proc-style NUL-separated environment blob."""
    out = {}
    for kv in raw.split(b"\0"):
        if b"=" not in kv:
            continue
        k, v = kv.split(b"=", 1)
        k = k.decode("utf-8", "replace")
        if k in keys:
            out[k] = v.decode("utf-8", "replace")
    return out


def _proc_session_env():
    """Fallback for `systemctl --user show-environment`: a systemd user
    service may have no D-Bus route to the user manager, leaving DISPLAY
    unset and the GUI unable to open a window. Every same-uid process's
    /proc/<pid>/environ is readable, and desktop-session processes carry
    the graphical vars; scan until both DISPLAY and WAYLAND_DISPLAY turn
    up (gnome-shell/XWayland qualify)."""
    env = {}
    try:
        me = os.getuid()
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                if os.stat("/proc/" + entry).st_uid != me:
                    continue
                with open("/proc/" + entry + "/environ", "rb") as f:
                    raw = f.read()
            except OSError:
                continue
            for k, v in _parse_environ(raw, _GUI_ENV_KEYS).items():
                env.setdefault(k, v)
            if "DISPLAY" in env and "WAYLAND_DISPLAY" in env:
                break
    except OSError:
        pass
    return env


def session_env():
    now = time.monotonic()
    if _SESSION_ENV["env"] is None or now - _SESSION_ENV["ts"] > 60.0:
        env = {}
        try:
            proc = subprocess.run(["systemctl", "--user", "show-environment"],
                                  capture_output=True, text=True, timeout=5)
            if proc.returncode == 0:
                skip = None  # inside a multi-line quoted value: drop lines
                for line in proc.stdout.splitlines():
                    if skip is not None:
                        if line.rstrip().endswith('"'):
                            skip = None
                        continue
                    if "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    if v.startswith('"'):
                        # systemd quotes values; backslash-newline marks
                        # multi-line values, whose continuations we skip
                        if "\\\n" in v or v.endswith("\\"):
                            skip = True
                            continue
                        v = v.strip('"')
                    env[k] = v
        except Exception:
            pass
        if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
            env.update(_proc_session_env())
        # XWayland auth fallback: a GNOME session exports DISPLAY but not
        # always XAUTHORITY; mutter's XWayland cookie lives in
        # XDG_RUNTIME_DIR as .mutter-Xwaylandauth.XXXXXX. Use the newest
        # when the session env carries no XAUTHORITY. A wrong cookie only
        # affects launches that had no auth at all.
        if (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")) \
                and not env.get("XAUTHORITY"):
            rd = env.get("XDG_RUNTIME_DIR") or ("/run/user/%d" % os.getuid())
            cands = glob.glob(os.path.join(rd, ".mutter-Xwaylandauth.*"))
            if cands:
                env["XAUTHORITY"] = max(cands, key=os.path.getmtime)
        _SESSION_ENV["env"] = env
        _SESSION_ENV["ts"] = now
    return _SESSION_ENV["env"]


def repl_action(cfg, name, kind, action):
    """Run one repl/reveal/flowstorm start or stop (blocking; the handler
    calls it through asyncio.to_thread).

    repl:    eca-clj-repl start|stop --dir DIR (stop also removes the box).
    reveal:  eca-reveal --dir DIR spawns the host Swing client; stop kills
             the pids whose command line carries the per-project reveal
             port, so hand-started instances die too.
    flowstorm: eca-flowstorm --dir DIR spawns the host debugger UI; stop
             kills on the per-project ws-port the same way.
    """
    d = repl_dir_for(cfg, name)
    if not d:
        raise ValueError("no src dir for %r (configure [[repl]] or check roots)"
                         % name)
    if action == "write-ports":
        # kind is irrelevant here (no wrapper involved); the file goes to
        # the resolved src dir, and only when absent.
        path, out = write_ports_file(d)
        return {"name": name, "kind": kind, "action": action, "rc": 0,
                "output": out}
    if kind == "repl":
        argv = [repo_bin("eca-clj-repl"), action, "--dir", d]
        env = dict(os.environ)
        if action == "start":
            # The starter resolves ECA_DEV_JVM_DEPS at create time and
            # bakes the path into the boot job, so the override must be
            # set here or the box falls back to the image's baked deps.
            deps = deps_override_for(d)
            if deps:
                env["ECA_DEV_JVM_DEPS"] = deps
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=180, env=env)
        return {"name": name, "kind": kind, "action": action,
                "rc": proc.returncode,
                "output": ((proc.stdout or "") + (proc.stderr or "")).strip()[:2000]}

    # host GUIs: start spawns and keeps running past this call; the state
    # poller sees it via pgrep. A quick 2s wait catches the immediate
    # failures (eca-reveal exits 1 when the dev JVM port is down).
    ports = ports_of(d)
    pattern = (REVEAL_PGREP % ports["reveal"]) if kind == "reveal" \
        else (FLOW_PGREP % ports["flowstorm"])
    if action == "start":
        argv = [repo_bin("eca-" + kind), "--dir", d]
        # The systemd service env has no DISPLAY/WAYLAND_DISPLAY, so a GUI
        # launched from it cannot open a window (works fine from a login
        # shell). Inherit the user session's environment instead.
        env = dict(os.environ)
        env.update(session_env())
        # Durable stderr capture: a GUI keeps writing long after the 6 s
        # decision window, so stderr goes to a log file (truncated per
        # launch) instead of a temp fd that gets closed.
        logdir = os.path.join(os.path.expanduser("~"), ".cache", "llmhub")
        os.makedirs(logdir, exist_ok=True)
        errpath = os.path.join(logdir, "gui-%s.log" % kind)
        errfile = open(errpath, "w+")
        # stdin: an open pipe, never /dev/null (instant EOF kills the JVM)
        rd, wr = os.pipe()
        _GUI_STDIN_PIPES.append(wr)
        proc = subprocess.Popen(argv, stdout=errfile, stderr=errfile,
                                stdin=rd, env=env)
        os.close(rd)
        try:
            # 6 s, not 2: a Swing/X11 connect failure surfaces a few
            # seconds into JVM start, and this window is what the log
            # window gets to show.
            rc = proc.wait(timeout=6)
        except subprocess.TimeoutExpired:
            rc = None  # still running after 6 s: that is the success path
        errfile.seek(0)
        err = errfile.read()[:4000].strip()
        if rc is not None:
            output = err or ("exited rc=%d with no output" % rc)
        else:
            # Success path: surface whatever stderr arrived in the 6 s
            # window too — silent-but-windowless failures hide there.
            output = "started"
            if err:
                output += "\nstderr so far:\n" + err
            if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
                output += ("\n(no DISPLAY/WAYLAND_DISPLAY in the launch env;"
                           " the GUI cannot open a window)")
            else:
                output += ("\nlaunch env: DISPLAY=%r XAUTHORITY=%r"
                           % (env.get("DISPLAY"), env.get("XAUTHORITY")))
        output += "\nfull stderr: " + errpath
        if rc is None:
            # The GUI outlives the decision window: a daemon watcher
            # records when and how it eventually dies in the same log.
            # rc=0 means the main function returned cleanly (the JVM
            # shut down and closed the prepl socket by itself).
            def _watch(p=proc, path=errpath):
                try:
                    code = p.wait()
                except Exception:
                    return
                try:
                    with open(path, "a") as f:
                        f.write("\n[llmhub] process exited rc=%d\n" % code)
                except OSError:
                    pass
            threading.Thread(target=_watch, daemon=True).start()
        errfile.close()
        return {"name": name, "kind": kind, "action": action, "rc": rc or 0,
                "output": output}
    # stop: SIGTERM every matching pid (java shuts down cleanly on it)
    pids = _pgrep(pattern)
    killed = 0
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except OSError:
            pass
    return {"name": name, "kind": kind, "action": action, "rc": 0,
            "output": "killed %d process(es)" % killed}


async def handle_repl_api(cfg, writer, method, path):
    """/api/repl: POST action=start|stop|write-ports
    &kind=repl|reveal|flowstorm&name=X.

    The name selects the row (configured repl name or sandbox name); the
    src dir is resolved server-side from config or the roots guess, never
    from the request, and every command runs in argv list form.
    write-ports writes the project's .eca-ports.edn with the defaults,
    only when the file is not there yet.
    """
    if method != "POST":
        await send_json(writer, 405, {"error": "method not allowed"})
        return
    qs = urllib.parse.parse_qs(path.partition("?")[2])
    name = (qs.get("name") or [""])[0]
    kind = (qs.get("kind") or [""])[0]
    action = (qs.get("action") or [""])[0]
    if kind not in ("repl", "reveal", "flowstorm") or \
            action not in ("start", "stop", "write-ports") or not name:
        await send_json(writer, 400, {"error": "need name, kind, action"})
        return
    try:
        result = await asyncio.to_thread(repl_action, cfg, name, kind, action)
    except ValueError as e:
        await send_json(writer, 400, {"error": str(e)[:200]})
        return
    except subprocess.TimeoutExpired:
        await send_json(writer, 504, {"error": "eca-clj-repl exceeded 180s"})
        return
    except Exception as e:  # noqa: BLE001
        await send_json(writer, 502, {"error": "%s: %s" % (type(e).__name__,
                                                           str(e)[:160])})
        return
    await send_json(writer, 200, result)


def list_block_disks():
    """[(name, model)] for whole physical disks: allowlist real-disk name
    prefixes, skip partitions and removable media (USB sticks, readers)."""
    out = []
    try:
        entries = sorted(os.listdir("/sys/block"))
    except OSError:
        return out
    for name in entries:
        if not name.startswith(("nvme", "sd", "hd", "vd", "mmcblk")):
            continue
        if name.startswith("sd") and name[2:3].isdigit():
            continue  # sd a1-style partitions, defensively
        base = f"/sys/block/{name}"
        if os.path.exists(f"{base}/partition"):
            continue
        try:
            with open(f"{base}/removable") as f:
                if f.read().strip() == "1":
                    continue
        except OSError:
            pass
        model = None
        try:
            model = read_first_line(f"{base}/device/model")
        except OSError:
            pass
        out.append((name, (model or name).strip()))
    return out


def read_disk_health(smartctl, name, model):
    """One disk's SMART wear counters via `sudo -n smartctl -j -a`.

    Degrades to an error string per disk (no sudoers rule, unreadable
    device, bad JSON); never raises. NVMe health-log fields populate the
    wear columns; SATA disks keep power-on hours only.
    """
    row = {"name": name, "model": model, "serial": None,
           "power_on_hours": None, "tb_written": None, "pct_used": None,
           "spare": None, "media_errors": None, "temp_c": None,
           "error": None}
    try:
        proc = subprocess.run(["sudo", "-n", smartctl, "-j", "-a",
                               "/dev/" + name],
                              capture_output=True, text=True, timeout=8)
    except FileNotFoundError:
        row["error"] = "smartctl not found"
        return row
    except subprocess.TimeoutExpired:
        row["error"] = "smartctl timeout"
        return row
    except Exception as e:  # noqa: BLE001
        row["error"] = f"{type(e).__name__}: {str(e)[:80]}"
        return row
    if proc.returncode != 0:
        lines = [l for l in (proc.stderr or "").strip().splitlines() if l]
        msg = lines[-1][:120] if lines else f"smartctl rc={proc.returncode}"
        row["error"] = msg
        return row
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        row["error"] = "smartctl returned no JSON"
        return row
    row["model"] = (data.get("model_name") or model or "").strip() or name
    row["serial"] = data.get("serial_number")
    row["power_on_hours"] = (data.get("power_on_time") or {}).get("hours")
    nvme = data.get("nvme_smart_health_information_log") or {}
    if nvme:
        duw = nvme.get("data_units_written")
        if duw is not None:
            row["tb_written"] = round(duw * 512000 / 1e12, 1)  # 1 unit = 512,000 B
        row["pct_used"] = nvme.get("percentage_used")
        row["spare"] = nvme.get("available_spare")
        row["media_errors"] = nvme.get("media_errors")
        # smartctl -j reports the composite temperature either in kelvin
        # (raw NVMe log, >= 200) or already in celsius, depending on
        # version; only subtract the offset for kelvin-range values.
        t = nvme.get("temperature")
        if t:
            if t >= 200:
                t -= 273.15
            row["temp_c"] = round(t, 1)
    else:
        for attr in ((data.get("ata_smart_attributes") or {})
                     .get("table") or []):
            val = (attr.get("raw") or {}).get("value")
            if attr.get("name") == "Wear_Leveling_Count" and val is not None:
                row["pct_used"] = None  # raw value is cycles, not %; keep honest
    return row


def disk_health_loop(cfg, shared):
    """Poll SMART wear counters on an interval and publish them.

    Mirrors check_services: failures become error strings inside the
    payload, the loop itself never dies.
    """
    interval = max(30.0, cfg["dh_interval"])
    smartctl = cfg["dh_smartctl"]
    while True:
        rows = [read_disk_health(smartctl, name, model)
                for name, model in list_block_disks()]
        err = None
        if rows and all(r["error"] for r in rows):
            err = rows[0]["error"]
        shared["disk_health"] = {"at": time.time(), "interval": interval,
                                 "disks": rows, "error": err}
        time.sleep(interval)


RANK_RE = re.compile(r"^(?:\d{1,3}/)+")


def strip_rank(model):
    """Client-side noise off a model string: build_models numbers every id with
    its listing position ("02/paiton/qwen4"), and a client may also keep the
    "llmhub" provider key ("llmhub/paiton/qwen4"). Both reduce to what routing
    and the upstream backend actually need: "paiton/qwen4".

    The number is decoration, so a stale one still routes: only the tail
    decides the backend.
    """
    m = model or ""
    prev = None
    while m != prev:  # the two prefixes can arrive in either order
        prev = m
        m = RANK_RE.sub("", m)
        if m.lower().startswith("llmhub/"):
            m = m[len("llmhub/"):]
    return m


def pick_backend(cfg, model, backend_name=None):
    """Explicit backend name / 'name/model' alias first, then model match,
    then the highest-preference online backend.

    cfg["backends"] arrives in preference order (BACKEND_ORDER, or [routing]
    order in the config), so every "any online backend" step below is a
    fallback chain paiton -> unsloth -> strata -> moonshot -> openrouter: the
    local GPU servers win, and the paid internet provider only takes a request
    when no local server answered the probe.
    """
    online = [b for b in cfg["backends"] if b["online"]]
    model = strip_rank(model)  # numbered ids and the llmhub/ key are noise here
    if backend_name:
        for b in online:
            if b["name"] == backend_name:
                return b
    if model:
        model_l = model.lower()
        # alias: "backend-name/model"
        if "/" in model_l:
            prefix, _, _rest = model_l.partition("/")
            for b in online:
                if b["name"] == prefix:
                    return b
        for b in online:
            if (model_l in [m.lower() for m in b["models"]]
                    or model_l in [s.lower() for s in b["served"]]):
                return b
    if online:
        return online[0]  # highest-preference live provider
    # nothing online: fall back to the highest-preference configured backend so
    # the error message names the provider the client meant to reach
    return cfg["backends"][0] if cfg["backends"] else None


# ----------------------------------------------------------- proxy core ----

def parse_usage(obj):
    u = obj.get("usage") or {}
    return (u.get("prompt_tokens"), u.get("completion_tokens"),
            (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)


async def proxy_openai(cfg, log, reader, writer, path, headers, body):
    try:
        req = json.loads(body) if body else {}
    except json.JSONDecodeError:
        req = {}
    # A client may send the numbered id the /v1/models listing hands out
    # ("02/paiton/qwen4") or the bare "paiton/qwen4"; both reduce to the same
    # string before routing, and the bare name is what the upstream backend
    # knows, so the numbered form never travels past this proxy.
    model = strip_rank(req.get("model") or "")
    req["model"] = model
    backend_name = req.pop("backend", None)  # llmhub extension: pick backend
    backend = pick_backend(cfg, model, backend_name)
    if backend is None:
        await send_json(writer, 503, {"error": "no backends configured"})
        return
    if backend and "/" in model:
        # alias "backend/model": forward the bare model name
        prefix = model.partition("/")[0].lower()
        if backend["name"].lower() == prefix:
            model = model.partition("/")[2]
            req["model"] = model
    stream_want = bool(req.get("stream"))
    req["stream"] = True
    so = dict(req.get("stream_options") or {})
    so["include_usage"] = True
    req["stream_options"] = so
    body = json.dumps(req).encode()

    rec = log.start(backend, model)
    # every exit path must finish the record: the normal and error paths
    # below call log.finish, and the finally guard catches the paths that
    # never reach them (client disconnect mid-stream, task cancellation),
    # which otherwise left the request in inflight forever and pinned the
    # dashboard's "in flight" count at 1
    finished = False
    prompt_tokens = None
    completion_tokens = 0
    reused = 0
    first_tok_t = None
    last_tok_t = None
    usage = None
    chunks_out = []

    try:
        scheme, host, port, base_path = backend_hostport(backend)
        if scheme == "https":
            cr, cw = await asyncio.open_connection(
                host, port, ssl=ssl.create_default_context(),
                server_hostname=host)
        else:
            cr, cw = await asyncio.open_connection(host, port)
        auth = (f"Authorization: Bearer {backend['api_key']}\r\n"
                if backend.get("api_key") else "")
        hdr = (f"POST {base_path}{path} HTTP/1.1\r\n"
               f"Host: {host}\r\n"
               f"{auth}"
               f"Accept: text/event-stream\r\n"
               f"Content-Type: application/json\r\n"
               f"Content-Length: {len(body)}\r\n"
               f"Connection: close\r\n\r\n").encode()
        cw.write(hdr + body)
        await cw.drain()

        # response head
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = await cr.read(65536)
            if not chunk:
                break
            head += chunk
        head, rest = (head.split(b"\r\n\r\n", 1) + [b""])[:2] \
            if b"\r\n\r\n" in head else (head, b"")
        status_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
        status_code = int(status_line.split(" ")[1]) if len(status_line.split(" ")) > 1 else 502

        if status_code >= 400:
            err_body = rest
            while True:
                c = await cr.read(65536)
                if not c:
                    break
                err_body += c
            await send_raw(writer, status_code, err_body, "application/json")
            log.finish(rec, f"error {status_code}", output=0)
            finished = True
            return

        # stream the body, chunked decoding if needed
        is_chunked = b"transfer-encoding: chunked" in head.lower()
        client_head_done = False
        buf = rest

        async def emit(data):
            nonlocal client_head_done
            if not client_head_done:
                writer.write(b"HTTP/1.1 200 OK\r\n"
                             b"Content-Type: text/event-stream\r\n"
                             b"Cache-Control: no-cache\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n")
                client_head_done = True
            if data:
                writer.write(b"%x\r\n" % len(data) + data + b"\r\n")
                await writer.drain()

        sse_buf = b""  # incomplete SSE line carried across reads

        async def consume(data):
            nonlocal prompt_tokens, completion_tokens, reused, first_tok_t, \
                last_tok_t, usage, sse_buf
            # stamp the arrival of this whole read once: every token
            # parsed from it shares one timestamp, so a response that
            # lands in a single network read registers first == last
            # and decode reports infinity deterministically, instead
            # of depending on how fast the parse loop walks the lines
            arrived = time.time()
            # an SSE event can straddle two reads; keep the trailing
            # fragment so split lines are not silently dropped
            *lines, sse_buf = (sse_buf + data).split(b"\n")
            for line in lines:
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if choices:
                    ch = choices[0]
                    delta = ch.get("delta") or {}
                    content = delta.get("content")
                    # a token event is any streamed payload: chat
                    # content, completion-style text, tool calls, or
                    # reasoning. Without this a tool-call-only reply
                    # reports usage tokens but never records a
                    # first-token moment, so TTFT and decode stay
                    # blank while tok/s (usage-based) shows.
                    if (content or ch.get("text") or delta.get("tool_calls")
                            or delta.get("reasoning")
                            or delta.get("reasoning_content")):
                        if first_tok_t is None:
                            first_tok_t = arrived
                            completion_tokens = 0
                        completion_tokens += 1  # fallback count
                        last_tok_t = arrived
                        if content or ch.get("text"):
                            chunks_out.append(content or ch.get("text"))
                        with log.lock:
                            rec["first_tok"] = first_tok_t
                            rec["output"] = completion_tokens
                p, c, cached = parse_usage(obj)
                if p is not None:
                    prompt_tokens = p
                    reused = cached
                    with log.lock:
                        rec["prompt"] = p
                        rec["reused"] = cached
                if c is not None:
                    usage = (p, c, cached)

        while True:
            if is_chunked:
                # decode one chunk
                idx = buf.find(b"\r\n")
                if idx < 0:
                    c = await cr.read(65536)
                    if not c:
                        break
                    buf += c
                    continue
                size = int(buf[:idx].split(b";")[0] or b"0", 16)
                need = idx + 2 + size + 2
                while len(buf) < need:
                    c = await cr.read(65536)
                    if not c:
                        break
                    buf += c
                if size == 0:
                    break
                data = buf[idx + 2:idx + 2 + size]
                buf = buf[need:]
            else:
                c = await cr.read(65536)
                if not c:
                    # A close-delimited body (HTTP/1.0, or HTTP/1.1 with
                    # Connection: close; strata frames its SSE like this)
                    # ends at EOF, so the loop must break here. Without the
                    # break an empty read with an empty buffer repeats
                    # forever, pinning one core at 100% and starving the
                    # event loop, so the client never gets its terminating
                    # chunk even though every token already arrived.
                    data = buf
                    buf = b""
                    if data:
                        await consume(data)
                        if stream_want:
                            await emit(data)
                    break
                data = buf + c
                buf = b""
            if data:
                await consume(data)
                if stream_want:
                    await emit(data)
                else:
                    pass  # buffer via chunks_out for reassembly

        # final response
        if stream_want:
            writer.write(b"0\r\n\r\n")
            await writer.drain()
        else:
            text = "".join(chunks_out)
            out = {
                "id": "chatcmpl-llmhub", "object": "chat.completion",
                "created": int(rec["t0"]), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": text},
                             "finish_reason": "stop"}],
            }
            if usage:
                out["usage"] = {"prompt_tokens": usage[0],
                                "completion_tokens": usage[1],
                                "total_tokens": (usage[0] or 0) + (usage[1] or 0)}
            payload = json.dumps(out).encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\n\r\n" % len(payload) + payload)
            await writer.drain()

        if usage:
            p_out = usage[1]
        else:
            p_out = completion_tokens
        dur = max(time.time() - rec["t0"], 1e-6)
        tok_s = p_out / dur if p_out else None
        # A completed stream that yielded zero tokens is not "done":
        # label it explicitly so the blank metrics read as an empty
        # return value, not as missing instrumentation.
        status = "done" if p_out else "empty"
        ttft = (first_tok_t - rec["t0"]) if (first_tok_t and p_out) else None
        prefill = None
        decode = None
        if ttft and ttft > 0 and prompt_tokens:
            prefill = prompt_tokens / ttft
        if first_tok_t and last_tok_t and p_out > 1:
            if last_tok_t > first_tok_t:
                decode = (p_out - 1) / (last_tok_t - first_tok_t)
            else:
                # every token arrived in one chunk: generation finished
                # before the first observable arrival, so the per-token
                # rate has a zero-length interval -> report infinity as
                # the marker for whole-response-in-one-arrival
                decode = "inf"
        log.finish(rec, status, prompt=prompt_tokens, reused=reused,
                   output=p_out, tok_s=tok_s, ttft=ttft,
                   prefill=prefill, decode=decode)
        finished = True
        cw.close()
    except (ConnectionError, asyncio.IncompleteReadError, OSError) as e:
        await send_json(writer, 502, {"error": f"backend {backend['name']}: {e}"})
        log.finish(rec, "error", output=completion_tokens)
        finished = True
    finally:
        if not finished:
            # client went away (or the task was cancelled) before the stream
            # completed: close the record so inflight does not keep it
            try:
                cw.close()
            except NameError:
                pass
            log.finish(rec, "aborted", prompt=prompt_tokens, reused=reused,
                       output=completion_tokens)
        try:
            writer.close()
        except OSError:
            pass


def backend_hostport(backend):
    """(scheme, host, port, base_path) from the backend url. base_path is
    the url path (without trailing slash), prepended to the request path,
    so "https://openrouter.ai/api" + "/v1/chat/completions" -> "/api/v1/...".
    """
    parts = backend["url"].split("://", 1)
    scheme = parts[0] if len(parts) == 2 else "http"
    rest = parts[1] if len(parts) == 2 else parts[0]
    hostport, _, base = rest.partition("/")
    host, _, port = hostport.partition(":")
    if not port:
        port = 443 if scheme == "https" else 80
    return scheme, host, int(port), ("/" + base if base else "")


async def send_json(writer, code, obj):
    payload = json.dumps(obj).encode()
    writer.write(b"HTTP/1.1 %d OK\r\nContent-Type: application/json\r\n"
                 b"Content-Length: %d\r\n\r\n" % (code, len(payload)) + payload)
    await writer.drain()
    writer.close()


async def send_raw(writer, code, payload, ctype, cache=b""):
    writer.write((b"HTTP/1.1 %d X\r\nContent-Type: %s\r\n" % (code, ctype.encode())
                  + cache + b"Content-Length: %d\r\n\r\n" % len(payload))
                 + payload)
    await writer.drain()
    writer.close()


# --------------------------------------------------------------- server ----

DASHBOARD_HTML = None  # startup copy; dashboard_html() re-reads per request
DASHBOARD_PATH = None  # dashboard source file, set by main()


def dashboard_html():
    """Current dashboard html, re-read on every request so dashboard edits
    land without a service restart; falls back to the startup copy if the
    file becomes unreadable."""
    try:
        with open(DASHBOARD_PATH) as f:
            return f.read()
    except OSError:
        return DASHBOARD_HTML


def build_models(cfg):
    """OpenAI /v1/models: the live backends' models, each id prefixed with the
    backend name ("strata/qwen4-35b-a3b"), so every entry routes unambiguously
    through the name/model alias.

    Offline backends are left out entirely: a configured provider that is not
    answering its probe (strata stopped, a vllm box rebooted) advertises
    nothing, so a client cannot pick a model the proxy cannot serve and
    silently land it on another provider. Entries come out in preference order
    (BACKEND_ORDER / [routing] order), local providers first.

    Every id carries its provider's rank: "01/paiton/qwen4",
    "05/openrouter/deepseek/deepseek-v4.1-flash-1214". The rank comes from
    BACKEND_ORDER, not from how many models a backend happens to serve, so it
    never moves: paiton 01, unsloth 02, strata 03, moonshot 04, openrouter 05,
    whatever those servers list today or tomorrow. A client that sorts ids
    alphabetically therefore shows provider order, and a client that keeps
    array order sees the same thing. Entries also repeat the numbers as fields
    (`provider_index` = rank, `index` = position in this answer) for consumers
    that would rather read them than parse the id.

    The rank is what the ECA config mirrors: the model keys declared under the
    "llmhub" provider carry the same prefix, which is how their limit,
    extraPayload and variants attach to a ranked id instead of sitting on a
    duplicate bare entry.

    The prefix is decoration for routing: strip_rank() removes it on the way
    in, so a ranked id, a stale rank, the bare "paiton/qwen4" and the config's
    "llmhub/paiton/qwen4" all route identically, and the upstream backend only
    ever sees the bare name.
    """
    seen, out = set(), []
    now = int(time.time())
    for rank, b in enumerate(cfg["backends"], start=1):
        if not b["online"]:
            continue
        for mid in (b["served"] or b["models"]):
            key = (b["name"], mid)
            if key in seen:
                continue
            seen.add(key)
            mid_id = mid
            if not mid.lower().startswith(b["name"].lower() + "/"):
                mid_id = b["name"] + "/" + mid
            entry = {"id": f"{rank:02d}/{mid_id}", "object": "model",
                     "created": now, "owned_by": b["name"],
                     "index": len(out) + 1, "provider_index": rank}
            ctx = (b["ctx_window"] or {}).get(mid)
            if isinstance(ctx, dict):
                ctx = next((ctx[k] for k in ("max_model_len",
                                             "context_length",
                                             "max_context_length")
                            if k in ctx), None)
            if ctx:
                entry["max_model_len"] = ctx
                # ECA's generic /models parser only recognizes OpenRouter's
                # `context_length` (and llama.cpp's meta.n_ctx*) as a reported
                # context window; vLLM's max_model_len alone is ignored, so the
                # chat shows no upper limit and auto-compact never fires.
                entry["context_length"] = ctx
            out.append(entry)
    return {"object": "list", "data": out}


async def handle_client(cfg, log, shared, reader, writer):
    try:
        head = b""
        content_length = 0
        while True:
            sep = head.find(b"\r\n\r\n")
            if sep >= 0:
                lines = head[:sep].split(b"\r\n")
                for l in lines[1:]:
                    if l.lower().startswith(b"content-length:"):
                        content_length = int(l.split(b":", 1)[1])
                break
            c = await reader.read(65536)
            if not c:
                return
            head += c
        sep = head.find(b"\r\n\r\n")
        lines = head[:sep].split(b"\r\n")
        request_line = lines[0].decode(errors="replace")
        method, path, _ = (request_line.split(" ") + ["", "", ""])[:3]
        headers = {}
        for l in lines[1:]:
            k, _, v = l.decode(errors="replace").partition(":")
            headers[k.strip().lower()] = v.strip()
        body = head[sep + 4:sep + 4 + content_length]
        while len(body) < content_length:
            c = await reader.read(content_length - len(body))
            if not c:
                break
            body += c

        if path == "/" or path == "/index.html":
            # no-store: the dashboard is re-read per request, so a browser
            # cache would mix stale CSS with fresh markup
            await send_raw(writer, 200, dashboard_html().encode(),
                           "text/html", cache=b"Cache-Control: no-store\r\n")
        elif path == "/api/stats":
            await send_json(writer, 200, build_stats(cfg, log, shared))
        elif path.split("?")[0].startswith("/api/msb"):
            await handle_msb_api(cfg, shared, writer, method, path)
        elif path.split("?")[0] == "/api/repl":
            await handle_repl_api(cfg, writer, method, path)
        elif path == "/v1/models":
            await send_json(writer, 200, build_models(cfg))
        elif path.startswith("/v1/"):
            await proxy_openai(cfg, log, reader, writer, path, headers, body)
        else:
            await send_json(writer, 404, {"error": "not found"})
    except (ConnectionError, asyncio.IncompleteReadError):
        try:
            writer.close()
        except OSError:
            pass


def build_stats(cfg, log, shared):
    sample = dict(shared.get("sample", {}))
    hist = {k: list(v) for k, v in shared["hist"].items()}
    rows, live = log.snapshot()

    # live speed: sum of tok/s across in-flight requests since first token
    speed = None
    now = time.time()
    rates = []
    for r in log.inflight:
        ft, out = r.get("first_tok"), r.get("output")
        if ft and out and now > ft:
            rates.append(out / (now - ft))
    if rates:
        speed = round(sum(rates), 1)
    elif rows:
        speed = rows[0]["tok_s"]

    # context fill from live requests (prompt tokens in flight)
    inflight_prompt = sum(r["prompt"] or 0 for r in live)
    ctx = {"prompt_tokens": inflight_prompt or None,
           "inflight": len(live), "kv_usage": None, "ctx_window": None}
    # the KV slider belongs to one backend: the one serving the live
    # requests when any are in flight, else the one reporting kv_usage.
    # The old loop took whichever backend came last in config order, so an
    # unrelated online provider (unsloth, 1M context) overwrote paiton's
    # 500K window on the readout.
    kv_backend = next((b for b in cfg["backends"]
                       if b.get("kv_usage") is not None), None)
    for r in live:
        b = next((b for b in cfg["backends"] if b["name"] == r["backend"]),
                 None)
        if b is not None and b.get("kv_usage") is not None:
            kv_backend = b
            break
    if kv_backend is not None:
        ctx["kv_usage"] = kv_backend["kv_usage"]
        if kv_backend["ctx_window"]:
            ctx["ctx_window"] = list(kv_backend["ctx_window"].values())[0]
    return {
        "sample": sample,
        "hist": hist,
        "requests": rows,
        "live": live,
        "ctx": ctx,
        "kv_hist": list(shared.get("kv_hist") or []),
        "token_totals": log.totals_snapshot(),
        "backends": [{
            "name": b["name"], "url": b["url"], "online": b["online"],
            "latency_ms": b["latency_ms"], "error": b["error"],
            "models": b["served"] or b["models"],
            "ctx_window": b["ctx_window"],
            "kv_usage": b.get("kv_usage"),
            "queue_running": b.get("queue_running"),
            "queue_waiting": b.get("queue_waiting"),
        } for b in cfg["backends"]],
        "speed": speed,
        "tiers": cfg["tiers"],
        "services": shared.get("services"),
        "msb": shared.get("msb"),
        "repls": build_repls(cfg, shared),
        "disk_health": shared.get("disk_health"),
        "config_path": cfg["config_path"],
    }


def main():
    ap = argparse.ArgumentParser(description="llmhub proxy + dashboard")
    ap.add_argument("--config", default=os.path.expanduser("~/.config/llmhub/config.toml"))
    ap.add_argument("--html", default=None, help="dashboard html file (default: embedded)")
    args = ap.parse_args()

    global DASHBOARD_HTML, DASHBOARD_PATH
    if args.html:
        DASHBOARD_PATH = args.html
    else:
        here = os.path.dirname(os.path.abspath(__file__))
        DASHBOARD_PATH = os.path.join(here, "dashboard.html")
    with open(DASHBOARD_PATH) as f:
        DASHBOARD_HTML = f.read()

    cfg = load_config(args.config)
    sampler = Sampler(cfg)
    shared = {"sample": {}, "hist": collections.defaultdict(
        lambda: collections.deque(maxlen=HISTORY)),
        # kv-cache usage history, filled by probe_backends each cycle
        "kv_hist": collections.deque(maxlen=HISTORY)}
    # token totals survive restarts through a state file next to the config
    persist_path = os.path.join(os.path.dirname(os.path.abspath(args.config)),
                                "llmhub-tokens.json")
    log = RequestLog(persist_path)

    import threading
    t = threading.Thread(target=sampler.run, args=(shared,), daemon=True)
    t.start()
    h = threading.Thread(target=probe_backends, args=(cfg, shared, log), daemon=True)
    h.start()
    s = threading.Thread(target=check_services, args=(cfg, shared), daemon=True)
    s.start()
    m = threading.Thread(target=check_msb, args=(cfg, shared), daemon=True)
    m.start()
    dh = threading.Thread(target=disk_health_loop, args=(cfg, shared),
                          daemon=True)
    dh.start()

    async def run():
        server = await asyncio.start_server(
            lambda r, w: handle_client(cfg, log, shared, r, w),
            cfg["host"], cfg["port"])
        addrs = ", ".join(str(s.getsockname()) for s in server.sockets)
        print(f"llmhub listening on {addrs}")
        print(f"  dashboard: http://localhost:{cfg['port']}/")
        print(f"  openai api: http://localhost:{cfg['port']}/v1")
        print(f"  backends: " + ", ".join(
            f"{b['name']}@{b['url']}" for b in cfg["backends"]))
        print(f"  services: {cfg['svc_script']} every {cfg['svc_interval']:.0f}s")
        print(f"  msb: {cfg['msb_binary']} every {cfg['msb_interval']:.0f}s")
        async with server:
            await server.serve_forever()

    try:
        asyncio.run(run())
    finally:
        # final save on shutdown, so the last interval's tokens persist
        # even when fewer than TOKEN_SAVE_INTERVAL_S seconds passed
        with log.lock:
            if log._dirty:
                log._save_totals()


if __name__ == "__main__":
    main()