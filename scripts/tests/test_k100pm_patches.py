#!/usr/bin/env python3
"""Tests for the vendored K100 Pro Max kernel patches (.github/patches/k100pm-opt).

Run from the repository root with either of:

    python -m unittest discover -s scripts/tests -p "test_k100pm_patches.py" -v
    python scripts/tests/test_k100pm_patches.py

No network and nothing that can hang; the only external program is git, used
solely by the opt-in kernel-tree test. Point K100PM_KERNEL_TREE at a checkout
of the android16-6.12 kernel/common tree to have every patch dry-run applied
to it; without that variable the test is skipped.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]
PATCH_DIR = REPO_ROOT / ".github" / "patches" / "k100pm-opt"
SUMS_NAME = "SHA256SUMS.txt"
KERNEL_TREE_ENV = "K100PM_KERNEL_TREE"
SUBPROCESS_TIMEOUT = 180

SHA256SUM_LINE = re.compile(r"^([0-9a-f]{64})  (\S+)$")
DIFF_GIT = re.compile(r"^diff --git a/(\S+) b/(\S+)$")


def patch_names() -> list[str]:
    return sorted(p.name for p in PATCH_DIR.glob("*.patch"))


class TestK100pmPatches(unittest.TestCase):
    def test_only_adios_is_vendored(self):
        self.assertEqual(patch_names(), ["0001-linux6.12.44-ADIOS-3.3.0.patch"])

    def test_sha256sums_match_every_other_file(self):
        raw = (PATCH_DIR / SUMS_NAME).read_bytes()
        self.assertNotIn(b"\r", raw)
        listed: dict[str, str] = {}
        for line in raw.decode("utf-8").splitlines():
            match = SHA256SUM_LINE.match(line)
            self.assertIsNotNone(match, f"not sha256sum format: {line!r}")
            listed[match.group(2)] = match.group(1)
        on_disk = sorted(
            p.name for p in PATCH_DIR.iterdir() if p.is_file() and p.name != SUMS_NAME
        )
        self.assertEqual(sorted(listed), on_disk)
        for name, digest in sorted(listed.items()):
            with self.subTest(file=name):
                actual = hashlib.sha256((PATCH_DIR / name).read_bytes()).hexdigest()
                self.assertEqual(actual, digest, f"{SUMS_NAME} is stale for {name}")

    def test_each_patch_is_a_git_unified_diff(self):
        names = patch_names()
        self.assertTrue(names, "no *.patch vendored")
        for name in names:
            with self.subTest(patch=name):
                text = (PATCH_DIR / name).read_bytes().decode("utf-8")
                heads = [DIFF_GIT.match(l) for l in text.splitlines() if l.startswith("diff --git ")]
                self.assertTrue(heads, "no diff --git header")
                for head in heads:
                    self.assertIsNotNone(head, "diff --git line is not a/ b/ form")
                    assert head is not None
                    self.assertEqual(head.group(1), head.group(2))
                lines = text.splitlines()
                # Every section has a +++ b/<path> line; its --- line is either
                # --- a/<path> or, for a newly created file, --- /dev/null.
                self.assertEqual(
                    sum(1 for l in lines if l.startswith("+++ b/")), len(heads)
                )
                self.assertEqual(
                    sum(1 for l in lines if l.startswith("--- a/") or l == "--- /dev/null"),
                    len(heads),
                )
                self.assertRegex(text, r"(?m)^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")

    def test_no_carriage_returns_in_any_file(self):
        for path in sorted(PATCH_DIR.iterdir()):
            if path.is_file():
                with self.subTest(file=path.name):
                    self.assertNotIn(b"\r", path.read_bytes(), f"{path.name} contains CR bytes")


class TestApplyToKernelTree(unittest.TestCase):
    """Opt-in: K100PM_KERNEL_TREE=<kernel/common checkout> dry-run applies every patch."""

    def test_git_apply_check(self):
        tree = os.environ.get(KERNEL_TREE_ENV)
        if not tree:
            self.skipTest(f"set {KERNEL_TREE_ENV} to a kernel/common checkout to run this")
        git = shutil.which("git")
        if git is None:
            self.skipTest("git is not on PATH")
        self.assertTrue(Path(tree).is_dir(), f"{KERNEL_TREE_ENV}={tree!r} is not a directory")
        for name in patch_names():
            with self.subTest(patch=name):
                result = subprocess.run(
                    [git, "apply", "--check", str(PATCH_DIR / name)],
                    cwd=str(Path(tree).resolve()),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=SUBPROCESS_TIMEOUT,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
