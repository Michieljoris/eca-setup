# GPU Power Control (AMD Radeon AI Pro R9700)

Setting and reading power levels for the Radeon AI Pro R9700 (gfx1201) on
Ubuntu, using `amd-smi`. `rocm-smi` is deprecated as of ROCm 10.1 and is
dropped here; ROCm 10.2 ships `amd-smi` 27.2.0, verified on this machine.

Card location on this host: `/sys/class/drm/card2/device` (Intel iGPU is
card1). Driver reports max socket power 300 W; stock board TDP is 195 W.

## Reading power

One-shot reading:

```bash
amd-smi metric -p
```

Example output (idle):

```text
GPU: 0
    POWER:
        SOCKET_POWER: 34 W
        GFX_VOLTAGE: 612 mV
        SOC_VOLTAGE: 805 mV
        MEM_VOLTAGE: 1253 mV
        THROTTLE_STATUS: THROTTLED
        POWER_MANAGEMENT: ENABLED
```

`THROTTLE_STATUS: THROTTLED` at idle reflects power-down states, not a hard
limit. Check specific throttle reasons under load with `amd-smi metric -e`.

Continuous monitoring (Ctrl-C to stop):

```bash
amd-smi monitor -p
```

Max power the card supports:

```bash
amd-smi static --power
```

## Setting the power cap

Requires root; run on the host.

```bash
sudo amd-smi set -o 170 ppt0     # cap socket power at 170 W
sudo amd-smi reset -o            # reset to max capable
```

Notes:

- Only PPT0 applies; the driver reports PPT1 bounds as N/A.
- `amd-smi set --help` prints "PPT0 min cap: 210 W", which is generic
  boilerplate; the real minimum on the R9700 is unverified. Pick a value,
  and if rejected, raise it until accepted.
- The cap bounds sustained load power. Idle power is unaffected because
  GFXOFF and BACO power-gating stay enabled.
- Settings do not survive reboot or driver reload.

## Companion knobs

| Action | Command |
|--------|---------|
| Force perf level (auto/high/manual) | `sudo amd-smi set -l MANUAL -g 0` |
| Cap max core clock (MHz) | `sudo amd-smi set -L sclk max 2000` |
| Cap memory clock range (MHz) | `sudo amd-smi set -L mclk max 1258` |
| Power-saving profile | `sudo amd-smi set -P POWER_SAVING` |
| List profiles | `amd-smi static --profile` |

Clock cap and watt cap stack; the tighter limit wins.

## Persistence across reboots

Systemd oneshot service, `/etc/systemd/system/gpu-powercap.service`:

```ini
[Unit]
Description=R9700 power cap
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/bin/amd-smi set -o 170 ppt0

[Install]
WantedBy=multi-user.target
```

Enable:

```bash
sudo systemctl enable gpu-powercap.service
```

## Tuning guide

1. Pick a cap between 150 W and 195 W (stock TDP).
2. Run the real workload, watch `amd-smi monitor -p` and clocks.
3. Expected trade: 150-170 W cap costs roughly 5-10% compute throughput.
4. Adjust by 10 W steps until throughput loss is acceptable.

## Deprecated equivalents

`rocm-smi` names, for old scripts only:

| amd-smi | rocm-smi (deprecated) |
|---------|----------------------|
| `set -o 170 ppt0` | `--setpoweroverdrive 170` |
| `reset -o` | `--resetpoweroverdrive` |
| `metric -p` | `-P` / `--showpower` |
| `static --power` | `--showmaxpower` |
| `set -L sclk max N` | `--setextremum max sclk N` |
| `set -P POWER_SAVING` | `--setprofile "POWER SAVING"` |