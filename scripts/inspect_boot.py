#!/usr/bin/env python3
"""Inspect a stock Android GKI boot.img (header v3/v4) and update pipeline defaults.

Pure Python standard library (zero third-party dependencies).
Extracts exact kernel banner, release string, KMI, page size, build timestamp,
and embedded IKCONFIG (CONFIG_*) for K100 Pro Max / GKI 2.0 workflows.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import struct
import sys
from pathlib import Path

MONTH_TO_PATCH = {
    # Fallback hint only; real mapping comes from .github/config/android16-6.12.json
}

_SCRIPT_PARENT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = _SCRIPT_PARENT if (_SCRIPT_PARENT / ".github" / "workflows").is_dir() else _SCRIPT_PARENT / "GKI_KernelSU_SUSFS"
DEFAULT_PIPELINE = DEFAULT_REPO / ".github" / "workflows" / "k100pm-pipeline.yml"
DEFAULT_STOCK_CFG = DEFAULT_REPO / "config" / "stock_defconfig"

IMPORTANT_CONFIGS = [
    "CONFIG_LOCALVERSION",
    "CONFIG_LOCALVERSION_AUTO",
    "CONFIG_ARM64_4K_PAGES",
    "CONFIG_ARM64_16K_PAGES",
    "CONFIG_KALLSYMS_ALL",
    "CONFIG_KASAN_HW_TAGS",
    "CONFIG_LIST_HARDENED",
    "CONFIG_TCP_CONG_BBR",
    "CONFIG_TCP_CONG_CUBIC",
    "CONFIG_DEFAULT_TCP_CONG",
    "CONFIG_NET_SCH_FQ",
    "CONFIG_NET_SCH_FQ_CODEL",
    "CONFIG_NET_SCH_CAKE",
    "CONFIG_WIREGUARD",
    "CONFIG_IP_SET",
    "CONFIG_IP6_NF_NAT",
    "CONFIG_CIFS",
    "CONFIG_OVERLAY_FS",
    "CONFIG_TMPFS_XATTR",
    "CONFIG_TMPFS_POSIX_ACL",
    "CONFIG_DEVTMPFS",
    "CONFIG_POSIX_MQUEUE",
    "CONFIG_USER_NS",
    "CONFIG_FANOTIFY",
    "CONFIG_LSM",
]


def parse_boot_img(boot_path: Path) -> tuple[dict, str | None]:
    data = boot_path.read_bytes()
    if data[:8] != b"ANDROID!":
        raise ValueError(f"Unsupported image magic: {data[:8]!r} (expected b'ANDROID!')")

    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<IIII", data, 8)
    header_version = struct.unpack_from("<I", data, 40)[0]
    cmdline = data[44 : 44 + 1536].split(b"\x00", 1)[0].decode("utf-8", "replace")

    if header_version not in (3, 4):
        raise ValueError(f"Expected boot header v3/v4 for GKI, got v{header_version}")

    page_size = 4096
    kernel_offset = ((header_size + page_size - 1) // page_size) * page_size
    kernel_raw = data[kernel_offset : kernel_offset + kernel_size]

    if kernel_raw[:2] == b"\x1f\x8b":
        compression = "gzip"
        kernel_blob = gzip.decompress(kernel_raw)
    elif kernel_raw[56:60] == b"ARMd":
        compression = "uncompressed-arm64-image"
        kernel_blob = kernel_raw
    else:
        compression = "unknown"
        kernel_blob = kernel_raw

    banner_match = re.search(rb"Linux version ([^\x00\n]{10,400})", kernel_blob)
    full_banner = f"Linux version {banner_match.group(1).decode('utf-8', 'replace').strip()}" if banner_match else ""

    release_match = re.search(r"^Linux version (\S+)", full_banner)
    release_string = release_match.group(1) if release_match else ""

    ts_match = re.search(r"#\d+\s+SMP(?:\s+PREEMPT(?:_RT)?)?\s+([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2}\s+UTC\s+\d{4})", full_banner)
    build_timestamp = ts_match.group(1) if ts_match else ""

    ver_match = re.match(r"^(\d+)\.(\d+)\.(\d+)-android(\d+)", release_string)
    kernel_family = ""
    major_minor = ""
    sublevel = ""
    android_gen = ""
    if ver_match:
        major, minor, sublevel, android_gen = ver_match.groups()
        major_minor = f"{major}.{minor}"
        kernel_family = f"{major}.{minor}.x-android{android_gen}"

    page_mode = "16k" if release_string.endswith("-16k") else "4k"
    if "-16k" not in release_string and "-4k" not in release_string:
        page_mode = "unknown"

    st = kernel_blob.find(b"IKCFG_ST")
    ed = kernel_blob.find(b"IKCFG_ED", st if st != -1 else 0)
    ikconfig: str | None = None
    config_flags: dict[str, str] = {}
    root_markers: list[str] = []

    if st != -1 and ed != -1:
        ikconfig = gzip.decompress(kernel_blob[st + 8 : ed]).decode("utf-8", "replace")
        for line in ikconfig.splitlines():
            if re.search(r"CONFIG_KSU|SCHED_BORE|SUSFS|CONFIG_NOMOUNT|CONFIG_BBG|CONFIG_KPM", line):
                root_markers.append(line)
            for key in IMPORTANT_CONFIGS:
                if line.startswith(f"{key}="):
                    config_flags[key] = line.split("=", 1)[1]
                elif line == f"# {key} is not set":
                    config_flags[key] = "not set"
        if page_mode == "unknown":
            if config_flags.get("CONFIG_ARM64_16K_PAGES") == "y":
                page_mode = "16k"
            elif config_flags.get("CONFIG_ARM64_4K_PAGES") == "y":
                page_mode = "4k"

    info = {
        "boot_image": str(boot_path),
        "file_size_bytes": len(data),
        "header_version": header_version,
        "header_size": header_size,
        "kernel_size_bytes": kernel_size,
        "ramdisk_size_bytes": ramdisk_size,
        "kernel_compression": compression,
        "cmdline": cmdline,
        "avb_footer_present": b"AVBf" in data[-4096:],
        "full_banner": full_banner,
        "release_string": release_string,
        "kernel_family": kernel_family,
        "android_gen": f"android{android_gen}" if android_gen else "",
        "major_minor": major_minor,
        "sublevel": sublevel,
        "page_size": page_mode,
        "build_timestamp": build_timestamp,
        "has_kernelsu_binary_marker": (b"kernelsu" in kernel_blob.lower() or b"ksud" in kernel_blob.lower()),
        "has_susfs_binary_marker": (b"susfs" in kernel_blob.lower()),
        "ikconfig_present": ikconfig is not None,
        "ikconfig_lines": len(ikconfig.splitlines()) if ikconfig else 0,
        "ikconfig_root_markers": root_markers,
        "important_configs": config_flags,
        "recommended_os_patch_level": lookup_patch_date(DEFAULT_REPO, major_minor, android_gen, sublevel),
    }
    return info, ikconfig


def lookup_patch_date(repo_dir: Path, major_minor: str, android_gen: str, sublevel: str) -> str:
    if not (major_minor and android_gen and sublevel):
        return ""
    cfg_path = repo_dir / ".github" / "config" / f"android{android_gen}-{major_minor}.json"
    if not cfg_path.is_file():
        return sublevel
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    matches = [
        row["date"]
        for row in data.get("include", [])
        if not row.get("disabled") and str(row.get("sublevel")) == str(sublevel)
    ]
    return matches[0] if len(matches) == 1 else (sublevel if not matches else matches[-1])


def update_pipeline_defaults(pipeline_path: Path, info: dict) -> None:
    text = pipeline_path.read_text(encoding="utf-8")
    replacements = {
        "kernel_build_version": info["kernel_family"],
        "os_patch_level": info["recommended_os_patch_level"],
        "page_size": info["page_size"] if info["page_size"] in ("4k", "16k") else "4k",
        "custom_build_timestamp": info["build_timestamp"],
        "stock_release_string": info["release_string"],
    }
    for key, val in replacements.items():
        if not val:
            continue
        pattern = rf"(^\s{{6}}{re.escape(key)}:\n(?:\s{{8}}.*\n)*?\s{{8}}default:\s*)(.+)$"
        quoted = f'"{val}"' if key in ("os_patch_level", "custom_build_timestamp", "stock_release_string") else val
        new_text, count = re.subn(pattern, rf"\g<1>{quoted}", text, count=1, flags=re.MULTILINE)
        if count != 1:
            raise RuntimeError(f"Failed to update default for '{key}' in {pipeline_path} (matches={count})")
        text = new_text
    pipeline_path.write_text(text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="解析原厂 GKI boot.img 并生成流水线参数")
    parser.add_argument("boot_img", type=Path, help="原厂 boot.img 路径")
    parser.add_argument("--out-json", type=Path, help="输出 JSON 档案路径")
    parser.add_argument(
        "--update-stock-config",
        action="store_true",
        help="将提取的 IKCONFIG 写入 GKI_KernelSU_SUSFS/config/stock_defconfig",
    )
    parser.add_argument(
        "--update-pipeline",
        action="store_true",
        help="将提取的家族/补丁月份/时间戳/原厂串写回 k100pm-pipeline.yml 默认值",
    )
    parser.add_argument("--gh-repo", default="YOUR_USERNAME/GKI_KernelSU_SUSFS", help="用于打印 gh workflow run 命令")
    args = parser.parse_args()

    if not args.boot_img.is_file():
        print(f"ERROR: boot.img not found: {args.boot_img}", file=sys.stderr)
        return 1

    info, ikconfig = parse_boot_img(args.boot_img)

    print("=== 原厂 boot.img 核验报告 ===")
    print(f"文件大小:       {info['file_size_bytes']} bytes (header v{info['header_version']})")
    print(f"内核大小/格式:  {info['kernel_size_bytes']} bytes / {info['kernel_compression']}")
    print(f"AVB Footer:     {'存在' if info['avb_footer_present'] else '未检测到'}")
    print(f"完整 Banner:    {info['full_banner']}")
    print(f"uname -r:       {info['release_string']}")
    print(f"内核家族:       {info['kernel_family']}  (页大小: {info['page_size']})")
    print(f"推荐补丁月份:   {info['recommended_os_patch_level']}")
    print(f"编译时间戳:     {info['build_timestamp']}")
    print(f"纯净度检查:     KSU={info['has_kernelsu_binary_marker']} / SUSFS={info['has_susfs_binary_marker']}")
    print(f"IKCONFIG:       {'找到 (' + str(info['ikconfig_lines']) + ' 行)' if info['ikconfig_present'] else '未找到'}")
    if info["ikconfig_root_markers"]:
        print(f"警告: IKCONFIG 含有异常标记: {info['ikconfig_root_markers']}")

    print("\n--- 关键内核开关快照 ---")
    for key in IMPORTANT_CONFIGS:
        if key in info["important_configs"]:
            print(f"  {key} = {info['important_configs'][key]}")

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\n[+] 已写入档案: {args.out_json}")

    if args.update_stock_config:
        if not ikconfig:
            print("ERROR: 未找到 IKCONFIG，无法更新 stock_defconfig", file=sys.stderr)
            return 2
        if info["has_kernelsu_binary_marker"] or info["has_susfs_binary_marker"] or info["ikconfig_root_markers"]:
            print("ERROR: 输入 boot.img 疑似非纯净原厂镜像，拒绝写入 stock_defconfig", file=sys.stderr)
            return 2
        DEFAULT_STOCK_CFG.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_STOCK_CFG.write_text(ikconfig, encoding="utf-8", newline="\n")
        print(f"[+] 已更新原厂伪装配置: {DEFAULT_STOCK_CFG}")

    if args.update_pipeline:
        update_pipeline_defaults(DEFAULT_PIPELINE, info)
        print(f"[+] 已更新流水线默认值: {DEFAULT_PIPELINE}")

    print("\n--- 一键触发云端构建命令 (GitHub CLI) ---")
    print(
        "gh workflow run k100pm-pipeline.yml \\\n"
        f"  -R {args.gh_repo} \\\n"
        "  --ref main \\\n"
        f"  -f kernel_build_version={info['kernel_family']} \\\n"
        f"  -f os_patch_level={info['recommended_os_patch_level']} \\\n"
        f"  -f page_size={info['page_size']} \\\n"
        f"  -f custom_build_timestamp=\"{info['build_timestamp']}\" \\\n"
        f"  -f stock_release_string=\"{info['release_string']}\""
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
