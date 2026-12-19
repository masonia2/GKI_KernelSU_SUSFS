#!/usr/bin/env python3
"""Post-build quality gate for K100 Pro Max GKI artifacts.

Combines best-practice positive & negative verification gates:
- WildKernels fragment checks (KSU / SUSFS / NoMount / BBG / NET / Misc)
- op15-gki-kernel binary & Play Integrity negative guards (no DEVTMPFS / POSIX_MQUEUE / USER_NS / KPM / FANOTIFY)
- Stock ABI preservation checks (CONFIG_KASAN_HW_TAGS=y, no BBRv3 CRC shift)
- AnyKernel3 layout & kernel Image banner verification
"""

from __future__ import annotations

import argparse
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


def check_config(config_path: Path, expect_net: bool = True) -> list[str]:
    errors: list[str] = []
    cfg = parse_config(config_path)

    net_only = {"CONFIG_DEFAULT_TCP_CONG", "CONFIG_NET_SCH_CAKE", "CONFIG_IP_SET", "CONFIG_IP6_NF_NAT", "CONFIG_CIFS"}
    print(f"=== .config 正/负向门禁检查: {config_path} ===")
    for key, want in REQUIRED_ON.items():
        if not expect_net and key in net_only:
            continue
        got = cfg.get(key, "<missing>")
        ok = got == want
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {key}: 期望={want} 实际={got}")
        if not ok:
            errors.append(f"{key}: expected {want}, got {got}")

    for key in REQUIRED_OFF:
        got = cfg.get(key, "n")
        ok = got == "n"
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] (负向) {key}: 期望=关闭/未定义 实际={got}")
        if not ok:
            errors.append(f"negative guard {key}: expected off, got {got}")
    return errors


def check_image(image_path: Path, expected_ts: str = "") -> list[str]:
    errors: list[str] = []
    blob = image_path.read_bytes()
    print(f"\n=== Image 二进制检查: {image_path} ({len(blob)} bytes) ===")

    checks = [
        ("ARM64 Image magic", blob[56:60] == b"ARMd"),
        ("SUSFS 标记存在", b"susfs" in blob.lower()),
        ("KernelSU 标记存在", b"kernelsu" in blob.lower() or b"ksud" in blob.lower()),
        ("kasan_flag_enabled 符号存在", b"kasan_flag_enabled" in blob),
    ]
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


def main() -> int:
    parser = argparse.ArgumentParser(description="K100 Pro Max GKI 构建产物本地质检")
    parser.add_argument("--config", type=Path, help="BuildInfo 中的 built.config 路径")
    parser.add_argument("--image", type=Path, help="AnyKernel3 解压出的 Image 路径")
    parser.add_argument("--ak3-zip", type=Path, help="待刷入的 AnyKernel3 ZIP 路径")
    parser.add_argument("--expect-timestamp", default="", help="期望的原厂编译时间戳")
    parser.add_argument("--no-net", action="store_true", help="如果本次关闭了 use_net 则跳过网络项检查")
    args = parser.parse_args()

    if not any([args.config, args.image, args.ak3_zip]):
        parser.error("请至少提供 --config / --image / --ak3-zip 之一")

    errors: list[str] = []
    if args.config:
        errors.extend(check_config(args.config, expect_net=not args.no_net))
    if args.image:
        errors.extend(check_image(args.image, expected_ts=args.expect_timestamp))
    if args.ak3_zip:
        errors.extend(check_ak3_zip(args.ak3_zip))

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
