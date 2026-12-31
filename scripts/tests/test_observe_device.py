"""Offline checks for one-shot readings. No phone required."""

import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location("observe_device", Path(__file__).resolve().parents[1] / "observe_device.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class DeviceReport(unittest.TestCase):
    def test_interface_replacement_is_not_queue_reset(self):
        def read(index, kind):
            return probe.parse(f"net\twlan0\t{index}\t{kind}\nnode\t/sys/example\tunknown\n")["net"]
        old = read(7, "fq")
        for index, kind, expected in [(7, "mq", "同编号"), (8, "mq", "可能重建"),
                                      (7, "unknown", "无法判断"), (7, "fq", "相同")]:
            self.assertIn(expected, probe.compare(old, read(index, kind))["wlan0"])

    def test_missing_interface_and_missing_response(self):
        self.assertIn("消失", probe.compare({"wlan0": {}}, {})["wlan0"])
        with self.assertRaises(ValueError):
            probe.parse("device offline")
