#!/usr/bin/env python3
"""Meridian 模块、WebUI 桥接与打包测试。所有节点和 tc 操作均使用临时假根。"""

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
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
    "customize.sh",
    "post-fs-data.sh",
    "service.sh",
    "uninstall.sh",
    "webui.sh",
    "metrics.sh",
    "webroot/index.html",
    "README.md",
)
RELEASE_SH = tuple(name for name in RELEASE_FILES if name.endswith(".sh"))
PAGE = MODULE_DIR / "webroot" / "index.html"

SPEC_DEFAULTS = {"ENABLE_NET": "1", "ENABLE_ADIOS": "1", "SYNC_ON_SUSPEND": "0"}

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
        self.assertEqual(props["name"], "Meridian")
        self.assertEqual(props["version"], "1.2.0")
        self.assertEqual(props["versionCode"], "10200")
        self.assertTrue(props["versionCode"].isdigit())
        for key in ("author", "description"):
            self.assertTrue(props.get(key), f"module.prop 缺少 {key}")
        for key in ("id", "name", "version", "versionCode", "author", "description"):
            self.assertNotIn("\n", props[key], f"module.prop 的 {key} 必须是单行")

    def test_config_defaults_match_spec(self):
        config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
        self.assertEqual(config, SPEC_DEFAULTS)

    def test_config_documents_every_option_used_by_scripts(self):
        config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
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
N_RUNID = "/dev/.k100pm_opt_companion_runid"
NOQUEUE = "qdisc noqueue 0: root refcnt 2"
FQ = "qdisc fq 8001: root refcnt 2 limit 10000p"
CLSACT = "qdisc clsact ffff: parent ffff:fff1"
MQ = (
    "qdisc mq 0: root\n"
    "qdisc pfifo_fast 0: parent :2 bands 3 priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1\n"
    "qdisc pfifo_fast 0: parent :1 bands 3\n" + CLSACT
)

# 模拟内核删除 root 后重新挂载原厂队列。clsact 独立于出口树。
STUB_TC = r"""#!/bin/sh
echo "tc $*" >> "$K100PM_TEST_STUB_LOG"
[ "$1" = qdisc ] && [ "$3" = dev ] || exit 2
file=$K100PM_TEST_ROOT/sys/class/net/$4/qdisc
[ "$K100PM_TEST_TC_FAIL" != "$2:$4" ] || exit 1
case "$2" in
    show) [ "$#" = 4 ] && cat "$file" ;;
    replace)
        [ "$5 $6" = "root fq" ] || exit 2
        [ "$K100PM_TEST_TC_NOOP" != replace ] || exit 0
        cp "$file" "$file.orig" || exit 1
        echo 'qdisc fq 8001: root refcnt 2 limit 10000p' > "$file"
        grep '^qdisc clsact ' "$file.orig" >> "$file" || :
        ;;
    del)
        [ "$5" = root ] && [ "$#" = 5 ] || exit 2
        [ "$K100PM_TEST_TC_NOOP" != del ] || exit 0
        cp "$file.orig" "$file" ;;
    *) exit 2 ;;
esac
"""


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
        self.install_stub("tc", STUB_TC)
        self.install_stub("sleep", '#!/bin/sh\necho sleep >> "$K100PM_TEST_STUB_LOG"\nexit 1\n')

    def cleanup(self):
        shutil.rmtree(self.tmp)

    def install_stub(self, name, text):
        target = self.bin / name
        target.write_bytes(text.encode("utf-8"))
        os.chmod(target, 0o755)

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

    def iface(self, name="wlan0", queue=NOQUEUE, index="4"):
        self.node(f"/sys/class/net/{name}/ifindex", index)
        self.node(f"/sys/class/net/{name}/qdisc", queue)

    def stub_calls(self):
        if not self.stub_log.is_file():
            return []
        return self.stub_log.read_text(encoding="utf-8").splitlines()

    def env(self, **overrides):
        env = dict(os.environ)
        env.update(
            K100PM_TEST_ROOT=sh_path(self.root),
            K100PM_TEST_STUB_LOG=sh_path(self.stub_log),
            PATH=os.pathsep.join([str(self.bin), os.environ.get("PATH", "")]),
        )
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

    def test_invalid_test_root_never_falls_back_to_host(self):
        for root in ("", "/", sh_path(self.sbx.tmp / "missing")):
            proc = self.sbx.run("webui.sh", args=("get",), K100PM_TEST_ROOT=root)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")

    def test_scripts_stay_ash_compatible(self):
        for name in RELEASE_SH:
            lines = (MODULE_DIR / name).read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "#!/system/bin/sh", f"{name} 的 shebang 不对")
            for line in lines:
                self.assertNotRegex(line, r"(?:^|\s)\[\[\s", f"{name}: 不许用 [[ ]]")
                self.assertNotIn("<<<", line, f"{name}: 不许用 here-string")
                self.assertNotRegex(line, r"\$\{\w+//", f"{name}: 不许用 ${{var//}}")
                self.assertNotIn("local -n", line, f"{name}: 不许用 local -n")
                self.assertNotRegex(line, r"^\s*set -[a-z]*e", f"{name}: 不许 set -e")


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


class RecoveryTest(SandboxTestCase):
    def test_repeated_apply_then_disable_and_uninstall(self):
        original = {N_TCP_CC: "reno", N_TCP_SSAI: "1", N_TCP_LOWWAT: "98765",
                    sched_node("sda"): "none [kyber] adios", N_SYNC: "1"}
        self.sbx.node(N_TCP_AVAIL, "reno cubic bbr")
        for path, value in original.items():
            self.sbx.node(path, value)
        for script in ("post-fs-data.sh", "service.sh"):
            self.assert_ok(self.sbx.run(script))
        self.assertEqual(self.sbx.value(N_SYNC), "0")
        self.assertEqual(self.sbx.value(sched_node("sda")), "adios")
        self.sbx.set_config(ENABLE_NET="0", ENABLE_ADIOS="0")
        self.assert_ok(self.sbx.run("webui.sh", args=("apply",)))
        for path in (N_TCP_CC, N_TCP_SSAI, N_TCP_LOWWAT):
            self.assertEqual(self.sbx.value(path), original[path])
        self.assertEqual(self.sbx.value(sched_node("sda")), "kyber")
        (self.sbx.module / "config.conf").unlink()
        self.assert_ok(self.sbx.run("uninstall.sh"))
        self.assertEqual(self.sbx.value(N_SYNC), "1")
        self.assertFalse(any(f.startswith("dev/") for f in self.sbx.files()))

    def test_existing_values_are_not_claimed_and_external_changes_win(self):
        self.sbx.node(N_TCP_AVAIL, "cubic bbr")
        self.sbx.node(N_TCP_CC, "bbr")
        self.sbx.node(N_TCP_LOWWAT, "99")
        self.sbx.node(sched_node("sda"), "none [kyber] adios")
        self.sbx.node(N_SYNC, "1")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.sbx.node(N_TCP_LOWWAT, "42")
        self.sbx.node(sched_node("sda"), "[none] adios kyber")
        self.sbx.node(N_SYNC, "1")
        self.assert_ok(self.sbx.run("service.sh"))
        self.assertEqual(self.sbx.value(N_SYNC), "1")
        self.assertEqual(self.sbx.value(N_TCP_LOWWAT), "42")
        self.sbx.node(N_TCP_LOWWAT, "131072")  # 外部再次改为同值，不能恢复已放弃的快照
        self.assert_ok(self.sbx.run("uninstall.sh"))
        self.assertEqual(self.sbx.value(N_TCP_CC), "bbr")
        self.assertEqual(self.sbx.value(N_TCP_LOWWAT), "131072")
        self.assertEqual(self.sbx.value(sched_node("sda")), "[none] adios kyber")

    def test_no_saved_state_never_guesses_original(self):
        self.sbx.node(N_TCP_CC, "bbr")
        self.sbx.node(sched_node("sda"), "none [adios]")
        self.sbx.node(N_SYNC, "0")
        self.sbx.iface(queue=FQ)
        self.sbx.set_config(ENABLE_NET="0", ENABLE_ADIOS="0")
        self.assert_ok(self.sbx.run("service.sh"))
        self.assert_ok(self.sbx.run("uninstall.sh"))
        self.assertEqual(self.sbx.value(N_TCP_CC), "bbr")
        self.assertEqual(self.sbx.value(sched_node("sda")), "none [adios]")
        self.assertEqual(self.sbx.value(N_SYNC), "0")
        self.assertEqual(self.sbx.stub_calls(), [])

    def test_scene_nodes_are_never_modified(self):
        paths = (N_WB_FACTOR, N_VFS_PRESSURE, N_PAGE_CLUSTER, N_LRU_MIN_TTL, N_WQ_POWER)
        for path in paths:
            self.sbx.node(path, "77")
        for script in ("post-fs-data.sh", "service.sh", "uninstall.sh"):
            self.assert_ok(self.sbx.run(script))
            for path in paths:
                self.assertEqual(self.sbx.value(path), "77")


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
                self.assert_ok(self.sbx.run("post-fs-data.sh", shell))
                self.assertEqual(self.sbx.value(sched_node("sda")), "adios")
                # 已经是 adios 的盘不重复写
                self.assertEqual(
                    self.sbx.value(sched_node("sdc")), "none mq-deadline kyber [adios]"
                )
                self.assert_ok(self.sbx.run("uninstall.sh", shell))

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
    queue = "/sys/class/net/wlan0/qdisc"
    delete = "tc qdisc del dev wlan0 root"

    def test_factory_mq_and_noqueue_applied_once_and_restored(self):
        self.sbx.iface(queue=MQ)
        self.sbx.iface("rmnet_data0", index="6")
        self.sbx.iface("eth0")
        self.assert_ok(self.sbx.run("post-fs-data.sh"))
        self.assertEqual(self.sbx.stub_calls(), [])
        self.assert_ok(self.sbx.run("service.sh"))
        self.assertEqual(self.sbx.value(self.queue), FQ + "\n" + CLSACT)
        self.assertEqual(self.sbx.value("/sys/class/net/rmnet_data0/qdisc"), FQ)
        self.assertEqual(self.sbx.value("/sys/class/net/eth0/qdisc"), NOQUEUE)
        self.assert_ok(self.sbx.run("webui.sh", args=("apply", "ENABLE_NET")))
        self.assertEqual(self.sbx.stub_calls().count(REPLACE_WLAN0), 1)
        self.assertNotIn("sleep", self.sbx.stub_calls())
        self.assertIsNone(self.sbx.value(N_RUNID))
        self.sbx.set_config(ENABLE_NET="0")
        self.assert_ok(self.sbx.run("webui.sh", args=("apply", "ENABLE_NET")))
        self.assertEqual(self.sbx.value(self.queue), MQ)
        self.assertEqual(self.sbx.value("/sys/class/net/rmnet_data0/qdisc"), NOQUEUE)
        self.assertEqual(self.sbx.stub_calls().count(self.delete), 1)
        self.assertIn("tc qdisc show dev wlan0", self.sbx.stub_calls()[self.sbx.stub_calls().index(self.delete)+1:])

    def test_rejects_custom_or_incomplete_trees(self):
        for tree in (
            FQ, "qdisc mq 0: root", "qdisc fq_codel 0: root", "qdisc cake 12: root",
            MQ.replace("mq 0:", "mq 1:"), MQ.replace("pfifo_fast 0:", "pfifo_fast 7:"),
            MQ.replace("pfifo_fast", "fq_codel", 1), MQ.replace("priomap 1", "priomap 2"),
            MQ.replace("bands 3", "bands 4"), MQ.replace(":2 bands", ":1 bands"),
            MQ + "\nqdisc cake 0: parent :3", NOQUEUE.replace("0:", "8001:"),
            NOQUEUE + "\nqdisc pfifo_fast 0: parent :1",
        ):
            with self.subTest(tree=tree):
                self.sbx.iface(queue=tree)
                self.assert_ok(self.sbx.run("service.sh"))
                self.assertEqual(self.sbx.value(self.queue), tree)
        self.assertNotIn(REPLACE_WLAN0, self.sbx.stub_calls())

    def test_external_fq_or_reused_interface_not_deleted(self):
        for tree, index in ((FQ.replace("10000p", "2000p"), "4"), (FQ, "55"), (MQ, "4")):
            with self.subTest(tree=tree, index=index):
                self.sbx.iface()
                self.assert_ok(self.sbx.run("service.sh"))
                self.assertEqual(self.sbx.value(self.queue), FQ)
                self.sbx.iface(queue=tree, index=index)
                self.assert_ok(self.sbx.run("uninstall.sh"))
                self.assertEqual(self.sbx.value(self.queue), tree)
        self.assertNotIn(self.delete, self.sbx.stub_calls())

    def test_missing_index_and_failed_show_never_replace(self):
        self.sbx.iface(index="")
        self.assert_ok(self.sbx.run("service.sh"))
        self.sbx.iface()
        proc = self.sbx.run("webui.sh", args=("apply", "ENABLE_NET"), K100PM_TEST_TC_FAIL="show:wlan0")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("失败", proc.stdout)
        self.assertNotIn(REPLACE_WLAN0, self.sbx.stub_calls())

    def test_failed_replace_does_not_block_other_interfaces(self):
        self.sbx.iface()
        self.sbx.iface("rmnet_data0", index="8")
        proc = self.sbx.run("webui.sh", args=("apply",), K100PM_TEST_TC_FAIL="replace:wlan0")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("wlan0", proc.stdout)
        self.assertEqual(self.sbx.value("/sys/class/net/rmnet_data0/qdisc"), FQ)
        self.assertEqual(self.sbx.value(self.queue), NOQUEUE)

    def test_replace_success_without_effect_is_failure(self):
        self.sbx.iface()
        proc = self.sbx.run("webui.sh", args=("apply",), K100PM_TEST_TC_NOOP="replace")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("验证失败", proc.stdout)

    def test_failed_delete_keeps_snapshot_for_retry(self):
        self.sbx.iface(queue=MQ)
        self.assert_ok(self.sbx.run("service.sh"))
        self.sbx.set_config(ENABLE_NET="0")
        proc = self.sbx.run("webui.sh", args=("apply", "ENABLE_NET"), K100PM_TEST_TC_FAIL="del:wlan0")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("回退失败", proc.stdout)
        self.assertEqual(self.sbx.value(self.queue), FQ + "\n" + CLSACT)
        self.assert_ok(self.sbx.run("uninstall.sh"))
        self.assertEqual(self.sbx.value(self.queue), MQ)

    def test_delete_verifies_restored_children(self):
        self.sbx.iface(queue=MQ)
        self.assert_ok(self.sbx.run("service.sh"))
        self.sbx.node(self.queue + ".orig", "qdisc mq 0: root\nqdisc pfifo_fast 0: parent :1")
        self.sbx.set_config(ENABLE_NET="0")
        proc = self.sbx.run("webui.sh", args=("apply", "ENABLE_NET"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("回退验证失败", proc.stdout)
        self.assertEqual(self.sbx.stub_calls().count(REPLACE_WLAN0), 1)


class BuildScriptTest(unittest.TestCase):
    """companion/build-companion-zip.sh：可重现、无 CRLF、失败不留半成品。"""

    ZIP_NAME = "Meridian-v1.2.0.zip"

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
        path.write_bytes(path.read_bytes().replace(b"version=1.2.0\n", b"version=1.0/0\n"))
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


class CustomizePreserveConfigTest(SandboxTestCase):
    """customize.sh：覆盖升级时保留旧 config.conf 中仍有效的键，丢弃已弃用键与非法值。"""

    def run_customize(self, old_dir):
        return self.sbx.run(
            "customize.sh",
            MODPATH=sh_path(self.sbx.module),
            K100PM_OLD_MODDIR=sh_path(old_dir),
        )

    def test_migrates_valid_keys_and_drops_deprecated_or_bad_values(self):
        old_dir = self.sbx.tmp / "old_mod"
        old_dir.mkdir()
        (old_dir / "config.conf").write_bytes(
            b"ENABLE_NET=0\r\nENABLE_VM=1\nQDISC_WATCH_SEC=30\n"
            b"ENABLE_ADIOS=2\nSYNC_ON_SUSPEND=1;touch bad\n"
            b"ENABLE_NET=$(touch bad)\nWQ_POWER_EFFICIENT=0\nSYNC_ON_SUSPEND=1"
        )
        self.assert_ok(self.run_customize(old_dir))
        raw = (self.sbx.module / "config.conf").read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertEqual(parse_kv(raw.decode()), dict(SPEC_DEFAULTS, ENABLE_NET="0", SYNC_ON_SUSPEND="1"))
        self.assertFalse((self.sbx.tmp / "bad").exists())

    def test_fresh_install_without_old_config_keeps_defaults(self):
        before = (self.sbx.module / "config.conf").read_bytes()
        self.assert_ok(self.run_customize(self.sbx.tmp / "missing_old_mod"))
        self.assertEqual((self.sbx.module / "config.conf").read_bytes(), before)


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
        self.sbx.node(N_SYNC, "0")
        self.sbx.iface(queue=MQ)

    def config_text(self):
        return (self.sbx.module / "config.conf").read_bytes()

    def test_get_returns_valid_json_with_config_defaults_schema_and_module(self):
        repo_config = parse_kv((MODULE_DIR / "config.conf").read_text(encoding="utf-8"))
        for shell in RUNTIME_SHELLS:
            with self.subTest(shell=shell):
                proc = self.assert_ok(self.sbx.run("webui.sh", shell, args=("get",)))
                data = json.loads(proc.stdout)
                self.assertEqual(data["config"], repo_config)
                # 默认值表必须与仓库里的 config.conf 一致（防止两处漂移）
                self.assertEqual(data["defaults"], repo_config)
                self.assertEqual(sorted(data["schema"]), sorted(repo_config))
                for key, rule in data["schema"].items():
                    self.assertEqual(rule["type"], "bool", key)
                    self.assertIsInstance(rule["requires_reboot"], bool, key)
                self.assertEqual(data["module"]["version"], "1.2.0")
                self.assertEqual(data["module"]["id"], "k100pm_opt_companion")

    def test_get_reports_runtime_facts(self):
        self.seed_runtime()
        status = self.get_json()["status"]
        self.assertTrue(status["kernel"])
        self.assertEqual(status["tcp_congestion_control"], "bbr")
        self.assertEqual(status["io_scheduler"], {"sda": "adios", "sdb": "mq-deadline"})
        self.assertEqual(status["sync_on_suspend"], "0")
        self.assertEqual(status["fq"], {"wlan0": "mq"})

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
                self.assert_ok(self.sbx.run("webui.sh", shell, args=("set", "ENABLE_ADIOS", "0")))
                after = self.config_text()
                self.assertNotIn(b"\r", after)
                self.assertTrue(after.endswith(b"\n"))
                expected = [
                    "ENABLE_ADIOS=0" if line.startswith("ENABLE_ADIOS=") else line
                    for line in before
                ]
                self.assertEqual(after.decode("utf-8").splitlines(), expected)

    def test_set_accepts_every_supported_shape(self):
        cases = (
            (("ENABLE_NET", "0"), "ENABLE_NET=0"),
            (("ENABLE_NET", "1"), "ENABLE_NET=1"),
            (("ENABLE_ADIOS", "0"), "ENABLE_ADIOS=0"),
            (("SYNC_ON_SUSPEND", "1"), "SYNC_ON_SUSPEND=1"),
        )
        for (key, value), expected in cases:
            with self.subTest(key=key, value=value):
                self.assert_ok(self.webui("set", key, value))
                lines = self.config_text().decode("utf-8").splitlines()
                self.assertEqual([l for l in lines if l.startswith(key + "=")], [expected])

    def test_set_rejects_bad_input_and_leaves_file_untouched(self):
        bad = (
            ("NOT_A_KEY", "1"), ("ENABLE_VM", "1"), ("WQ_POWER_EFFICIENT", "0"),
            ("QDISC_WATCH_SEC", "0"), ("MGLRU_MIN_TTL_MS", "1"),
            ("enable_net", "1"),
            ("ENABLE_NET", "2"),
            ("ENABLE_NET", "true"),
            ("ENABLE_NET", ""),
            ("QDISC_WATCH_SEC", "abc"),
            ("QDISC_WATCH_SEC", "-1"),
            ("QDISC_WATCH_SEC", "999999"),
            ("QDISC_WATCH_SEC", "0x10"),
            ("ENABLE_ZRAM_RECOMP", "0"),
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

    def test_parsing_never_executes_config(self):
        path = self.sbx.module / "config.conf"
        path.write_bytes(b"ENABLE_NET=0\r\nENABLE_ADIOS=$(touch bad)\nSYNC_ON_SUSPEND=2\n"
                         b"touch bad\n. ./missing\nexit 42\nR=/bad\n")
        self.assertEqual(self.get_json()["config"], dict(SPEC_DEFAULTS, ENABLE_NET="0"))
        self.sbx.node(N_SYNC, "1")
        for script in ("post-fs-data.sh", "service.sh"):
            self.assert_ok(self.sbx.run(script))
        self.assert_ok(self.webui("apply"))
        self.assertEqual(self.sbx.value(N_SYNC), "0")
        self.assertFalse((self.sbx.tmp / "bad").exists())

    def test_keyed_apply_is_isolated_and_quiet_on_success(self):
        self.sbx.iface(queue=MQ)
        self.sbx.node(N_TCP_SSAI, "1")
        self.sbx.node(sched_node("sda"), "[none] adios")
        self.sbx.node(N_SYNC, "0")
        self.assert_ok(self.webui("set", "SYNC_ON_SUSPEND", "1"))
        self.assertEqual(self.assert_ok(self.webui("apply", "SYNC_ON_SUSPEND")).stdout, "")
        self.assertEqual(self.sbx.value(N_SYNC), "1")
        self.assertEqual(self.sbx.value(sched_node("sda")), "[none] adios")
        self.assertEqual(self.assert_ok(self.webui("apply", "ENABLE_ADIOS")).stdout, "")
        self.assertEqual(self.sbx.value(sched_node("sda")), "adios")
        self.assertEqual(self.sbx.value(N_TCP_SSAI), "1")
        self.assertEqual(self.sbx.stub_calls(), [])
        for args in (("apply", ""), ("apply", "all"), ("apply", "ENABLE_VM"),
                     ("apply", "ENABLE_NET", "1"), ("mark", "extra"), ("stats", "x")):
            self.assertEqual(self.webui(*args).returncode, 2)
        self.assertEqual(self.sbx.stub_calls(), [])

    def test_full_apply_is_quiet_and_keyed_apply_never_reinstalls_fq(self):
        self.sbx.iface(queue=MQ)
        self.sbx.node(N_TCP_AVAIL, "cubic bbr")
        self.sbx.node(N_TCP_CC, "cubic")
        self.sbx.node(N_TCP_SSAI, "1")
        self.sbx.node(N_TCP_LOWWAT, "-1")
        self.sbx.node(N_SYNC, "1")
        self.sbx.node(sched_node("sda"), "[none] adios")
        self.assertEqual(self.assert_ok(self.webui("apply")).stdout, "")
        calls = self.sbx.stub_calls()
        self.sbx.iface(queue=MQ)
        for key, val in (("ENABLE_ADIOS", "0"), ("SYNC_ON_SUSPEND", "1")):
            self.assert_ok(self.webui("set", key, val))
            self.assertEqual(self.assert_ok(self.webui("apply", key)).stdout, "")
        self.assertEqual(self.sbx.stub_calls(), calls)
        self.assertEqual(self.sbx.value("/sys/class/net/wlan0/qdisc"), MQ)
        self.assertEqual(self.sbx.value(sched_node("sda")), "none")
        self.assertEqual(self.sbx.value(N_SYNC), "1")

    def test_skip_is_distinct_from_failure(self):
        self.sbx.node(sched_node("sda"), "none [kyber]")
        self.assertIn("跳过", self.assert_ok(self.webui("apply", "ENABLE_ADIOS")).stdout)
        self.sbx.node(N_SYNC, "")
        proc = self.webui("apply", "SYNC_ON_SUSPEND")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("失败", proc.stdout)

    def test_metrics_delegates_arguments_stdout_and_exit_status(self):
        (self.sbx.module / "metrics.sh").write_bytes(b'printf "%s/%s" "$#" "$1"\nexit 7\n')
        (self.sbx.module / "config.conf").unlink()
        for command in ("stats", "mark"):
            proc = self.webui(command)
            self.assertEqual(proc.returncode, 7)
            self.assertEqual(proc.stdout, "1/" + command)


NODE = shutil.which("node")


class WebuiPageTest(unittest.TestCase):
    """保留独立于视觉风格的 HTML 和脚本检查。"""

    @classmethod
    def setUpClass(cls):
        cls.html = PAGE.read_text(encoding="utf-8")

    def test_page_is_pure_lf(self):
        self.assertNotIn(b"\r", PAGE.read_bytes())

    def test_html_tags_are_balanced(self):
        from html.parser import HTMLParser

        void = set("area base br col embed hr img input link meta param source track wbr".split())
        stack = []
        errors = []

        class Checker(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag not in void:
                    stack.append((tag, self.getpos()[0]))

            def handle_endtag(self, tag):
                if tag in void:
                    return
                if not stack or stack[-1][0] != tag:
                    errors.append(f"line {self.getpos()[0]}: unexpected </{tag}> (stack={stack[-3:]})")
                    return
                stack.pop()

        Checker().feed(self.html)
        self.assertEqual(errors, [], "\n".join(errors))
        self.assertEqual(stack, [], f"unclosed tags: {stack}")

    def test_miuix_switches_and_licenses(self):
        for token in ("Analytical_CN", "MIT License", "Permission is hereby granted",
                      "Miuix Web", "Apache License", "Version 2.0"):
            self.assertIn(token, self.html)
        classes = set(" ".join(re.findall(r'class="([^"]+)"', self.html)).split())
        self.assertTrue({"miuix", "mx-card", "mx-switch", "mx-nav"} <= classes)
        keys = re.findall(r'<input\b[^>]*\bdata-key="([^"]+)"', self.html)
        self.assertCountEqual(keys, SPEC_DEFAULTS.keys())
        self.assertNotRegex(self.html, r"<script[^>]*\bsrc\s*=|<link\b[^>]*\bhref\s*=")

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
