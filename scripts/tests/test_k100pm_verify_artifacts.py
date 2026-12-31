#!/usr/bin/env python3
"""Unit tests for the --opt gates in scripts/verify_artifacts.py.

Run from anywhere: python scripts/tests/test_k100pm_verify_artifacts.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "verify_artifacts.py"


def _load():
    spec = importlib.util.spec_from_file_location("verify_artifacts", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


va = _load()


def config_text(**overrides: str) -> str:
    """A .config that satisfies the stock baseline plus every --opt requirement, then applies overrides."""
    values = {**va.REQUIRED_ON, **va.OPT_REQUIRED_ON, **va.OPT_NET_ON}
    values.update(overrides)
    lines = []
    for key, val in values.items():
        lines.append(f"# {key} is not set" if val == "n" else f"{key}={val}")
    return "\n".join(lines) + "\n"


def run_config(text: str, **kwargs) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "built.config"
        path.write_text(text, encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            return va.check_config(path, **kwargs)


class ConfigGateTests(unittest.TestCase):
    def test_default_baseline_ignores_opt_symbols(self):
        # No optimization symbol present: the stock-equivalent baseline must still pass untouched.
        text = "\n".join(f"{k}={v}" for k, v in va.REQUIRED_ON.items()) + "\n"
        self.assertEqual(run_config(text), [])
        self.assertEqual(run_config(text, opt=False, opt_skip=None, extra_off=None), [])

    def test_opt_pass(self):
        self.assertEqual(run_config(config_text(), opt=True), [])

    def test_opt_requires_power_opts(self):
        errors = run_config(config_text(CONFIG_WQ_POWER_EFFICIENT_DEFAULT="n", CONFIG_SUSPEND_SKIP_SYNC="n"), opt=True)
        joined = "\n".join(errors)
        self.assertIn("CONFIG_WQ_POWER_EFFICIENT_DEFAULT", joined)
        self.assertNotIn("CONFIG_SUSPEND_SKIP_SYNC", joined)

    def test_opt_keeps_stock_sync_even_when_power_is_skipped(self):
        errors = run_config(config_text(CONFIG_SUSPEND_SKIP_SYNC="y"), opt=True, opt_skip=va.OPT_POWER_SYMBOLS)
        self.assertTrue(any("CONFIG_SUSPEND_SKIP_SYNC" in e for e in errors), errors)

    def test_opt_ntfs_is_independent_of_power_and_net(self):
        errors = run_config(
            config_text(CONFIG_NTFS3_FS="m"), opt=True, expect_net=False,
            opt_skip=va.OPT_POWER_SYMBOLS,
        )
        self.assertEqual(errors, ["CONFIG_NTFS3_FS: expected y, got m"])

    def test_opt_network_requires_bbr_and_fq_defaults(self):
        for key, bad in {
            "CONFIG_DEFAULT_TCP_CONG": '"cubic"', "CONFIG_DEFAULT_BBR": "n", "CONFIG_TCP_CONG_CUBIC": "m",
            "CONFIG_TCP_CONG_BBR": "n", "CONFIG_DEFAULT_CUBIC": "y", "CONFIG_TCP_CONG_BIC": "y",
            "CONFIG_TCP_CONG_WESTWOOD": "m", "CONFIG_TCP_CONG_HTCP": "y", "CONFIG_WIREGUARD": "n",
            "CONFIG_CIFS": "n", "CONFIG_IP_SET": "n", "CONFIG_IP6_NF_NAT": "n", "CONFIG_NET_SCH_CAKE": "n",
            "CONFIG_NET_SCH_FQ": "n", "CONFIG_NET_SCH_DEFAULT": "n",
            "CONFIG_DEFAULT_FQ": "n", "CONFIG_DEFAULT_NET_SCH": '"fq_codel"',
        }.items():
            with self.subTest(symbol=key):
                errors = run_config(config_text(**{key: bad}), opt=True)
                self.assertTrue(any(key in e for e in errors), errors)

    def test_no_net_skips_opt_network_overrides(self):
        text = config_text(CONFIG_DEFAULT_TCP_CONG='"cubic"', CONFIG_DEFAULT_CUBIC="y", CONFIG_TCP_CONG_BIC="m")
        self.assertEqual(run_config(text, opt=True, expect_net=False), [])

    def test_opt_keeps_init_on_alloc(self):
        errors = run_config(config_text(CONFIG_INIT_ON_ALLOC_DEFAULT_ON="n"), opt=True)
        self.assertTrue(any("CONFIG_INIT_ON_ALLOC_DEFAULT_ON" in e for e in errors), errors)

    def test_opt_skip_flags_relax_only_their_group(self):
        errors = run_config(
            config_text(CONFIG_WQ_POWER_EFFICIENT_DEFAULT="n"), opt=True, opt_skip=set(va.OPT_POWER_SYMBOLS)
        )
        self.assertEqual(errors, [])

    def test_trim_debug_is_opt_in(self):
        text = config_text(CONFIG_PM_DEBUG="y")
        self.assertEqual(run_config(text, opt=True), [])
        errors = run_config(text, opt=True, extra_off=va.TRIM_DEBUG_OFF)
        self.assertTrue(any("CONFIG_PM_DEBUG" in e for e in errors), errors)
        self.assertEqual(run_config(config_text(), opt=True, extra_off=va.TRIM_DEBUG_OFF), [])

    def test_trim_sched_debug_is_opt_in(self):
        text = config_text(CONFIG_SCHEDSTATS="y", CONFIG_SCHED_DEBUG="y")
        self.assertEqual(run_config(text, opt=True), [])
        errors = run_config(text, opt=True, extra_off=va.TRIM_SCHED_DEBUG_OFF)
        self.assertEqual(len(errors), 2, errors)
        self.assertEqual(run_config(config_text(), opt=True, extra_off=va.TRIM_SCHED_DEBUG_OFF), [])

    def test_negative_guards_still_enforced_under_opt(self):
        errors = run_config(config_text(CONFIG_KPM="y", CONFIG_TCP_CONG_BBR3="y", CONFIG_KASAN_HW_TAGS="n"), opt=True)
        joined = "\n".join(errors)
        for symbol in ("CONFIG_KPM", "CONFIG_TCP_CONG_BBR3", "CONFIG_KASAN_HW_TAGS"):
            self.assertIn(symbol, joined)


class CliTests(unittest.TestCase):
    def _run(self, *argv: str) -> int:
        return subprocess.run([sys.executable, "-X", "utf8", str(SCRIPT), *argv], capture_output=True).returncode

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.config"
            good.write_text(config_text(), encoding="utf-8")
            bad = Path(tmp) / "bad.config"
            bad.write_text(config_text(CONFIG_DEFAULT_FQ="n"), encoding="utf-8")
            self.assertEqual(self._run("--config", str(good), "--opt", "--expect-trim-debug"), 0)
            self.assertEqual(self._run("--config", str(bad), "--opt"), 1)
            # Without --opt the optimization symbols are not part of the baseline gate.
            baseline = Path(tmp) / "baseline.config"
            baseline.write_text(config_text(CONFIG_DEFAULT_FQ="n", CONFIG_DEFAULT_NET_SCH='"fq_codel"'), encoding="utf-8")
            self.assertEqual(self._run("--config", str(baseline)), 0)
            self.assertEqual(self._run("--config", str(bad), "--opt", "--opt-no-power"), 1)


if __name__ == "__main__":
    unittest.main()
