#!/usr/bin/env python3
"""CI wiring tests for feat/k100pm-optimizations (W4-orchestration).

Run from the repository root with either of:

    python -m unittest discover -s scripts/tests -p "test_k100pm_orchestration.py" -v
    python scripts/tests/test_k100pm_orchestration.py

No network and nothing that can hang: the clang exercised by the -mtune tests
is a small Python stub, and the fragment / patch tests work in a throw-away
temporary directory on copies of the real append_fragment.py.
"""

from __future__ import annotations

import contextlib
import difflib
import importlib.util
import io
import itertools
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml

# k100pm_opt.py and append_fragment.py are loaded by path below; keep their
# bytecode caches out of the repository tree.
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parents[2]

BUILD_YML = REPO_ROOT / ".github" / "workflows" / "build.yml"
PREPARE_YML = REPO_ROOT / ".github" / "workflows" / "prepare.yml"
PIPELINE_YML = REPO_ROOT / ".github" / "workflows" / "k100pm-pipeline.yml"
MAIN_YML = REPO_ROOT / ".github" / "workflows" / "main.yml"
OPT_DIR = REPO_ROOT / ".github" / "actions" / "k100pm-opt"
OPT_ACTION = OPT_DIR / "action.yml"
OPT_SCRIPT = OPT_DIR / "k100pm_opt.py"
BUILD_KERNEL = REPO_ROOT / ".github" / "actions" / "build-kernel" / "action.yml"
APPEND_FRAGMENT = REPO_ROOT / ".github" / "scripts" / "append_fragment.py"

OWNED_EXISTING = [
    ".github/workflows/build.yml",
    ".github/workflows/prepare.yml",
    ".github/workflows/k100pm-pipeline.yml",
    ".github/actions/build-kernel/action.yml",
]

PIPELINE_DEFAULTS = {"use_power_opts": True, "use_adios": True}
FIXED_INPUTS = {
    "k100pm_profile": True,
    "zip_anykernel3": True,
    "artifact_tag": "opt",
    "use_bazel_disk_cache": True,
}
INTERNAL_PROBES = ("use_oryon_tune", "use_trim_debug", "use_trim_sched_debug")
ALL_NEW_INPUTS = [*PIPELINE_DEFAULTS, *FIXED_INPUTS, *INTERNAL_PROBES]
BOOLEAN_INPUTS = set(ALL_NEW_INPUTS) - {"artifact_tag"}
UPSTREAM_NOOP_DEFAULTS = {**dict.fromkeys(BOOLEAN_INPUTS, False), "artifact_tag": ""}

PROTECTED_SYMBOLS = ("CONFIG_KASAN_HW_TAGS", "CONFIG_INIT_ON_ALLOC_DEFAULT_ON")

# Steps added by this change. Their `run` blocks must never interpolate
# `${{ inputs.* }}` (script injection) - inputs reach them through `env:`.
NEW_RUN_STEPS = {
    BUILD_YML: ["Resolve artifact tag", "Package AnyKernel3 as a flashable zip"],
    PIPELINE_YML: ["Build Meridian module zip"],
}


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(doc) -> dict:
    """`on:` - PyYAML reads the unquoted key as boolean True (YAML 1.1)."""
    return doc.get(True) or doc.get("on") or {}


def workflow_call_inputs(doc) -> dict:
    return triggers(doc)["workflow_call"]["inputs"]


def steps_of(doc, job: str) -> list:
    return doc["jobs"][job]["steps"]


def find_step(steps: list, name: str) -> dict:
    for step in steps:
        if step.get("name") == name:
            return step
    raise AssertionError(f"step not found: {name!r}; have: {[s.get('name') for s in steps]}")


def find_steps_containing(steps: list, text: str) -> list:
    return [s for s in steps if text in str(s.get("name", ""))]


def step_names(doc, job: str) -> list:
    return [s.get("name") for s in steps_of(doc, job)]


def norm_expr(value) -> str:
    """Normalise a GitHub expression: strip ${{ }} and collapse whitespace."""
    text = str(value).strip()
    match = re.fullmatch(r"\$\{\{(.*)\}\}", text, re.S)
    if match:
        text = match.group(1)
    return " ".join(text.split())


def run_text(step: dict) -> str:
    return step.get("run", "")


def load_opt_module():
    spec = importlib.util.spec_from_file_location("k100pm_opt", OPT_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclass lookups go through sys.modules[cls.__module__]; register first
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def run_cli(args: list, env_extra: dict | None = None, cwd: Path | None = None):
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env.pop("GITHUB_OUTPUT", None)
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, str(OPT_SCRIPT), *args],
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


def read_output_file(path: Path) -> dict:
    """$GITHUB_OUTPUT contents; empty when the command never got to write it."""
    values = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key] = value
    return values


def lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def write_lf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def fragment_symbols(path: Path) -> dict:
    """Same symbol -> line view of a fragment as append_fragment.read_symbols."""
    symbol = re.compile(r"^(?:# )?(CONFIG_[A-Za-z0-9_]+)(?:=.*| is not set)$")
    values = {}
    for line in lf(path).splitlines():
        match = symbol.match(line.strip())
        if match:
            values[match.group(1)] = line.strip()
    return values


def make_patch(path: Path, old_name: str, new_name: str, old: list, new: list) -> None:
    diff = difflib.unified_diff(old, new, fromfile=old_name, tofile=new_name, lineterm="\n")
    text = "".join(diff)
    write_lf(path, text if text.endswith("\n") else text + "\n")


def git_show_main(relpath: str):
    try:
        result = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", f"main:{relpath}"],
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def git_diff_is_clean(*relpaths: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "diff", "--quiet", "main", "--", *relpaths],
        capture_output=True,
        timeout=120,
    )
    return result.returncode == 0


GNU_PATCH = shutil.which("patch")
requires_gnu_patch = unittest.skipUnless(GNU_PATCH, "GNU patch is not on PATH")


# --------------------------------------------------------------------------- #
# ① everything parses, composite run steps declare a shell
# --------------------------------------------------------------------------- #
class TestFilesParse(unittest.TestCase):
    def test_workflows_and_actions_parse_to_mappings(self):
        for path in (BUILD_YML, PREPARE_YML, PIPELINE_YML, OPT_ACTION, BUILD_KERNEL):
            with self.subTest(path=path.name):
                self.assertIsInstance(load_yaml(path), dict)

    def test_composite_run_steps_declare_shell(self):
        for path in (OPT_ACTION, BUILD_KERNEL):
            doc = load_yaml(path)
            self.assertEqual(doc["runs"]["using"], "composite")
            for index, step in enumerate(doc["runs"]["steps"], start=1):
                self.assertTrue("run" in step or "uses" in step, f"{path.name} step {index} has neither run nor uses")
                if "run" in step:
                    with self.subTest(path=path.name, step=step.get("name", index)):
                        self.assertIn("shell", step)

    def test_new_files_are_pure_lf(self):
        for path in sorted(OPT_DIR.iterdir()) + [Path(__file__).resolve()]:
            if path.is_file():
                self.assertNotIn(b"\r", path.read_bytes(), f"{path} contains CR")

    def test_workflows_use_lf_on_every_platform(self):
        for path in (BUILD_YML, PREPARE_YML, PIPELINE_YML, OPT_ACTION):
            self.assertNotIn(b"\r", path.read_bytes(), path)


# --------------------------------------------------------------------------- #
# ② input contract
# --------------------------------------------------------------------------- #
class TestInputContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = load_yaml(BUILD_YML)
        cls.prepare = load_yaml(PREPARE_YML)
        cls.pipeline = load_yaml(PIPELINE_YML)

    def test_pipeline_dispatch_inputs_exist_with_expected_defaults(self):
        inputs = triggers(self.pipeline)["workflow_dispatch"]["inputs"]
        for name, default in PIPELINE_DEFAULTS.items():
            self.assertEqual(inputs[name]["default"], default)
            self.assertEqual(inputs[name]["type"], "boolean")
        for name in (*FIXED_INPUTS, *INTERNAL_PROBES, "use_opt_patches"):
            self.assertNotIn(name, inputs)
            self.assertNotIn("inputs." + name, lf(PIPELINE_YML))

    def test_profile_is_isolated_and_internal_probes_are_off(self):
        for doc in (self.build, self.prepare):
            self.assertNotIn("use_opt_patches", workflow_call_inputs(doc))
        action = load_yaml(OPT_ACTION)
        self.assertNotIn("use_opt_patches", action["inputs"])
        for name in ("k100pm_profile", "use_net", *INTERNAL_PROBES):
            self.assertEqual(action["inputs"][name]["default"], "false")
        steps = steps_of(self.build, "build-gki")
        opt = next(step for step in steps if step.get("id") == "k100pm_opt")
        self.assertIn("inputs.k100pm_profile", opt["if"])
        self.assertEqual(opt["with"]["k100pm_profile"], "${{ inputs.k100pm_profile }}")
        self.assertEqual(norm_expr(opt["with"]["use_net"]), norm_expr(find_step(steps, "Setup Networking")["if"]))
        self.assertLess(steps.index(find_step(steps, "Setup Networking")), steps.index(opt))
        self.assertEqual(find_step(steps, "Consolidated Build Summary")["with"]["k100pm_profile"],
                         "${{ inputs.k100pm_profile }}")

    def test_build_and_prepare_inputs_exist_with_noop_defaults(self):
        for label, doc in (("build", self.build), ("prepare", self.prepare)):
            inputs = workflow_call_inputs(doc)
            for name in ALL_NEW_INPUTS:
                with self.subTest(workflow=label, input=name):
                    self.assertIn(name, inputs)
                    self.assertEqual(inputs[name].get("default"), UPSTREAM_NOOP_DEFAULTS[name])
                    # required: false is what lets main.yml simply not pass them
                    self.assertIs(inputs[name].get("required", False), False)
                    if name in BOOLEAN_INPUTS:
                        self.assertEqual(inputs[name].get("type"), "boolean")

    def test_pipeline_forwards_public_options_and_pins_packaging(self):
        with_block = self.pipeline["jobs"]["build-k100pm"]["with"]
        for name in PIPELINE_DEFAULTS:
            self.assertEqual(with_block[name], "${{ inputs.%s }}" % name)
        for name, expected in FIXED_INPUTS.items():
            self.assertEqual(with_block[name], expected)
        for name in (*INTERNAL_PROBES, "use_opt_patches"):
            self.assertNotIn(name, with_block)

    def test_prepare_forwards_every_input_to_build(self):
        with_block = self.prepare["jobs"]["build"]["with"]
        self.assertEqual(self.prepare["jobs"]["build"]["uses"], "./.github/workflows/build.yml")
        for name in ALL_NEW_INPUTS:
            with self.subTest(input=name):
                self.assertEqual(with_block.get(name), "${{ inputs.%s }}" % name)

    def test_build_passes_disk_cache_flag_to_build_kernel(self):
        step = find_step(steps_of(self.build, "build-gki"), "Build Normal Kernel")
        self.assertEqual(step["uses"], "./.github/actions/build-kernel")
        self.assertEqual(step["with"].get("use_bazel_disk_cache"), "${{ inputs.use_bazel_disk_cache }}")

    def test_build_kernel_action_declares_disk_cache_input_off_by_default(self):
        doc = load_yaml(BUILD_KERNEL)
        self.assertIn("use_bazel_disk_cache", doc["inputs"])
        self.assertFalse(doc["inputs"]["use_bazel_disk_cache"]["default"])

    def test_main_yml_has_no_optimization_inputs(self):
        inputs = triggers(load_yaml(MAIN_YML))["workflow_dispatch"]["inputs"]
        for name in ALL_NEW_INPUTS:
            with self.subTest(input=name):
                self.assertNotIn(name, inputs)
        text = lf(MAIN_YML)
        for name in ALL_NEW_INPUTS:
            self.assertNotIn(name, text)
        self.assertNotIn("k100pm-opt", text)

    def test_main_yml_calls_prepare_the_same_number_of_times_as_main(self):
        baseline = git_show_main(".github/workflows/main.yml")
        if baseline is None:
            self.skipTest("branch 'main' is not available")
        calls_now = lf(MAIN_YML).count("uses: ./.github/workflows/prepare.yml")
        self.assertEqual(calls_now, baseline.count("uses: ./.github/workflows/prepare.yml"))

    def test_main_yml_prepare_calls_do_not_pass_optimization_inputs(self):
        doc = load_yaml(MAIN_YML)
        callers = [job for job in doc["jobs"].values() if job.get("uses") == "./.github/workflows/prepare.yml"]
        self.assertTrue(callers)
        for job in callers:
            for name in ALL_NEW_INPUTS:
                self.assertNotIn(name, job["with"])


# --------------------------------------------------------------------------- #
# ③ CI-2: boolean input compared against a string
# --------------------------------------------------------------------------- #
class TestCi2(unittest.TestCase):
    def test_allow_version_mismatch_input_is_boolean(self):
        declared = workflow_call_inputs(load_yaml(BUILD_YML))["allow_version_mismatch"]
        self.assertEqual(declared["type"], "boolean")

    def test_bypass_step_uses_the_bare_boolean(self):
        doc = load_yaml(BUILD_YML)
        step = find_step(steps_of(doc, "build-gki"), "Apply Kernel Bypass Hack")
        self.assertEqual(norm_expr(step["if"]), "inputs.allow_version_mismatch")

    def test_no_step_if_compares_a_boolean_input_with_a_string(self):
        # `inputs.x == 'true'` is never true for a `type: boolean` input: the
        # value is a boolean, and the comparison is against a string.
        pattern = re.compile(r"inputs\.([A-Za-z0-9_]+)\s*(?:==|!=)\s*'(true|false)'")
        for path in (BUILD_YML, PREPARE_YML, PIPELINE_YML):
            doc = load_yaml(path)
            boolean_inputs = {
                name
                for name, spec in (triggers(doc).get("workflow_dispatch", {}).get("inputs", {}))
                .items()
                if spec.get("type") == "boolean"
            } | {
                name
                for name, spec in (triggers(doc).get("workflow_call", {}).get("inputs", {})).items()
                if spec.get("type") == "boolean"
            }
            for job_name, job in doc["jobs"].items():
                for index, step in enumerate(job.get("steps", []), start=1):
                    condition = step.get("if")
                    if condition is None:
                        continue
                    for match in pattern.finditer(str(condition)):
                        with self.subTest(path=path.name, job=job_name, step=step.get("name", index)):
                            self.assertNotIn(match.group(1), boolean_inputs)


# --------------------------------------------------------------------------- #
# ④ fragment generation
# --------------------------------------------------------------------------- #
class TestFragmentPlanning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opt = load_opt_module()

    def combos(self):
        return itertools.product((False, True), repeat=4)  # power, trim_debug, trim_sched, adios

    def lines(self, power=False, trim_debug=False, trim_sched=False, adios=False):
        return self.opt.plan_fragment_lines(
            power=power, trim_debug=trim_debug, trim_sched=trim_sched, adios=adios
        )

    def test_each_switch_maps_to_exact_lines(self):
        self.assertEqual(
            self.lines(power=True),
            ["CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y"],
        )
        self.assertEqual(
            self.lines(trim_debug=True),
            [
                "# CONFIG_PM_DEBUG is not set",
                "# CONFIG_PM_ADVANCED_DEBUG is not set",
                "# CONFIG_PM_SLEEP_DEBUG is not set",
            ],
        )
        self.assertEqual(
            self.lines(trim_sched=True),
            ["# CONFIG_SCHEDSTATS is not set", "# CONFIG_SCHED_DEBUG is not set"],
        )
        self.assertEqual(
            self.lines(adios=True),
            ["CONFIG_MQ_IOSCHED_ADIOS=y", "# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set"],
        )

    def test_all_off_plans_nothing(self):
        self.assertEqual(self.lines(), [])

    def test_all_on_is_the_ordered_union_without_duplicates(self):
        lines = self.lines(power=True, trim_debug=True, trim_sched=True, adios=True)
        self.assertEqual(len(lines), 8)
        self.assertEqual(len(set(lines)), 8)
        self.assertEqual(
            lines,
            self.lines(power=True)
            + self.lines(trim_debug=True)
            + self.lines(trim_sched=True)
            + self.lines(adios=True),
        )

    def test_adios_always_requests_both_lines(self):
        for power, trim_debug, trim_sched, adios in self.combos():
            lines = self.lines(power, trim_debug, trim_sched, adios)
            has_y = "CONFIG_MQ_IOSCHED_ADIOS=y" in lines
            has_n = "# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set" in lines
            with self.subTest(combo=(power, trim_debug, trim_sched, adios)):
                self.assertEqual(has_y, adios)
                self.assertEqual(has_n, adios)

    def test_no_combination_touches_protected_symbols(self):
        for combo in self.combos():
            lines = self.lines(*combo)
            for line in lines:
                for protected in PROTECTED_SYMBOLS:
                    self.assertNotIn(protected, line)
        # and the trim-debug switch only owns the three PM debug symbols
        for line in self.lines(trim_debug=True):
            self.assertIn("CONFIG_PM_", line)


class TestFragmentWrite(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.dest = self.tmp / "common" / "wild_defconfig.fragment"
        write_lf(self.dest, "CONFIG_KSU=y\n")

    def tearDown(self):
        self._tmp.cleanup()

    def run_fragment(self, *flags, output="out.txt"):
        out = self.tmp / output
        result = run_cli(
            [
                "fragment",
                "--dest",
                str(self.dest),
                "--append-script",
                str(APPEND_FRAGMENT),
                "--report",
                str(self.tmp / "report.txt"),
                *flags,
            ],
            env_extra={"GITHUB_OUTPUT": str(out)},
        )
        return result, read_output_file(out)

    def test_appends_exact_lines_and_labels_the_source(self):
        result, outputs = self.run_fragment("--power", "--trim-debug")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["changed"], "true")
        symbols = fragment_symbols(self.dest)
        self.assertEqual(
            set(symbols.values()),
            {
                "CONFIG_KSU=y",
                "CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y",
                "# CONFIG_PM_DEBUG is not set",
                "# CONFIG_PM_ADVANCED_DEBUG is not set",
                "# CONFIG_PM_SLEEP_DEBUG is not set",
            },
        )
        # earlier lines keep their place: the file is de-duplicated per symbol
        self.assertTrue(lf(self.dest).startswith("CONFIG_KSU=y\n"))
        self.assertIn("k100pm-opt", result.stdout)

    def test_ntfs_is_independent_of_power_adios_and_net(self):
        result, _ = self.run_fragment("--k100pm")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(lf(self.dest), "CONFIG_KSU=y\nCONFIG_NTFS3_FS=y\n")

    def test_profile_overrides_only_tcp_defaults_in_real_net_fragment(self):
        shared = REPO_ROOT / ".github/actions/networking-config/networking-config.fragment"
        write_lf(self.dest, lf(shared))
        upstream = fragment_symbols(self.dest)
        self.assertEqual(upstream["CONFIG_DEFAULT_TCP_CONG"], 'CONFIG_DEFAULT_TCP_CONG="bbr"')
        result, _ = self.run_fragment("--net")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(fragment_symbols(self.dest), upstream)
        result, _ = self.run_fragment("--k100pm", "--net", "--power", "--adios")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        expected = dict(upstream)
        for key in ("TCP_CONG_BIC", "TCP_CONG_WESTWOOD", "TCP_CONG_HTCP", "DEFAULT_BBR", "MQ_IOSCHED_DEFAULT_ADIOS"):
            expected["CONFIG_" + key] = f"# CONFIG_{key} is not set"
        for key in ("NTFS3_FS", "DEFAULT_CUBIC", "TCP_CONG_CUBIC", "TCP_CONG_BBR", "WQ_POWER_EFFICIENT_DEFAULT", "MQ_IOSCHED_ADIOS"):
            expected["CONFIG_" + key] = f"CONFIG_{key}=y"
        expected["CONFIG_DEFAULT_TCP_CONG"] = 'CONFIG_DEFAULT_TCP_CONG="cubic"'
        self.assertEqual(fragment_symbols(self.dest), expected)
        self.assertEqual(len(lf(self.dest).splitlines()), len(expected))

    def test_rerunning_adds_no_duplicate_lines(self):
        self.run_fragment("--power", "--adios", output="first.txt")
        before = lf(self.dest)
        result, outputs = self.run_fragment("--power", "--adios", output="second.txt")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(lf(self.dest), before)
        self.assertEqual(outputs["changed"], "false")
        self.assertNotIn("CONFIG_SUSPEND_SKIP_SYNC", lf(self.dest))
        self.assertEqual(lf(self.dest).count("CONFIG_MQ_IOSCHED_ADIOS=y"), 1)
        self.assertEqual(lf(self.dest).count("# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set"), 1)

    def test_all_off_writes_nothing(self):
        write_lf(self.dest, "CONFIG_KSU=y\n")
        before = self.dest.read_bytes()
        result, outputs = self.run_fragment()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.dest.read_bytes(), before)
        self.assertEqual(outputs["changed"], "false")

    def test_protected_symbols_survive_untouched(self):
        write_lf(self.dest, "CONFIG_KASAN_HW_TAGS=y\nCONFIG_INIT_ON_ALLOC_DEFAULT_ON=y\n")
        flags = ["--power", "--trim-debug", "--trim-sched-debug", "--adios"]
        result, _ = self.run_fragment(*flags)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = lf(self.dest)
        self.assertEqual(text.count("CONFIG_KASAN_HW_TAGS=y"), 1)
        self.assertEqual(text.count("CONFIG_INIT_ON_ALLOC_DEFAULT_ON=y"), 1)
        self.assertNotIn("CONFIG_KASAN_HW_TAGS is not set", text)
        self.assertNotIn("CONFIG_INIT_ON_ALLOC_DEFAULT_ON is not set", text)
        # lines 1 and 2 are the untouched protected pair, in their original order
        self.assertEqual(lf(self.dest).splitlines()[:2], [symbol + "=y" for symbol in PROTECTED_SYMBOLS])

    def test_report_is_written_next_to_the_other_build_reports(self):
        self.run_fragment("--power")
        report = lf(self.tmp / "report.txt")
        self.assertIn("k100pm-opt", report)
        self.assertIn("CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y", report)
        self.assertNotIn("CONFIG_SUSPEND_SKIP_SYNC", report)

    def test_a_missing_append_script_is_a_clean_error(self):
        # A broken environment is reported as an error, not as a traceback.
        out = self.tmp / "out-missing.txt"
        result = run_cli(
            [
                "fragment",
                "--dest",
                str(self.dest),
                "--append-script",
                str(self.tmp / "not-there.py"),
                "--power",
            ],
            env_extra={"GITHUB_OUTPUT": str(out)},
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("::error", result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(read_output_file(out), {})


# --------------------------------------------------------------------------- #
# ⑤ -mtune probe
# --------------------------------------------------------------------------- #
CLANG_STUB = r'''
import os
import sys

args = sys.argv[1:]
mode = "__MODE__"
if "-mcpu=help" in args:
    cpus = ["generic", "cortex-a53", "cortex-a78"]
    if mode in ("ok", "help-only"):
        cpus.append("oryon-1")
    print("Target: aarch64")
    print("CPU names:")
    for cpu in cpus:
        print("   " + cpu)
    sys.exit(0)
mtune = [a for a in args if a.startswith("-mtune=")]
if mtune:
    value = mtune[0].split("=", 1)[1]
    if mode == "reject":
        sys.stderr.write("error: unknown target CPU '%s'\n" % value)
        sys.exit(1)
    if mode == "warn":
        # What LLVM does for a tune CPU it does not know: a note on stderr,
        # the generic scheduling model, and a successful compile.
        sys.stderr.write(
            "'%s' is not a recognized processor for this target (ignoring processor)\n" % value
        )
    if mode == "help-only":
        sys.stderr.write("error: unknown tune CPU '%s'\n" % value)
        sys.exit(1)
# a real compiler writes the object it was asked for
if "-o" in args:
    target = args[args.index("-o") + 1]
    if target != os.devnull:
        with open(target, "wb") as handle:
            handle.write(b"k100pm-opt probe object")
sys.exit(0)
'''


def write_clang_stub(directory: Path, mode: str) -> Path:
    stub = directory / ("clang_stub_%s.py" % mode)
    write_lf(stub, "#!/usr/bin/env python3\n" + CLANG_STUB.replace("__MODE__", mode))
    return stub


class TestMtuneProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opt = load_opt_module()

    def test_rejects_a_clang_that_errors_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = write_clang_stub(Path(tmp), "reject")
            result = self.opt.probe_mtune([sys.executable, str(stub)], Path(tmp))
        self.assertFalse(result.supported)

    def test_rejects_a_clang_that_only_warns_and_ignores_the_flag(self):
        # clang 19.0.1 (r536225) has no Oryon model: it exits 0 and prints
        # "'oryon-1' is not a recognized processor ... (ignoring processor)".
        # Judging by the exit code alone would inject a flag that does nothing.
        with tempfile.TemporaryDirectory() as tmp:
            stub = write_clang_stub(Path(tmp), "warn")
            result = self.opt.probe_mtune([sys.executable, str(stub)], Path(tmp))
        self.assertFalse(result.supported)
        self.assertTrue(result.reason)

    def test_rejects_when_only_the_cpu_list_knows_the_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = write_clang_stub(Path(tmp), "help-only")
            result = self.opt.probe_mtune([sys.executable, str(stub)], Path(tmp))
        self.assertFalse(result.supported)

    def test_accepts_a_clang_that_really_supports_the_tune_cpu(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = write_clang_stub(Path(tmp), "ok")
            result = self.opt.probe_mtune([sys.executable, str(stub)], Path(tmp))
        self.assertTrue(result.supported)

    def test_accepts_a_string_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub = write_clang_stub(Path(tmp), "ok")
            result = self.opt.probe_mtune(f'"{sys.executable}" "{stub}"', Path(tmp))
        self.assertTrue(result.supported)

    def test_injection_block_only_adds_mtune(self):
        block = self.opt.mtune_makefile_block()
        self.assertIn("KBUILD_CFLAGS += -mtune=oryon-1", block)
        for forbidden in ("-march", "-mcpu", "mtune=generic", "KCFLAGS"):
            self.assertNotIn(forbidden, block)

    def test_a_missing_clang_binary_is_unsupported_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.opt.probe_mtune("k100pm-no-such-clang-binary", Path(tmp))
        self.assertFalse(result.supported)
        self.assertEqual(result.reason, "clang-unavailable")

    def test_an_unexpected_error_in_mtune_never_fails_the_build(self):
        # Whatever goes wrong while handling the optional tune flag, the CLI
        # must exit 0, report "not applied" and say why.
        def boom(_args):
            raise RuntimeError("simulated probe failure")

        with tempfile.TemporaryDirectory() as raw:
            out = Path(raw) / "out.txt"
            self.opt.cmd_mtune = boom
            try:
                with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}):
                    with contextlib.redirect_stdout(io.StringIO()) as captured:
                        code = self.opt.main(["mtune", "--kernel-root", raw])
            finally:
                del self.opt.cmd_mtune
            values = read_output_file(out)
            text = captured.getvalue()
        self.assertEqual(code, 0)
        self.assertEqual(values["applied"], "false")
        self.assertEqual(values["reason"], "probe-error")
        self.assertIn("::warning", text)
        self.assertIn("simulated probe failure", text)


class TestMtuneCli(unittest.TestCase):
    def make_tree(self, tmp: Path, mode: str | None):
        write_lf(tmp / "common" / "build.config.constants", "BRANCH=android16-6.12\nCLANG_VERSION=rtest\n")
        write_lf(
            tmp / "common" / "arch" / "arm64" / "Makefile",
            "# Stable ARM64 architecture\n\nall: $(notdir $(KBUILD_EXTMOD))\n",
        )
        if mode is not None:
            stub = write_clang_stub(tmp, mode)
            return [sys.executable, str(stub)]
        return None

    def run_mtune(self, tmp: Path, clang_cmd):
        out = tmp / "out.txt"
        args = ["mtune", "--kernel-root", str(tmp), "--report", str(tmp / "report.txt")]
        for word in clang_cmd or []:
            args += ["--clang", word]
        result = run_cli(args, env_extra={"GITHUB_OUTPUT": str(out)})
        return result, read_output_file(out)

    def test_unsupported_clang_is_skipped_with_a_warning_and_does_not_fail(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            makefile = tmp / "common" / "arch" / "arm64" / "Makefile"
            clang_cmd = self.make_tree(tmp, "warn")
            before = makefile.read_bytes()
            result, outputs = self.run_mtune(tmp, clang_cmd)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("::warning", result.stdout)
            self.assertEqual(outputs["applied"], "false")
            self.assertEqual(makefile.read_bytes(), before)

    def test_supported_clang_gets_the_flag_injected_and_logged(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            makefile = tmp / "common" / "arch" / "arm64" / "Makefile"
            clang_cmd = self.make_tree(tmp, "ok")
            result, outputs = self.run_mtune(tmp, clang_cmd)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(outputs["applied"], "true")
            self.assertIn("oryon-1", result.stdout)
            self.assertNotIn("::warning", result.stdout)
            text = lf(makefile)
            self.assertEqual(text.count("KBUILD_CFLAGS += -mtune=oryon-1"), 1)
            # appended, never rewritten: the original content is still there
            self.assertTrue(text.startswith("# Stable ARM64 architecture\n"))
            self.assertIn("all: $(notdir $(KBUILD_EXTMOD))", text)

    def test_injection_is_idempotent(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            makefile = tmp / "common" / "arch" / "arm64" / "Makefile"
            clang_cmd = self.make_tree(tmp, "ok")
            self.run_mtune(tmp, clang_cmd)
            once = makefile.read_bytes()
            result, outputs = self.run_mtune(tmp, clang_cmd)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(outputs["applied"], "true")
            self.assertEqual(makefile.read_bytes(), once)
            self.assertEqual(lf(makefile).count("-mtune=oryon-1"), 1)

    def test_missing_clang_is_skipped_not_fatal(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            makefile = tmp / "common" / "arch" / "arm64" / "Makefile"
            self.make_tree(tmp, None)
            before = makefile.read_bytes()
            result, outputs = self.run_mtune(tmp, None)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("::warning", result.stdout)
            self.assertEqual(outputs["applied"], "false")
            self.assertEqual(makefile.read_bytes(), before)


# --------------------------------------------------------------------------- #
# patch selection / application
# --------------------------------------------------------------------------- #
class TestPatchSelection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.opt = load_opt_module()

    def test_adios_is_recognised_by_the_four_digit_ad_ios_name_pattern(self):
        is_adios = self.opt.is_adios_patch
        self.assertTrue(is_adios("0001-linux6.12.44-ADIOS-3.3.0.patch"))
        self.assertTrue(is_adios("0002-foo-ADIOS-x.patch"))
        self.assertFalse(is_adios("reduce_freeze_timeout.patch"))
        self.assertFalse(is_adios("f2fs_enlarge_min_fsync_blocks.patch"))
        self.assertFalse(is_adios("silence_irq_cpu_logspam.patch"))
        self.assertFalse(is_adios("0001-linux6.12.44-adios-3.3.0.patch"))
        self.assertFalse(is_adios("100-linux6.12.44-ADIOS-3.3.0.patch"))
        self.assertFalse(is_adios("0001-linux6.12.44-ADIOS-3.3.0.patch.bak"))


class TestPatchesCli(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.kernel = self.tmp / "common"
        self.patches = self.tmp / "patches"
        write_lf(self.kernel / "a.txt", "one\ntwo\nthree\n")
        write_lf(self.kernel / "block" / "Kconfig.iosched", "config MQ_IOSCHED_DEADLINE\n\ttristate\n")
        make_patch(
            self.patches / "0002-a.patch",
            "a/a.txt",
            "b/a.txt",
            ["one\n", "two\n", "three\n"],
            ["one\n", "TWO\n", "three\n"],
        )
        make_patch(
            self.patches / "0003-linux6.12.44-ADIOS-3.3.0.patch",
            "a/block/Kconfig.iosched",
            "b/block/Kconfig.iosched",
            ["config MQ_IOSCHED_DEADLINE\n", "\ttristate\n"],
            [
                "config MQ_IOSCHED_ADIOS\n",
                '\ttristate "Adaptive Deadline I/O Scheduler"\n',
                "\n",
                "config MQ_IOSCHED_DEADLINE\n",
                '\ttristate "Deadline"\n',
            ],
        )

    def tearDown(self):
        self._tmp.cleanup()

    def run_patches(self, *flags, patches_dir=None):
        out = self.tmp / "out.txt"
        args = [
            "patches",
            "--patches-dir",
            str(patches_dir or self.patches),
            "--kernel-dir",
            str(self.kernel),
            "--report",
            str(self.tmp / "report.txt"),
            *flags,
        ]
        result = run_cli(args, env_extra={"GITHUB_OUTPUT": str(out)})
        return result, read_output_file(out)

    def test_enabled_set_with_no_matching_patch_fails_loudly(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        result, _ = self.run_patches("--adios", patches_dir=empty)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error", result.stdout)

    def test_retired_blanket_patch_flag_is_rejected(self):
        result, _ = self.run_patches("--opt", "--adios")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--opt", result.stderr)

    def test_missing_patch_directory_fails_instead_of_being_skipped(self):
        result, _ = self.run_patches("--adios", patches_dir=self.tmp / "does-not-exist")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error", result.stdout)

    @requires_gnu_patch
    def test_adios_applies_only_the_adios_patch(self):
        result, outputs = self.run_patches("--adios")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["applied"], "1")
        self.assertEqual(outputs["adios_available"], "true")
        self.assertEqual(lf(self.kernel / "a.txt"), "one\ntwo\nthree\n")
        self.assertIn("config MQ_IOSCHED_ADIOS", lf(self.kernel / "block" / "Kconfig.iosched"))

    @requires_gnu_patch
    def test_rerun_reports_already_applied_and_changes_nothing(self):
        self.run_patches("--adios")
        snapshot = {p: p.read_bytes() for p in self.kernel.rglob("*") if p.is_file()}
        result, outputs = self.run_patches("--adios")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(outputs["applied"], "0")
        self.assertEqual(outputs["already_applied"], "1")
        self.assertEqual({p: p.read_bytes() for p in self.kernel.rglob("*") if p.is_file()}, snapshot)

    @requires_gnu_patch
    def test_reject_fails_the_step_and_names_the_patch(self):
        write_lf(self.kernel / "block" / "Kconfig.iosched", "something else entirely\n")
        result, outputs = self.run_patches("--adios")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error", result.stdout)
        self.assertIn("0003-linux6.12.44-ADIOS-3.3.0.patch", result.stdout)
        self.assertEqual(outputs.get("rej_count"), "1")
        self.assertTrue(list(self.kernel.rglob("*.rej")))

    @requires_gnu_patch
    def test_adios_without_the_kconfig_symbol_fails(self):
        broken = self.tmp / "broken-adios"
        broken.mkdir()
        make_patch(
            broken / "0009-linux6.12.44-ADIOS-3.3.0.patch",
            "a/c.txt",
            "b/c.txt",
            [],
            ["int adios;\n"],
        )
        result, _ = self.run_patches("--adios", patches_dir=broken)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MQ_IOSCHED_ADIOS", result.stdout)


# --------------------------------------------------------------------------- #
# ⑥ artifact_tag, zip_anykernel3, companion
# --------------------------------------------------------------------------- #
class TestNamesAndArtifacts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = load_yaml(BUILD_YML)
        cls.pipeline = load_yaml(PIPELINE_YML)

    def run_names(self, file_name: str, tag: str):
        step = find_step(steps_of(self.build, "build-gki"), "Resolve artifact tag")
        bash = shutil.which("bash")
        if os.name == "nt" and shutil.which("git"):
            git_bash = Path(shutil.which("git")).resolve().parents[1] / "bin" / "bash.exe"
            if git_bash.is_file():
                bash = str(git_bash)
        if not bash:
            self.skipTest("bash is not on PATH")
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            out = tmp / "output.txt"
            env = dict(os.environ)
            env.pop("GITHUB_OUTPUT", None)
            env.update({"FILE_NAME": file_name, "ARTIFACT_TAG": tag, "GITHUB_OUTPUT": out.as_posix()})
            result = subprocess.run(
                [bash, "-e", "-o", "pipefail", "-c", run_text(step)],
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            values = read_output_file(out) if out.exists() else {}
        return result, values

    def test_empty_tag_leaves_names_untouched(self):
        result, values = self.run_names("6.12.69-android16-2026-03-KernelSU", "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values["file_name"], "6.12.69-android16-2026-03-KernelSU")
        self.assertEqual(values["tag_suffix"], "")

    def test_tag_becomes_a_suffix(self):
        result, values = self.run_names("6.12.69-android16-2026-03-KernelSU", "opt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values["file_name"], "6.12.69-android16-2026-03-KernelSU-opt")
        self.assertEqual(values["tag_suffix"], "-opt")

    def test_unsafe_tags_are_rejected(self):
        for bad in ("a b", "opt;x", "../opt", "opt/..", "$(id)", "`id`", "x" * 40):
            with self.subTest(tag=bad):
                result, values = self.run_names("file", bad)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("::error", result.stdout)

    def test_names_step_reads_inputs_only_through_env(self):
        step = find_step(steps_of(self.build, "build-gki"), "Resolve artifact tag")
        self.assertEqual(step["env"]["ARTIFACT_TAG"], "${{ inputs.artifact_tag }}")
        self.assertEqual(step["env"]["FILE_NAME"], "${{ steps.extract.outputs.file_name }}")
        self.assertNotIn("${{", run_text(step))

    def test_artifact_names_are_built_from_the_tagged_base(self):
        steps = steps_of(self.build, "build-gki")
        base = "${{ steps.names.outputs.file_name }}"
        self.assertEqual(find_step(steps, "Upload Rejects")["with"]["name"], base + "-Rejects")
        self.assertEqual(find_step(steps, "Upload Artifacts")["with"]["name"], base + "-AnyKernel3")
        self.assertEqual(find_step(steps, "Upload Build Summary + Metadata")["with"]["name"], base + "-BuildInfo")
        self.assertEqual(find_step(steps, "Consolidated Build Summary")["with"]["file_name"], base)
        self.assertEqual(
            find_step(steps, "Write Build-verified only artifact metadata")["with"]["file_name"], base
        )
        for step in steps:
            self.assertNotIn("${{ steps.extract.outputs.file_name }}", str(step.get("with", {}).get("name", "")))

    def test_names_step_runs_right_after_the_file_name_is_known(self):
        names = step_names(self.build, "build-gki")
        self.assertLess(names.index("Extract Sublevel and Set File Name"), names.index("Resolve artifact tag"))
        self.assertLess(names.index("Resolve artifact tag"), names.index("Upload Rejects"))

    def test_zip_steps_exist_and_are_gated_by_zip_anykernel3(self):
        steps = steps_of(self.build, "build-gki")
        pack = find_step(steps, "Package AnyKernel3 as a flashable zip")
        upload = find_step(steps, "Upload AnyKernel3 zip")
        for step in (pack, upload):
            self.assertEqual(norm_expr(step["if"]), "inputs.zip_anykernel3")
        text = run_text(pack)
        self.assertIn("zip ", text)
        self.assertNotIn("${{", text)
        # archive root = the AnyKernel3 directory itself (no wrapping folder)
        self.assertRegex(text, r'cd "\$ANYKERNEL3_DIR"')
        # .git must never end up inside a flashable zip
        self.assertIn(".git", text)
        self.assertEqual(upload["uses"], "actions/upload-artifact@v7")
        self.assertEqual(upload["with"]["path"], "${{ steps.anykernel3_zip.outputs.zip_path }}")
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

    def test_zip_is_packaged_after_the_loose_artifact(self):
        names = step_names(self.build, "build-gki")
        self.assertLess(names.index("Upload Artifacts"), names.index("Package AnyKernel3 as a flashable zip"))

    def test_companion_job_runs_after_a_successful_build(self):
        job = self.pipeline["jobs"]["companion-module"]
        self.assertIn("build-k100pm", job["needs"])
        self.assertEqual(norm_expr(job["if"]), "success()")
        build = find_step(job["steps"], "Build Meridian module zip")
        text = run_text(build)
        self.assertIn('bash companion/build-companion-zip.sh "$OUTPUT_DIR"', text)
        self.assertNotIn("${{", text)
        self.assertIn('--opt --check-companion-zip "$package"', text)
        self.assertEqual(build["env"]["OUTPUT_DIR"], "${{ runner.temp }}/companion-dist")
        upload = find_step(job["steps"], "Upload Meridian")
        self.assertEqual(upload["uses"], "actions/upload-artifact@v7")
        self.assertEqual(upload["with"]["name"], "Meridian")
        paths = upload["with"]["path"].split()
        self.assertTrue(any(p.endswith("/Meridian-v1.2.0.zip") for p in paths), paths)
        self.assertTrue(any(p.endswith("/Meridian-v1.2.0.zip.sha256") for p in paths), paths)
        self.assertEqual(upload["with"]["if-no-files-found"], "error")

    def test_nomount_is_uploaded_as_the_flashable_zip_and_its_checksum(self):
        steps = steps_of(self.pipeline, "build-nomount-module")
        upload = find_step(steps, "Upload NoMount metamodule")
        paths = [line.strip() for line in upload["with"]["path"].splitlines() if line.strip()]
        self.assertEqual(
            paths,
            [
                "${{ steps.buildmod.outputs.module_path }}",
                "${{ steps.buildmod.outputs.module_path }}.sha256",
            ],
        )
        self.assertEqual(upload["with"]["if-no-files-found"], "error")
        self.assertEqual(upload["with"]["compression-level"], 0)

    def test_post_install_guide_reflects_standard_build(self):
        job = self.pipeline["jobs"]["spoof-guide"]
        step = find_step(job["steps"], "Generate K100PM post-install and BRENE spoofing guide")
        text = run_text(step)
        self.assertNotIn("${{ inputs.", text)
        for item in ("k100pm-opt-post-install.md", "NTFS3", "CUBIC", "BBR", "Meridian-v1.2.0.zip",
                     "metrics.sh", "sync_on_suspend", "--opt", "--config built.config", "--check-companion-zip"):
            self.assertIn(item, text)
        self.assertEqual(
            find_step(job["steps"], "Upload post-install guide")["with"]["name"], "K100PM-PostInstall-Guide"
        )

    def test_new_run_steps_never_interpolate_inputs(self):
        for path, step_names_added in NEW_RUN_STEPS.items():
            doc = load_yaml(path)
            for job_name, job in doc["jobs"].items():
                if "steps" not in job:  # a reusable-workflow call, nothing to run here
                    continue
                for name in step_names_added:
                    step = find_step(job["steps"], name) if name in step_names(doc, job_name) else None
                    if step is not None:
                        with self.subTest(path=path.name, step=name):
                            self.assertNotIn("${{ inputs.", run_text(step))
        # and the guide step (edited here) still interpolates nothing from inputs
        guide = find_step(
            load_yaml(PIPELINE_YML)["jobs"]["spoof-guide"]["steps"],
            "Generate K100PM post-install and BRENE spoofing guide",
        )
        self.assertNotIn("${{ inputs.", run_text(guide))


# --------------------------------------------------------------------------- #
# ⑦ uname banner / LOCALVERSION untouched
# --------------------------------------------------------------------------- #
class TestNoBannerChange(unittest.TestCase):
    BANNER = re.compile(r"LOCALVERSION|setlocalversion|uname|banner|KBUILD_BUILD_TIMESTAMP|build-timestamp|SOURCE_DATE_EPOCH", re.I)

    def relevant_lines(self, text: str) -> set:
        # Descriptions and guide text can change independently of banner writers.
        return {
            line.strip() for line in text.splitlines()
            if self.BANNER.search(line) and not re.match(r"^\s*(?:#|description:|\d+\. )", line)
        }

    def test_edited_files_only_add_lines_never_drop_or_rewrite_ones_about_the_version(self):
        for relpath in OWNED_EXISTING:
            baseline = git_show_main(relpath)
            if baseline is None:
                self.skipTest("branch 'main' is not available")
            with self.subTest(path=relpath):
                before = self.relevant_lines(baseline)
                after = self.relevant_lines((REPO_ROOT / relpath).read_text(encoding="utf-8"))
                self.assertTrue(before <= after, "removed or changed:\n" + "\n".join(sorted(before - after)))
                # New lines may *mention* the version string (comments and
                # input descriptions say it is not touched); none may write it.
                for line in after - before:
                    stripped = line.strip()
                    if stripped.startswith("#") or stripped.startswith("description:"):
                        continue
                    with self.subTest(path=relpath, line=stripped[:80]):
                        self.assertNotRegex(line, r"LOCALVERSION|setlocalversion")

    def test_no_file_assigns_a_localversion(self):
        paths = [REPO_ROOT / rel for rel in OWNED_EXISTING] + sorted(OPT_DIR.iterdir())
        for path in paths:
            if path.is_file():
                with self.subTest(path=path.name):
                    self.assertNotRegex(lf(path), r"CONFIG_LOCALVERSION|(^|[^A-Z_])LOCALVERSION\s*[:?+]?=")

    def test_the_only_version_string_writers_are_untouched(self):
        self.assertTrue(
            git_diff_is_clean(
                ".github/actions/apply-kernel-branding",
                ".github/actions/clean-kernel-flags",
                ".github/actions/extract-sublevel-file-name",
            )
        )

    def test_opt_action_never_touches_march_or_the_version_string(self):
        # The probe itself may ask clang to list its CPUs (-mcpu=help), so the
        # ban is on everything that reaches the kernel: the injected block and
        # every run block of the composite action.
        opt = load_opt_module()
        injected = opt.mtune_makefile_block()
        for path in sorted(OPT_DIR.iterdir()):
            if path.is_file() and path.suffix in (".yml", ".yaml"):
                with self.subTest(path=path.name):
                    self.assertNotIn("setlocalversion", lf(path))
                    self.assertNotIn("-march", lf(path))
                    self.assertNotIn("-mcpu=", lf(path))
        for forbidden in ("-march", "-mcpu=", "KCFLAGS", "setlocalversion"):
            self.assertNotIn(forbidden, injected)


# --------------------------------------------------------------------------- #
# CI-6: Bazel disk cache
# --------------------------------------------------------------------------- #
class TestBazelDiskCache(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.steps = load_yaml(BUILD_KERNEL)["runs"]["steps"]

    def test_only_the_kleaf_build_passes_disk_cache(self):
        users = [s for s in self.steps if "--disk_cache=" in run_text(s)]
        self.assertEqual([s["name"] for s in users], ["Build Kernel (Kleaf)"])
        legacy = next(s for s in self.steps if s["name"] == "Build Kernel (build.sh)")
        self.assertNotIn("disk_cache", run_text(legacy))

    def test_config_fast_is_still_passed_and_comes_first(self):
        step = next(s for s in self.steps if s["name"] == "Build Kernel (Kleaf)")
        text = run_text(step)
        self.assertIn("--config=fast", text)
        self.assertLess(text.index("--config=fast"), text.index("--disk_cache="))
        self.assertEqual(step["env"]["USE_BAZEL_DISK_CACHE"], "${{ inputs.use_bazel_disk_cache }}")
        self.assertNotIn("${{ inputs.use_bazel_disk_cache", text)

    def test_restore_and_save_are_opt_in_resilient_and_kleaf_only(self):
        restore = next(s for s in self.steps if s.get("uses", "").startswith("actions/cache/restore@"))
        save = next(s for s in self.steps if s.get("uses", "").startswith("actions/cache/save@"))
        self.assertTrue(restore["uses"].endswith("@v6") and save["uses"].endswith("@v6"))
        for step in (restore, save):
            with self.subTest(step=step["name"]):
                self.assertTrue(step["continue-on-error"])
                condition = norm_expr(step["if"])
                self.assertIn("inputs.use_bazel_disk_cache == 'true'", condition)
                self.assertIn("!startsWith(inputs.version, 'android12')", condition)
                self.assertIn("!startsWith(inputs.version, 'android13')", condition)
                self.assertIn("~/.cache/bazel-disk-cache", step["with"]["path"])
        self.assertIn("kernel_commit", restore["with"]["key"])
        self.assertIn("clang_version", restore["with"]["key"])
        self.assertIn("github.sha", restore["with"]["key"])

    def test_save_does_not_overwrite_an_exact_cache_hit(self):
        save = next(s for s in self.steps if s.get("uses", "").startswith("actions/cache/save@"))
        self.assertIn("cache-hit != 'true'", norm_expr(save["if"]))
        self.assertEqual(save["with"]["key"], "${{ steps.bazel_disk_cache_restore.outputs.cache-primary-key }}")


if __name__ == "__main__":
    unittest.main()
