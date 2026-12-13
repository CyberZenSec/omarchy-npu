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

- A Qualcomm Snapdragon Linux laptop with FastRPC (`fastrpc`) and **`hexstat`** installed on `PATH`:
  - Built from [CyberZenSec/hexrt](https://github.com/CyberZenSec/hexrt) (or packaged in `omarchy-pkgs` via [omacom/omarchy-pkgs#5646](https://github.com/omacom/omarchy-pkgs/pull/5646)).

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
