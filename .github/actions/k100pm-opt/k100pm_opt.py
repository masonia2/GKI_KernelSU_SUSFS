#!/usr/bin/env python3
"""The logic behind the k100pm-opt composite action.

action.yml only orchestrates; everything that has to be right lives in this
file so scripts/tests/test_k100pm_orchestration.py can import and exercise it
directly (no network, no kernel tree needed).

Subcommands
    fragment   append the enabled Kconfig lines to wild_defconfig.fragment,
               through .github/scripts/append_fragment.py like every other
               fragment in this repo
    patches    apply the vendored patches from .github/patches/k100pm-opt/
    mtune      probe the build's own clang for -mtune=oryon-1 and, only if it
               really supports it, inject the flag into arch/arm64/Makefile

Every subcommand appends a section to the report file given with --report
(build-reports/k100pm-opt.txt, shipped with the BuildInfo artifact) and writes
its results to $GITHUB_OUTPUT when that variable is set.

What this never does: touch CONFIG_KASAN_HW_TAGS / CONFIG_INIT_ON_ALLOC_DEFAULT_ON,
the kernel version string, or the target ISA.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

# --------------------------------------------------------------------------- #
# Kconfig
# --------------------------------------------------------------------------- #
POWER_LINES = (
    "CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y",
    "CONFIG_SUSPEND_SKIP_SYNC=y",
)
TRIM_DEBUG_LINES = (
    "# CONFIG_PM_DEBUG is not set",
    "# CONFIG_PM_ADVANCED_DEBUG is not set",
    "# CONFIG_PM_SLEEP_DEBUG is not set",
)
TRIM_SCHED_DEBUG_LINES = (
    "# CONFIG_SCHEDSTATS is not set",
    "# CONFIG_SCHED_DEBUG is not set",
)
# Built in, but never the boot default: the companion module switches to it.
ADIOS_LINES = (
    "CONFIG_MQ_IOSCHED_ADIOS=y",
    "# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set",
)
# Reserved for the stock GKI base; no switch here may ever write them.
PROTECTED_SYMBOLS = (
    "CONFIG_KASAN_HW_TAGS",
    "CONFIG_INIT_ON_ALLOC_DEFAULT_ON",
)

KCONFIG_DECLARES = re.compile(r"^[ \t]*(?:menu)?config[ \t]+(?P<symbol>[A-Za-z0-9_]+)", re.M)

# --------------------------------------------------------------------------- #
# patches
# --------------------------------------------------------------------------- #
# [0-9][0-9][0-9][0-9]-*-ADIOS-*.patch (glob spelling from the plan)
ADIOS_PATCH_NAME = re.compile(r"[0-9]{4}-.*-ADIOS-.*\.patch")
ADIOS_SYMBOL = "MQ_IOSCHED_ADIOS"
ADIOS_DEFAULT_SYMBOL = "MQ_IOSCHED_DEFAULT_ADIOS"

# --------------------------------------------------------------------------- #
# -mtune
# --------------------------------------------------------------------------- #
MTUNE_CPU = "oryon-1"
MTUNE_FLAG = "-mtune=" + MTUNE_CPU
MTUNE_MARKER = "# k100pm-opt:"
ARM64_MAKEFILE = Path("common") / "arch" / "arm64" / "Makefile"
BUILD_CONSTANTS = Path("common") / "build.config.constants"
CLANG_VERSION_LINE = re.compile(r"""^[ \t]*CLANG_VERSION[ \t]*=[ \t]*["']?([A-Za-z0-9._-]+)""", re.M)
CLANG_HOST_DIR = Path("prebuilts") / "clang" / "host" / "linux-x86"

# A compile that succeeds is not proof: for a tune CPU it does not know, LLVM
# prints "'<cpu>' is not a recognized processor for this target (ignoring
# processor)" on stderr, exits 0 and schedules for generic. Any of these means
# the flag was not honoured.
MTUNE_BAD_DIAGNOSTICS = (
    "is not a recognized processor",
    "unknown target cpu",
    "unknown tune",
    "unused during compilation",
    "not supported",
    "error:",
    "invalid argument",
    "unknown argument",
)

PROBE_SOURCE = """/* k100pm-opt probe: a real function, so clang has to pick a scheduling model. */
int k100pm_mtune_probe(void)
{
    return 0;
}
"""


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def github_log(level: str, message: str) -> None:
    """One-line workflow command (::warning:: / ::error:: / ::notice::)."""
    print(f"::{level} title=k100pm-opt::{' '.join(str(message).split())}")


def emit(key: str, value) -> None:
    """Write key=value to $GITHUB_OUTPUT when running inside Actions."""
    output = os.environ.get("GITHUB_OUTPUT")
    if not output:
        return
    with open(output, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{key}={value}\n")


def write_report(path, title: str, lines: list) -> None:
    """Append a section to the report; a report that cannot be written is a warning."""
    if not path:
        return
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"# k100pm-opt: {title}\n")
            for line in lines:
                handle.write(f"{line}\n")
            handle.write("\n")
    except OSError as error:
        github_log("warning", f"could not append to the report {path}: {error}")


def run_command(command: list, cwd=None, stdin: str | None = None, timeout: int = 600):
    """Run a command and always return a CompletedProcess.

    A missing executable or a timeout comes back as a failed result instead of
    an exception, so no caller can turn "the optional tune flag" into a crash.
    """
    try:
        return subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            input=stdin,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"timed out after {timeout}s")
    except OSError as error:
        return subprocess.CompletedProcess(command, 127, "", f"{type(error).__name__}: {error}")


def load_append_fragment(script: Path):
    """append_fragment.py as a module, so the symbol view has one definition."""
    if not script.is_file():
        raise FileNotFoundError(f"append_fragment.py not found: {script}")
    spec = importlib.util.spec_from_file_location("k100pm_opt_append_fragment", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    # loading by path must not drop a __pycache__ next to the script
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


# --------------------------------------------------------------------------- #
# Kconfig fragment
# --------------------------------------------------------------------------- #
def plan_fragment_lines(power: bool, trim_debug: bool, trim_sched: bool, adios: bool) -> list:
    """The exact fragment lines for a switch combination, in a fixed order."""
    lines: list = []
    if power:
        lines += POWER_LINES
    if trim_debug:
        lines += TRIM_DEBUG_LINES
    if trim_sched:
        lines += TRIM_SCHED_DEBUG_LINES
    if adios:
        lines += ADIOS_LINES
    for line in lines:
        if any(line.lstrip("# ").startswith(symbol) for symbol in PROTECTED_SYMBOLS):
            raise ValueError(f"refusing to write a protected symbol: {line}")
    return lines


def write_fragment(dest: Path, lines: list, append_script: Path, label: str = "k100pm-opt") -> bool:
    """Append `lines` through append_fragment.py; returns whether `dest` changed.

    An empty plan leaves the file alone byte for byte.
    """
    if not lines:
        return False
    append_fragment = load_append_fragment(append_script)
    read_symbols = append_fragment.read_symbols
    before = read_symbols(str(dest))
    result = run_command(
        [sys.executable, str(append_script), "-", "--dest", str(dest), "--label", label],
        stdin="\n".join(lines) + "\n",
        timeout=120,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.returncode != 0:
        raise RuntimeError(f"{append_script.name} exited with {result.returncode}")
    after = read_symbols(str(dest))
    for symbol in PROTECTED_SYMBOLS:
        if before.get(symbol) != after.get(symbol):
            raise RuntimeError(f"{symbol} changed from {before.get(symbol)!r} to {after.get(symbol)!r}")
    return before != after


def cmd_fragment(args) -> int:
    lines = plan_fragment_lines(args.power, args.trim_debug, args.trim_sched_debug, args.adios)
    dest = Path(args.dest)
    try:
        changed = write_fragment(dest, lines, Path(args.append_script))
    except (OSError, RuntimeError) as error:
        github_log("error", f"could not append the k100pm-opt fragment to {dest}: {error}")
        return 1
    emit("changed", "true" if changed else "false")
    emit("lines", len(lines))
    summary = [
        f"fragment: {dest}",
        f"requested {len(lines)} line(s), fragment {'changed' if changed else 'unchanged'}",
    ]
    summary += [f"  {line}" for line in lines]
    for line in summary:
        print(line)
    write_report(args.report, "Kconfig fragment", summary)
    return 0


# --------------------------------------------------------------------------- #
# patches
# --------------------------------------------------------------------------- #
def is_adios_patch(name: str) -> bool:
    return ADIOS_PATCH_NAME.fullmatch(name) is not None


def select_patches(names: list) -> tuple:
    """(opt, adios): the *.patch files of each set, each sorted by file name."""
    patches = sorted(name for name in names if name.endswith(".patch"))
    opt = [name for name in patches if not is_adios_patch(name)]
    adios = [name for name in patches if is_adios_patch(name)]
    return opt, adios


def find_rejects(kernel_dir: Path) -> set:
    rejects = set()
    for dirpath, dirnames, filenames in os.walk(kernel_dir):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for name in filenames:
            if name.endswith(".rej"):
                rejects.add(Path(dirpath, name))
    return rejects


def apply_one(kernel_dir: Path, patch_file: Path) -> tuple:
    """Apply one patch with GNU patch; returns (status, output).

    status is "applied", "already" (the reverse dry-run succeeds, so the tree
    already carries it) or "failed".
    """
    base = ["patch", "-p1", "--forward", "--no-backup-if-mismatch", "-i", str(patch_file)]
    reverse = run_command(base + ["--dry-run", "-R"], cwd=kernel_dir)
    if reverse.returncode == 0:
        return "already", reverse.stdout + reverse.stderr
    result = run_command(base, cwd=kernel_dir)
    return ("applied" if result.returncode == 0 else "failed"), result.stdout + result.stderr


def kconfig_declares(kernel_dir: Path, symbol: str, subtree: str = "block") -> bool:
    root = kernel_dir / subtree
    if not root.is_dir():
        return False
    for path in sorted(root.rglob("Kconfig*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if any(m.group("symbol") == symbol for m in KCONFIG_DECLARES.finditer(text)):
            return True
    return False


def cmd_patches(args) -> int:
    patches_dir = Path(args.patches_dir)
    kernel_dir = Path(args.kernel_dir)
    summary: list = []

    def fail(message: str) -> int:
        github_log("error", message)
        summary.append(f"ERROR: {message}")
        write_report(args.report, "patches", summary)
        return 1

    if not patches_dir.is_dir():
        return fail(f"patch directory not found: {patches_dir}")
    opt, adios = select_patches([entry.name for entry in patches_dir.iterdir() if entry.is_file()])
    queue: list = []
    if args.opt:
        if not opt:
            return fail(f"use_opt_patches is on but {patches_dir} holds no *.patch outside the ADIOS set")
        queue += [("opt", name) for name in opt]
    if args.adios:
        if not adios:
            return fail(
                f"use_adios is on but no file in {patches_dir} matches [0-9][0-9][0-9][0-9]-*-ADIOS-*.patch"
            )
        queue += [("adios", name) for name in adios]

    before = find_rejects(kernel_dir)
    applied = already = failed = 0
    for kind, name in queue:
        status, output = apply_one(kernel_dir, patches_dir / name)
        sys.stdout.write(output)
        if status == "applied":
            applied += 1
            print(f"[+] applied {name}")
            summary.append(f"applied       {name} ({kind})")
        elif status == "already":
            already += 1
            print(f"[=] already present: {name}")
            summary.append(f"already there {name} ({kind})")
        else:
            failed += 1
            github_log("error", f"patch did not apply cleanly: {name}")
            summary.append(f"REJECTED      {name} ({kind})")
    new_rejects = sorted(find_rejects(kernel_dir) - before)
    for reject in new_rejects:
        summary.append(f"reject        {reject.relative_to(kernel_dir)}")

    adios_available = False
    if args.adios:
        if kconfig_declares(kernel_dir, ADIOS_SYMBOL):
            adios_available = True
        else:
            failed += 1
            github_log(
                "error",
                f"the ADIOS patch left no `config {ADIOS_SYMBOL}` under block/ - CONFIG_{ADIOS_SYMBOL}=y could not be honoured",
            )
            summary.append(f"ERROR: config {ADIOS_SYMBOL} is not declared under block/")
        summary.append(
            f"note: config {ADIOS_DEFAULT_SYMBOL} "
            + ("declared" if kconfig_declares(kernel_dir, ADIOS_DEFAULT_SYMBOL) else "not declared (absent = off)")
        )

    emit("applied", applied)
    emit("already_applied", already)
    emit("adios_available", "true" if adios_available else "false")
    emit("rej_count", len(new_rejects))
    summary.insert(0, f"{applied} applied, {already} already there, {failed} failed, {len(new_rejects)} reject file(s)")
    for line in summary:
        print(f"k100pm-opt: {line}")
    write_report(args.report, "patches", summary)

    if failed or new_rejects:
        github_log(
            "error",
            f"{failed} k100pm-opt patch(es) failed, {len(new_rejects)} reject file(s) - "
            "the tree keeps them for build.yml's scan-patch-rejects step",
        )
        return 1
    return 0


# --------------------------------------------------------------------------- #
# -mtune
# --------------------------------------------------------------------------- #
@dataclasses.dataclass(frozen=True)
class ProbeResult:
    supported: bool
    reason: str
    detail: str = ""


def _clang_command(clang) -> list:
    if isinstance(clang, str):
        return shlex.split(clang)
    return [str(part) for part in clang]


def probe_mtune(clang, workdir: Path, cpu: str = MTUNE_CPU) -> ProbeResult:
    """Ask the real compiler, in two ways, whether `-mtune=<cpu>` is honoured.

    1. `-mcpu=help` lists every CPU the target knows; <cpu> must be one of them.
    2. A tiny C file is compiled with -mtune=<cpu>: the compile must succeed,
       produce an object, and print nothing that says the flag was ignored.
    """
    command = _clang_command(clang)
    target = ["--target=aarch64-linux-gnu"]
    unavailable = (124, 127)  # timeout, executable not found - see run_command
    listing = run_command(
        command + target + ["-mcpu=help", "-c", "-x", "c", os.devnull, "-o", os.devnull],
        cwd=workdir,
        timeout=120,
    )
    if listing.returncode in unavailable:
        return ProbeResult(False, "clang-unavailable", (listing.stdout + listing.stderr).strip())
    words = set(re.split(r"[\s,]+", (listing.stdout + listing.stderr).lower()))
    if listing.returncode == 0 and "generic" in words:
        if cpu not in words:
            return ProbeResult(False, "cpu-not-listed", f"-mcpu=help does not list {cpu}")

    source = workdir / "k100pm_mtune_probe.c"
    obj = workdir / "k100pm_mtune_probe.o"
    source.write_text(PROBE_SOURCE, encoding="utf-8", newline="\n")
    compiled = run_command(
        command + target + [f"-mtune={cpu}", "-c", source.name, "-o", obj.name],
        cwd=workdir,
        timeout=300,
    )
    output = compiled.stdout + compiled.stderr
    if compiled.returncode in unavailable:
        return ProbeResult(False, "clang-unavailable", output.strip())
    if compiled.returncode != 0:
        return ProbeResult(False, "compile-failed", output.strip())
    lowered = output.lower()
    ignored = [marker for marker in MTUNE_BAD_DIAGNOSTICS if marker in lowered]
    if ignored:
        return ProbeResult(False, "flag-ignored", f"{ignored[0]}: {output.strip()}")
    if not obj.is_file() or obj.stat().st_size == 0:
        return ProbeResult(False, "no-object", output.strip())
    return ProbeResult(True, "supported", output.strip())


def read_clang_version(constants: Path) -> str:
    try:
        text = constants.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = CLANG_VERSION_LINE.search(text)
    return match.group(1) if match else ""


def resolve_build_clang(kernel_root: Path) -> tuple:
    """The clang the kernel build uses: prebuilts/.../clang-<CLANG_VERSION>/bin/clang.

    Returns (path or None, version or "unknown"). Falls back to the only
    clang-* directory when build.config.constants is missing; if that is
    ambiguous the flag is not injected.
    """
    version = read_clang_version(kernel_root / BUILD_CONSTANTS)
    host = kernel_root / CLANG_HOST_DIR
    if version:
        candidate = host / f"clang-{version}" / "bin" / "clang"
        if candidate.is_file():
            return candidate, version
    found = sorted(path for path in host.glob("clang-*/bin/clang") if path.is_file())
    if len(found) == 1:
        return found[0], found[0].parent.parent.name.removeprefix("clang-")
    return None, version or "unknown"


def mtune_makefile_block() -> str:
    return (
        "\n"
        "# k100pm-opt: tune instruction scheduling for the Qualcomm Oryon cores this\n"
        "# kernel ships on. The build's own clang was probed for the flag before this\n"
        "# block was added; only scheduling is affected, the architecture level and\n"
        "# the instruction set are left alone.\n"
        f"KBUILD_CFLAGS += {MTUNE_FLAG}\n"
    )


def inject_mtune(text: str) -> tuple:
    """Append the -mtune block once; returns (new text, changed)."""
    if MTUNE_FLAG in text:
        return text, False
    newline = "\r\n" if "\r\n" in text else "\n"
    if not text.endswith(("\n", "\r")):
        text += newline
    return text + mtune_makefile_block().replace("\n", newline), True


def cmd_mtune(args) -> int:
    kernel_root = Path(args.kernel_root).resolve()
    makefile = kernel_root / ARM64_MAKEFILE
    summary: list = []

    def finish(applied: bool, reason: str) -> int:
        emit("applied", "true" if applied else "false")
        emit("reason", reason)
        summary.insert(0, f"-mtune flag: {'INJECTED' if applied else 'not injected'} ({reason})")
        for line in summary:
            print(f"k100pm-opt: {line}")
        write_report(args.report, "-mtune", summary)
        return 0

    text = ""
    if makefile.is_file():
        text = makefile.read_bytes().decode("utf-8", errors="surrogateescape")
    if MTUNE_FLAG in text:
        print(f"k100pm-opt: {MTUNE_FLAG} is already in {ARM64_MAKEFILE}")
        summary.append(f"{ARM64_MAKEFILE} already carries {MTUNE_FLAG}")
        return finish(True, "already-injected")

    if args.clang:
        clang = args.clang
        version = "explicit"
    else:
        clang_path, version = resolve_build_clang(kernel_root)
        if clang_path is None:
            github_log(
                "warning",
                f"use_oryon_tune is on but the build clang was not found under {CLANG_HOST_DIR} "
                f"(CLANG_VERSION={version}) - skipping {MTUNE_FLAG}, the build continues unchanged",
            )
            summary.append(f"build clang not found (CLANG_VERSION={version})")
            return finish(False, "clang-not-found")
        clang = [str(clang_path)]

    banner = run_command(_clang_command(clang) + ["--version"])
    version_line = (banner.stdout + banner.stderr).strip().splitlines()
    version_line = version_line[0] if version_line else ""
    summary.append(f"clang: {' '.join(_clang_command(clang))}")
    if version_line:
        summary.append(f"clang version: {version_line}")
        print(f"k100pm-opt: probing {version_line}")

    with tempfile.TemporaryDirectory(prefix="k100pm-opt-mtune-") as scratch:
        result = probe_mtune(clang, Path(scratch))
    summary.append(f"probe: {result.reason}" + (f" - {result.detail}" if result.detail else ""))
    if not result.supported:
        github_log(
            "warning",
            f"the build clang does not honour {MTUNE_FLAG} ({result.reason}) - skipping it, "
            "the build continues with the stock scheduling model",
        )
        return finish(False, "unsupported")

    if not makefile.is_file():
        github_log("error", f"{makefile} not found - cannot inject {MTUNE_FLAG}")
        summary.append(f"ERROR: {makefile} not found")
        write_report(args.report, "-mtune", summary)
        return 1
    new_text, _ = inject_mtune(text)
    makefile.write_bytes(new_text.encode("utf-8", errors="surrogateescape"))
    print(f"k100pm-opt: injected {MTUNE_FLAG} into {ARM64_MAKEFILE} (scheduling only)")
    summary.append(f"injected into {ARM64_MAKEFILE}")
    return finish(True, "injected")


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    fragment = commands.add_parser("fragment", help="append Kconfig lines through append_fragment.py")
    fragment.add_argument("--dest", required=True, help="the shared wild_defconfig.fragment")
    fragment.add_argument("--append-script", required=True, help="path to append_fragment.py")
    fragment.add_argument("--report", default=None, help="file to append a report section to")
    fragment.add_argument("--power", action="store_true", help="workqueue power-efficient + suspend skip sync")
    fragment.add_argument("--trim-debug", action="store_true", help="PM_DEBUG / PM_ADVANCED_DEBUG / PM_SLEEP_DEBUG off")
    fragment.add_argument("--trim-sched-debug", action="store_true", help="SCHEDSTATS / SCHED_DEBUG off")
    fragment.add_argument("--adios", action="store_true", help="CONFIG_MQ_IOSCHED_ADIOS=y, not the boot default")
    fragment.set_defaults(handler=cmd_fragment)

    patches = commands.add_parser("patches", help="apply the vendored k100pm-opt patches")
    patches.add_argument("--patches-dir", required=True, help=".github/patches/k100pm-opt")
    patches.add_argument("--kernel-dir", required=True, help="the kernel checkout (kernel/common)")
    patches.add_argument("--report", default=None, help="file to append a report section to")
    patches.add_argument("--opt", action="store_true", help="apply every *.patch except the ADIOS patch")
    patches.add_argument("--adios", action="store_true", help="apply only [0-9][0-9][0-9][0-9]-*-ADIOS-*.patch")
    patches.set_defaults(handler=cmd_patches)

    mtune = commands.add_parser("mtune", help="probe clang for -mtune=oryon-1 and inject it")
    mtune.add_argument("--kernel-root", required=True, help="the kernel workspace (holds common/ and prebuilts/)")
    mtune.add_argument("--report", default=None, help="file to append a report section to")
    mtune.add_argument(
        "--clang",
        action="append",
        help="override the compiler command (repeat once per word); default: the tree's prebuilt clang",
    )
    mtune.set_defaults(handler=cmd_mtune)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "mtune":
        # The tune flag is an optional optimisation. Nothing about probing it
        # or writing it into the tree may ever fail the kernel build, so an
        # unexpected error here degrades to "not injected", loudly.
        try:
            return args.handler(args)
        except Exception as error:  # noqa: BLE001 - deliberate last resort
            github_log(
                "warning",
                f"use_oryon_tune could not be applied ({type(error).__name__}: {error}) - "
                f"the build continues without {MTUNE_FLAG}",
            )
            emit("applied", "false")
            emit("reason", "probe-error")
            return 0
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
