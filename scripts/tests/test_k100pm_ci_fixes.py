#!/usr/bin/env python3
"""Regression tests for the K100 Pro Max CI fixes (CI-1 / CI-3 / CI-4).

Run from the repository root with either of:

    python -m unittest discover -s scripts/tests -p "test_k100pm_ci_fixes.py" -v
    python scripts/tests/test_k100pm_ci_fixes.py

No network and nothing that can hang: the stock-config step is executed from
the real action.yml in a throw-away fake workspace, with a stub ``curl`` on
PATH and a stub ``scripts/extract-ikconfig`` so the live-download fallback is
exercised offline too. The zip steps of main.yml are run against the real
artifact-directory layout with a stub ``zip`` that only records its calls.
"""

from __future__ import annotations

import base64
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
GITHUB_DIR = REPO_ROOT / ".github"
STOCK_CONFIG_ACTION = GITHUB_DIR / "actions" / "stock-config" / "action.yml"
MAIN_WORKFLOW = GITHUB_DIR / "workflows" / "main.yml"
NETWORKING_ACTION = GITHUB_DIR / "actions" / "networking" / "action.yml"
NETWORKING_PATCHES = GITHUB_DIR / "actions" / "networking" / "patches"
BBRV3_ACTION = GITHUB_DIR / "actions" / "bbrv3" / "action.yml"
BBRV3_PATCHES = GITHUB_DIR / "actions" / "bbrv3" / "patches"
COMMITTED_STOCK_DEFCONFIG = REPO_ROOT / "config" / "stock_defconfig"

# Directories the tests never scan or enter, and files the reference scan
# does not open.
SKIP_DIRS = {".git", "__pycache__", "node_modules", "venv", ".venv"}
MAX_SCANNED_BYTES = 4 * 1024 * 1024

# The NoMount metamodule is uploaded as "NoMount-Metamodule-<version>-<commit>"
# and lands in release-assets/<artifact name>/, so the directory is never an
# exact "NoMount-Metamodule".
NOMOUNT_ARTIFACT_DIR = "NoMount-Metamodule-1.0-abc1234"


def load_yaml(path: pathlib.Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def find_step(workflow: dict, job_name: str, step_name: str) -> dict:
    for step in workflow["jobs"][job_name].get("steps") or []:
        if step.get("name") == step_name:
            return step
    raise AssertionError(f"step {step_name!r} not found in job {job_name!r}")


def _looks_like_wsl_launcher(path: str) -> bool:
    parts = {part.lower() for part in pathlib.Path(path).parts}
    return "system32" in parts or "windowsapps" in parts


def _find_bash() -> str | None:
    """Locate a usable bash.

    On Windows ``shutil.which("bash")`` can resolve to the WSL launcher in
    System32 (or its Store alias), which is not Git Bash: prefer the bash that
    ships with the git installation, then anything on PATH that is not one of
    those launchers.
    """
    candidates: list[str] = []
    git = shutil.which("git")
    if git:
        for parent in pathlib.Path(git).resolve().parents:
            if (parent / "mingw64").is_dir() or (parent / "cmd" / "git.exe").is_file():
                candidates += [str(parent / "bin" / "bash.exe"), str(parent / "usr" / "bin" / "bash.exe")]
                break
    on_path = shutil.which("bash")
    if on_path and not _looks_like_wsl_launcher(on_path):
        candidates.append(on_path)
    for candidate in candidates:
        if pathlib.Path(candidate).is_file():
            return candidate
    return None


BASH = _find_bash()
# The flags GitHub Actions uses for a `shell: bash` step.
BASH_FLAGS = ["--noprofile", "--norc", "-e", "-o", "pipefail"]


def write_file(path: pathlib.Path, data: str | bytes, executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
    else:
        path.write_bytes(data)
    if executable:
        path.chmod(0o755)


def scratch_dir(testcase: unittest.TestCase, prefix: str) -> pathlib.Path:
    """A throw-away directory outside the repository, removed after the test."""
    path = pathlib.Path(tempfile.mkdtemp(prefix=prefix))
    testcase.addCleanup(shutil.rmtree, path, ignore_errors=True)
    return path


# Prepended to a script when a stub directory is used. Prepending to PATH from
# Python is not enough: the Git\bin\bash.exe launcher puts mingw64/bin back in
# front on start-up, which let the real curl through. cygpath turns the Windows
# path into the MSYS one; where it does not exist the path is POSIX already.
STUB_PATH_PREAMBLE = """\
stub_bin="$(cygpath -u "$1" 2>/dev/null || echo "$1")"
PATH="$stub_bin:$PATH"
export PATH
shift
"""

# Even if a stub were bypassed, the real curl must not leave the machine: the
# proxies point at a local port nothing listens on.
OFFLINE_ENV = {
    "http_proxy": "http://127.0.0.1:9",
    "https_proxy": "http://127.0.0.1:9",
    "all_proxy": "http://127.0.0.1:9",
    "HTTP_PROXY": "http://127.0.0.1:9",
    "HTTPS_PROXY": "http://127.0.0.1:9",
    "ALL_PROXY": "http://127.0.0.1:9",
    "NO_PROXY": "",
    "no_proxy": "",
}

# Startup files and inherited shell options must not leak into the steps.
SHELL_STARTUP_VARS = ("BASH_ENV", "ENV", "SHELLOPTS", "BASHOPTS", "PROMPT_COMMAND")


def run_bash(
    script: str,
    cwd: pathlib.Path,
    env_extra: dict,
    timeout: int = 120,
    stub_bin: pathlib.Path | None = None,
):
    """Run *script* the way GitHub Actions runs a `shell: bash` step.

    With *stub_bin*, its executables shadow the real ones and the network is
    cut off (see STUB_PATH_PREAMBLE / OFFLINE_ENV).
    """
    env = dict(os.environ)
    for name in SHELL_STARTUP_VARS:
        env.pop(name, None)
    env.update(env_extra)
    args = [BASH, *BASH_FLAGS, "-c", script]
    if stub_bin is not None:
        env.update(OFFLINE_ENV)
        args = [BASH, *BASH_FLAGS, "-c", STUB_PATH_PREAMBLE + script, "k100pm-test", stub_bin.as_posix()]
    return subprocess.run(
        args,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# CI-1: stock-config must only use a committed config that is an exact match
# ---------------------------------------------------------------------------

FAKE_KERNEL_MAKEFILE = (
    "# Minimal stand-in for kernel/Makefile: only the config_data rule matters.\n"
    "$(obj)/config_data: $(KCONFIG_CONFIG) FORCE\n"
    "\t$(call if_changed,ikconfiggz)\n"
)

# Offline stand-in for scripts/extract-ikconfig: the "image" is the config.
STUB_EXTRACT_IKCONFIG = """\
#!/bin/sh
cat "$1"
"""

# Offline stand-in for curl: never touches the network, it prints the base64 of
# a fake GKI image whose embedded config is tagged with the page-size
# directory that was requested.
STUB_CURL = """\
#!/bin/sh
printf '%s\\n' "$*" >> "$K100PM_TEST_CURL_LOG"
case " $* " in
  *"/16k/"*) printf '%s\\n' "$K100PM_TEST_IMG_16K" ;;
  *) printf '%s\\n' "$K100PM_TEST_IMG_4K" ;;
esac
"""


def fake_config(source: str) -> str:
    """A config that passes the step's sanity checks and carries a source tag."""
    return (
        "#\n"
        "# Automatically generated file; DO NOT EDIT.\n"
        "# Android arm64 Kernel Configuration\n"
        "#\n"
        f"# K100PM_TEST_SOURCE={source}\n"
        "CONFIG_ARM64=y\n"
    )


def step_result(proc, curl_log: str, github_output: str) -> types.SimpleNamespace:
    """What the harness observed of one step run."""
    return types.SimpleNamespace(
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        curl_log=curl_log,
        github_output=github_output,
        output=proc.stdout + proc.stderr,
    )


@unittest.skipUnless(BASH, "bash is not available")
class K100pmProfileTests(unittest.TestCase):
    def test_standard_fragment_passes_opt_on_stock_base(self):
        # Exercise the actual composite shell and verifier together. This models
        # fragment merging only. Kconfig dependency resolution needs a kernel build.
        workspace = scratch_dir(self, "k100pm-profile-")
        actions = GITHUB_DIR / "actions"
        action = load_yaml(actions / "k100pm-opt/action.yml")
        step = next(item for item in action["runs"]["steps"] if item["id"] == "fragment")
        sources = [
            COMMITTED_STOCK_DEFCONFIG,
            actions / "root-setup/enable-root-configuration.fragment",
            actions / "susfs-config/enable-susfs-kernel-configs.fragment",
            actions / "nomount/enable-nomount-in-kernel-defconfig.fragment",
            actions / "bbg/enable-kernel-configs.fragment",
            actions / "networking-config/networking-config.fragment",
            actions / "cifs/enable-cifs-configs.fragment",
            actions / "misc/enable-kernel-configs.fragment",
        ]
        dest = workspace / "wild_defconfig.fragment"
        write_file(dest, "\n".join(path.read_text(encoding="utf-8") for path in sources))
        env = {
            "K100PM_OPT_SCRIPT": (actions / "k100pm-opt/k100pm_opt.py").as_posix(),
            "APPEND_FRAGMENT": (GITHUB_DIR / "scripts/append_fragment.py").as_posix(),
            "K100PM_OPT_REPORT": (workspace / "report.txt").as_posix(),
            "K100PM_PROFILE": "true", "WANT_NET": "true", "WANT_POWER": "true", "WANT_ADIOS": "true",
            "WANT_TRIM_DEBUG": "false", "WANT_TRIM_SCHED_DEBUG": "false",
            "GITHUB_OUTPUT": (workspace / "outputs").as_posix(),
            "TEST_PYTHON": pathlib.Path(sys.executable).as_posix(),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        script = 'python3() { "$TEST_PYTHON" "$@"; }\n' + step["run"]
        result = run_bash(script, workspace, env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(REPO_ROOT / "scripts/verify_artifacts.py"),
             "--opt", "--config", str(dest)],
            capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class StockConfigSelectionTests(unittest.TestCase):
    """Run the real `stock-config` step against fake workspaces.

    The env of the step is what build.yml passes: VERSION is the kernel family
    (e.g. android16-6.12), PAGE_SIZE is 4k or 16k, STOCK_CONFIG_DIR is the
    directory of prefetched stock_<kver>[_16k].config files (relative to the
    workspace, as in build.yml).
    """

    def setUp(self):
        if not BASH:
            self.skipTest("bash is not available")
        action = load_yaml(STOCK_CONFIG_ACTION)
        run_steps = [step for step in action["runs"]["steps"] if "run" in step]
        self.assertEqual(len(run_steps), 1, "expected a single run step")
        self.step = run_steps[0]
        self.assertEqual(self.step.get("shell"), "bash")
        # What the step reads must stay bound to the inputs of the action.
        self.assertEqual(
            self.step["env"],
            {
                "VERSION": "${{ inputs.version }}",
                "PAGE_SIZE": "${{ inputs.page_size }}",
                "STOCK_CONFIG_DIR": "${{ inputs.stock_config_dir }}",
            },
        )
        self.scratch = scratch_dir(self, "k100pm-ci-fixes-stock-")
        self.stub_bin = self.scratch / "stub-bin"
        write_file(self.stub_bin / "curl", STUB_CURL, executable=True)

    def build_workspace(self, name, committed=(), prefetched=(), bare_from_repo=False):
        """Fake workspace: config/, stock-configs/ and kernel/common/."""
        workspace = self.scratch / name
        for filename in committed:
            if filename == "stock_defconfig" and bare_from_repo:
                content = COMMITTED_STOCK_DEFCONFIG.read_bytes()
            else:
                content = fake_config(f"committed:{filename}")
            write_file(workspace / "config" / filename, content)
        # The prefetched directory always exists (build.yml downloads it as a
        # hard requirement); only its content varies.
        write_file(workspace / "stock-configs" / "heads" / ".keep", "")
        for filename in prefetched:
            write_file(workspace / "stock-configs" / filename, fake_config(f"prefetched:{filename}"))
        write_file(workspace / "kernel" / "common" / "scripts" / "extract-ikconfig", STUB_EXTRACT_IKCONFIG)
        write_file(workspace / "kernel" / "common" / "kernel" / "Makefile", FAKE_KERNEL_MAKEFILE)
        return workspace

    def run_step(self, workspace, version, page_size, stock_config_dir="stock-configs"):
        # github.workspace is the only expression of the step.
        script = self.step["run"].replace("${{ github.workspace }}", workspace.as_posix())
        self.assertNotIn("${{", script)
        stem = self.scratch / workspace.name
        curl_log = stem.with_suffix(".curl.log")
        github_output = stem.with_suffix(".github_output")
        github_env = stem.with_suffix(".github_env")
        for path in (curl_log, github_output, github_env):
            write_file(path, "")
        proc = run_bash(
            script,
            cwd=workspace,
            env_extra={
                "VERSION": version,
                "PAGE_SIZE": page_size,
                "STOCK_CONFIG_DIR": stock_config_dir,
                "GITHUB_WORKSPACE": workspace.as_posix(),
                "GITHUB_OUTPUT": github_output.as_posix(),
                "GITHUB_ENV": github_env.as_posix(),
                "K100PM_TEST_CURL_LOG": curl_log.as_posix(),
                "K100PM_TEST_IMG_4K": base64.b64encode(fake_config("download:4k").encode()).decode(),
                "K100PM_TEST_IMG_16K": base64.b64encode(fake_config("download:16k").encode()).decode(),
            },
            stub_bin=self.stub_bin,
        )
        return step_result(proc, curl_log.read_text(encoding="utf-8"), github_output.read_text(encoding="utf-8"))

    def installed_config(self, workspace) -> str:
        installed = workspace / "kernel" / "common" / "arch" / "arm64" / "configs" / "stock_defconfig"
        self.assertTrue(installed.is_file(), "stock_defconfig was not installed into the kernel tree")
        return installed.read_text(encoding="utf-8")

    def installed_source(self, workspace) -> str:
        match = re.search(r"^# K100PM_TEST_SOURCE=(.*)$", self.installed_config(workspace), re.M)
        self.assertIsNotNone(match, "installed config has no source tag")
        return match.group(1)

    def assert_makefile_switched_to_stock_config(self, workspace):
        makefile = (workspace / "kernel" / "common" / "kernel" / "Makefile").read_text(encoding="utf-8")
        self.assertIn("config_data: arch/arm64/configs/stock_defconfig FORCE", makefile)
        self.assertNotIn("config_data: $(KCONFIG_CONFIG) FORCE", makefile)

    # (scenario, VERSION, PAGE_SIZE, committed files in config/, prefetched
    #  files in stock-configs/, source expected in the installed config,
    #  expected log line)
    SCENARIOS = (
        # (i) K100 Pro Max default: unchanged, the bare committed file wins
        # even though prefetched configs exist.
        (
            "i-k100pm-default",
            "android16-6.12",
            "4k",
            ("stock_defconfig",),
            ("stock_6.12.config", "stock_6.12_16k.config"),
            "committed:stock_defconfig",
            "[+] Using committed config/stock_defconfig",
        ),
        # (ii) same family on 16k: the bare file is the 4k IKCONFIG, it must
        # not be served -> prefetched 16k config.
        (
            "ii-k100pm-16k-falls-back",
            "android16-6.12",
            "16k",
            ("stock_defconfig",),
            ("stock_6.12.config", "stock_6.12_16k.config"),
            "prefetched:stock_6.12_16k.config",
            "[+] Using prefetched stock config: stock_6.12_16k.config",
        ),
        # (iii) any other family: prefetched, never the bare file.
        (
            "iii-other-family-4k",
            "android14-6.1",
            "4k",
            ("stock_defconfig",),
            ("stock_6.1.config",),
            "prefetched:stock_6.1.config",
            "[+] Using prefetched stock config: stock_6.1.config",
        ),
        (
            "iii-other-family-16k",
            "android15-6.6",
            "16k",
            ("stock_defconfig",),
            ("stock_6.6.config", "stock_6.6_16k.config"),
            "prefetched:stock_6.6_16k.config",
            "[+] Using prefetched stock config: stock_6.6_16k.config",
        ),
        (
            "iii-newest-family",
            "android17-6.18",
            "4k",
            ("stock_defconfig",),
            ("stock_6.18.config",),
            "prefetched:stock_6.18.config",
            "[+] Using prefetched stock config: stock_6.18.config",
        ),
        # (iv) a committed stock_<kver><suffix>_defconfig is an exact match.
        (
            "iv-suffixed-16k",
            "android15-6.6",
            "16k",
            ("stock_defconfig", "stock_6.6_16k_defconfig"),
            ("stock_6.6_16k.config",),
            "committed:stock_6.6_16k_defconfig",
            "[+] Using committed config/stock_6.6_16k_defconfig",
        ),
        (
            "iv-suffixed-4k",
            "android17-6.18",
            "4k",
            ("stock_defconfig", "stock_6.18_defconfig"),
            ("stock_6.18.config",),
            "committed:stock_6.18_defconfig",
            "[+] Using committed config/stock_6.18_defconfig",
        ),
        # The suffixed file is the exact match, so it wins over the bare one
        # even for the family the bare file belongs to.
        (
            "v-suffixed-wins-over-bare-16k",
            "android16-6.12",
            "16k",
            ("stock_defconfig", "stock_6.12_16k_defconfig"),
            ("stock_6.12_16k.config",),
            "committed:stock_6.12_16k_defconfig",
            "[+] Using committed config/stock_6.12_16k_defconfig",
        ),
        (
            "v-suffixed-wins-over-bare-4k",
            "android16-6.12",
            "4k",
            ("stock_defconfig", "stock_6.12_defconfig"),
            ("stock_6.12.config",),
            "committed:stock_6.12_defconfig",
            "[+] Using committed config/stock_6.12_defconfig",
        ),
        # A suffixed file only matches its own family and page size.
        (
            "suffix-must-match-page-size",
            "android15-6.6",
            "4k",
            ("stock_6.6_16k_defconfig",),
            ("stock_6.6.config",),
            "prefetched:stock_6.6.config",
            "[+] Using prefetched stock config: stock_6.6.config",
        ),
        (
            "suffix-must-match-family",
            "android15-6.6",
            "16k",
            ("stock_6.12_16k_defconfig",),
            ("stock_6.6_16k.config",),
            "prefetched:stock_6.6_16k.config",
            "[+] Using prefetched stock config: stock_6.6_16k.config",
        ),
        # Nothing usable for this build: the upstream live download.
        (
            "vi-nothing-committed-downloads",
            "android14-6.1",
            "4k",
            (),
            (),
            "download:4k",
            "[*] Extracting embedded config with scripts/extract-ikconfig",
        ),
        (
            "vi-k100pm-16k-nothing-prefetched-downloads-16k",
            "android16-6.12",
            "16k",
            ("stock_defconfig",),
            (),
            "download:16k",
            "[*] Extracting embedded config with scripts/extract-ikconfig",
        ),
        # The bare file is missing even for its own family: prefetched.
        (
            "vii-bare-missing-falls-back",
            "android16-6.12",
            "4k",
            (),
            ("stock_6.12.config",),
            "prefetched:stock_6.12.config",
            "[+] Using prefetched stock config: stock_6.12.config",
        ),
    )

    def test_source_selection_per_scenario(self):
        for scenario, version, page_size, committed, prefetched, source, log_line in self.SCENARIOS:
            with self.subTest(scenario=scenario):
                workspace = self.build_workspace(scenario, committed=committed, prefetched=prefetched)
                result = self.run_step(workspace, version, page_size)
                self.assertEqual(result.returncode, 0, result.output)
                self.assertNotIn("stock-config skipped", result.output)
                self.assertIn(log_line, result.stdout)
                self.assertIn("[+] /proc/config.gz will report the stock GKI config", result.stdout)
                self.assertEqual(self.installed_source(workspace), source)
                self.assert_makefile_switched_to_stock_config(workspace)
                # The action declares no outputs: nothing may leak out.
                self.assertEqual(result.github_output, "")
                # Only the live-download fallback may ever reach curl.
                if source.startswith("download:"):
                    self.assertIn("/16k/" if page_size == "16k" else "/arm64/+/refs/heads/", result.curl_log)
                else:
                    self.assertEqual(result.curl_log, "")

    def test_empty_stock_config_dir_falls_through_to_download(self):
        # stock_config_dir defaults to '' (auto-fetch): nothing prefetched,
        # and still no committed file for this family/page size.
        workspace = self.build_workspace("empty-dir", committed=("stock_defconfig",))
        result = self.run_step(workspace, "android15-6.6", "16k", stock_config_dir="")
        self.assertEqual(result.returncode, 0, result.output)
        self.assertIn("/16k/", result.curl_log)
        self.assertEqual(self.installed_source(workspace), "download:16k")

    def test_default_scenario_is_unchanged_for_the_k100_pro_max(self):
        # android16-6.12 + 4k behaves exactly as before the fix: the committed
        # config/stock_defconfig is installed byte for byte (even when a
        # prefetched config exists) and the Makefile rule is switched to it.
        workspace = self.build_workspace("default", committed=("stock_defconfig",), bare_from_repo=True)
        result = self.run_step(workspace, "android16-6.12", "4k")
        self.assertEqual(result.returncode, 0, result.output)
        self.assertIn("[+] Using committed config/stock_defconfig", result.stdout)
        self.assertNotIn("stock-config skipped", result.output)
        self.assertEqual(result.curl_log, "")
        installed = workspace / "kernel" / "common" / "arch" / "arm64" / "configs" / "stock_defconfig"
        self.assertEqual(installed.read_bytes(), COMMITTED_STOCK_DEFCONFIG.read_bytes())
        self.assert_makefile_switched_to_stock_config(workspace)

    def test_bare_file_is_guarded_by_family_and_page_size(self):
        # The bare config/stock_defconfig must not be picked up on its own:
        # the script has to know both conditions from the fix.
        script = self.step["run"]
        self.assertIn('stock_${KVER}${SUFFIX}_defconfig', script)
        self.assertIn('"android16-6.12"', script)

    def test_inspect_boot_still_writes_the_bare_committed_file(self):
        # File-name contract: scripts/inspect_boot.py --update-stock-config
        # keeps writing config/stock_defconfig, which the action keeps reading
        # for android16-6.12 + 4k.
        source = (REPO_ROOT / "scripts" / "inspect_boot.py").read_text(encoding="utf-8")
        self.assertRegex(source, r'DEFAULT_STOCK_CFG\s*=\s*DEFAULT_REPO\s*/\s*"config"\s*/\s*"stock_defconfig"')
        self.assertIn('"--update-stock-config"', source)
        self.assertTrue(COMMITTED_STOCK_DEFCONFIG.is_file())

    def test_step_script_is_valid_bash(self):
        syntax = subprocess.run(
            [BASH, "--noprofile", "--norc", "-n"],
            input=self.step["run"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)


# ---------------------------------------------------------------------------
# CI-3: the NoMount metamodule directory carries a version/commit suffix
# ---------------------------------------------------------------------------

# Offline stand-in for zip: records the call (working directory and
# arguments), writes nothing.
STUB_ZIP = """\
#!/bin/sh
printf '%s|%s\\n' "$(pwd)" "$*" >> "$K100PM_TEST_ZIP_LOG"
"""


class NoMountGlobStaticTests(unittest.TestCase):
    """Structural checks on main.yml (no shell needed)."""

    @classmethod
    def setUpClass(cls):
        cls.main = load_yaml(MAIN_WORKFLOW)

    def iter_step_text(self):
        for job_name, job in self.main["jobs"].items():
            for index, step in enumerate(job.get("steps") or []):
                if "run" in step:
                    yield job_name, index, str(step["run"])
                for key, value in (step.get("with") or {}).items():
                    yield job_name, index, f"{key}: {value}"

    def test_no_exact_suffix_nomount_glob_remains(self):
        # `*NoMount-Metamodule` without a trailing `*` can never match the
        # NoMount-Metamodule-<ver>-<sha> artifact directory.
        pattern = re.compile(r"\*NoMount-Metamodule(?!\*)")
        offenders = [
            f"{job_name}[{index}]: {match.group(0)}"
            for job_name, index, text in self.iter_step_text()
            for match in pattern.finditer(text)
        ]
        self.assertEqual(offenders, [])

    def test_artifact_is_uploaded_and_downloaded_under_a_suffixed_name(self):
        # The contract that makes the bare glob wrong.
        producer = "build-nomount-module"
        naming = find_step(self.main, producer, "Name the NoMount metamodule artifact")["run"]
        self.assertIn("name=NoMount-Metamodule-${ver}-${sha:0:7}", naming)
        upload = find_step(self.main, producer, "Upload NoMount metamodule")["with"]
        self.assertEqual(upload["name"], "${{ steps.nmname.outputs.name }}")
        for consumer in ("release", "nightly-release"):
            download = find_step(self.main, consumer, "Download NoMount metamodule")["with"]
            self.assertEqual(download["pattern"].strip("'\""), "*NoMount-Metamodule*")
            self.assertIs(download["merge-multiple"], False)
            self.assertEqual(download["path"], "release-assets")

    def test_zip_steps_iterate_every_nomount_directory(self):
        release_zip = find_step(self.main, "release", "Zip NoMount Metamodule for Release")["run"]
        self.assertIn("release-assets/*NoMount-Metamodule*", release_zip)
        nightly_zip = find_step(self.main, "nightly-release", "Zip artifacts for Release")["run"]
        self.assertIn("release-assets/*NoMount-Metamodule*", nightly_zip)

    def test_release_verification_expects_the_zips_the_zip_step_writes(self):
        # `zip_name="${dir}.zip"` yields release-assets/NoMount-Metamodule-*.zip,
        # which is exactly what the verification step demands.
        zip_step = find_step(self.main, "release", "Zip NoMount Metamodule for Release")["run"]
        self.assertIn('zip_name="${dir}.zip"', zip_step)
        verify = find_step(self.main, "release", "Verify NoMount metamodule zip")["run"]
        self.assertIn("release-assets/NoMount-Metamodule*.zip", verify)


class NoMountZipStepTests(unittest.TestCase):
    """Run the real zip steps of main.yml on the real directory layout."""

    ANYKERNEL3_DIR = "6.12.69-android16-Wild-AnyKernel3"
    OTHER_METAMODULE_DIR = "NoMount-Suite-1.0"

    def setUp(self):
        if not BASH:
            self.skipTest("bash is not available")
        self.main = load_yaml(MAIN_WORKFLOW)
        self.scratch = scratch_dir(self, "k100pm-ci-fixes-zip-")
        self.workspace = self.scratch / "ws"
        stub_bin = self.scratch / "stub-bin"
        write_file(stub_bin / "zip", STUB_ZIP, executable=True)
        self.stub_bin = stub_bin
        for directory in (self.ANYKERNEL3_DIR, NOMOUNT_ARTIFACT_DIR, self.OTHER_METAMODULE_DIR):
            write_file(self.workspace / "release-assets" / directory / "module.prop", "id=test\n")
        self.zip_log = self.scratch / "zip.log"
        write_file(self.zip_log, "")
        self.env_extra = {"K100PM_TEST_ZIP_LOG": self.zip_log.as_posix()}

    def run_step(self, job_name, step_name):
        step = find_step(self.main, job_name, step_name)
        self.assertNotIn("${{", step["run"], "this harness resolves no expressions")
        result = run_bash(
            step["run"], cwd=self.workspace, env_extra=self.env_extra, timeout=60, stub_bin=self.stub_bin
        )
        calls = self.zip_log.read_text(encoding="utf-8").splitlines()
        return result, [call.replace("\\", "/") for call in calls]

    @staticmethod
    def zipped_directories(calls):
        """Map artifact directory name -> zip arguments, one entry per call.

        The stub records the absolute working directory, which is spelled
        differently by MSYS and Python, so only the part below
        release-assets/ is compared.
        """
        zipped = {}
        for call in calls:
            directory, arguments = call.rsplit("/release-assets/", 1)[1].split("|", 1)
            zipped[directory] = arguments
        return zipped

    def test_release_step_zips_the_suffixed_directory(self):
        result, calls = self.run_step("release", "Zip NoMount Metamodule for Release")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.zipped_directories(calls),
            {NOMOUNT_ARTIFACT_DIR: f"-r -q -9 ../{NOMOUNT_ARTIFACT_DIR}.zip ."},
        )

    def test_nightly_step_zips_the_suffixed_directory(self):
        result, calls = self.run_step("nightly-release", "Zip artifacts for Release")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.zipped_directories(calls),
            {
                self.ANYKERNEL3_DIR: f"-r -q -9 ../{self.ANYKERNEL3_DIR}.zip .",
                NOMOUNT_ARTIFACT_DIR: f"-r -q -9 ../{NOMOUNT_ARTIFACT_DIR}.zip .",
            },
        )

    def test_only_the_suffixed_glob_matches_the_real_layout(self):
        script = (
            "shopt -s nullglob\n"
            'for dir in release-assets/*NoMount-Metamodule; do echo "bare:$dir"; done\n'
            'for dir in release-assets/*NoMount-Metamodule*; do echo "star:$dir"; done\n'
        )
        result = run_bash(script, cwd=self.workspace, env_extra={}, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        # The bare glob matches nothing (the bug); the starred one matches the
        # metamodule only, not the other metamodule or the kernel.
        self.assertEqual(result.stdout.splitlines(), [f"star:release-assets/{NOMOUNT_ARTIFACT_DIR}"])


# ---------------------------------------------------------------------------
# CI-4: the BBRv3 patches duplicated under networking/ were removed
# ---------------------------------------------------------------------------

# sha256 of the LF-normalised content, i.e. of the blob git stores. A
# core.autocrlf=true checkout turns every LF into CRLF (f5633b35... /
# ef5e1f87...), so hashing the raw bytes would only pass on one platform.
REMOVED_DUPLICATES = (
    (
        "0001-net-tcp-backport-BBRv3-to-android14-5.15.patch",
        "e013ae90cdcfdc5cbeac8ac5f5ed8a40d79445304a0e59c27a18838b733a65d8",
    ),
    (
        "0002-net-tcp-add-tcp_snd_cwnd-and-tcp_snd_cwnd_set-helper-functions.patch",
        "b3dfeec06287dc32372d88f141f5e377d40f019ddc59a9d2bf6395ff4b5ad308",
    ),
)


def sha256_lf(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def active_lines(path: pathlib.Path) -> str:
    """The file with full-line comments dropped: only live configuration."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def iter_repo_files():
    this_file = pathlib.Path(__file__).resolve()
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        for filename in filenames:
            path = pathlib.Path(dirpath) / filename
            if path != this_file:
                yield path


class DuplicateBbrv3PatchTests(unittest.TestCase):
    def test_networking_copies_are_gone(self):
        for name, _ in REMOVED_DUPLICATES:
            self.assertFalse((NETWORKING_PATCHES / name).exists(), f"{name} is back under networking/patches")

    def test_bbrv3_copies_are_untouched(self):
        for name, digest in REMOVED_DUPLICATES:
            path = BBRV3_PATCHES / name
            self.assertTrue(path.is_file(), f"{name} is missing from bbrv3/patches")
            self.assertEqual(sha256_lf(path), digest, name)

    def test_lts_variant_of_the_monthly_patch_is_still_there(self):
        name = "0001-net-tcp-backport-BBRv3-to-android14-5.15-lts.patch"
        self.assertTrue((BBRV3_PATCHES / name).is_file(), name)

    def test_nothing_references_the_networking_patch_directory(self):
        hits = [
            path.relative_to(REPO_ROOT).as_posix()
            for path in iter_repo_files()
            if path.stat().st_size <= MAX_SCANNED_BYTES and b"networking/patches" in path.read_bytes()
        ]
        self.assertEqual(hits, [])

    def test_networking_action_does_not_read_its_patch_directory(self):
        # Why removing files from networking/patches changes nothing: no step
        # of the networking action opens the directory, neither through a path
        # nor through action_path. (Descriptions may mention the word
        # "patches"; only live step configuration counts.)
        steps = load_yaml(NETWORKING_ACTION)["runs"]["steps"]
        self.assertTrue(steps)
        for step in steps:
            parts = [str(step.get("uses", "")), str(step.get("run", ""))]
            parts += [str(value) for value in (step.get("with") or {}).values()]
            text = " ".join(parts)
            label = step.get("name") or step.get("uses")
            self.assertNotIn("/patches", text, label)
            self.assertNotIn(".patch", text, label)
            self.assertNotIn("github.action_path", text, label)

    def test_bbrv3_action_resolves_its_patches_from_its_own_directory(self):
        # github.action_path is the directory of the action itself, so every
        # patch the bbrv3 action names comes from bbrv3/patches.
        live = active_lines(BBRV3_ACTION)
        self.assertNotIn("networking", live)
        action = load_yaml(BBRV3_ACTION)
        envs = [step["env"] for step in action["runs"]["steps"] if "APATCHES" in step.get("env", {})]
        self.assertEqual([env["APATCHES"] for env in envs], ["${{ github.action_path }}/patches"])
        named = re.findall(r"github\.action_path\s*\}\}/patches/(\S+)", live)
        self.assertIn("0002-net-tcp-add-tcp_snd_cwnd-and-tcp_snd_cwnd_set-helper-functions.patch", named)
        for name in named:
            self.assertTrue((BBRV3_PATCHES / name).is_file(), name)
        picks = re.findall(r'pick "\$APATCHES" ([^)]+)\)', live)
        self.assertIn("0001-net-tcp-backport-BBRv3-to-android14-5.15", picks)
        for arguments in picks:
            monthly = arguments.split()[0]
            self.assertTrue((BBRV3_PATCHES / f"{monthly}.patch").is_file(), monthly)


if __name__ == "__main__":
    unittest.main()
