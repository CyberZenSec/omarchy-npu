# omarchy-npu

An [Omarchy](https://omarchy.org/) shell bar plugin showing live **Qualcomm Hexagon NPU (CDSP)** utilization, HVX vector and HMX matrix engine load, CDSP clock, NSP temperature, and power draw on Snapdragon Linux laptops.

![Bar indicator](assets/bar.png)

![Popup card](assets/popup.png)

## Features

- **Bar indicator:** displays live NPU utilization (`󰘚 42%`), highlights in your theme's urgent color under heavy load or high temperature, and pauses polling automatically while locked, fullscreen, or bar-hidden.
- **Interactive popup card:** live animated load bars for **NPU Total**, **HVX Vector**, and **HMX Matrix**, plus **CDSP Clock (MHz)**, **NSP Temp (°C)**, **Power (W)**, and hardware identification.
- **Quick monitor shortcut:** right-click opens `btop` in a floating terminal.
- **Native Omarchy look & i18n:** follows your active Omarchy theme colors, fonts, spacing, corner radius, motion settings, and locale number formatting live.

## Requirements

- A Qualcomm Snapdragon Linux laptop with FastRPC (`fastrpc`) and **`hexstat`** installed on `PATH` (or configured via `hexstatPath`).

### Installing `hexstat`

On Omarchy (`aarch64`), `hexstat` is packaged in the `omarchy` repository ([omacom/omarchy-pkgs#5646](https://github.com/omacom/omarchy-pkgs/pull/5646)):

```bash
sudo pacman -S hexstat
```

#### Building `hexstat` from source (pinned, integrity-verified)

Alternatively, build and install **only** the `hexstat` binary from the pinned [CyberZenSec/hexrt `v0.1.0`](https://github.com/CyberZenSec/hexrt/releases/tag/v0.1.0) release tarball without touching any existing plugins, shell configs, or systemd units:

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

Prerequisites for building from source: `cmake` and a C/C++ compiler (`base-devel`). Runtime `fastrpc` is loaded dynamically when present and is not required at build time. Ensure `$HOME/.local/bin` is on `PATH` (default on Omarchy) or set `hexstatPath` explicitly. (Do not run `hexrt`'s full desktop installer if you only want `hexstat`.)

## Install

```bash
omarchy plugin add https://github.com/CyberZenSec/omarchy-npu.git --enable
```

## Configuration

Customize per-widget options via `omarchy bar set`:

| Option | Default | Description |
| --- | --- | --- |
| `hexstatPath` | `"hexstat"` | Path or binary name for `hexstat` |
| `intervalMs` | `1000` | Polling interval in milliseconds (`500`–`10000`) |
| `hideWhenUnavailable` | `false` | Hide the widget if `hexstat` is not found on `PATH` |

Examples:

```bash
omarchy bar set cyberzensec.npu intervalMs 2000 --json
omarchy bar set cyberzensec.npu hideWhenUnavailable true --json
omarchy bar move cyberzensec.npu --before omarchy.power
```

## Update / Remove

```bash
omarchy plugin update cyberzensec.npu
omarchy plugin remove cyberzensec.npu
```

## License

MIT
