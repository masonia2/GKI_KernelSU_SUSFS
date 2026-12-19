#!/usr/bin/env python3
"""Unit tests for the --opt gates in scripts/verify_artifacts.py.

Run from anywhere: python scripts/tests/test_k100pm_verify_artifacts.py
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
import zipfile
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
    values = {**va.REQUIRED_ON, **va.OPT_REQUIRED_ON}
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


def build_companion_zip(directory: Path, files: dict[str, bytes], module_id: str = va.COMPANION_ID) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    module_prop = f"id={module_id}\nname=K100PM-Opt-Companion\nversion=1.0.0\nversionCode=10000\n".encode()
    payload = {"module.prop": module_prop, **files}
    zip_path = directory / "K100PM-Opt-Companion-v1.0.0.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        for name, data in payload.items():
            zf.writestr(name, data)
    return zip_path


def run_companion(zip_path: Path) -> list[str]:
    with contextlib.redirect_stdout(io.StringIO()):
        return va.check_companion_zip(zip_path)


class ConfigGateTests(unittest.TestCase):
    def test_default_baseline_ignores_opt_symbols(self):
        # No optimization symbol present: the stock-equivalent baseline must still pass untouched.
        text = "\n".join(f"{k}={v}" for k, v in va.REQUIRED_ON.items()) + "\n"
        self.assertEqual(run_config(text), [])
        self.assertEqual(run_config(text, opt=False, opt_skip=None, extra_off=None), [])

    def test_opt_pass(self):
        self.assertEqual(run_config(config_text(), opt=True), [])

    def test_opt_requires_adios_builtin(self):
        errors = run_config(config_text(CONFIG_MQ_IOSCHED_ADIOS="n"), opt=True)
        self.assertTrue(any("CONFIG_MQ_IOSCHED_ADIOS" in e for e in errors), errors)

    def test_opt_rejects_adios_as_boot_default(self):
        errors = run_config(config_text(CONFIG_MQ_IOSCHED_DEFAULT_ADIOS="y"), opt=True)
        self.assertTrue(any("CONFIG_MQ_IOSCHED_DEFAULT_ADIOS" in e for e in errors), errors)

    def test_opt_requires_power_opts(self):
        errors = run_config(config_text(CONFIG_WQ_POWER_EFFICIENT_DEFAULT="n", CONFIG_SUSPEND_SKIP_SYNC="n"), opt=True)
        joined = "\n".join(errors)
        self.assertIn("CONFIG_WQ_POWER_EFFICIENT_DEFAULT", joined)
        self.assertIn("CONFIG_SUSPEND_SKIP_SYNC", joined)

    def test_opt_keeps_init_on_alloc(self):
        errors = run_config(config_text(CONFIG_INIT_ON_ALLOC_DEFAULT_ON="n"), opt=True)
        self.assertTrue(any("CONFIG_INIT_ON_ALLOC_DEFAULT_ON" in e for e in errors), errors)

    def test_opt_skip_flags_relax_only_their_group(self):
        errors = run_config(
            config_text(CONFIG_MQ_IOSCHED_ADIOS="n", CONFIG_MQ_IOSCHED_DEFAULT_ADIOS="y"),
            opt=True,
            opt_skip=set(va.OPT_ADIOS_SYMBOLS),
        )
        self.assertEqual(errors, [])
        errors = run_config(
            config_text(CONFIG_WQ_POWER_EFFICIENT_DEFAULT="n"), opt=True, opt_skip=set(va.OPT_POWER_SYMBOLS)
        )
        self.assertEqual(errors, [])
        # Skipping power must not silence ADIOS.
        errors = run_config(config_text(CONFIG_MQ_IOSCHED_ADIOS="n"), opt=True, opt_skip=set(va.OPT_POWER_SYMBOLS))
        self.assertTrue(any("CONFIG_MQ_IOSCHED_ADIOS" in e for e in errors), errors)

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


class CompanionZipTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.good = {name: f"#!/system/bin/sh\n# {name}\n".encode() for name in va.COMPANION_REQUIRED if name != "module.prop"}
        self.good["README.md"] = "# companion\n".encode()

    def tearDown(self):
        self._tmp.cleanup()

    def test_valid_zip_passes(self):
        self.assertEqual(run_companion(build_companion_zip(self.dir, self.good)), [])

    def test_optional_files_are_allowed(self):
        files = {**self.good, "boot-completed.sh": b"#!/system/bin/sh\n", "customize.sh": b"#!/system/bin/sh\n"}
        self.assertEqual(run_companion(build_companion_zip(self.dir, files)), [])

    def test_missing_required_file_fails(self):
        files = {k: v for k, v in self.good.items() if k != "uninstall.sh"}
        errors = run_companion(build_companion_zip(self.dir, files))
        self.assertTrue(any("uninstall.sh" in e for e in errors), errors)

    def test_crlf_content_fails(self):
        files = {**self.good, "service.sh": b"#!/system/bin/sh\r\necho hi\r\n"}
        errors = run_companion(build_companion_zip(self.dir, files))
        self.assertTrue(any("CR bytes" in e and "service.sh" in e for e in errors), errors)

    def test_unexpected_entries_fail(self):
        files = {**self.good, "service.log": b"noise\n", "__pycache__/x.pyc": b"\x00"}
        errors = run_companion(build_companion_zip(self.dir, files))
        self.assertTrue(any("unexpected entries" in e for e in errors), errors)

    def test_wrong_module_id_fails(self):
        errors = run_companion(build_companion_zip(self.dir, self.good, module_id="someone_elses_module"))
        self.assertTrue(any("id mismatch" in e for e in errors), errors)

    def test_sibling_sha256_is_verified(self):
        zip_path = build_companion_zip(self.dir, self.good)
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        sha_path = zip_path.with_name(zip_path.name + ".sha256")
        sha_path.write_text(f"{digest}  {zip_path.name}\n", encoding="utf-8")
        self.assertEqual(run_companion(zip_path), [])
        sha_path.write_text(f"{'0' * 64}  {zip_path.name}\n", encoding="utf-8")
        errors = run_companion(zip_path)
        self.assertTrue(any("sha256 mismatch" in e for e in errors), errors)


class ImageAdiosMarkerTests(unittest.TestCase):
    def test_adios_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Image"
            blob = bytearray(4096)
            blob[56:60] = b"ARMd"
            blob[200:205] = b"susfs"
            blob[210:220] = b"kernelsu"
            blob[230:248] = b"kasan_flag_enabled"
            path.write_bytes(bytes(blob))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(any("ADIOS" in e for e in va.check_image(path)))
                self.assertTrue(any("ADIOS" in e for e in va.check_image(path, expect_adios=True)))
            blob[300:305] = b"adios"
            path.write_bytes(bytes(blob))
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertFalse(any("ADIOS" in e for e in va.check_image(path, expect_adios=True)))


class CliTests(unittest.TestCase):
    def _run(self, *argv: str) -> int:
        return subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True, text=True).returncode

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.config"
            good.write_text(config_text(), encoding="utf-8")
            bad = Path(tmp) / "bad.config"
            bad.write_text(config_text(CONFIG_MQ_IOSCHED_ADIOS="n"), encoding="utf-8")
            self.assertEqual(self._run("--config", str(good), "--opt", "--expect-trim-debug"), 0)
            self.assertEqual(self._run("--config", str(bad), "--opt"), 1)
            # Without --opt the optimization symbols are not part of the baseline gate.
            self.assertEqual(self._run("--config", str(bad)), 0)
            self.assertEqual(self._run("--config", str(bad), "--opt", "--opt-no-adios"), 0)


if __name__ == "__main__":
    unittest.main()
