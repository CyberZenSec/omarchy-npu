#!/usr/bin/env python3
"""Universal Linux NPU telemetry streamer for the cyberzensec.npu Omarchy plugin.

Streams one compact JSON object per interval to stdout with automatic hardware
detection across:
  - Intel NPU (drivers/accel/ivpu, Core Ultra Meteor/Arrow/Lunar/Panther Lake)
  - AMD Ryzen AI NPU (drivers/accel/amdxdna, XDNA / XDNA 2 via DRM fdinfo and
    read-only DRM_IOCTL_AMDXDNA_GET_INFO while awake)
  - Apple Neural Engine (Apple Silicon on Linux via omarchy-ane ane_stats or
    eiln/ane under /sys/class/accel/accel*)
  - Qualcomm Hexagon NPU (Snapdragon Linux via hexstat over FastRPC)
  - Rockchip NPU (mainline drivers/accel/rocket or readable rknpu debugfs)
  - Generic Linux /sys/class/accel/accel* accelerators

Pure Python 3 standard library. No root privileges, no shell execution, no
network access.
"""

import argparse
import ctypes
import fcntl
import glob
import json
import os
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time

# ---------------------------------------------------------------------------
# Linux DRM / AMDXDNA UAPI constants (include/uapi/drm/amdxdna_accel.h)
# ---------------------------------------------------------------------------
# _IOWR('d', DRM_COMMAND_BASE (0x40) + DRM_AMDXDNA_GET_INFO (7), 16)
DRM_IOCTL_AMDXDNA_GET_INFO = (3 << 30) | (16 << 16) | (ord("d") << 8) | (0x40 + 7)
DRM_AMDXDNA_QUERY_CLOCK_METADATA = 3
DRM_AMDXDNA_QUERY_SENSORS = 4
AMDXDNA_SENSOR_TYPE_POWER = 0
AMDXDNA_SENSOR_TYPE_COLUMN_UTILIZATION = 1

# struct amdxdna_drm_get_info { u32 param; u32 buffer_size; u64 buffer; }
STRUCT_GET_INFO = struct.Struct("<IIQ")
# struct amdxdna_drm_query_clock_metadata { clock mp_npu; clock h_clock; }
# struct amdxdna_drm_query_clock { u8 name[16]; u32 freq_mhz; u32 pad; }
STRUCT_CLOCK_META = struct.Struct("<16sII16sII")
# struct amdxdna_drm_query_sensor {
#   u8 label[64]; u32 input; u32 max; u32 avg; u32 highest;
#   u8 status[64]; u8 units[16]; s8 unitm; u8 type; u8 pad[6];
# }
STRUCT_SENSOR = struct.Struct("<64sIIII64s16sbB6s")
MAX_AMDXDNA_SENSORS = 9
MAX_HELPER_LINE_BYTES = 4096

# PCI device maps from mainline Linux drivers/accel/ivpu and drivers/accel/amdxdna
INTEL_NPU_PCI_NAMES = {
    0x7D1D: "Intel NPU (Meteor Lake)",
    0xAD1D: "Intel NPU (Arrow Lake)",
    0x643E: "Intel NPU (Lunar Lake)",
    0xB03E: "Intel NPU (Panther Lake)",
    0xFD3E: "Intel NPU (Wildcat Lake)",
    0xD71D: "Intel NPU (Nova Lake)",
}

AMD_NPU_PCI_NAMES = {
    0x1502: "AMD Ryzen AI NPU (XDNA)",
    0x17F0: "AMD Ryzen AI NPU (XDNA 2)",
    0x17F1: "AMD Ryzen AI NPU (XDNA 2)",
    0x17F2: "AMD Ryzen AI NPU (XDNA 2)",
    0x17F3: "AMD Ryzen AI NPU (XDNA 2)",
}

APPLE_ANE_COMPAT_NAMES = {
    "apple,t8103-ane": "Apple Neural Engine (M1)",
    "apple,t6000-ane": "Apple Neural Engine (M1 Pro)",
    "apple,t6001-ane": "Apple Neural Engine (M1 Max)",
    "apple,t6002-ane": "Apple Neural Engine (M1 Ultra)",
    "apple,t8112-ane": "Apple Neural Engine (M2)",
    "apple,t6020-ane": "Apple Neural Engine (M2 Pro)",
    "apple,t6021-ane": "Apple Neural Engine (M2 Max)",
    "apple,t6022-ane": "Apple Neural Engine (M2 Ultra)",
    "apple,t8122-ane": "Apple Neural Engine (M3)",
    "apple,t6030-ane": "Apple Neural Engine (M3 Pro)",
    "apple,t6031-ane": "Apple Neural Engine (M3 Max)",
    "apple,t6034-ane": "Apple Neural Engine (M3 Max)",
    "apple,t8132-ane": "Apple Neural Engine (M4)",
    "apple,t6040-ane": "Apple Neural Engine (M4 Pro)",
    "apple,t6041-ane": "Apple Neural Engine (M4 Max)",
    "apple,t8142-ane": "Apple Neural Engine (M5)",
    "apple,t8152-ane": "Apple Neural Engine (M5)",
}

SIZE_UNIT_MULT = {
    "b": 1.0,
    "kib": 1024.0,
    "kb": 1000.0,
    "mib": 1024.0 * 1024.0,
    "mb": 1000.0 * 1000.0,
    "gib": 1024.0 * 1024.0 * 1024.0,
    "gb": 1000.0 * 1000.0 * 1000.0,
}

stop_event = threading.Event()


def handle_signal(_signum, _frame):
    stop_event.set()


def sanitize_text(raw, max_len=48):
    cleaned = re.sub(r"[\x00-\x1f\x7f<>]+", " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def clamp(val, lo, hi):
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


def read_str(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_int(path):
    s = read_str(path)
    if not s:
        return None
    try:
        return int(s, 0)
    except ValueError:
        return None


def read_temp_c(path):
    if not path:
        return None
    v = read_int(path)
    if v is not None and -40000 <= v <= 150000:
        return round(v / 1000.0, 1)
    return None


def parse_size_bytes(raw_val):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)?", str(raw_val or ""))
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "B").lower()
    mult = SIZE_UNIT_MULT.get(unit)
    if mult is None:
        return None
    return num * mult


def discover_npu_thermal_paths(sys_root="/sys"):
    """Find dedicated NPU / NSP / VPU thermal zone paths (never CPU/GPU fallback)."""
    paths = []
    tz_glob = os.path.join(sys_root, "class", "thermal", "thermal_zone*")
    for z in sorted(glob.glob(tz_glob)):
        ztype = read_str(os.path.join(z, "type")).lower()
        tpath = os.path.join(z, "temp")
        if not os.access(tpath, os.R_OK):
            continue
        if (
            ztype.startswith("nsp")
            or "npu" in ztype
            or "cdsp" in ztype
            or "vpu" in ztype
            or "xdna" in ztype
            or re.search(r"(?:^|[-_])ane(?:$|[-_0-9])", ztype)
        ):
            paths.append((ztype, tpath))
    return paths


def read_max_temp(paths):
    best = None
    for _ztype, p in paths:
        t = read_temp_c(p)
        if t is not None and (best is None or t > best):
            best = t
    return best


def get_driver_name(dev_dir):
    drv_link = os.path.join(dev_dir, "driver")
    try:
        if os.path.islink(drv_link):
            return os.path.basename(os.readlink(drv_link)).lower()
    except OSError:
        pass
    uevent = read_str(os.path.join(dev_dir, "uevent"))
    for line in uevent.splitlines():
        if line.startswith("DRIVER="):
            return line.split("=", 1)[1].strip().lower()
    return ""


def make_sample(
    backend="none",
    available=False,
    missing_helper=False,
    active=False,
    status="unavailable",
    device="",
    npu_busy_pct=0.0,
    engines=None,
    clock_mhz=None,
    clock_label="npu",
    hclock_mhz=None,
    max_clock_mhz=None,
    temp_c=None,
    temp_label="npu",
    power_w=None,
    mem_mb=None,
    jobs_per_sec=None,
):
    return {
        "backend": backend,
        "available": bool(available),
        "missing_helper": bool(missing_helper),
        "active": bool(active),
        "status": status,
        "device": sanitize_text(device, 48),
        "npu_busy_pct": round(clamp(float(npu_busy_pct), 0.0, 100.0), 1),
        "engines": engines or [],
        "clock_mhz": round(float(clock_mhz), 1) if clock_mhz is not None else None,
        "clock_label": clock_label,
        "hclock_mhz": round(float(hclock_mhz), 1) if hclock_mhz is not None else None,
        "max_clock_mhz": round(float(max_clock_mhz), 1) if max_clock_mhz is not None else None,
        "temp_c": round(float(temp_c), 1) if temp_c is not None else None,
        "temp_label": temp_label,
        "power_w": round(float(power_w), 2) if power_w is not None else None,
        "mem_mb": round(float(mem_mb), 1) if mem_mb is not None else None,
        "jobs_per_sec": round(float(jobs_per_sec), 1) if jobs_per_sec is not None else None,
    }


def scan_drm_fdinfo(driver_names, engine_prefixes, proc_root="/proc"):
    """Scan accessible /proc/<pid>/fdinfo/<fd> entries for a DRM/accel driver.

    Returns (total_engine_ns, total_mem_bytes, active_clients) deduplicated by
    drm-client-id so multiple duplicated fds of the same client are not double-counted.
    """
    uid = os.getuid()
    seen_clients = set()
    total_ns = 0
    total_mem = 0.0
    found_any = False

    try:
        entries = os.listdir(proc_root)
    except OSError:
        return 0, None, 0

    for pid in entries:
        if not pid.isdigit():
            continue
        pdir = os.path.join(proc_root, pid)
        try:
            st = os.stat(pdir)
            if st.st_uid != uid:
                continue
        except OSError:
            continue

        fdinfo_dir = os.path.join(pdir, "fdinfo")
        try:
            fds = os.listdir(fdinfo_dir)
        except OSError:
            continue

        for fd in fds:
            fpath = os.path.join(fdinfo_dir, fd)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read(4096)
            except OSError:
                continue

            if "drm-driver:" not in text:
                continue

            drv = ""
            client_id = None
            eng_ns = 0
            internal_b = None
            external_b = None
            total_b = None

            for line in text.splitlines():
                if ":" not in line:
                    continue
                key, val = line.split(":", 1)
                key_s = key.strip()
                val_s = val.strip()
                if key_s == "drm-driver":
                    drv = val_s.lower()
                elif key_s == "drm-client-id":
                    client_id = val_s
                elif any(key_s.startswith(pref) for pref in engine_prefixes):
                    m = re.match(r"^(\d+)\s*ns", val_s)
                    if m:
                        eng_ns += int(m.group(1))
                elif key_s.endswith("-internal-alloc"):
                    sz = parse_size_bytes(val_s)
                    if sz is not None:
                        internal_b = (internal_b or 0.0) + sz
                elif key_s.endswith("-external-alloc"):
                    sz = parse_size_bytes(val_s)
                    if sz is not None:
                        external_b = (external_b or 0.0) + sz
                elif key_s == "drm-total-memory":
                    sz = parse_size_bytes(val_s)
                    if sz is not None:
                        total_b = (total_b or 0.0) + sz

            if drv not in driver_names:
                continue

            dedup_key = (drv, client_id) if client_id else (pid, fd)
            if dedup_key in seen_clients:
                continue
            seen_clients.add(dedup_key)
            found_any = True
            total_ns += eng_ns

            # Per mainline amdxdna_pci_drv.c: internal + external avoids double-counting HEAP BOs
            if internal_b is not None or external_b is not None:
                total_mem += (internal_b or 0.0) + (external_b or 0.0)
            elif total_b is not None:
                total_mem += total_b

    return total_ns, (total_mem if found_any else None), len(seen_clients)


# ---------------------------------------------------------------------------
# Backend 1: Intel NPU (drivers/accel/ivpu — intel_vpu)
# ---------------------------------------------------------------------------
class IntelVpuBackend:
    def __init__(self, accel_dir, sys_root="/sys"):
        self.accel_dir = accel_dir
        self.dev_dir = os.path.join(accel_dir, "device")
        self.thermal_paths = discover_npu_thermal_paths(sys_root)
        self.device_name = self._detect_name()
        self._prev_busy_us = None
        self._prev_ts = None

    def _detect_name(self):
        dev_id = read_int(os.path.join(self.dev_dir, "device"))
        if dev_id in INTEL_NPU_PCI_NAMES:
            return INTEL_NPU_PCI_NAMES[dev_id]
        return "Intel NPU"

    def _read_freq_mhz(self):
        for rel in ("freq/current_freq", "npu_current_frequency_mhz"):
            v = read_int(os.path.join(self.dev_dir, rel))
            if v is not None and 0 <= v <= 10000:
                return float(v)
        return None

    def _read_max_freq_mhz(self):
        for rel in ("freq/hw_max_freq", "npu_max_frequency_mhz"):
            v = read_int(os.path.join(self.dev_dir, rel))
            if v is not None and 0 < v <= 10000:
                return float(v)
        return None

    def sample(self, now=None):
        ts = time.monotonic() if now is None else now
        busy_us = read_int(os.path.join(self.dev_dir, "npu_busy_time_us"))
        busy_pct = 0.0
        if busy_us is not None:
            if self._prev_busy_us is not None and self._prev_ts is not None:
                dt_us = (ts - self._prev_ts) * 1_000_000.0
                db_us = busy_us - self._prev_busy_us
                if dt_us > 0 and db_us >= 0:
                    busy_pct = clamp((db_us / dt_us) * 100.0, 0.0, 100.0)
            self._prev_busy_us = busy_us
            self._prev_ts = ts

        runtime_status = read_str(os.path.join(self.dev_dir, "power", "runtime_status")).lower()
        clk = self._read_freq_mhz()
        max_clk = self._read_max_freq_mhz()
        mem_bytes = read_int(os.path.join(self.dev_dir, "npu_memory_utilization"))
        mem_mb = (mem_bytes / (1024.0 * 1024.0)) if (mem_bytes is not None and mem_bytes >= 0) else None
        temp_c = read_max_temp(self.thermal_paths)

        is_active = runtime_status == "active" or busy_pct > 0.1 or (clk is not None and clk > 0)
        return make_sample(
            backend="intel_vpu",
            available=True,
            active=is_active,
            status="active" if is_active else "idle",
            device=self.device_name,
            npu_busy_pct=busy_pct,
            clock_mhz=clk,
            clock_label="npu",
            max_clock_mhz=max_clk,
            temp_c=temp_c,
            temp_label="npu",
            mem_mb=mem_mb,
        )

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Backend 2: AMD Ryzen AI NPU (drivers/accel/amdxdna)
# ---------------------------------------------------------------------------
def parse_amdxdna_clock_metadata(raw_bytes):
    if len(raw_bytes) < STRUCT_CLOCK_META.size:
        return None, None
    _mp_name, mp_mhz, _p1, _h_name, h_mhz, _p2 = STRUCT_CLOCK_META.unpack_from(raw_bytes, 0)
    mp = float(mp_mhz) if 0 <= mp_mhz <= 10000 else None
    hc = float(h_mhz) if 0 <= h_mhz <= 10000 else None
    return mp, hc


def parse_amdxdna_sensors(raw_bytes, valid_size=None):
    """Parse array of struct amdxdna_drm_query_sensor returned by AMDXDNA_GET_INFO."""
    limit = len(raw_bytes) if valid_size is None else min(len(raw_bytes), valid_size)
    power_w = None
    col_engines = []

    offset = 0
    idx = 0
    while offset + STRUCT_SENSOR.size <= limit:
        label_b, inp, _mx, _avg, _hi, _st, units_b, unitm, stype, _pad = STRUCT_SENSOR.unpack_from(
            raw_bytes, offset
        )
        offset += STRUCT_SENSOR.size
        label = sanitize_text(label_b.split(b"\x00", 1)[0].decode("utf-8", errors="replace"), 32)
        units = units_b.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()

        if stype == AMDXDNA_SENSOR_TYPE_POWER:
            # Mainline aie2_pci.c sets units="mW" and unitm=-3 (input is mW -> W)
            if unitm != 0:
                val_w = float(inp) * (10.0 ** unitm)
            elif units.lower() == "mw":
                val_w = float(inp) / 1000.0
            else:
                val_w = float(inp)
            if 0.0 <= val_w <= 250.0:
                power_w = val_w
        elif stype == AMDXDNA_SENSOR_TYPE_COLUMN_UTILIZATION:
            pct = clamp(float(inp) * (10.0 ** unitm), 0.0, 100.0)
            col_engines.append({
                "id": f"col{idx}",
                "label": f"AIE Col {idx}",
                "pct": round(pct, 1),
            })
            idx += 1

    return power_w, col_engines


def query_amdxdna_ioctl(dev_node):
    """Read-only DRM_IOCTL_AMDXDNA_GET_INFO for clocks, power, and column util."""
    fd = -1
    try:
        fd = os.open(dev_node, os.O_RDWR | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        try:
            fd = os.open(dev_node, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            return None

    try:
        mp_mhz = None
        h_mhz = None
        power_w = None
        col_engines = []

        # 1. Clock metadata
        clk_buf = ctypes.create_string_buffer(STRUCT_CLOCK_META.size)
        info_clk = bytearray(
            STRUCT_GET_INFO.pack(
                DRM_AMDXDNA_QUERY_CLOCK_METADATA,
                STRUCT_CLOCK_META.size,
                ctypes.addressof(clk_buf),
            )
        )
        try:
            fcntl.ioctl(fd, DRM_IOCTL_AMDXDNA_GET_INFO, info_clk, True)
            mp_mhz, h_mhz = parse_amdxdna_clock_metadata(clk_buf.raw)
        except OSError:
            pass

        # 2. Sensors (power + per-column utilization)
        sens_size = STRUCT_SENSOR.size * MAX_AMDXDNA_SENSORS
        sens_buf = ctypes.create_string_buffer(sens_size)
        info_sens = bytearray(
            STRUCT_GET_INFO.pack(
                DRM_AMDXDNA_QUERY_SENSORS,
                sens_size,
                ctypes.addressof(sens_buf),
            )
        )
        try:
            fcntl.ioctl(fd, DRM_IOCTL_AMDXDNA_GET_INFO, info_sens, True)
            _p, returned_size, _ptr = STRUCT_GET_INFO.unpack(info_sens)
            power_w, col_engines = parse_amdxdna_sensors(sens_buf.raw, returned_size)
        except OSError:
            pass

        return {
            "mp_mhz": mp_mhz,
            "h_mhz": h_mhz,
            "power_w": power_w,
            "col_engines": col_engines,
        }
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


class AmdXdnaBackend:
    DRIVER_NAMES = frozenset({"amdxdna_accel_driver", "amdxdna"})
    ENGINE_PREFIXES = ("drm-engine-amdxdna", "drm-engine-npu")

    def __init__(self, accel_dir, sys_root="/sys", proc_root="/proc", dev_root="/dev"):
        self.accel_dir = accel_dir
        self.dev_dir = os.path.join(accel_dir, "device")
        self.dev_node = os.path.join(dev_root, "accel", os.path.basename(accel_dir))
        self.proc_root = proc_root
        self.thermal_paths = discover_npu_thermal_paths(sys_root)
        self.device_name = self._detect_name()
        self._prev_ns = None
        self._prev_ts = None
        self._ioctl_supported = True

    def _detect_name(self):
        dev_id = read_int(os.path.join(self.dev_dir, "device"))
        if dev_id in AMD_NPU_PCI_NAMES:
            return AMD_NPU_PCI_NAMES[dev_id]
        return "AMD Ryzen AI NPU"

    def sample(self, now=None, ioctl_fn=query_amdxdna_ioctl):
        ts = time.monotonic() if now is None else now
        runtime_status = read_str(os.path.join(self.dev_dir, "power", "runtime_status")).lower()

        # 1. DRM fdinfo (zero-root, never wakes a suspended PCI device)
        eng_ns, mem_bytes, clients = scan_drm_fdinfo(
            self.DRIVER_NAMES, self.ENGINE_PREFIXES, proc_root=self.proc_root
        )
        fdinfo_pct = 0.0
        if self._prev_ns is not None and self._prev_ts is not None:
            dt_ns = (ts - self._prev_ts) * 1_000_000_000.0
            db_ns = eng_ns - self._prev_ns
            if dt_ns > 0 and db_ns >= 0:
                fdinfo_pct = clamp((db_ns / dt_ns) * 100.0, 0.0, 100.0)
        self._prev_ns = eng_ns
        self._prev_ts = ts

        # 2. Optional mainline read-only AMDXDNA_GET_INFO ioctl — skip while
        #    autosuspended so polling never wakes an idle NPU from runtime PM!
        mp_mhz = None
        h_mhz = None
        power_w = None
        col_engines = []
        if self._ioctl_supported and runtime_status != "suspended" and os.path.exists(self.dev_node):
            res = ioctl_fn(self.dev_node)
            if res is None:
                self._ioctl_supported = False
            else:
                mp_mhz = res.get("mp_mhz")
                h_mhz = res.get("h_mhz")
                power_w = res.get("power_w")
                col_engines = res.get("col_engines") or []

        # Combine hardware column utilization with fdinfo busy time
        busy_pct = fdinfo_pct
        if col_engines:
            avg_col = sum(e["pct"] for e in col_engines) / len(col_engines)
            busy_pct = max(busy_pct, avg_col)

        # Keep popup compact: show up to 4 AIE columns (or top 4 if more)
        shown_engines = col_engines[:4]

        mem_mb = (mem_bytes / (1024.0 * 1024.0)) if mem_bytes is not None else None
        temp_c = read_max_temp(self.thermal_paths)
        is_active = (
            runtime_status == "active"
            or clients > 0
            or busy_pct > 0.1
            or (mp_mhz is not None and mp_mhz > 0)
        )

        return make_sample(
            backend="amdxdna",
            available=True,
            active=is_active,
            status="active" if is_active else "idle",
            device=self.device_name,
            npu_busy_pct=busy_pct,
            engines=shown_engines,
            clock_mhz=mp_mhz,
            clock_label="npu",
            hclock_mhz=h_mhz,
            temp_c=temp_c,
            temp_label="npu",
            power_w=power_w,
            mem_mb=mem_mb,
        )

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Backend 3: Apple Neural Engine (omarchy-ane / eiln/ane on Apple Silicon Linux)
# ---------------------------------------------------------------------------
def read_of_compatibles(dev_dir):
    compats = []
    of_path = os.path.join(dev_dir, "of_node", "compatible")
    try:
        with open(of_path, "rb") as f:
            raw = f.read(1024)
        for part in raw.split(b"\x00"):
            s = part.decode("utf-8", errors="replace").strip().lower()
            if s:
                compats.append(s)
    except OSError:
        pass
    if not compats:
        uevent = read_str(os.path.join(dev_dir, "uevent"))
        for line in uevent.splitlines():
            if line.startswith("OF_COMPATIBLE_"):
                val = line.split("=", 1)[1].strip().lower()
                if val and not val.isdigit():
                    compats.append(val)
    return compats


def parse_ane_stats(text):
    """Parse omarchy-ane ane_stats sysfs ('busy_ns <u64>\\njobs <u64>\\n')."""
    busy_ns = None
    jobs = None
    for line in str(text or "").splitlines():
        parts = line.strip().split()
        if len(parts) < 2:
            continue
        key = parts[0].lower()
        try:
            val = int(parts[1], 10)
        except ValueError:
            continue
        if val < 0:
            continue
        if key == "busy_ns":
            busy_ns = val
        elif key == "jobs":
            jobs = val
    return busy_ns, jobs


def is_apple_ane_device(dev_dir, drv_name):
    if drv_name in ("ane", "ane_t6021", "apple-ane", "apple_ane") or drv_name.startswith("ane_"):
        return True
    if os.path.exists(os.path.join(dev_dir, "ane_stats")):
        return True
    for c in read_of_compatibles(dev_dir):
        if c.startswith("apple,") and "ane" in c:
            return True
    return False


class AppleAneBackend:
    def __init__(self, accel_dir, sys_root="/sys", proc_root="/proc"):
        self.accel_dir = accel_dir
        self.dev_dir = os.path.join(accel_dir, "device")
        self.proc_root = proc_root
        self.thermal_paths = discover_npu_thermal_paths(sys_root)
        self.device_name = self._detect_name()
        self._prev_busy_ns = None
        self._prev_jobs = None
        self._prev_ts = None

    def _detect_name(self):
        for compat in read_of_compatibles(self.dev_dir):
            if compat in APPLE_ANE_COMPAT_NAMES:
                return APPLE_ANE_COMPAT_NAMES[compat]
        return "Apple Neural Engine"

    def _read_ane_stats_path(self):
        for p in (
            os.path.join(self.dev_dir, "ane_stats"),
            os.path.join(self.accel_dir, "ane_stats"),
        ):
            if os.access(p, os.R_OK):
                return p
        return None

    def sample(self, now=None):
        ts = time.monotonic() if now is None else now
        busy_pct = 0.0
        jobs_per_sec = None

        stats_path = self._read_ane_stats_path()
        if stats_path:
            busy_ns, jobs = parse_ane_stats(read_str(stats_path))
            if busy_ns is not None:
                if self._prev_busy_ns is not None and self._prev_ts is not None:
                    dt_s = ts - self._prev_ts
                    if dt_s > 0:
                        db_ns = busy_ns - self._prev_busy_ns
                        if db_ns >= 0:
                            busy_pct = clamp((db_ns / (dt_s * 1_000_000_000.0)) * 100.0, 0.0, 100.0)
                        if jobs is not None and self._prev_jobs is not None:
                            dj = jobs - self._prev_jobs
                            if dj >= 0:
                                jobs_per_sec = dj / dt_s
                elif jobs is not None:
                    jobs_per_sec = 0.0
                self._prev_busy_ns = busy_ns
                self._prev_jobs = jobs
                self._prev_ts = ts
        else:
            # Fallback for eiln/ane without ane_stats: optional DRM fdinfo
            eng_ns, _mem_bytes, _clients = scan_drm_fdinfo(
                {"ane", "ane_t6021"}, ("drm-engine-",), proc_root=self.proc_root
            )
            if self._prev_busy_ns is not None and self._prev_ts is not None:
                dt_ns = (ts - self._prev_ts) * 1_000_000_000.0
                db_ns = eng_ns - self._prev_busy_ns
                if dt_ns > 0 and db_ns >= 0:
                    busy_pct = clamp((db_ns / dt_ns) * 100.0, 0.0, 100.0)
            self._prev_busy_ns = eng_ns
            self._prev_ts = ts

        wedged = read_int(os.path.join(self.dev_dir, "wedged")) == 1
        runtime_status = read_str(os.path.join(self.dev_dir, "power", "runtime_status")).lower()
        temp_c = read_max_temp(self.thermal_paths)

        is_active = (not wedged) and (
            runtime_status == "active"
            or busy_pct > 0.1
            or (jobs_per_sec is not None and jobs_per_sec > 0.0)
        )
        status = "wedged" if wedged else ("active" if is_active else "idle")
        return make_sample(
            backend="apple_ane",
            available=True,
            active=is_active,
            status=status,
            device=self.device_name,
            npu_busy_pct=busy_pct,
            temp_c=temp_c,
            temp_label="npu",
            jobs_per_sec=jobs_per_sec,
        )

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Backend 4: Qualcomm Hexagon NPU (hexstat over FastRPC)
# ---------------------------------------------------------------------------
def stop_helper(proc, thread=None):
    if proc is None:
        return
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass
    if thread is not None:
        thread.join(timeout=0.5)
    if thread is None or not thread.is_alive():
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass


def parse_hexstat_line(line):
    if not line or len(line) > 4096:
        return None
    try:
        obj = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict):
        return None

    def bound(key, lo, hi, default=None):
        v = obj.get(key)
        if v is None:
            return default
        try:
            n = float(v)
        except (ValueError, TypeError):
            return default
        if n != n:  # NaN
            return default
        return clamp(n, lo, hi)

    cdsp = obj.get("cdsp_running") is True
    npu_busy = bound("npu_busy_pct", 0.0, 100.0, 0.0)
    hvx_busy = bound("hvx_busy_pct", 0.0, 100.0, 0.0)
    hmx_busy = bound("hmx_busy_pct", 0.0, 100.0, 0.0)
    clk = bound("cdsp_clk_mhz", 0.0, 5000.0, None)
    temp = bound("nsp_temp_c", -40.0, 150.0, None)
    pwr = bound("battery_power_w", 0.0, 250.0, None)
    dev = sanitize_text(obj.get("device", ""), 48) or "Qualcomm Hexagon NPU"

    return make_sample(
        backend="hexagon",
        available=True,
        active=cdsp,
        status="cdsp_active" if cdsp else "cdsp_offline",
        device=dev,
        npu_busy_pct=npu_busy,
        engines=[
            {"id": "hvx", "label": "HVX Vector", "pct": round(hvx_busy, 1)},
            {"id": "hmx", "label": "HMX Matrix", "pct": round(hmx_busy, 1)},
        ],
        clock_mhz=clk,
        clock_label="cdsp",
        temp_c=temp,
        temp_label="nsp",
        power_w=pwr,
    )


class BoundedLineFramer:
    """Incrementally frame newline-delimited bytes with a strict byte ceiling.

    Never buffers more than max_bytes of an unterminated record; oversized
    records are discarded completely until the next newline so a runaway helper
    cannot grow memory or emit a truncated tail as a valid record.
    """

    def __init__(self, max_bytes=MAX_HELPER_LINE_BYTES):
        self.max_bytes = max(1, int(max_bytes))
        self.buf = bytearray()
        self.dropping = False

    def feed(self, chunk):
        lines = []
        if not chunk:
            return lines
        view = memoryview(chunk)
        pos = 0
        total = len(view)

        while pos < total:
            nl = chunk.find(b"\n", pos)
            if self.dropping:
                if nl == -1:
                    return lines
                self.dropping = False
                pos = nl + 1
                continue

            if nl == -1:
                rem = total - pos
                if len(self.buf) + rem > self.max_bytes:
                    self.buf.clear()
                    self.dropping = True
                else:
                    self.buf.extend(view[pos:total])
                return lines

            seg_len = nl - pos
            if len(self.buf) + seg_len <= self.max_bytes:
                if self.buf:
                    self.buf.extend(view[pos:nl])
                    lines.append(bytes(self.buf))
                    self.buf.clear()
                else:
                    lines.append(bytes(view[pos:nl]))
            else:
                self.buf.clear()
            pos = nl + 1

        return lines


class HexagonBackend:
    def __init__(self, hexstat_bin, interval_ms, sys_root="/sys"):
        self.hexstat_bin = hexstat_bin
        self.interval_ms = interval_ms
        self.thermal_paths = discover_npu_thermal_paths(sys_root)
        self.resolved_bin = self._resolve_bin(hexstat_bin)
        self._proc = None
        self._thread = None
        self._lock = threading.Lock()
        self._latest = None
        self._exited = False
        if self.resolved_bin:
            self._start_stream()

    @staticmethod
    def _resolve_bin(bin_name):
        if not bin_name:
            return None
        if os.path.sep in bin_name:
            return bin_name if os.access(bin_name, os.X_OK) else None
        return shutil.which(bin_name)

    def _start_stream(self):
        try:
            self._proc = subprocess.Popen(
                [self.resolved_bin, "--json", "--interval", str(self.interval_ms)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                bufsize=0,
                close_fds=True,
            )
        except OSError:
            self._proc = None
            return

        def reader():
            fd = self._proc.stdout.fileno()
            framer = BoundedLineFramer(MAX_HELPER_LINE_BYTES)
            try:
                while not stop_event.is_set():
                    try:
                        ready, _, _ = select.select([fd], [], [], 0.25)
                    except (OSError, ValueError):
                        break
                    if not ready:
                        if self._proc.poll() is not None:
                            break
                        continue
                    try:
                        chunk = os.read(fd, MAX_HELPER_LINE_BYTES)
                    except OSError:
                        break
                    if not chunk:
                        break
                    for raw_line in framer.feed(chunk):
                        parsed = parse_hexstat_line(raw_line.decode("utf-8", errors="replace").strip())
                        if parsed is not None:
                            with self._lock:
                                self._latest = parsed
            finally:
                with self._lock:
                    self._exited = True

        self._thread = threading.Thread(target=reader, daemon=True)
        self._thread.start()

    def sample(self, wait_first=False):
        if not self.resolved_bin:
            temp_c = read_max_temp(self.thermal_paths)
            return make_sample(
                backend="hexagon",
                available=False,
                missing_helper=True,
                active=False,
                status="missing_helper",
                device="Qualcomm Hexagon NPU",
                temp_c=temp_c,
                temp_label="nsp",
            )

        if wait_first:
            deadline = time.monotonic() + min(2.0, (self.interval_ms / 1000.0) + 0.8)
            while not stop_event.is_set() and time.monotonic() < deadline:
                with self._lock:
                    if self._latest is not None or self._exited:
                        break
                time.sleep(0.05)

        with self._lock:
            latest = self._latest
            exited = self._exited

        if latest is not None:
            return latest

        temp_c = read_max_temp(self.thermal_paths)
        return make_sample(
            backend="hexagon",
            available=not exited,
            missing_helper=False,
            active=False,
            status="cdsp_offline",
            device="Qualcomm Hexagon NPU",
            temp_c=temp_c,
            temp_label="nsp",
        )

    def close(self):
        stop_helper(self._proc, self._thread)
        self._proc = None
        self._thread = None


# ---------------------------------------------------------------------------
# Backend 4: Rockchip BSP rknpu debugfs (/sys/kernel/debug/rknpu/load)
# ---------------------------------------------------------------------------
def parse_rknpu_load(text):
    """Parse 'NPU load:  Core0: 45%, Core1: 30%, Core2: 10%,' or single-core load."""
    engines = []
    for m in re.finditer(r"Core\s*(\d+)\s*:\s*(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE):
        idx = int(m.group(1))
        pct = clamp(float(m.group(2)), 0.0, 100.0)
        engines.append({"id": f"core{idx}", "label": f"Core {idx}", "pct": round(pct, 1)})
    if engines:
        avg = sum(e["pct"] for e in engines) / len(engines)
        return round(avg, 1), engines
    m_single = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if m_single:
        return round(clamp(float(m_single.group(1)), 0.0, 100.0), 1), []
    return 0.0, []


class RknpuBackend:
    def __init__(self, load_path="/sys/kernel/debug/rknpu/load", sys_root="/sys"):
        self.load_path = load_path
        self.thermal_paths = discover_npu_thermal_paths(sys_root)

    def sample(self):
        raw = read_str(self.load_path)
        busy_pct, engines = parse_rknpu_load(raw)
        temp_c = read_max_temp(self.thermal_paths)
        return make_sample(
            backend="rknpu",
            available=True,
            active=busy_pct > 0.1,
            status="active" if busy_pct > 0.1 else "idle",
            device="Rockchip NPU",
            npu_busy_pct=busy_pct,
            engines=engines[:4],
            temp_c=temp_c,
            temp_label="npu",
        )

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Backend 5: Generic Linux /sys/class/accel/accel* (rocket, qaic, ethosu, ...)
# ---------------------------------------------------------------------------
class GenericAccelBackend:
    def __init__(self, accel_dir, driver_name, sys_root="/sys", proc_root="/proc"):
        self.accel_dir = accel_dir
        self.dev_dir = os.path.join(accel_dir, "device")
        self.driver_name = driver_name or os.path.basename(accel_dir)
        self.proc_root = proc_root
        self.thermal_paths = discover_npu_thermal_paths(sys_root)
        self.device_name = sanitize_text(f"Linux NPU ({self.driver_name})", 48)
        self._prev_busy_us = None
        self._prev_fd_ns = None
        self._prev_ts = None

    def sample(self, now=None):
        ts = time.monotonic() if now is None else now
        busy_pct = 0.0
        mem_mb = None

        busy_us = read_int(os.path.join(self.dev_dir, "npu_busy_time_us"))
        if busy_us is not None:
            if self._prev_busy_us is not None and self._prev_ts is not None:
                dt_us = (ts - self._prev_ts) * 1_000_000.0
                db_us = busy_us - self._prev_busy_us
                if dt_us > 0 and db_us >= 0:
                    busy_pct = clamp((db_us / dt_us) * 100.0, 0.0, 100.0)
            self._prev_busy_us = busy_us
            self._prev_ts = ts
        else:
            eng_ns, mem_bytes, _clients = scan_drm_fdinfo(
                {self.driver_name}, ("drm-engine-",), proc_root=self.proc_root
            )
            if self._prev_fd_ns is not None and self._prev_ts is not None:
                dt_ns = (ts - self._prev_ts) * 1_000_000_000.0
                db_ns = eng_ns - self._prev_fd_ns
                if dt_ns > 0 and db_ns >= 0:
                    busy_pct = clamp((db_ns / dt_ns) * 100.0, 0.0, 100.0)
            self._prev_fd_ns = eng_ns
            self._prev_ts = ts
            if mem_bytes is not None:
                mem_mb = mem_bytes / (1024.0 * 1024.0)

        runtime_status = read_str(os.path.join(self.dev_dir, "power", "runtime_status")).lower()
        temp_c = read_max_temp(self.thermal_paths)
        is_active = runtime_status == "active" or busy_pct > 0.1
        return make_sample(
            backend="accel",
            available=True,
            active=is_active,
            status="active" if is_active else "idle",
            device=self.device_name,
            npu_busy_pct=busy_pct,
            temp_c=temp_c,
            temp_label="npu",
            mem_mb=mem_mb,
        )

    def close(self):
        pass


# ---------------------------------------------------------------------------
# Auto-detection
# ---------------------------------------------------------------------------
def discover_accel_devices(sys_root="/sys"):
    accel_glob = os.path.join(sys_root, "class", "accel", "accel*")
    found = []
    for adir in sorted(glob.glob(accel_glob)):
        dev_dir = os.path.join(adir, "device")
        drv = get_driver_name(dev_dir)
        vendor = read_int(os.path.join(dev_dir, "vendor"))
        has_ivpu_attr = os.path.exists(os.path.join(dev_dir, "npu_busy_time_us"))
        if drv == "intel_vpu" or (vendor == 0x8086 and has_ivpu_attr):
            kind = "intel"
        elif drv == "amdxdna" or (vendor == 0x1022 and drv in ("", "amdxdna")):
            kind = "amd"
        elif is_apple_ane_device(dev_dir, drv):
            kind = "apple"
        else:
            kind = "accel"
        found.append((kind, drv, adir))
    return found


def has_qualcomm_fastrpc(dev_root="/dev", sys_root="/sys"):
    if glob.glob(os.path.join(dev_root, "fastrpc-cdsp*")):
        return True
    for ztype, _p in discover_npu_thermal_paths(sys_root):
        if ztype.startswith("nsp") or "cdsp" in ztype:
            return True
    return False


def create_backend(
    backend_pref="auto",
    hexstat_bin="hexstat",
    interval_ms=1000,
    sys_root="/sys",
    proc_root="/proc",
    dev_root="/dev",
    rknpu_load="/sys/kernel/debug/rknpu/load",
):
    pref = (backend_pref or "auto").strip().lower()
    accels = discover_accel_devices(sys_root)

    if pref in ("intel", "intel_vpu"):
        for kind, _drv, adir in accels:
            if kind == "intel":
                return IntelVpuBackend(adir, sys_root=sys_root)
        return None

    if pref in ("amd", "amdxdna"):
        for kind, _drv, adir in accels:
            if kind == "amd":
                return AmdXdnaBackend(adir, sys_root=sys_root, proc_root=proc_root, dev_root=dev_root)
        return None

    if pref in ("apple", "ane", "apple_ane"):
        for kind, _drv, adir in accels:
            if kind == "apple":
                return AppleAneBackend(adir, sys_root=sys_root, proc_root=proc_root)
        return None

    if pref == "hexagon":
        return HexagonBackend(hexstat_bin, interval_ms, sys_root=sys_root)

    if pref == "rknpu":
        if os.access(rknpu_load, os.R_OK):
            return RknpuBackend(load_path=rknpu_load, sys_root=sys_root)
        return None

    if pref == "accel":
        if accels:
            kind, drv, adir = accels[0]
            if kind == "intel":
                return IntelVpuBackend(adir, sys_root=sys_root)
            if kind == "amd":
                return AmdXdnaBackend(adir, sys_root=sys_root, proc_root=proc_root, dev_root=dev_root)
            if kind == "apple":
                return AppleAneBackend(adir, sys_root=sys_root, proc_root=proc_root)
            return GenericAccelBackend(adir, drv, sys_root=sys_root, proc_root=proc_root)
        return None

    # Auto mode:
    # 1. Native Linux accel drivers (Intel NPU, AMD Ryzen AI, Apple ANE)
    for kind, _drv, adir in accels:
        if kind == "intel":
            return IntelVpuBackend(adir, sys_root=sys_root)
    for kind, _drv, adir in accels:
        if kind == "amd":
            return AmdXdnaBackend(adir, sys_root=sys_root, proc_root=proc_root, dev_root=dev_root)
    for kind, _drv, adir in accels:
        if kind == "apple":
            return AppleAneBackend(adir, sys_root=sys_root, proc_root=proc_root)

    # 2. Qualcomm Hexagon (hexstat installed OR Snapdragon FastRPC present)
    if HexagonBackend._resolve_bin(hexstat_bin) or has_qualcomm_fastrpc(dev_root=dev_root, sys_root=sys_root):
        return HexagonBackend(hexstat_bin, interval_ms, sys_root=sys_root)

    # 3. Any other /sys/class/accel device (e.g. Rockchip mainline rocket)
    if accels:
        _kind, drv, adir = accels[0]
        return GenericAccelBackend(adir, drv, sys_root=sys_root, proc_root=proc_root)

    # 4. Readable Rockchip BSP rknpu debugfs
    if os.access(rknpu_load, os.R_OK):
        return RknpuBackend(load_path=rknpu_load, sys_root=sys_root)

    return None


def emit(sample):
    sys.stdout.write(json.dumps(sample, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main():
    parser = argparse.ArgumentParser(description="Universal Linux NPU telemetry helper")
    parser.add_argument("--interval", type=int, default=1000, help="Polling interval in ms (500-10000)")
    parser.add_argument("--hexstat", default="hexstat", help="Path or binary name for Qualcomm hexstat")
    parser.add_argument("--backend", default="auto", help="auto|intel|amd|apple|hexagon|rknpu|accel")
    parser.add_argument("--once", action="store_true", help="Emit a single telemetry sample and exit")
    args = parser.parse_args()

    interval_ms = int(clamp(args.interval, 500, 10000))
    interval_s = interval_ms / 1000.0

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    backend = create_backend(
        backend_pref=args.backend,
        hexstat_bin=args.hexstat,
        interval_ms=interval_ms,
    )

    if backend is None:
        emit(make_sample(backend="none", available=False, status="unavailable"))
        return 0

    try:
        if isinstance(backend, HexagonBackend):
            first = backend.sample(wait_first=True)
            emit(first)
            if args.once or first.get("missing_helper"):
                return 0
            while not stop_event.is_set():
                if stop_event.wait(interval_s):
                    break
                emit(backend.sample(wait_first=False))
        else:
            # Prime delta counters, emit immediately, then stream every interval
            emit(backend.sample())
            if args.once:
                return 0
            while not stop_event.is_set():
                if stop_event.wait(interval_s):
                    break
                emit(backend.sample())
    except BrokenPipeError:
        return 0
    finally:
        backend.close()

    return 0


if __name__ == "__main__":
    sys.exit(main())
