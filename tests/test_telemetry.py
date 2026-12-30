#!/usr/bin/env python3
"""Offline unit tests for omarchy-npu universal telemetry helper."""

import os
import struct
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import telemetry  # noqa: E402


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestIntelVpuBackend(unittest.TestCase):
    def test_intel_discovery_busy_delta_freq_memory_and_pm(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            accel = sys_root / "class" / "accel" / "accel0"
            dev = accel / "device"
            drv_target = sys_root / "bus" / "pci" / "drivers" / "intel_vpu"
            drv_target.mkdir(parents=True)
            dev.mkdir(parents=True)
            os.symlink(drv_target, dev / "driver")

            write_text(dev / "vendor", "0x8086\n")
            write_text(dev / "device", "0x643e\n")  # Lunar Lake
            write_text(dev / "npu_busy_time_us", "1000000\n")
            write_text(dev / "npu_memory_utilization", str(256 * 1024 * 1024) + "\n")
            write_text(dev / "freq" / "current_freq", "1400\n")
            write_text(dev / "freq" / "hw_max_freq", "1950\n")
            write_text(dev / "power" / "runtime_status", "active\n")

            backend = telemetry.create_backend(
                backend_pref="auto",
                hexstat_bin="/nonexistent/hexstat",
                sys_root=str(sys_root),
                dev_root=str(Path(tmp) / "dev"),
                rknpu_load=str(Path(tmp) / "no_rknpu"),
            )
            self.assertIsInstance(backend, telemetry.IntelVpuBackend)

            s1 = backend.sample(now=100.0)
            self.assertTrue(s1["available"])
            self.assertEqual(s1["backend"], "intel_vpu")
            self.assertEqual(s1["device"], "Intel NPU (Lunar Lake)")
            self.assertEqual(s1["npu_busy_pct"], 0.0)
            self.assertEqual(s1["clock_mhz"], 1400.0)
            self.assertEqual(s1["max_clock_mhz"], 1950.0)
            self.assertEqual(s1["mem_mb"], 256.0)
            self.assertEqual(s1["status"], "active")

            # Advance 1.0s real time with 450ms busy time => 45.0%
            write_text(dev / "npu_busy_time_us", "1450000\n")
            s2 = backend.sample(now=101.0)
            self.assertEqual(s2["npu_busy_pct"], 45.0)
            self.assertTrue(s2["active"])

            # Legacy alias freq file fallback + suspended idle state
            (dev / "freq" / "current_freq").unlink()
            write_text(dev / "npu_current_frequency_mhz", "0\n")
            write_text(dev / "power" / "runtime_status", "suspended\n")
            s3 = backend.sample(now=102.0)
            self.assertEqual(s3["npu_busy_pct"], 0.0)
            self.assertEqual(s3["status"], "idle")
            self.assertFalse(s3["active"])


class TestAmdXdnaBackend(unittest.TestCase):
    def test_struct_decoding_clocks_and_sensors(self):
        clk_raw = telemetry.STRUCT_CLOCK_META.pack(
            b"MP-NPU Clock\x00\x00\x00\x00", 1200, 0,
            b"H Clock\x00\x00\x00\x00\x00\x00\x00\x00\x00", 800, 0,
        )
        mp, hc = telemetry.parse_amdxdna_clock_metadata(clk_raw)
        self.assertEqual(mp, 1200.0)
        self.assertEqual(hc, 800.0)

        s_pwr = telemetry.STRUCT_SENSOR.pack(
            b"Total Power".ljust(64, b"\x00"),
            4350, 0, 0, 0,
            b"OK".ljust(64, b"\x00"),
            b"mW".ljust(16, b"\x00"),
            -3,
            telemetry.AMDXDNA_SENSOR_TYPE_POWER,
            b"\x00" * 6,
        )
        s_col0 = telemetry.STRUCT_SENSOR.pack(
            b"Column 0 Utilization".ljust(64, b"\x00"),
            62, 100, 0, 0,
            b"OK".ljust(64, b"\x00"),
            b"%".ljust(16, b"\x00"),
            0,
            telemetry.AMDXDNA_SENSOR_TYPE_COLUMN_UTILIZATION,
            b"\x00" * 6,
        )
        s_col1 = telemetry.STRUCT_SENSOR.pack(
            b"Column 1 Utilization".ljust(64, b"\x00"),
            38, 100, 0, 0,
            b"OK".ljust(64, b"\x00"),
            b"%".ljust(16, b"\x00"),
            0,
            telemetry.AMDXDNA_SENSOR_TYPE_COLUMN_UTILIZATION,
            b"\x00" * 6,
        )
        raw = s_pwr + s_col0 + s_col1
        pwr_w, cols = telemetry.parse_amdxdna_sensors(raw, len(raw))
        self.assertAlmostEqual(pwr_w, 4.35, places=2)
        self.assertEqual(len(cols), 2)
        self.assertEqual(cols[0]["label"], "AIE Col 0")
        self.assertEqual(cols[0]["pct"], 62.0)
        self.assertEqual(cols[1]["pct"], 38.0)

    def test_amd_fdinfo_and_suspended_pm_skips_ioctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            proc_root = Path(tmp) / "proc"
            dev_root = Path(tmp) / "dev"
            accel = sys_root / "class" / "accel" / "accel0"
            dev = accel / "device"
            drv_target = sys_root / "bus" / "pci" / "drivers" / "amdxdna"
            drv_target.mkdir(parents=True)
            dev.mkdir(parents=True)
            os.symlink(drv_target, dev / "driver")

            write_text(dev / "vendor", "0x1022\n")
            write_text(dev / "device", "0x17f0\n")  # XDNA 2
            write_text(dev / "power" / "runtime_status", "suspended\n")
            write_text(dev_root / "accel" / "accel0", "")

            fdinfo = proc_root / "4242" / "fdinfo" / "7"
            write_text(
                fdinfo,
                "drm-driver:\tamdxdna_accel_driver\n"
                "drm-client-id:\t9\n"
                "drm-engine-amdxdna_accel_driver:\t1000000000 ns\n"
                "amdxdna_accel_driver-internal-alloc:\t64 MiB\n"
                "amdxdna_accel_driver-external-alloc:\t32 MiB\n",
            )

            backend = telemetry.create_backend(
                backend_pref="auto",
                hexstat_bin="/nonexistent/hexstat",
                sys_root=str(sys_root),
                proc_root=str(proc_root),
                dev_root=str(dev_root),
                rknpu_load=str(Path(tmp) / "no_rknpu"),
            )
            self.assertIsInstance(backend, telemetry.AmdXdnaBackend)

            ioctl_calls = []

            def fake_ioctl(node):
                ioctl_calls.append(node)
                return {
                    "mp_mhz": 1100.0,
                    "h_mhz": 750.0,
                    "power_w": 5.2,
                    "col_engines": [
                        {"id": "col0", "label": "AIE Col 0", "pct": 80.0},
                        {"id": "col1", "label": "AIE Col 1", "pct": 40.0},
                    ],
                }

            # Suspended: ioctl must NOT be invoked (keeps runtime PM asleep)
            s1 = backend.sample(now=10.0, ioctl_fn=fake_ioctl)
            self.assertEqual(len(ioctl_calls), 0)
            self.assertEqual(s1["device"], "AMD Ryzen AI NPU (XDNA 2)")
            self.assertEqual(s1["mem_mb"], 96.0)

            # Active + 0.5s busy in 1.0s => 50% fdinfo vs 60% avg column => 60%
            write_text(dev / "power" / "runtime_status", "active\n")
            write_text(
                fdinfo,
                "drm-driver:\tamdxdna_accel_driver\n"
                "drm-client-id:\t9\n"
                "drm-engine-amdxdna_accel_driver:\t1500000000 ns\n"
                "amdxdna_accel_driver-internal-alloc:\t128 MiB\n",
            )
            s2 = backend.sample(now=11.0, ioctl_fn=fake_ioctl)
            self.assertEqual(len(ioctl_calls), 1)
            self.assertEqual(s2["npu_busy_pct"], 60.0)
            self.assertEqual(s2["clock_mhz"], 1100.0)
            self.assertEqual(s2["hclock_mhz"], 750.0)
            self.assertEqual(s2["power_w"], 5.2)
            self.assertEqual(s2["mem_mb"], 128.0)
            self.assertEqual(len(s2["engines"]), 2)


class TestHexagonAndRockchipAndSanitization(unittest.TestCase):
    def test_hexstat_json_and_markup_sanitization(self):
        line = (
            '{"device":"<img src=x>Hexagon HTP\\tv73","cdsp_running":true,'
            '"npu_busy_pct":42.34,"hvx_busy_pct":38.5,"hmx_busy_pct":54.1,'
            '"cdsp_clk_mhz":1344,"nsp_temp_c":46.5,"battery_power_w":7.42}'
        )
        s = telemetry.parse_hexstat_line(line)
        self.assertIsNotNone(s)
        self.assertEqual(s["backend"], "hexagon")
        self.assertEqual(s["status"], "cdsp_active")
        self.assertNotIn("<", s["device"])
        self.assertNotIn(">", s["device"])
        self.assertEqual(s["npu_busy_pct"], 42.3)
        self.assertEqual(s["engines"][0]["id"], "hvx")
        self.assertEqual(s["engines"][1]["id"], "hmx")
        self.assertEqual(s["clock_label"], "cdsp")
        self.assertEqual(s["temp_label"], "nsp")

    def test_hexagon_missing_helper_with_fastrpc_and_nsp_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            dev_root = Path(tmp) / "dev"
            write_text(dev_root / "fastrpc-cdsp", "")
            write_text(sys_root / "class" / "thermal" / "thermal_zone0" / "type", "nsp0-thermal\n")
            write_text(sys_root / "class" / "thermal" / "thermal_zone0" / "temp", "45200\n")

            backend = telemetry.create_backend(
                backend_pref="auto",
                hexstat_bin="/nonexistent/hexstat",
                sys_root=str(sys_root),
                dev_root=str(dev_root),
                rknpu_load=str(Path(tmp) / "no_rknpu"),
            )
            self.assertIsInstance(backend, telemetry.HexagonBackend)
            s = backend.sample()
            self.assertFalse(s["available"])
            self.assertTrue(s["missing_helper"])
            self.assertEqual(s["temp_c"], 45.2)

    def test_rknpu_parse_multicore(self):
        avg, engines = telemetry.parse_rknpu_load("NPU load:  Core0: 45%, Core1: 30%, Core2: 15%,")
        self.assertEqual(avg, 30.0)
        self.assertEqual(len(engines), 3)
        self.assertEqual(engines[0]["label"], "Core 0")


class TestAppleAneBackend(unittest.TestCase):
    def test_apple_ane_omarchy_stats_busy_jobs_and_wedged(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            accel = sys_root / "class" / "accel" / "accel0"
            dev = accel / "device"
            drv_target = sys_root / "bus" / "platform" / "drivers" / "ane_t6021"
            drv_target.mkdir(parents=True)
            dev.mkdir(parents=True)
            os.symlink(drv_target, dev / "driver")

            of_dir = dev / "of_node"
            of_dir.mkdir(parents=True)
            (of_dir / "compatible").write_bytes(b"apple,t6021-ane\x00apple,ane\x00")
            write_text(dev / "ane_stats", "busy_ns 1000000000\njobs 100\n")
            write_text(dev / "wedged", "0\n")

            backend = telemetry.create_backend(
                backend_pref="auto",
                hexstat_bin="/nonexistent/hexstat",
                sys_root=str(sys_root),
                dev_root=str(Path(tmp) / "dev"),
                rknpu_load=str(Path(tmp) / "no_rknpu"),
            )
            self.assertIsInstance(backend, telemetry.AppleAneBackend)

            s1 = backend.sample(now=50.0)
            self.assertTrue(s1["available"])
            self.assertEqual(s1["backend"], "apple_ane")
            self.assertEqual(s1["device"], "Apple Neural Engine (M2 Max)")
            self.assertEqual(s1["npu_busy_pct"], 0.0)
            self.assertEqual(s1["jobs_per_sec"], 0.0)

            # Advance 2.0s with 1.2s busy_ns (60.0%) and 240 jobs (120.0 jobs/s)
            write_text(dev / "ane_stats", "busy_ns 2200000000\njobs 340\n")
            s2 = backend.sample(now=52.0)
            self.assertEqual(s2["npu_busy_pct"], 60.0)
            self.assertEqual(s2["jobs_per_sec"], 120.0)
            self.assertEqual(s2["status"], "active")
            self.assertTrue(s2["active"])

            # Wedged state reported as warning status
            write_text(dev / "wedged", "1\n")
            s3 = backend.sample(now=53.0)
            self.assertEqual(s3["status"], "wedged")
            self.assertFalse(s3["active"])

    def test_apple_ane_m1_without_ane_stats_falls_back_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            proc_root = Path(tmp) / "proc"
            accel = sys_root / "class" / "accel" / "accel0"
            dev = accel / "device"
            drv_target = sys_root / "bus" / "platform" / "drivers" / "ane"
            drv_target.mkdir(parents=True)
            dev.mkdir(parents=True)
            os.symlink(drv_target, dev / "driver")
            write_text(dev / "uevent", "DRIVER=ane\nOF_COMPATIBLE_0=apple,t8103-ane\n")
            write_text(dev / "power" / "runtime_status", "active\n")

            backend = telemetry.create_backend(
                backend_pref="apple",
                hexstat_bin="/nonexistent/hexstat",
                sys_root=str(sys_root),
                proc_root=str(proc_root),
                dev_root=str(Path(tmp) / "dev"),
                rknpu_load=str(Path(tmp) / "no_rknpu"),
            )
            self.assertIsInstance(backend, telemetry.AppleAneBackend)
            s = backend.sample(now=10.0)
            self.assertEqual(s["device"], "Apple Neural Engine (M1)")
            self.assertTrue(s["available"])
            self.assertEqual(s["status"], "active")
            self.assertIsNone(s["jobs_per_sec"])


class TestBoundedLineFramer(unittest.TestCase):
    def test_unterminated_stream_enforces_strict_byte_ceiling(self):
        framer = telemetry.BoundedLineFramer(max_bytes=4096)
        chunk = b"x" * 4096
        for _ in range(100):
            lines = framer.feed(chunk)
            self.assertEqual(lines, [])
            self.assertLessEqual(len(framer.buf), 4096)
        self.assertTrue(framer.dropping)
        self.assertEqual(len(framer.buf), 0)

        # Terminating the oversized record discards it and resumes normal framing
        valid = b'{"cdsp_running":true,"npu_busy_pct":12.5}'
        lines = framer.feed(b"tail-of-oversized\n" + valid + b"\n")
        self.assertEqual(lines, [valid])
        self.assertFalse(framer.dropping)
        parsed = telemetry.parse_hexstat_line(lines[0].decode("utf-8"))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["npu_busy_pct"], 12.5)

    def test_oversized_single_chunk_record_discarded_and_split_valid_reassembled(self):
        framer = telemetry.BoundedLineFramer(max_bytes=64)
        out = framer.feed(b"a" * 80 + b"\n" + b'{"cdsp_run')
        self.assertEqual(out, [])
        self.assertLessEqual(len(framer.buf), 64)

        out2 = framer.feed(b'ning":true,"npu_busy_pct":55}\n')
        self.assertEqual(len(out2), 1)
        parsed = telemetry.parse_hexstat_line(out2[0].decode("utf-8"))
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["npu_busy_pct"], 55.0)


if __name__ == "__main__":
    unittest.main()
