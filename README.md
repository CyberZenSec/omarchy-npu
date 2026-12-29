# omarchy-npu

An [Omarchy](https://omarchy.org/) shell bar plugin showing live **Linux NPU** utilization, engine load, clocks, memory, throughput, temperature, and power draw across **Intel Core Ultra**, **AMD Ryzen AI**, **Apple Silicon**, **Qualcomm Snapdragon**, and generic Linux `accel` NPUs.

![NPU Monitor preview](preview.png)

## Supported Hardware

Auto-detected at startup — no manual driver selection needed:

| Vendor / Hardware | Kernel Driver / Source | External Dependency | Metrics Shown |
| --- | --- | --- | --- |
| **Intel Core Ultra** (Meteor / Arrow / Lunar / Panther / Wildcat / Nova Lake) | Mainline `intel_vpu` (`/sys/class/accel/accel*`) | **None** | NPU Total %, NPU Clock / Max MHz, Resident Memory, Active/Idle state, NPU Temp (if exposed) |
| **AMD Ryzen AI** (Phoenix / Hawk Point XDNA, Strix / Krackan / Strix Halo XDNA 2) | Mainline `amdxdna` (DRM `fdinfo` + read-only `AMDXDNA_GET_INFO` while awake) | **None** | NPU Total %, AIE Column utilization, MP-NPU Clock, H-Clock, Allocated Memory, NPU Power (W) |
| **Apple Silicon** (M1 / M2 / M3 / M4 / M5 Apple Neural Engine on Linux) | `omarchy-ane` (`ane` / `ane_t6021` `ane_stats` sysfs) or `eiln/ane` under `/sys/class/accel/*` | **None** | NPU Total %, Throughput (`jobs/s`), Active/Idle/Wedged status, SoC model detection |
| **Qualcomm Snapdragon** (Hexagon HTP / CDSP) | FastRPC + `hexstat` | `hexstat` (`sudo pacman -S hexstat`) | NPU Total %, HVX Vector %, HMX Matrix %, CDSP Clock, NSP Temp, Power (W) |
| **Rockchip & Generic Linux `accel`** | Mainline `rocket` / `/sys/class/accel/*` or readable `rknpu` debugfs | **None** | NPU Total %, per-core load (`rknpu`), Active/Idle state, NPU Temp |

## Features

- **Bar indicator:** displays live NPU utilization (`󰘚 42%`), dims when idle, highlights in your theme's urgent color under heavy load or high temperature, adapts cleanly to vertical bars, and pauses polling automatically while locked, fullscreen, or bar-hidden.
- **Runtime-PM friendly:** Intel reads non-intrusive `sysfs` counters; AMD checks `power/runtime_status` before querying hardware sensors so polling never wakes a suspended NPU.
- **Adaptive popup card:** shows **NPU Total** plus vendor engine bars when available (Qualcomm HVX/HMX, AMD AIE columns, Rockchip cores), along with live clocks, NPU memory, temperature, and power — hiding any metric a given platform does not expose.
- **Quick monitor shortcut:** right-click opens `btop` in a floating terminal.
- **Native Omarchy look & i18n:** follows active Omarchy theme colors, fonts, spacing, corner radius, motion preferences, and locale number formatting live.

## Install

```bash
omarchy plugin add https://github.com/CyberZenSec/omarchy-npu.git --enable
```

Intel Core Ultra (`intel_vpu`), AMD Ryzen AI (`amdxdna`), and Apple Silicon (`omarchy-ane` / `eiln/ane`) work out of the box with `python3` (included with Omarchy).

### Optional: Qualcomm Snapdragon (`hexstat`)

On Omarchy (`aarch64`), install `hexstat` from the `omarchy` repository ([omacom/omarchy-pkgs#5646](https://github.com/omacom/omarchy-pkgs/pull/5646)):

```bash
sudo pacman -S hexstat
```

#### Building `hexstat` from source (pinned, integrity-verified)

Alternatively, build and install only the `hexstat` binary from the pinned [CyberZenSec/hexrt `v0.1.0`](https://github.com/CyberZenSec/hexrt/releases/tag/v0.1.0) release tarball:

```bash
(
  set -euo pipefail
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  curl -fsSL "https://github.com/CyberZenSec/hexrt/archive/refs/tags/v0.1.0.tar.gz" -o "$work/hexrt-0.1.0.tar.gz"
  echo "38dc8c5fe1501f5a0236c508aa78787c8d49077c83e9e32628838f5feb48a3c5  $work/hexrt-0.1.0.tar.gz" | sha256sum -c -
  tar -xzf "$work/hexrt-0.1.0.tar.gz" -C "$work"
  cmake -S "$work/hexrt-0.1.0" -B "$work/build" -DCMAKE_BUILD_TYPE=Release -DHEXRT_USE_COMPAT_FASTRPC=ON
  cmake --build "$work/build" --target hexstat
  install -Dm755 "$work/build/hexstat" "$HOME/.local/bin/hexstat"
)
```

## Configuration

Customize per-widget options via `omarchy bar set`:

| Option | Default | Description |
| --- | --- | --- |
| `backend` | `"auto"` | Force a specific backend (`"auto"`, `"intel"`, `"amd"`, `"apple"`, `"hexagon"`, `"rknpu"`, `"accel"`) |
| `intervalMs` | `1000` | Polling interval in milliseconds (`500`–`10000`) |
| `hideWhenUnavailable` | `false` | Hide the widget if no supported NPU is detected |
| `hexstatPath` | `"hexstat"` | Path or binary name for Qualcomm `hexstat` |

Examples:

```bash
omarchy bar set cyberzensec.npu intervalMs 2000 --json
omarchy bar set cyberzensec.npu hideWhenUnavailable true --json
omarchy bar move cyberzensec.npu --before omarchy.power
```

## Development & Testing

```bash
python3 -m unittest discover -s tests -v   # offline tests for Intel, AMD, Qualcomm, Rockchip backends
python3 telemetry.py --once                # print one live JSON telemetry sample
omarchy plugin validate .
```

## Update / Remove

```bash
omarchy plugin update cyberzensec.npu
omarchy plugin remove cyberzensec.npu
```

## License

MIT
