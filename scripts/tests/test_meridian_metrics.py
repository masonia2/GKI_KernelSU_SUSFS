"""离线测试 metrics.sh，所有设备节点和观察快照均在临时假根内。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "companion/k100pm-opt-companion/metrics.sh"
SHELL = shutil.which("dash") or shutil.which("sh")
STATS = "sys/power/suspend_stats/"
BAT = "sys/class/power_supply/battery/capacity"
BOOT = "proc/sys/kernel/random/boot_id"
WAKE = "sys/kernel/debug/wakeup_sources"


@unittest.skipUnless(SHELL, "需要 sh 或 dash")
class MeridianMetrics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="metrics test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def put(self, path, value):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(f"{value}\n".encode())

    def invoke(self, action="stats", root=None):
        return subprocess.run(
            [SHELL, SCRIPT.as_posix(), action],
            env=dict(os.environ, K100PM_TEST_ROOT=self.root.as_posix() if root is None else root),
            cwd=self.root, capture_output=True, encoding="utf-8", timeout=10,
        )

    def metrics(self, action="stats"):
        result = self.invoke(action)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        return json.loads(result.stdout, parse_constant=self.fail)

    def boot(self):
        self.put(BOOT, "boot-a")
        self.put("proc/uptime", "100.50 12345.00")
        self.put(BAT, 72)
        for key, value in dict(success=10, fail=3, failed_freeze=2, total_hw_sleep=8000000).items():
            self.put(STATS + key, value)

    def test_empty_read_only(self):
        self.assertEqual(self.metrics(), {
            "sleep": dict(elapsed=None, success=None, fail=None, failed_freeze=None,
                          last_failed_dev=None, battery=None, drain=None,
                          suspend_sec=None, wakeups=[]),
            "disks": [], "scx": dict(state=None, ops=None), "ntfs3": None,
        })
        self.assertEqual(list(self.root.iterdir()), [])

    def test_interval_reboot_and_repeated_mark(self):
        self.boot()
        before = self.metrics()["sleep"]
        self.assertIsNone(before["elapsed"])
        self.assertEqual(before["success"], 10)
        self.assertEqual(before["suspend_sec"], 8)
        start = self.metrics("mark")["sleep"]
        for key in ("elapsed", "success", "fail", "failed_freeze", "drain", "suspend_sec"):
            self.assertEqual(start[key], 0, key)
        self.put("proc/uptime", "122.50 90000.00")
        self.put(BAT, 69)
        self.put(STATS + "success", 14)
        self.put(STATS + "fail", 5)
        self.put(STATS + "failed_freeze", 3)
        self.put(STATS + "total_hw_sleep", 20500000)
        self.put(STATS + "last_failed_dev", 'usb"\\\t中\x01')
        expected = dict(elapsed=22, success=4, fail=2, failed_freeze=1,
                        last_failed_dev='usb"\\\t中\x01', battery=69, drain=3,
                        suspend_sec=12.5, wakeups=[])
        self.assertEqual(self.metrics()["sleep"], expected)
        self.assertEqual(self.metrics()["sleep"], expected)
        self.assertEqual(self.metrics("mark")["sleep"]["success"], 0)
        self.assertEqual(len(list(self.root.glob(".meridian-sleep*"))), 1)
        self.put(BOOT, "boot-b")
        sleep = self.metrics()["sleep"]
        self.assertIsNone(sleep["elapsed"])
        self.assertIsNone(sleep["drain"])
        self.assertEqual(sleep["success"], 14)

    def test_resets_invalid_and_charging(self):
        self.boot()
        (self.root / (STATS + "failed_freeze")).unlink()
        self.metrics("mark")
        self.put(STATS + "failed_freeze", 1)
        self.put(STATS + "success", 1)
        self.put(STATS + "fail", -3)
        self.put(STATS + "total_hw_sleep", "12 ms")
        self.put(BAT, 75)
        sleep = self.metrics()["sleep"]
        for key in ("failed_freeze", "success", "fail", "suspend_sec"):
            self.assertIsNone(sleep[key])
        self.assertEqual(sleep["drain"], -3)
        self.put(BAT, 101)
        self.put("proc/uptime", "1.01 999999")
        sleep = self.metrics()["sleep"]
        self.assertIsNone(sleep["battery"])
        self.assertIsNone(sleep["elapsed"])
        self.assertEqual(sleep["success"], 1)

    def test_wakeups(self):
        self.boot()
        header = "name\tactive_count\tevent_count\twakeup_count\n"
        names = ['dev"\\a'] + [f"dev{i}" for i in range(1, 8)]
        self.put(WAKE, header + "\n".join(f"{n}\t1\t99\t{i+1}" for i, n in enumerate(names)))
        self.assertEqual([row["count"] for row in self.metrics()["sleep"]["wakeups"]],
                         [8, 7, 6, 5, 4])
        self.assertEqual(self.metrics("mark")["sleep"]["wakeups"], [])
        self.put(WAKE, header + f"{names[0]}\t1\t100\t7\ndev1\t1\t101\t3\ndev7\t2\t99\t1")
        self.assertEqual(self.metrics()["sleep"]["wakeups"],
                         [dict(name=names[0], count=6), dict(name="dev1", count=1)])

    def test_padded_name_and_boot_time_fallback(self):
        self.put("proc/stat", "cpu 1 2 3\nbtime 12345")
        self.put("proc/uptime", "42 60")
        self.put(WAKE, "name\twakeup_count\npower key   \t5")
        self.metrics("mark")
        self.put(WAKE, "name\twakeup_count\npower key   \t7")
        self.assertEqual(self.metrics()["sleep"]["wakeups"], [dict(name="power key", count=2)])
        self.put("proc/stat", "btime 54321")
        self.assertIsNone(self.metrics()["sleep"]["elapsed"])

    def test_sysfs_fallback_and_debug_stats(self):
        self.put("sys/class/wakeup/wakeup1/name", "power key")
        self.put("sys/class/wakeup/wakeup1/wakeup_count", 6)
        self.put("sys/kernel/debug/suspend_stats", "success: 007\nfail: 2\nfailed_freeze: 1")
        self.put("proc/uptime", "100 60")
        sleep = self.metrics()["sleep"]
        self.assertEqual(sleep["wakeups"], [dict(name="power key", count=6)])
        self.assertEqual(sleep["success"], 7)
        self.assertIsNone(sleep["suspend_sec"])

    def test_adios_and_capabilities(self):
        queue = "sys/block/sda/queue/"
        io = queue + "iosched/"
        batch = "Total  : 20\nDiscard: 1\nRead   : 15\nWrite  : 4"
        self.put(queue + "scheduler", "none [adios] mq-deadline")
        self.put(io + "adios_version", "3.3.0")
        self.put(io + "lat_model_read", "base : 0012 ns\nslope: 0 ns/KiB")
        self.put(io + "lat_model_write", "base : -1 ns\nslope: 34 ns/KiB")
        self.put(io + "batch_actual_max", batch)
        self.put(io + "lat_target_read", "000500")
        self.put(io + "lat_target_write", '9"\\')
        self.put("sys/block/sdb/queue/scheduler", "[none] adios")
        self.put("sys/block/loop0/queue/scheduler", "[none]")
        self.put("sys/kernel/sched_ext/state", "enabled")
        self.put("sys/kernel/sched_ext/root/ops", 'scx"\\ops')
        self.put("proc/filesystems", "nodev\tsysfs\n\tntfs3")
        stats = self.metrics()
        self.assertEqual(len(stats["disks"]), 2)
        self.assertEqual(stats["disks"][0], dict(
            name="sda", scheduler="adios", version="3.3.0", read_base=12,
            read_slope=0, write_base=None, write_slope=34, batch=batch,
            read_target="000500", write_target='9"\\'))
        self.assertEqual(stats["disks"][1]["scheduler"], "none")
        self.assertIsNone(stats["disks"][1]["version"])
        self.assertEqual(stats["scx"], dict(state="enabled", ops='scx"\\ops'))
        self.assertIs(stats["ntfs3"], True)
        self.put("proc/filesystems", "nodev\tntfs3_extra")
        self.assertIs(self.metrics()["ntfs3"], False)

    def test_unsafe_or_missing_baseline(self):
        self.assertNotEqual(self.invoke("mark", "").returncode, 0)
        self.assertNotEqual(self.invoke("mark", "/").returncode, 0)
        self.assertNotEqual(self.invoke("unknown").returncode, 0)
        failed = self.invoke("mark")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stdout), self.metrics())
        self.assertEqual(list(self.root.iterdir()), [])
        self.boot()
        snap = self.root / ".meridian-sleep"
        snap.write_bytes(b"v1 boot-a\nelapsed 1\nsuccess 2\n$(touch injected)\n")
        self.assertIsNone(self.metrics()["sleep"]["elapsed"])
        self.assertFalse((self.root / "injected").exists())


if __name__ == "__main__":
    unittest.main()
