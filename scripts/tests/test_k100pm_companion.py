#!/usr/bin/env python3
"""K100PM-Opt-Companion 伴侣模块与打包脚本的本地单元测试。

运行方式（任一）：
    python scripts/tests/test_k100pm_companion.py
    python -m unittest discover -s scripts/tests -p "test_k100pm_companion.py" -v

不依赖网络。模块脚本通过 K100PM_TEST_ROOT（假根目录）在真实解释器里执行：
一次性调优用 K100PM_NO_BACKGROUND=1 关掉后台任务；需要观察后台循环的用例
用 PATH 前置的假 sleep 把等待压缩到几十毫秒，并在断言后让循环自行退出。
"""

import gzip
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MODULE_DIR = REPO_ROOT / "companion" / "k100pm-opt-companion"
BUILD_SCRIPT = REPO_ROOT / "companion" / "build-companion-zip.sh"
VALIDATE_SHELL = REPO_ROOT / ".github" / "scripts" / "validate_shell.py"

# 解释器一律按绝对路径调用：Windows 上直接写 "bash" 会先命中 System32 里的
# WSL bash，而不是 Git Bash。
BASH = shutil.which("bash")
SH = shutil.which("sh")
# 严格 POSIX 的解释器（比 Git Bash 的 sh 更接近 KernelSU 的 busybox ash），有就一并跑
DASH = shutil.which("dash")
RUNTIME_SHELLS = [shell for shell in (SH, DASH) if shell]

# ZIP 根目录的条目集合（模块目录里只允许出现这些文件）
RELEASE_FILES = (
    "module.prop",
    "config.conf",
    "post-fs-data.sh",
    "service.sh",
    "uninstall.sh",
    "webui.sh",
    "webroot/index.html",
    "README.md",
)
RELEASE_SH = ("post-fs-data.sh", "service.sh", "uninstall.sh", "webui.sh")
PAGE = MODULE_DIR / "webroot" / "index.html"

# 方案第四节规定的默认值（独立于实现的"已知正确值"）
SPEC_DEFAULTS = {
    "ENABLE_NET": "1",
    "ENABLE_VM": "1",
    "ENABLE_ZRAM_RECOMP": "1",
    "MGLRU_MIN_TTL_MS": "0",
    "QDISC_WATCH_SEC": "60",
    "ENABLE_ADIOS": "1",
    "WQ_POWER_EFFICIENT": "1",
    "SYNC_ON_SUSPEND": "0",
}

# 严格 POSIX 的解释器（比 Git Bash 的 sh 更接近 KernelSU 的 busybox ash），有就一并跑
STRICT_SH = DASH


def sh_path(path):
    """把本机路径转成 Git Bash / MSYS 可用的 POSIX 形式（非 Windows 原样返回）。"""
    text = str(path)
    if os.name != "nt":
        return text
    drive, rest = os.path.splitdrive(text)
    if not drive:
        return text.replace("\\", "/")
    return "/" + drive[0].lower() + rest.replace("\\", "/")


def parse_kv(text):
    """解析 KEY=VALUE 行（跳过注释与空行）。"""
    result = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


class ValidateShellGateTest(unittest.TestCase):
    """validate_shell.py 必须能在当前平台检查到仓库里的每一个 .sh，且全部通过。"""

    def test_checks_every_shell_script_without_path_errors(self):
        result = subprocess.run(
            [sys.executable, str(VALIDATE_SHELL)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=300,
        )
        self.assertNotIn("No such file or directory", result.stdout)
        on_disk = [
            path for path in REPO_ROOT.rglob("*.sh") if ".git" not in path.parts
        ]
        self.assertRegex(
            result.stdout, rf"Checked {len(on_disk)} shell script\(s\)\."
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class FileLevelTest(unittest.TestCase):
    """模块目录与打包脚本的静态契约。"""

    def test_release_files_exist(self):
        for name in RELEASE_FILES:
            self.assertTrue((MODULE_DIR / name).is_file(), f"缺少 {name}")
        self.assertTrue(BUILD_SCRIPT.is_file(), "缺少打包脚本")

    def test_all_text_files_are_lf(self):
        files = sorted(path for path in MODULE_DIR.rglob("*") if path.is_file())
        self.assertEqual(
            sorted(path.relative_to(MODULE_DIR).as_posix() for path in files),
            sorted(RELEASE_FILES),
            "模块目录里出现了非发布文件",
        )
        files.append(BUILD_SCRIPT)
        for path in files:
            data = path.read_bytes()
            self.assertNotIn(b"\r", data, f"{path} 含有 CR（必须是纯 LF）")

    def test_shell_scripts_pass_bash_n(self):
        for name in RELEASE_SH:
            checked = subprocess.run(
                [BASH, "-n", sh_path(MODULE_DIR / name)], capture_output=True, text=True
            )
            self.assertEqual(checked.returncode, 0, f"{name}: {checked.stderr}")
        checked = subprocess.run(
            [BASH, "-n", sh_path(BUILD_SCRIPT)], capture_output=True, text=True
        )
        self.assertEqual(
            checked.returncode, 0, f"build-companion-zip.sh: {checked.stderr}"
        )

    @unittest.skipUnless(STRICT_SH, "本机没有 dash")
    def test_shell_scripts_pass_strict_posix_parser(self):
        for name in RELEASE_SH:
            checked = subprocess.run(
                [STRICT_SH, "-n", sh_path(MODULE_DIR / name)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(checked.returncode, 0, f"{name}: {checked.stderr}")

    def test_module_prop_contract(self):
        props = parse_kv((MODULE_DIR / "module.prop").read_text(encoding="utf-8"))
        self.assertEqual(props["id"], "k100pm_opt_companion")
        self.assertRegex(props["id"], r"^[a-zA-Z][a-zA-Z0-9._-]+$")
        self.assertEqual(props["name"], "K100PM-Opt-Companion")
        self.assertEqual(props["version"], "1.0.0")
        self.assertEqual(props["versionCode"], "10000")
        self.assertTrue(props["versionCode"].isdigit())
        for key in ("author", "description"):
            self.assertTrue(props.get(key), f"module.prop 缺少 {key}")
        self.assertIn("运行时", props["description"])
        self.assertIn("停用", props["description"])
        for key in ("id", "name", "version", "versionCode", "author", "description"):
            self.assertNotIn("\n", props[key], f"module.prop 的 {key} 必须是单行")

    def test_config_defaults_match_spec(self):
        config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
        for key, expected in SPEC_DEFAULTS.items():
            self.assertEqual(config.get(key), expected, f"config.conf 的 {key} 默认值不对")

    def test_config_documents_every_option_used_by_scripts(self):
        config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
        used = set()
        for name in RELEASE_SH:
            source = (MODULE_DIR / name).read_text(encoding="utf-8")
            used.update(re.findall(r"\b(ENABLE_[A-Z_]+|ZRAM_[A-Z_]+|QDISC_[A-Z_]+|MGLRU_[A-Z_]+)\b", source))
        missing = sorted(key for key in used if key not in config)
        self.assertEqual(missing, [], "脚本里用到的开关没有在 config.conf 里给出默认值和注释")
        lines = (MODULE_DIR / "config.conf").read_text(encoding="utf-8").splitlines()
        for key, value in config.items():
            index = next(i for i, line in enumerate(lines) if line.startswith(key + "="))
            self.assertTrue(any(line.lstrip().startswith("#") for line in lines[max(0, index - 12):index]), f"{key} 上方缺少中文注释说明")


# ---------------------------------------------------------------------------
# 行为测试：在假根目录（K100PM_TEST_ROOT）里真实执行模块脚本
# ---------------------------------------------------------------------------

N_TCP_AVAIL = "/proc/sys/net/ipv4/tcp_available_congestion_control"
N_TCP_CC = "/proc/sys/net/ipv4/tcp_congestion_control"
N_TCP_SSAI = "/proc/sys/net/ipv4/tcp_slow_start_after_idle"
N_TCP_LOWWAT = "/proc/sys/net/ipv4/tcp_notsent_lowat"
N_WB_FACTOR = "/proc/sys/vm/watermark_boost_factor"
N_VFS_PRESSURE = "/proc/sys/vm/vfs_cache_pressure"
N_PAGE_CLUSTER = "/proc/sys/vm/page-cluster"
N_LRU_MIN_TTL = "/sys/kernel/mm/lru_gen/min_ttl_ms"
N_WQ_POWER = "/sys/module/workqueue/parameters/power_efficient"
N_SYNC = "/sys/power/sync_on_suspend"
N_ZRAM_COMP_ALGO = "/sys/block/zram0/comp_algorithm"
N_ZRAM_RECOMP_ALGO = "/sys/block/zram0/recomp_algorithm"
N_ZRAM_RECOMPRESS = "/sys/block/zram0/recompress"
N_ZRAM_IDLE = "/sys/block/zram0/idle"
N_ZRAM_INITSTATE = "/sys/block/zram0/initstate"
N_RUNID = "/dev/.k100pm_opt_companion_runid"
N_CONFIG_GZ = "/proc/config.gz"
ACTIME_ON = gzip.compress(
    b"# Linux/arm64 6.12.69 Kernel Configuration\nCONFIG_ZRAM=m\n"
    b"CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y\n",
    mtime=0,
)

# PATH 前置的桩：只做最小行为，并把每次调用记到 K100PM_TEST_STUB_LOG
STUB_TC = r"""#!/bin/sh
echo "tc $*" >> "$K100PM_TEST_STUB_LOG"
[ "$1" = qdisc ] || exit 0
case "$2" in
  show)
    if [ "${5:-}" = "root" ]; then
      echo 'What is "root"? Try "tc qdisc help".' >&2
      exit 255
    fi
    kind=$(grep "^$4=" "$K100PM_TEST_TC_STATE" 2>/dev/null | cut -d= -f2)
    echo "qdisc ${kind:-noqueue} 8001: root refcnt 2"
    echo "qdisc pfifo_fast 0: parent :1 bands 3"
    echo "qdisc clsact ffff: parent ffff:fff1"
    ;;
  replace)
    case " ${K100PM_TEST_TC_FAIL_IF:-} " in *" $4 "*) exit 1;; esac
    grep -v "^$4=" "$K100PM_TEST_TC_STATE" 2>/dev/null > "$K100PM_TEST_TC_STATE.tmp"
    echo "$4=$7" >> "$K100PM_TEST_TC_STATE.tmp"
    mv "$K100PM_TEST_TC_STATE.tmp" "$K100PM_TEST_TC_STATE"
    ;;
esac
exit 0
"""
STUB_GETPROP = r"""#!/bin/sh
echo "getprop $*" >> "$K100PM_TEST_STUB_LOG"
grep "^$1=" "$K100PM_TEST_PROPS" 2>/dev/null | head -n 1 | cut -d= -f2-
exit 0
"""
STUB_PIDOF = r"""#!/bin/sh
echo "pidof $*" >> "$K100PM_TEST_STUB_LOG"
if [ -n "${K100PM_TEST_MMD_PID:-}" ]; then echo "$K100PM_TEST_MMD_PID"; exit 0; fi
exit 1
"""
# sleep 桩：真睡一小会儿避免空转，并记录请求的秒数；
# 被调用次数失控时停用模块目录，保证循环一定会退出（测试兜底）。
STUB_SLEEP = r"""#!/bin/sh
echo "sleep $*" >> "$K100PM_TEST_STUB_LOG"
calls=$(wc -l < "$K100PM_TEST_STUB_LOG")
if [ "$calls" -gt 2000 ]; then : > "$K100PM_TEST_MODULE_DIR/disable"; exit 1; fi
exec "@REAL_SLEEP@" 0.02
"""
STUBS = {
    "tc": STUB_TC,
    "getprop": STUB_GETPROP,
    "pidof": STUB_PIDOF,
    "sleep": STUB_SLEEP.replace(
        "@REAL_SLEEP@", sh_path(shutil.which("sleep") or "/bin/sleep")
    ),
}


class Sandbox:
    """把模块目录复制到临时目录，并提供假根目录与 PATH 桩。"""

    def __init__(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="k100pm-companion-"))
        self.module = self.tmp / "module"
        shutil.copytree(MODULE_DIR, self.module)
        self.root = self.tmp / "root"
        self.bin = self.tmp / "bin"
        self.root.mkdir()
        self.bin.mkdir()
        self.stub_log = self.tmp / "stub.log"
        self.props = self.tmp / "props.txt"
        self.tc_state = self.tmp / "tc-state.txt"
        self._handles = []
        for name, text in STUBS.items():
            self.install_stub(name, text)

    def cleanup(self):
        for handle in self._handles:
            handle.close()
        # 后台子进程可能还握着输出文件：Windows 上要等它退出后才能删
        for _ in range(40):
            shutil.rmtree(self.tmp, ignore_errors=True)
            if not self.tmp.exists():
                break
            time.sleep(0.25)

    def install_stub(self, name, text):
        target = self.bin / name
        target.write_bytes(text.encode("utf-8"))
        os.chmod(target, 0o755)

    def remove_stub(self, name):
        (self.bin / name).unlink(missing_ok=True)

    def node(self, rel, value=""):
        """在假根目录里放一个节点（带换行，模拟 sysfs）。"""
        self.node_bytes(rel, (value + "\n").encode("utf-8"))

    def node_bytes(self, rel, data):
        target = self.root / rel.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def value(self, rel):
        target = self.root / rel.lstrip("/")
        if not target.is_file():
            return None
        return target.read_bytes().decode("utf-8").rstrip("\n")

    def files(self):
        return sorted(
            str(path.relative_to(self.root)).replace(os.sep, "/")
            for path in self.root.rglob("*")
            if path.is_file()
        )

    def set_config(self, **values):
        """改写模块副本里的 config.conf（保持 LF）。"""
        path = self.module / "config.conf"
        lines = []
        for line in path.read_text(encoding="utf-8").splitlines():
            key = line.split("=", 1)[0] if "=" in line and not line.startswith("#") else None
            lines.append(f"{key}={values.pop(key)}" if key in values else line)
        assert not values, f"config.conf 里没有这些键: {sorted(values)}"
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))

    def set_prop(self, name, value):
        with self.props.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{name}={value}\n")

    def set_qdisc(self, iface, kind):
        with self.tc_state.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{iface}={kind}\n")

    def stub_calls(self):
        if not self.stub_log.is_file():
            return []
        return self.stub_log.read_text(encoding="utf-8").splitlines()

    def env(self, **overrides):
        env = dict(os.environ)
        env.update(
            K100PM_TEST_ROOT=sh_path(self.root),
            K100PM_NO_BACKGROUND="1",
            K100PM_TEST_STUB_LOG=sh_path(self.stub_log),
            K100PM_TEST_PROPS=sh_path(self.props),
            K100PM_TEST_TC_STATE=sh_path(self.tc_state),
            K100PM_TEST_MODULE_DIR=sh_path(self.module),
            PATH=os.pathsep.join([str(self.bin), os.environ.get("PATH", "")]),
        )
        env.pop("K100PM_TEST_MMD_PID", None)
        for key, value in overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        return env

    def run(self, script, shell=SH, timeout=120, args=(), **overrides):
        return subprocess.run(
            [shell, sh_path(self.module / script)] + [str(arg) for arg in args],
            cwd=str(self.tmp),
            env=self.env(**overrides),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )

    # ---- 后台任务相关：启动后在后台真实循环，测试结束时让它自行退出 ----
    def mkdir(self, rel):
        (self.root / rel.lstrip("/")).mkdir(parents=True, exist_ok=True)

    def iface(self, name):
        self.mkdir(f"/sys/class/net/{name}")

    def start(self, script="service.sh", shell=SH, **overrides):
        """启动脚本但不等待：脚本的输出写到文件，后台子进程也写进去。"""
        handle = open(self.tmp / "script.out", "w", encoding="utf-8", newline="\n")
        self._handles.append(handle)
        return subprocess.Popen(
            [shell, sh_path(self.module / script)],
            cwd=str(self.tmp),
            env=self.env(**overrides),
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
        )

    def output(self):
        path = self.tmp / "script.out"
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def wait_until(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return bool(predicate())

    def disable_module(self):
        (self.module / "disable").touch()

    def count_calls(self, prefix):
        return sum(1 for call in self.stub_calls() if call.startswith(prefix))

    def wait_quiet(self, timeout=20):
        """等待后台任务停止活动：桩的调用计数在一段时间内不再增长。"""
        baseline = [None]

        def quiet():
            now = len(self.stub_calls())
            stopped = baseline[0] is not None and now == baseline[0]
            baseline[0] = now
            time.sleep(0.4)
            return stopped

        return self.wait_until(quiet, timeout)

    def stop_background(self):
        if (self.module / "disable").exists():
            return
        self.disable_module()
        self.wait_quiet(timeout=10)


class SandboxTestCase(unittest.TestCase):
    def setUp(self):
        self.sbx = Sandbox()
        self.addCleanup(self.sbx.cleanup)

    def assert_ok(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc


class ScriptHygieneTest(SandboxTestCase):
    def test_missing_nodes_write_nothing_and_exit_zero(self):
        for script in ("post-fs-data.sh", "service.sh"):
            for shell in RUNTIME_SHELLS:
                with self.subTest(script=script, shell=shell):
                    self.assert_ok(self.sbx.run(script, shell))
                    self.assertEqual(self.sbx.files(), [])

    def test_scripts_stay_ash_compatible(self):
        for name in RELEASE_SH:
            lines = (MODULE_DIR / name).read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "#!/system/bin/sh", f"{name} 的 shebang 不对")
            for line in lines:
                self.assertNotIn("[[", line, f"{name}: 不许用 [[ ]]")
                self.assertNotIn("<<<", line, f"{name}: 不许用 here-string")
                self.assertNotRegex(line, r"\$\{\w+//", f"{name}: 不许用 ${{var//}}")
                self.assertNotIn("local -n", line, f"{name}: 不许用 local -n")
                self.assertNotRegex(line, r"^\s*set -[a-z]*e", f"{name}: 不许 set -e")

    def test_every_node_path_goes_through_test_root_prefix(self):
        # 允许两种写法：行内 "$R/路径"，或把路径交给会自己加前缀的辅助函数
        raw_node = re.compile(
            r"(?<![A-Za-z0-9_${}])/(?:proc/sys|sys)/|(?<![A-Za-z0-9_${}])/dev/(?!null)"
        )
        helper_arg = re.compile(r"\b(?:read_node|has_node|write_node|ensure_node)\s+\"?$")
        for name in RELEASE_SH:
            for number, line in enumerate(
                (MODULE_DIR / name).read_text(encoding="utf-8").splitlines(), 1
            ):
                code = "" if line.lstrip().startswith("#") else line.split(" #", 1)[0]
                code = code.replace('"$R"', "$R")
                for match in raw_node.finditer(code):
                    self.assertTrue(
                        helper_arg.search(code, 0, match.start()),
                        f"{name}:{number}: 节点路径必须写成 \"$R/...\" 或交给节点读写函数，"
                        "否则测试接缝失效",
                    )


class PostFsDataNetTest(SandboxTestCase):
    def seed_tcp_nodes(self):
        self.sbx.node(N_TCP_AVAIL, "reno cubic bbr")
        self.sbx.node(N_TCP_CC, "cubic")
        self.sbx.node(N_TCP_SSAI, "1")
        self.sbx.node(N_TCP_LOWWAT, "-1")

    def test_applies_tcp_sysctls_when_bbr_is_available(self):
        self.seed_tcp_nodes()
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                self.assert_ok(self.sbx.run("post-fs-data.sh", shell))
                self.assertEqual(self.sbx.value(N_TCP_CC), "bbr")
                self.assertEqual(self.sbx.value(N_TCP_SSAI), "0")
                self.assertEqual(self.sbx.value(N_TCP_LOWWAT), "131072")

    def test_never_forces_bbr_when_kernel_lacks_it(self):
        self.seed_tcp_nodes()
        self.sbx.node(N_TCP_AVAIL, "reno cubic")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_TCP_CC), "cubic")
        self.assertEqual(self.sbx.value(N_TCP_SSAI), "0")

    def test_enable_net_zero_touches_no_network_node(self):
        self.seed_tcp_nodes()
        self.sbx.set_config(ENABLE_NET="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_TCP_CC), "cubic")
        self.assertEqual(self.sbx.value(N_TCP_SSAI), "1")
        self.assertEqual(self.sbx.value(N_TCP_LOWWAT), "-1")


class PostFsDataVmPowerTest(SandboxTestCase):
    def seed(self):
        self.sbx.node(N_WB_FACTOR, "15000")
        self.sbx.node(N_VFS_PRESSURE, "100")
        self.sbx.node(N_PAGE_CLUSTER, "3")
        self.sbx.node(N_LRU_MIN_TTL, "0")
        self.sbx.node(N_WQ_POWER, "0")
        self.sbx.node(N_SYNC, "1")

    def test_applies_vm_sysctls_and_mglru(self):
        self.seed()
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                self.assert_ok(self.sbx.run("post-fs-data.sh", shell))
                self.assertEqual(self.sbx.value(N_WB_FACTOR), "0")
                self.assertEqual(self.sbx.value(N_VFS_PRESSURE), "50")
                self.assertEqual(self.sbx.value(N_PAGE_CLUSTER), "0")
                self.assertEqual(self.sbx.value(N_LRU_MIN_TTL), "0")

    def test_applies_runtime_power_switches(self):
        self.seed()
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_WQ_POWER), "1")
        self.assertEqual(self.sbx.value(N_SYNC), "0")

    def test_power_switches_follow_config_in_both_directions(self):
        self.seed()
        self.sbx.node(N_WQ_POWER, "1")
        self.sbx.node(N_SYNC, "0")
        self.sbx.set_config(WQ_POWER_EFFICIENT="0", SYNC_ON_SUSPEND="1")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_WQ_POWER), "0")
        self.assertEqual(self.sbx.value(N_SYNC), "1")

    def test_mglru_ttl_follows_config(self):
        self.seed()
        self.sbx.set_config(MGLRU_MIN_TTL_MS="2000")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_LRU_MIN_TTL), "2000")

    def test_enable_vm_zero_touches_no_vm_node(self):
        self.seed()
        self.sbx.set_config(ENABLE_VM="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_WB_FACTOR), "15000")
        self.assertEqual(self.sbx.value(N_VFS_PRESSURE), "100")
        self.assertEqual(self.sbx.value(N_PAGE_CLUSTER), "3")

    def test_second_run_rewrites_nothing_already_correct(self):
        self.seed()
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        second = self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertNotIn("已写入", second.stdout, "值已正确时不应重复写")


class PostFsDataZramTest(SandboxTestCase):
    """zram 段：登记二段重压缩算法，遇到不满足条件时安静跳过。"""

    STOCK_COMP = "[lzo-rle] lz4 zstd"

    def seed(self, recomp_algo="", initstate="0", comp_algo=STOCK_COMP):
        self.sbx.node(N_ZRAM_COMP_ALGO, comp_algo)
        self.sbx.node(N_ZRAM_RECOMP_ALGO, recomp_algo)
        self.sbx.node(N_ZRAM_RECOMPRESS, "")
        self.sbx.node(N_ZRAM_IDLE, "")
        self.sbx.node(N_ZRAM_INITSTATE, initstate)

    def assert_zram_untouched(self, comp_algo=STOCK_COMP):
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "")
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), comp_algo)
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMPRESS), "")
        self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "")

    def test_registers_secondary_algorithm_before_zram_is_initialized(self):
        self.seed()
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                proc = self.assert_ok(self.sbx.run("post-fs-data.sh", shell))
                self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=zstd")
                self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), self.STOCK_COMP)
                self.assertEqual(self.sbx.value(N_ZRAM_RECOMPRESS), "")
                self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "")
                self.assertIn("zstd", proc.stdout)

    def test_uses_configured_secondary_algorithm(self):
        self.seed()
        self.sbx.set_config(ZRAM_RECOMP_ALGO="lz4")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=lz4")

    def test_does_not_rewrite_when_already_configured(self):
        self.seed(recomp_algo="#1: lzo-rle [zstd]")
        proc = self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "#1: lzo-rle [zstd]")
        self.assertNotIn("已写入", proc.stdout)

    def test_skips_when_kernel_lacks_recompression_nodes(self):
        self.sbx.node(N_ZRAM_COMP_ALGO, self.STOCK_COMP)
        proc = self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), self.STOCK_COMP)
        self.assertIn("跳过", proc.stdout)

    def test_skips_when_zstd_is_not_a_candidate(self):
        self.seed(comp_algo="[lzo-rle] lz4")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assert_zram_untouched(comp_algo="[lzo-rle] lz4")

    def test_skips_when_zram0_is_already_initialized(self):
        self.seed(initstate="1")
        proc = self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assert_zram_untouched()
        self.assertIn("已初始化", proc.stdout)

    def test_skips_whole_section_when_mmd_owns_zram(self):
        signals = (
            ("props", "mmd.zram.enabled=true"),
            ("props", "init.svc.mmd=running"),
            ("props", "init.svc.vendor.mmd=running"),
            ("pidof", "mmd"),
        )
        for kind, signal in signals:
            with self.subTest(signal=signal):
                sbx = self.sbx
                self.seed(initstate="0")
                if kind == "props":
                    name, value = signal.split("=", 1)
                    sbx.set_prop(name, value)
                    proc = sbx.run("post-fs-data.sh")
                else:
                    proc = sbx.run("post-fs-data.sh", K100PM_TEST_MMD_PID="4242")
                self.assert_ok(proc)
                self.assert_zram_untouched()
                self.assertIn("mmd", proc.stdout)
                sbx.node(N_ZRAM_RECOMP_ALGO, "")
                sbx.props.unlink()
                sbx.props.touch()
        # set_config(ZRAM_MAIN_ALGO=...) 也不得在 mmd 托管时写主算法
        self.sbx.set_config(ZRAM_MAIN_ALGO="lz4")
        self.sbx.set_prop("mmd.zram.enabled", "true")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assert_zram_untouched()

    def test_mmd_check_can_be_bypassed_explicitly(self):
        self.seed()
        self.sbx.set_prop("mmd.zram.enabled", "true")
        self.sbx.set_config(ZRAM_MMD_CHECK="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=zstd")

    def test_main_algo_defaults_to_keeping_system_setting(self):
        self.seed()
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), self.STOCK_COMP)

    def test_main_algo_follows_config(self):
        self.seed()
        self.sbx.set_config(ZRAM_MAIN_ALGO="lz4")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), "lz4")

    def test_main_algo_rejected_when_unknown_or_initialized(self):
        self.seed()
        self.sbx.set_config(ZRAM_MAIN_ALGO="bogus")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), self.STOCK_COMP)
        self.sbx.set_config(ZRAM_MAIN_ALGO="lz4")
        self.sbx.node(N_ZRAM_INITSTATE, "1")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_COMP_ALGO), self.STOCK_COMP)

    def test_enable_zram_recomp_zero_writes_nothing(self):
        self.seed()
        self.sbx.set_config(ENABLE_ZRAM_RECOMP="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assert_zram_untouched()


def sched_node(disk):
    return f"/sys/block/{disk}/queue/scheduler"


class PostFsDataAdiosTest(SandboxTestCase):
    WITH_ADIOS = "none [mq-deadline] kyber adios"

    def test_switches_disks_that_offer_adios(self):
        self.sbx.node(sched_node("sda"), self.WITH_ADIOS)
        self.sbx.node(sched_node("sdc"), "none mq-deadline kyber [adios]")
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                self.sbx.node(sched_node("sda"), self.WITH_ADIOS)
                proc = self.assert_ok(self.sbx.run("post-fs-data.sh", shell))
                self.assertEqual(self.sbx.value(sched_node("sda")), "adios")
                # 已经是 adios 的盘不重复写
                self.assertEqual(
                    self.sbx.value(sched_node("sdc")), "none mq-deadline kyber [adios]"
                )
                self.assertEqual(proc.stdout.count("已写入"), 1)

    def test_leaves_disks_without_adios_candidate_alone(self):
        self.sbx.node(sched_node("sda"), "none [mq-deadline] kyber")
        self.sbx.node(sched_node("sdb"), "[mq-deadline]")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(sched_node("sda")), "none [mq-deadline] kyber")
        self.assertEqual(self.sbx.value(sched_node("sdb")), "[mq-deadline]")

    def test_never_touches_virtual_or_non_sd_devices(self):
        untouched = {}
        for disk in ("loop0", "zram0", "ram0", "ramdisk", "dm-0", "mmcblk0", "nvme0n1"):
            untouched[sched_node(disk)] = "none [mq-deadline] adios"
            self.sbx.node(sched_node(disk), untouched[sched_node(disk)])
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        for node, before in untouched.items():
            self.assertEqual(self.sbx.value(node), before, node)

    def test_enable_adios_zero_writes_nothing(self):
        self.sbx.node(sched_node("sda"), self.WITH_ADIOS)
        self.sbx.set_config(ENABLE_ADIOS="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(sched_node("sda")), self.WITH_ADIOS)


REPLACE_WLAN0 = "tc qdisc replace dev wlan0 root fq"


class ServiceQdiscTest(SandboxTestCase):
    """service 阶段的一次性工作：给当前存在的 wlan0、rmnet_data* 设 fq。"""

    def seed_ifaces(self, reset=True):
        for name in ("wlan0", "wlan1", "rmnet_data0", "rmnet_data3", "dummy0"):
            self.sbx.iface(name)
        if reset:
            self.sbx.tc_state.unlink(missing_ok=True)
            self.sbx.stub_log.unlink(missing_ok=True)
            for iface, kind in (("wlan0", "mq"), ("wlan1", "mq"), ("rmnet_data0", "pfifo_fast"), ("dummy0", "mq")):
                self.sbx.set_qdisc(iface, kind)

    def test_sets_fq_on_existing_target_interfaces_once(self):
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                self.seed_ifaces()
                self.assert_ok(self.sbx.run("service.sh", shell))
                calls = self.sbx.stub_calls()
                for iface in ("wlan0", "rmnet_data0", "rmnet_data3"):
                    self.assertIn(f"tc qdisc replace dev {iface} root fq", calls)
                for iface in ("wlan1", "dummy0"):
                    self.assertNotIn(f"tc qdisc replace dev {iface} root fq", calls)
                self.assertEqual(self.sbx.count_calls("sleep"), 0, "NO_BACKGROUND 下不得有延时任务")
                self.assertIsNone(self.sbx.value(N_RUNID))

    def test_leaves_interfaces_already_on_fq_alone(self):
        self.sbx.iface("wlan0")
        self.sbx.set_qdisc("wlan0", "fq")
        self.assert_ok(self.sbx.run("service.sh"))
        self.assertNotIn(REPLACE_WLAN0, self.sbx.stub_calls())
        self.assertIn("tc qdisc show dev wlan0", self.sbx.stub_calls())

    def test_replaces_fq_codel_root_with_fq(self):
        self.sbx.iface("wlan0")
        self.sbx.set_qdisc("wlan0", "fq_codel")
        self.assert_ok(self.sbx.run("service.sh"))
        self.assertIn(REPLACE_WLAN0, self.sbx.stub_calls())

    def test_skips_qdisc_when_tc_is_missing(self):
        self.seed_ifaces()
        self.sbx.node(N_TCP_SSAI, "1")
        self.sbx.remove_stub("tc")
        proc = self.assert_ok(self.sbx.run("service.sh"))
        self.assertIn("tc", proc.stdout)
        self.assertEqual(self.sbx.value(N_TCP_SSAI), "0", "其余调优照常进行")

    def test_enable_net_zero_runs_no_tc(self):
        self.seed_ifaces()
        self.sbx.set_config(ENABLE_NET="0")
        self.assert_ok(self.sbx.run("service.sh"))
        self.assertEqual(self.sbx.count_calls("tc"), 0)

    def test_failure_on_one_interface_does_not_stop_the_others(self):
        self.seed_ifaces()
        proc = self.assert_ok(
            self.sbx.run("service.sh", K100PM_TEST_TC_FAIL_IF="rmnet_data0")
        )
        self.assertIn(REPLACE_WLAN0, self.sbx.stub_calls())
        self.assertIn("tc qdisc replace dev rmnet_data0 root fq", self.sbx.stub_calls())
        self.assertIn("rmnet_data0", proc.stdout)


class ServiceBackgroundTest(SandboxTestCase):
    """后台任务：用 PATH 前置的假 sleep 把等待压缩到几十毫秒后观察真实循环。"""

    def setUp(self):
        super().setUp()
        self.addCleanup(self.sbx.stop_background)
        self.sbx.mkdir("/dev")

    def seed_zram_ready(self, recomp_algo="#1: lzo-rle [zstd]"):
        self.sbx.node(N_ZRAM_COMP_ALGO, "[lzo-rle] lz4 zstd")
        self.sbx.node(N_ZRAM_RECOMP_ALGO, recomp_algo)
        self.sbx.node(N_ZRAM_RECOMPRESS, "")
        self.sbx.node(N_ZRAM_IDLE, "")
        self.sbx.node(N_ZRAM_INITSTATE, "1")

    def start(self, **config):
        if config:
            self.sbx.set_config(**config)
        self.proc = self.sbx.start("service.sh", K100PM_NO_BACKGROUND=None)

    def test_runid_marker_is_written_when_background_enabled(self):
        self.start(QDISC_WATCH_SEC=0)
        self.proc.wait(timeout=30)
        self.assertTrue((self.sbx.value(N_RUNID) or "").strip(), "后台模式应留下本次启动标记")

    def test_zram_recomp_marks_idle_waits_then_triggers(self):
        self.seed_zram_ready()
        self.start(ZRAM_RECOMP_DELAY_SEC=1, ZRAM_RECOMP_IDLE_SEC=1, QDISC_WATCH_SEC=0)
        self.assertTrue(
            self.sbx.wait_until(lambda: self.sbx.value(N_ZRAM_RECOMPRESS) == "type=idle")
        )
        self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "all")
        # 一次延时（配置为 1 秒）+ 一次闲置宽限（配置的 1 秒被抬到下限 60 秒）
        self.assertEqual(self.sbx.count_calls("sleep 1"), 1)
        self.assertGreaterEqual(self.sbx.count_calls("sleep 60"), 1)
        out = self.sbx.output()
        self.assertLess(out.index("zram0/idle = all"), out.index("zram0/recompress = type=idle"))

    def test_zram_recomp_runs_only_once_by_default(self):
        self.seed_zram_ready()
        self.start(ZRAM_RECOMP_DELAY_SEC=1, ZRAM_RECOMP_IDLE_SEC=1, QDISC_WATCH_SEC=0)
        self.assertTrue(
            self.sbx.wait_until(lambda: self.sbx.value(N_ZRAM_RECOMPRESS) == "type=idle")
        )
        self.assertTrue(self.sbx.wait_quiet(), "默认只跑一次，之后应安静下来")
        self.assertEqual(self.sbx.count_calls("sleep"), 2)

    def test_zram_recomp_repeats_with_interval(self):
        self.seed_zram_ready()
        self.start(
            ZRAM_RECOMP_DELAY_SEC=1,
            ZRAM_RECOMP_IDLE_SEC=1,
            ZRAM_RECOMP_INTERVAL_SEC=60,
            QDISC_WATCH_SEC=0,
        )
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls("sleep 60") >= 2))

    def test_zram_recomp_not_triggered_when_mmd_owns_zram(self):
        self.seed_zram_ready()
        self.sbx.set_prop("init.svc.mmd", "running")
        self.start(ZRAM_RECOMP_DELAY_SEC=1, QDISC_WATCH_SEC=0)
        self.proc.wait(timeout=30)
        self.assertTrue(self.sbx.wait_quiet())
        self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "")
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMPRESS), "")
        self.assertIn("mmd", self.sbx.output())

    def test_zram_recomp_not_triggered_when_algorithm_is_not_registered(self):
        self.seed_zram_ready(recomp_algo="")
        self.start(ZRAM_RECOMP_DELAY_SEC=1, QDISC_WATCH_SEC=0)
        self.proc.wait(timeout=30)
        self.assertTrue(self.sbx.wait_quiet())
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMPRESS), "")

    def test_huge_type_skips_idle_marking(self):
        self.seed_zram_ready()
        self.start(ZRAM_RECOMP_DELAY_SEC=1, ZRAM_RECOMP_TYPE="huge", QDISC_WATCH_SEC=0)
        self.assertTrue(
            self.sbx.wait_until(lambda: self.sbx.value(N_ZRAM_RECOMPRESS) == "type=huge")
        )
        self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "")

    def test_watcher_reapplies_fq_when_system_resets_it(self):
        self.sbx.iface("wlan0")
        self.sbx.set_qdisc("wlan0", "mq")
        self.start(QDISC_WATCH_SEC=5)
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls(REPLACE_WLAN0) >= 1))
        self.sbx.set_qdisc("wlan0", "pfifo_fast")
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls(REPLACE_WLAN0) >= 2))

    def test_watcher_runs_only_once_when_interval_is_zero(self):
        self.sbx.iface("wlan0")
        self.sbx.set_qdisc("wlan0", "mq")
        self.start(QDISC_WATCH_SEC=0)
        self.proc.wait(timeout=30)
        self.assertEqual(self.sbx.count_calls(REPLACE_WLAN0), 1)
        self.sbx.set_qdisc("wlan0", "pfifo_fast")
        time.sleep(1.0)
        self.assertEqual(self.sbx.count_calls(REPLACE_WLAN0), 1, "QDISC_WATCH_SEC=0 只在开机时设一次")
        self.assertEqual(self.sbx.count_calls("sleep"), 0)

    def test_invalid_or_tiny_intervals_are_sanitised(self):
        self.sbx.iface("wlan0")
        self.start(QDISC_WATCH_SEC="abc")
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls("sleep 60") >= 1))
        self.assertIn("QDISC_WATCH_SEC", self.sbx.output())

    def test_tiny_interval_is_raised_to_floor(self):
        self.sbx.iface("wlan0")
        self.start(QDISC_WATCH_SEC=1)
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls("sleep 5") >= 1))
        self.assertEqual(self.sbx.count_calls("sleep 1"), 0)

    def test_background_tasks_exit_when_module_is_disabled(self):
        self.sbx.iface("wlan0")
        self.start(QDISC_WATCH_SEC=5)
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls("sleep 5") >= 3))
        self.sbx.disable_module()
        self.assertTrue(self.sbx.wait_quiet(), "模块被停用后后台任务必须退出")

    def test_background_tasks_exit_when_superseded_by_a_newer_start(self):
        self.sbx.iface("wlan0")
        self.start(QDISC_WATCH_SEC=5)
        self.assertTrue(self.sbx.wait_until(lambda: self.sbx.count_calls("sleep 5") >= 3))
        self.sbx.node(N_RUNID, "999999")
        self.assertTrue(self.sbx.wait_quiet(), "启动标记被改写后旧任务必须退出")


class BuildScriptTest(unittest.TestCase):
    """companion/build-companion-zip.sh：可重现、无 CRLF、失败不留半成品。"""

    ZIP_NAME = "K100PM-Opt-Companion-v1.0.0.zip"

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="k100pm-build-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.companion = self.tmp / "companion"
        shutil.copytree(REPO_ROOT / "companion", self.companion)
        self.script = self.companion / "build-companion-zip.sh"
        self.module = self.companion / "k100pm-opt-companion"
        self.out = self.tmp / "out"

    def build(self, *args, tool=None):
        """以给定参数运行打包脚本的临时副本；args 为空表示不带任何参数。"""
        env = dict(os.environ)
        env.pop("K100PM_COMPANION_ZIP", None)
        if tool:
            env["K100PM_COMPANION_ZIP"] = tool
        argv = [BASH, sh_path(self.script)] + [sh_path(arg) for arg in args]
        return subprocess.run(
            argv,
            cwd=str(self.tmp),
            env=env,
            capture_output=True,
            timeout=240,
            encoding="utf-8",
            errors="replace",
        )

    def assert_built(self, out_dir):
        """断言产物齐全、校验和正确、条目集合与内容无误；返回 {条目名: (内容, ZipInfo)}。"""
        zip_path = out_dir / self.ZIP_NAME
        self.assertTrue(zip_path.is_file(), f"没有生成 {zip_path}")
        self.assertEqual(
            sorted(p.name for p in out_dir.iterdir()),
            sorted((self.ZIP_NAME, self.ZIP_NAME + ".sha256")),
        )
        data = zip_path.read_bytes()
        expected = f"{hashlib.sha256(data).hexdigest()}  {self.ZIP_NAME}\n"
        self.assertEqual((out_dir / (self.ZIP_NAME + ".sha256")).read_bytes(), expected.encode())
        entries = {}
        with zipfile.ZipFile(zip_path) as archive:
            self.assertEqual(sorted(archive.namelist()), sorted(RELEASE_FILES))
            for name in RELEASE_FILES:
                content = archive.read(name)
                self.assertEqual(content, (self.module / name).read_bytes(), name)
                self.assertNotIn(b"\r", content, f"{name} 在 ZIP 里含有 CR")
                entries[name] = (content, archive.getinfo(name))
        return entries

    def out_names(self):
        if not self.out.is_dir():
            return []
        return sorted(p.name for p in self.out.iterdir())

    def test_python_fallback_builds_reproducible_zip_with_files_at_root(self):
        proc = self.build(self.out, tool="python")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        entries = self.assert_built(self.out)
        second_out = self.tmp / "out2"
        proc = self.build(second_out, tool="python")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_built(second_out)
        self.assertEqual(
            (self.out / self.ZIP_NAME).read_bytes(),
            (second_out / self.ZIP_NAME).read_bytes(),
            "同样的输入必须得到逐字节相同的 ZIP",
        )
        self.assertEqual(
            entries["post-fs-data.sh"][1].date_time, (2000, 1, 1, 0, 0, 0), "时间戳必须固定"
        )
        for name in RELEASE_SH:
            mode = (entries[name][1].external_attr >> 16) & 0o777
            self.assertEqual(mode, 0o755, f"{name} 在 ZIP 里应为可执行")

    @unittest.skipUnless(shutil.which("zip"), "本机没有 zip 命令")
    def test_zip_tool_builds_same_layout(self):
        proc = self.build(self.out, tool="zip")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_built(self.out)

    def test_creates_missing_output_directory_and_prints_artifacts(self):
        proc = self.build(self.out / "nested", tool="python")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_built(self.out / "nested")
        self.assertIn(self.ZIP_NAME, proc.stdout)
        self.assertIn(self.ZIP_NAME + ".sha256", proc.stdout)

    def test_non_release_files_are_excluded(self):
        (self.module / "debug.log").write_bytes(b"noise\n")
        (self.module / "__pycache__").mkdir()
        (self.module / "__pycache__" / "x.pyc").write_bytes(b"\x00")
        (self.module / "notes.txt").write_bytes(b"scratch\n")
        proc = self.build(self.out, tool="python")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assert_built(self.out)

    def test_crlf_input_fails_and_leaves_no_artifact(self):
        path = self.module / "README.md"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        proc = self.build(self.out, tool="python")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("CR", proc.stdout + proc.stderr)
        self.assertEqual(self.out_names(), [])

    def test_missing_release_file_fails_and_leaves_no_artifact(self):
        (self.module / "uninstall.sh").unlink()
        proc = self.build(self.out, tool="python")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("uninstall.sh", proc.stdout + proc.stderr)
        self.assertEqual(self.out_names(), [])

    def test_unsafe_version_in_module_prop_fails(self):
        path = self.module / "module.prop"
        path.write_bytes(path.read_bytes().replace(b"version=1.0.0\n", b"version=1.0/0\n"))
        proc = self.build(self.out, tool="python")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.out_names(), [])

    def test_usage_error_without_output_directory(self):
        proc = self.build()
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    def test_unknown_tool_override_fails(self):
        proc = self.build(self.out, tool="7z")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.out_names(), [])

    def test_extra_argument_is_a_usage_error(self):
        proc = self.build(self.out, None, "extra")
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)


class ZramIdlePolicyTest(SandboxTestCase):
    """闲置页重压缩的标记方式：默认用 all 标记（不依赖 ACTIME），保守模式可关。"""

    def seed(self, initstate="0", recomp_algo=""):
        self.sbx.node(N_ZRAM_COMP_ALGO, "[lzo-rle] lz4 zstd")
        self.sbx.node(N_ZRAM_RECOMP_ALGO, recomp_algo)
        self.sbx.node(N_ZRAM_RECOMPRESS, "")
        self.sbx.node(N_ZRAM_IDLE, "")
        self.sbx.node(N_ZRAM_INITSTATE, initstate)

    def test_all_marking_is_used_by_default_even_without_actime(self):
        self.seed()
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=zstd")

    def test_conservative_mode_skips_idle_recomp_without_actime(self):
        self.seed()
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0")
        proc = self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "")
        self.assertIn("未启用闲置页跟踪", proc.stdout)

    def test_conservative_mode_allows_idle_recomp_when_actime_is_enabled(self):
        self.seed()
        self.sbx.node_bytes(N_CONFIG_GZ, ACTIME_ON)
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=zstd")

    def test_unreadable_kernel_config_counts_as_no_actime(self):
        self.seed()
        self.sbx.node_bytes(N_CONFIG_GZ, b"this is not gzip")
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "")

    def test_huge_type_does_not_need_idle_pages(self):
        self.seed()
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0", ZRAM_RECOMP_TYPE="huge")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMP_ALGO), "algo=zstd")

    def test_conservative_mode_never_writes_recompress_in_background(self):
        self.seed(initstate="1", recomp_algo="#1: lzo-rle [zstd]")
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0")
        self.sbx.mkdir("/dev")
        self.addCleanup(self.sbx.stop_background)
        proc = self.sbx.start("service.sh", K100PM_NO_BACKGROUND=None)
        self.assertTrue(self.sbx.wait_quiet())
        self.assertEqual(self.sbx.value(N_ZRAM_RECOMPRESS), "")
        self.assertEqual(self.sbx.value(N_ZRAM_IDLE), "")


class WebuiBridgeTest(SandboxTestCase):
    """webui.sh：WebUI 与模块之间的桥接（get / set / apply）。"""

    def webui(self, *args):
        return self.sbx.run("webui.sh", args=args)

    def get_json(self):
        proc = self.assert_ok(self.webui("get"))
        self.assertTrue(proc.stdout.lstrip().startswith("{"), proc.stdout)
        return json.loads(proc.stdout)

    def seed_runtime(self):
        self.sbx.node(N_TCP_CC, "bbr")
        self.sbx.node(sched_node("sda"), "none [adios] kyber")
        self.sbx.node(sched_node("sdb"), "none [mq-deadline] kyber adios")
        self.sbx.node(sched_node("zram0"), "none [mq-deadline]")
        self.sbx.node(N_ZRAM_COMP_ALGO, "[lzo-rle] lz4 zstd")
        self.sbx.node(N_ZRAM_RECOMP_ALGO, "#1: lzo-rle [zstd]")
        self.sbx.node(N_ZRAM_RECOMPRESS, "")
        self.sbx.node(N_ZRAM_INITSTATE, "1")
        self.sbx.iface("wlan0")
        self.sbx.set_qdisc("wlan0", "mq")

    def config_text(self):
        return (self.sbx.module / "config.conf").read_bytes()

    def test_get_returns_valid_json_with_config_defaults_schema_and_module(self):
        repo_config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
        data = self.get_json()
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                proc = self.assert_ok(self.sbx.run("webui.sh", shell, args=("get",)))
                data = json.loads(proc.stdout)
                self.assertEqual(data["config"], repo_config)
                # 默认值表必须与仓库里的 config.conf 一致（防止两处漂移）
                self.assertEqual(data["defaults"], repo_config)
                self.assertEqual(sorted(data["schema"]), sorted(repo_config))
                for key, rule in data["schema"].items():
                    self.assertIn(rule["type"], ("bool", "int", "enum"), key)
                    self.assertIsInstance(rule["requires_reboot"], bool, key)
                self.assertEqual(data["module"]["version"], "1.0.0")
                self.assertEqual(data["module"]["id"], "k100pm_opt_companion")

    def test_get_reports_runtime_facts(self):
        self.seed_runtime()
        status = self.get_json()["status"]
        self.assertTrue(status["kernel"])
        self.assertEqual(status["tcp_congestion_control"], "bbr")
        self.assertEqual(status["io_scheduler"], {"sda": "adios", "sdb": "mq-deadline"})
        self.assertEqual(
            status["zram"],
            {"nodes": True, "initialized": True, "primary": "lzo-rle", "secondary": "zstd"},
        )
        self.assertFalse(status["mmd"])
        self.assertFalse(status["zram_idle_age_tracking"])
        self.assertTrue(status["zram_recomp_available"])
        self.assertIn("尚待真机确认", status["zram_recomp_note"])
        self.assertEqual(status["fq"], {"wlan0": "mq"})

    def test_get_reflects_mmd_and_conservative_mode(self):
        self.seed_runtime()
        self.sbx.set_prop("init.svc.mmd", "running")
        status = self.get_json()["status"]
        self.assertTrue(status["mmd"])
        self.assertFalse(status["zram_recomp_available"])

        self.sbx.props.unlink()
        self.sbx.node_bytes(N_CONFIG_GZ, ACTIME_ON)
        status = self.get_json()["status"]
        self.assertTrue(status["zram_idle_age_tracking"])

        self.sbx.root.joinpath("proc", "config.gz").unlink()
        self.sbx.set_config(ZRAM_IDLE_ALL_MARK="0")
        status = self.get_json()["status"]
        self.assertFalse(status["zram_idle_age_tracking"])
        self.assertFalse(status["zram_recomp_available"])
        self.assertIn("闲置页重压缩不可用", status["zram_recomp_note"])

    def test_get_ignores_unknown_keys_but_keeps_them_in_the_file(self):
        path = self.sbx.module / "config.conf"
        path.write_bytes(path.read_bytes() + b"MY_OWN_NOTE=hello\n")
        data = self.get_json()
        self.assertNotIn("MY_OWN_NOTE", data["config"])
        self.assertIn(b"MY_OWN_NOTE=hello\n", path.read_bytes())

    def test_set_updates_only_the_target_line(self):
        before = self.config_text().decode("utf-8").splitlines()
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                (self.sbx.module / "config.conf").write_bytes("\n".join(before).encode() + b"\n")
                self.assert_ok(self.sbx.run("webui.sh", shell, args=("set", "QDISC_WATCH_SEC", "120")))
                after = self.config_text()
                self.assertNotIn(b"\r", after)
                self.assertTrue(after.endswith(b"\n"))
                expected = [
                    "QDISC_WATCH_SEC=120" if line.startswith("QDISC_WATCH_SEC=") else line
                    for line in before
                ]
                self.assertEqual(after.decode("utf-8").splitlines(), expected)

    def test_set_accepts_every_supported_shape(self):
        cases = (
            (("ENABLE_NET", "0"), "ENABLE_NET=0"),
            (("ENABLE_NET", "1"), "ENABLE_NET=1"),
            (("QDISC_WATCH_SEC", "0"), "QDISC_WATCH_SEC=0"),
            (("ZRAM_RECOMP_IDLE_SEC", "60"), "ZRAM_RECOMP_IDLE_SEC=60"),
            (("ZRAM_RECOMP_TYPE", "huge_idle"), "ZRAM_RECOMP_TYPE=huge_idle"),
            (("ZRAM_MAIN_ALGO", "lz4"), "ZRAM_MAIN_ALGO=lz4"),
            (("ZRAM_MAIN_ALGO", "none"), "ZRAM_MAIN_ALGO="),
        )
        for (key, value), expected in cases:
            with self.subTest(key=key, value=value):
                self.assert_ok(self.webui("set", key, value))
                lines = self.config_text().decode("utf-8").splitlines()
                self.assertEqual([l for l in lines if l.startswith(key + "=")], [expected])

    def test_set_rejects_bad_input_and_leaves_file_untouched(self):
        bad = (
            ("NOT_A_KEY", "1"),
            ("enable_net", "1"),
            ("ENABLE_NET", "2"),
            ("ENABLE_NET", "true"),
            ("ENABLE_NET", ""),
            ("QDISC_WATCH_SEC", "abc"),
            ("QDISC_WATCH_SEC", "-1"),
            ("QDISC_WATCH_SEC", "999999"),
            ("QDISC_WATCH_SEC", "0x10"),
            ("ZRAM_RECOMP_IDLE_SEC", "10"),
            ("ZRAM_RECOMP_TYPE", "all"),
            ("ZRAM_RECOMP_ALGO", "zstd;reboot"),
            ("ZRAM_MAIN_ALGO", "zstd;reboot"),
            ("MGLRU_MIN_TTL_MS", "1;reboot"),
            ("MGLRU_MIN_TTL_MS", "$(id)"),
            ("MGLRU_MIN_TTL_MS", "`id`"),
            ("ENABLE_NET", 'a"b'),
            ("ENABLE_NET", "1'2"),
            ("ENABLE_NET", "1 2"),
            ("ENABLE_NET", "1\\2"),
            ("ENABLE_NET", "../x"),
            ("ENABLE_NET", "*"),
            ("ENABLE_NET", "1\nreboot"),
            ("ENABLE_NET", "1|reboot"),
            ("ENABLE_NET", "1&reboot"),
            ("ENABLE_NET", "1>reboot"),
            ("ENABLE_NET", "key=value"),
            ("ENABLE_NET", "中文"),
            ("ENABLE_NET", "1\t2"),
        )
        before = self.config_text()
        for key, value in bad:
            with self.subTest(key=key, value=value):
                proc = self.webui("set", key, value)
                self.assertNotEqual(proc.returncode, 0, f"{key}={value!r} 不应被接受")
                self.assertEqual(self.config_text(), before, f"{key}={value!r} 不应改动文件")
        for args in (("set",), ("set", "ENABLE_NET"), ("set", "ENABLE_NET", "1", "x"), ("get", "x"), ("rm", "-rf")):
            with self.subTest(args=args):
                proc = self.webui(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
                self.assertEqual(self.config_text(), before)

    def test_set_appends_when_the_key_is_missing(self):
        path = self.sbx.module / "config.conf"
        kept = [l for l in path.read_bytes().decode().splitlines() if not l.startswith("ENABLE_ADIOS=")]
        path.write_bytes(("\n".join(kept) + "\n").encode())
        self.assert_ok(self.webui("set", "ENABLE_ADIOS", "0"))
        self.assertEqual(path.read_bytes().decode().splitlines(), kept + ["ENABLE_ADIOS=0"])

    def test_apply_reapplies_immediately_effective_settings_without_background(self):
        self.seed_runtime()
        self.sbx.node(N_TCP_SSAI, "1")
        self.sbx.node(N_VFS_PRESSURE, "100")
        self.sbx.node(N_WQ_POWER, "0")
        self.sbx.node(N_SYNC, "1")
        self.sbx.set_config(ENABLE_NET="1", ENABLE_VM="1")
        proc = self.assert_ok(self.webui("apply"))
        self.assertEqual(self.sbx.value(N_TCP_SSAI), "0")
        self.assertEqual(self.sbx.value(N_VFS_PRESSURE), "50")
        self.assertEqual(self.sbx.value(N_WQ_POWER), "1")
        self.assertEqual(self.sbx.value(N_SYNC), "0")
        self.assertEqual(self.sbx.value(sched_node("sdb")), "adios")
        self.assertEqual(self.sbx.value(sched_node("sda")), "none [adios] kyber")
        self.assertIn(REPLACE_WLAN0, self.sbx.stub_calls())
        self.assertEqual(self.sbx.count_calls("sleep"), 0, "apply 不得启动后台任务")
        self.assertIsNone(self.sbx.value(N_RUNID))
        self.assertIn("重新应用", proc.stdout)


NODE = shutil.which("node")


class WebuiPageTest(unittest.TestCase):
    """webroot/index.html：单文件、离线、按 MIUIX 规格实现。"""

    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")
        cls.keys = sorted(parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8")))

    def test_page_is_pure_lf(self):
        self.assertNotIn(b"\r", PAGE.read_bytes())

    def test_page_has_no_external_resources(self):
        # 不出现 http:// 或 https:// 的 script/link 引用。文件头注释里允许写参考文档的 URL，
        # 所以先去掉注释再断言：正文里一个外链都没有。
        body = re.sub(r"<!--[\s\S]*?-->", "", self.html)
        self.assertNotRegex(body, r"https?://")
        self.assertNotRegex(self.html, r"<script[^>]*\bsrc\s*=", "脚本必须内联")
        self.assertNotRegex(self.html, r"<link\b", "样式必须内联")
        self.assertNotRegex(self.html, r"@import", "样式必须内联")
        self.assertNotRegex(self.html, r"<img\b", "不依赖图片")

    def test_every_config_key_has_exactly_one_control(self):
        found = sorted(set(re.findall(r'data-key="([^"]+)"', self.html)))
        self.assertEqual(found, self.keys)
        for key in self.keys:
            self.assertEqual(self.html.count(f'data-key="{key}"'), 1, key)

    def test_page_uses_official_bridge_with_separate_arguments(self):
        self.assertIn("ksu.spawn(", self.html)
        self.assertIn("ksu.moduleInfo(", self.html)
        self.assertIn("ksu.toast(", self.html)
        self.assertNotIn("<select", self.html, "枚举用底部选择面板，不用原生 select")
        self.assertNotIn("eval(", self.html)

    def test_page_follows_miux_spec_tokens(self):
        for token in (
            '"MiSans"', '"HarmonyOS Sans SC"', '"PingFang SC"',
            "#FF6900", "#F7F7F7", "#1A1A1A", "#8A8A8A", "#EEEEEE", "#E0E0E0",
            "#0D0D0D", "#1C1C1C", "#E6E6E6", "#8F8F8F", "#2A2A2A",
            "prefers-color-scheme: dark", "backdrop-filter: blur(20px)",
            "24px", "44px", "26px", "safe-area-inset", 'name="theme-color"',
            "K100PM 内核调优", "运行状态", "保存并立即应用", "恢复默认",
        ):
            self.assertIn(token, self.html, token)
        self.assertRegex(self.html, r"\.row\s*\{[^}]*min-height:\s*56px")

    def test_page_keeps_attribution_for_reused_code(self):
        self.assertIn("Modules-Updater", self.html)
        self.assertIn("Analytical_CN", self.html)
        self.assertIn("MIT License", self.html)
        self.assertIn("Permission is hereby granted", self.html)

    @unittest.skipUnless(NODE, "本机没有 node")
    def test_inline_script_is_valid_javascript(self):
        scripts = re.findall(r"<script[^>]*>([\s\S]*?)</script>", self.html)
        self.assertTrue(scripts)
        with tempfile.TemporaryDirectory(prefix="k100pm-page-") as tmp:
            path = pathlib.Path(tmp) / "inline.js"
            path.write_text("\n".join(scripts), encoding="utf-8", newline="\n")
            checked = subprocess.run(
                [NODE, "--check", str(path)], capture_output=True, text=True
            )
        self.assertEqual(checked.returncode, 0, checked.stderr)


if __name__ == "__main__":
    unittest.main()
