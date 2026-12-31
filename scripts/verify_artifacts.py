#!/usr/bin/env python3
"""Post-build quality gate for K100 Pro Max GKI artifacts.

Combines best-practice positive & negative verification gates:
- WildKernels fragment checks (KSU / SUSFS / NoMount / BBG / NET / Misc)
- op15-gki-kernel binary & Play Integrity negative guards (no DEVTMPFS / POSIX_MQUEUE / USER_NS / KPM / FANOTIFY)
- Stock ABI preservation checks (CONFIG_KASAN_HW_TAGS=y, no BBRv3 CRC shift)
- AnyKernel3 layout & kernel Image banner verification
- Optimization-branch gates (``--opt``): NTFS3, ADIOS, stock CUBIC, power defaults and Meridian ZIP
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from pathlib import Path

REQUIRED_ON = {
    "CONFIG_KSU": "y",
    "CONFIG_KSU_SUSFS": "y",
    "CONFIG_NOMOUNT": "y",
    "CONFIG_BBG": "y",
    "CONFIG_TCP_CONG_BBR": "y",
    "CONFIG_DEFAULT_TCP_CONG": '"bbr"',
    "CONFIG_NET_SCH_FQ": "y",
    "CONFIG_NET_SCH_FQ_CODEL": "y",
    "CONFIG_NET_SCH_CAKE": "y",
    "CONFIG_IP_SET": "y",
    "CONFIG_IP6_NF_NAT": "y",
    "CONFIG_CIFS": "y",
    "CONFIG_WIREGUARD": "y",
    "CONFIG_OVERLAY_FS": "y",
    "CONFIG_TMPFS_XATTR": "y",
    "CONFIG_TMPFS_POSIX_ACL": "y",
    "CONFIG_KALLSYMS_ALL": "y",
    "CONFIG_ARM64_4K_PAGES": "y",
    "CONFIG_KASAN_HW_TAGS": "y",
    "CONFIG_LIST_HARDENED": "y",
}

# Negative guards to protect Play Integrity, ABI, and minimal attack surface
REQUIRED_OFF = [
    "CONFIG_KPM",
    "CONFIG_FANOTIFY",
    "CONFIG_DEVTMPFS",
    "CONFIG_POSIX_MQUEUE",
    "CONFIG_USER_NS",
    "CONFIG_ARM64_16K_PAGES",
    "CONFIG_TCP_CONG_BBR3",
]

# Optimization-branch gates (feat/k100pm-optimizations), enforced only with --opt.
# The default baseline above must stay unchanged for the stock-equivalent build.
OPT_REQUIRED_ON = {
    "CONFIG_MQ_IOSCHED_ADIOS": "y",
    "CONFIG_WQ_POWER_EFFICIENT_DEFAULT": "y",
    "CONFIG_NTFS3_FS": "y",
    "CONFIG_INIT_ON_ALLOC_DEFAULT_ON": "y",
}
OPT_REQUIRED_OFF = ["CONFIG_MQ_IOSCHED_DEFAULT_ADIOS", "CONFIG_SUSPEND_SKIP_SYNC"]
OPT_NET_ON = {
    "CONFIG_TCP_CONG_CUBIC": "y",
    "CONFIG_DEFAULT_CUBIC": "y",
    "CONFIG_DEFAULT_TCP_CONG": '"cubic"',
}
OPT_NET_OFF = ["CONFIG_DEFAULT_BBR", "CONFIG_TCP_CONG_BIC", "CONFIG_TCP_CONG_WESTWOOD", "CONFIG_TCP_CONG_HTCP"]
OPT_ADIOS_SYMBOLS = {"CONFIG_MQ_IOSCHED_ADIOS", "CONFIG_MQ_IOSCHED_DEFAULT_ADIOS"}
OPT_POWER_SYMBOLS = {"CONFIG_WQ_POWER_EFFICIENT_DEFAULT"}

# Optional debug trims; each is asserted only when its --expect-* flag is given.
TRIM_DEBUG_OFF = ["CONFIG_PM_DEBUG", "CONFIG_PM_ADVANCED_DEBUG", "CONFIG_PM_SLEEP_DEBUG"]
TRIM_SCHED_DEBUG_OFF = ["CONFIG_SCHEDSTATS", "CONFIG_SCHED_DEBUG"]

# Meridian module ZIP: flashable layout, LF-only bytes, stable identity
COMPANION_ID = "k100pm_opt_companion"
COMPANION_REQUIRED = ("module.prop", "config.conf", "post-fs-data.sh", "service.sh", "metrics.sh", "uninstall.sh")
COMPANION_OPTIONAL = ("README.md", "boot-completed.sh", "customize.sh", "webui.sh", "webroot/index.html")


def parse_config(config_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in config_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("# ") and line.endswith(" is not set"):
            key = line[2 : -len(" is not set")].strip()
            values[key] = "n"
        elif "=" in line and not line.startswith("#"):
            key, val = line.split("=", 1)
            values[key.strip()] = val.strip()
    return values


def _report(key: str, want: str, got: str, errors: list[str], negative: bool = False) -> None:
    ok = got == want
    mark = "PASS" if ok else "FAIL"
    if negative:
        print(f"  [{mark}] (负向) {key}: 期望=关闭/未定义 实际={got}")
        if not ok:
            errors.append(f"negative guard {key}: expected off, got {got}")
        return
    print(f"  [{mark}] {key}: 期望={want} 实际={got}")
    if not ok:
        errors.append(f"{key}: expected {want}, got {got}")


def check_config(
    config_path: Path,
    expect_net: bool = True,
    opt: bool = False,
    opt_skip: set[str] | None = None,
    extra_off: list[str] | None = None,
) -> list[str]:
    errors: list[str] = []
    cfg = parse_config(config_path)
    skip = opt_skip or set()

    net_only = {"CONFIG_DEFAULT_TCP_CONG", "CONFIG_NET_SCH_CAKE", "CONFIG_IP_SET", "CONFIG_IP6_NF_NAT", "CONFIG_CIFS"}
    print(f"=== .config 正/负向门禁检查: {config_path}{' [opt]' if opt else ''} ===")
    required = REQUIRED_ON.copy()
    if opt and expect_net:
        required.update(OPT_NET_ON)
    for key, want in required.items():
        if not expect_net and key in net_only:
            continue
        _report(key, want, cfg.get(key, "<missing>"), errors)

    off = list(REQUIRED_OFF)
    if opt:
        for key, want in OPT_REQUIRED_ON.items():
            if key not in skip:
                _report(key, want, cfg.get(key, "<missing>"), errors)
        off += [key for key in OPT_REQUIRED_OFF if key not in skip]
        if expect_net:
            off += OPT_NET_OFF
    off += list(extra_off or [])
    for key in off:
        _report(key, "n", cfg.get(key, "n"), errors, negative=True)
    return errors


def check_image(image_path: Path, expected_ts: str = "", expect_adios: bool = False) -> list[str]:
    errors: list[str] = []
    blob = image_path.read_bytes()
    print(f"\n=== Image 二进制检查: {image_path} ({len(blob)} bytes) ===")

    checks = [
        ("ARM64 Image magic", blob[56:60] == b"ARMd"),
        ("SUSFS 标记存在", b"susfs" in blob.lower()),
        ("KernelSU 标记存在", b"kernelsu" in blob.lower() or b"ksud" in blob.lower()),
        ("kasan_flag_enabled 符号存在", b"kasan_flag_enabled" in blob),
    ]
    if expect_adios:
        # The iosched registers under its literal name, so a built-in ADIOS leaves it in .rodata.
        checks.append(("ADIOS I/O 调度器已内置", b"adios" in blob.lower()))
    for label, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        if not ok:
            errors.append(f"Image check failed: {label}")

    banner_m = re.search(rb"Linux version ([^\x00\n]{10,400})", blob)
    if banner_m:
        banner = f"Linux version {banner_m.group(1).decode('utf-8', 'replace').strip()}"
        print(f"  [INFO] Banner: {banner}")
        if "-dirty" in banner or "-Wild" in banner:
            errors.append(f"Banner contains dirty/brand suffix: {banner}")
            print("  [FAIL] Banner 包含 -dirty 或 -Wild 后缀")
        else:
            print("  [PASS] Banner 无 -dirty / -Wild 后缀")
        if "kleaf@build-host" in banner:
            print("  [PASS] 构建主机身份匹配 kleaf@build-host")
        else:
            print("  [WARN] 构建主机身份不是 kleaf@build-host，请检查 KBUILD_BUILD_USER/HOST")
        if expected_ts:
            if expected_ts in banner:
                print(f"  [PASS] 编译时间戳精确匹配: {expected_ts}")
            else:
                errors.append(f"Timestamp mismatch: expected '{expected_ts}' in '{banner}'")
                print(f"  [FAIL] 编译时间戳不匹配: 期望 '{expected_ts}'")
    else:
        errors.append("No Linux version banner found in Image")
        print("  [FAIL] 未在 Image 中找到 Linux version banner")
    return errors


def check_ak3_zip(zip_path: Path) -> list[str]:
    errors: list[str] = []
    print(f"\n=== AnyKernel3 ZIP 结构检查: {zip_path} ===")
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
    for required in ("anykernel.sh", "Image"):
        ok = required in names
        print(f"  [{'PASS' if ok else 'FAIL'}] ZIP 根目录包含 {required}")
        if not ok:
            errors.append(f"AnyKernel3 zip missing root entry: {required}")
    return errors


def check_companion_zip(zip_path: Path) -> list[str]:
    """Gate the Meridian ZIP: flashable layout, LF-only bytes, stable identity."""
    errors: list[str] = []
    print(f"\n=== 伴侣模块 ZIP 检查: {zip_path} ===")
    with zipfile.ZipFile(zip_path) as zf:
        infos = [info for info in zf.infolist() if not info.is_dir()]
        names = {info.filename for info in infos}

        for required in COMPANION_REQUIRED:
            ok = required in names
            print(f"  [{'PASS' if ok else 'FAIL'}] ZIP 根目录包含 {required}")
            if not ok:
                errors.append(f"companion zip missing root entry: {required}")

        unexpected = sorted(names - set(COMPANION_REQUIRED) - set(COMPANION_OPTIONAL))
        if unexpected:
            print(f"  [FAIL] 包含非发布文件: {', '.join(unexpected)}")
            errors.append(f"companion zip has unexpected entries: {unexpected}")
        else:
            print("  [PASS] 无多余文件、无嵌套目录")

        crlf = [info.filename for info in infos if b"\r" in zf.read(info)]
        if crlf:
            print(f"  [FAIL] 含 CR 字节（必须纯 LF）: {', '.join(crlf)}")
            errors.append(f"companion zip entries contain CR bytes: {crlf}")
        else:
            print("  [PASS] 全部文件纯 LF")

        props: dict[str, str] = {}
        if "module.prop" in names:
            for raw in zf.read("module.prop").decode("utf-8", "replace").splitlines():
                if "=" in raw:
                    key, val = raw.split("=", 1)
                    props[key.strip()] = val.strip()
            ok = props.get("id") == COMPANION_ID
            print(f"  [{'PASS' if ok else 'FAIL'}] module.prop id={props.get('id', '<missing>')}（期望 {COMPANION_ID}）")
            if not ok:
                errors.append(f"companion module id mismatch: expected {COMPANION_ID}, got {props.get('id')}")
            for key, expected in (("name", "Meridian"), ("version", "1.2.0")):
                if props.get(key) != expected:
                    errors.append(f"companion module.prop {key}: expected {expected}, got {props.get(key)}")
            if not props.get("versionCode"):
                errors.append("companion module.prop missing versionCode")

        if "config.conf" in names:
            config = zf.read("config.conf")
            if re.search(rb"(?m)^[ \t]*(ENABLE_VM|MGLRU_MIN_TTL_MS)[ \t]*=", config):
                errors.append("companion config.conf contains obsolete memory controls")

    sha_path = zip_path.with_name(zip_path.name + ".sha256")
    if sha_path.exists():
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        fields = sha_path.read_text(encoding="utf-8", errors="replace").split()
        recorded = fields[0] if fields else "<empty>"
        ok = digest == recorded
        print(f"  [{'PASS' if ok else 'FAIL'}] .sha256 校验")
        if not ok:
            errors.append(f"companion zip sha256 mismatch: recorded {recorded}, actual {digest}")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="K100 Pro Max GKI 构建产物本地质检")
    parser.add_argument("--config", type=Path, help="BuildInfo 中的 built.config 路径")
    parser.add_argument("--image", type=Path, help="AnyKernel3 解压出的 Image 路径")
    parser.add_argument("--ak3-zip", type=Path, help="待刷入的 AnyKernel3 ZIP 路径")
    parser.add_argument("--expect-timestamp", default="", help="期望的原厂编译时间戳")
    parser.add_argument("--no-net", action="store_true", help="如果本次关闭了 use_net 则跳过网络项检查")
    parser.add_argument("--opt", action="store_true", help="K100PM 标准门禁，检查 NTFS3、ADIOS、CUBIC、节能与原厂同步默认值")
    parser.add_argument("--expect-trim-debug", action="store_true", help="要求 PM_DEBUG / PM_ADVANCED_DEBUG / PM_SLEEP_DEBUG 已关闭")
    parser.add_argument("--expect-trim-sched-debug", action="store_true", help="要求 SCHEDSTATS / SCHED_DEBUG 已关闭")
    parser.add_argument("--opt-no-adios", action="store_true", help="本次关闭了 use_adios，跳过 ADIOS 相关断言")
    parser.add_argument("--opt-no-power", action="store_true", help="本次关闭了 use_power_opts，跳过工作队列节能断言")
    parser.add_argument("--check-companion-zip", type=Path, help="校验 Meridian 模块 ZIP")
    args = parser.parse_args()

    if not any([args.config, args.image, args.ak3_zip, args.check_companion_zip]):
        parser.error("请至少提供 --config / --image / --ak3-zip / --check-companion-zip 之一")

    opt_skip: set[str] = set()
    if args.opt_no_adios:
        opt_skip |= OPT_ADIOS_SYMBOLS
    if args.opt_no_power:
        opt_skip |= OPT_POWER_SYMBOLS
    extra_off: list[str] = []
    if args.expect_trim_debug:
        extra_off += TRIM_DEBUG_OFF
    if args.expect_trim_sched_debug:
        extra_off += TRIM_SCHED_DEBUG_OFF

    errors: list[str] = []
    if args.config:
        errors.extend(
            check_config(args.config, expect_net=not args.no_net, opt=args.opt, opt_skip=opt_skip, extra_off=extra_off)
        )
    if args.image:
        errors.extend(check_image(args.image, expected_ts=args.expect_timestamp, expect_adios=args.opt and not args.opt_no_adios))
    if args.ak3_zip:
        errors.extend(check_ak3_zip(args.ak3_zip))
    if args.check_companion_zip:
        errors.extend(check_companion_zip(args.check_companion_zip))

    print("\n=== 质检结论 ===")
    if errors:
        print(f"FAIL ({len(errors)} 项未通过):")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("PASS: 所有已执行门禁全部通过！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
