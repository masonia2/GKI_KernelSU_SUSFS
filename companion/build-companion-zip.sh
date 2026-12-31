#!/usr/bin/env bash
# =============================================================================
# build-companion-zip.sh —— 打包 Meridian 模块 ZIP（供 GitHub Actions 使用）
#
# 用法：bash companion/build-companion-zip.sh <输出目录>
# 产物：<输出目录>/Meridian-v<version>.zip 及同名 .zip.sha256
#
# 约定：
#   · ZIP 根目录直接是 module.prop 等文件，不套一层目录，KernelSU 管理器可直接安装；
#   · 只打包下面的发布文件清单，模块目录里的 *.log、__pycache__ 等一律不进包；
#   · 逐字节保持内容，且必须是纯 LF：发现 CRLF 直接失败，绝不悄悄转换；
#   · 固定时间戳与条目顺序，同样的输入必得到同样的 ZIP；
#   · 有 zip 命令就用 zip，没有就回退到 python3 的 zipfile（本机 Windows 也能测）；
#   · 先在临时目录里做完并自检，再搬进输出目录：失败时非零退出且不留半成品。
# =============================================================================
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
MODULE_DIR=$SCRIPT_DIR/k100pm-opt-companion
MODULE_NAME=Meridian
# ZIP 能表示的最早时间是 1980 年，取一个固定的整点保证可重现
FIXED_TIME="2000-01-01 00:00:00 +0000"

# 发布文件清单（也是 ZIP 根目录的条目集合）
RELEASE_FILES=(
    module.prop
    config.conf
    customize.sh
    post-fs-data.sh
    service.sh
    uninstall.sh
    webui.sh
    metrics.sh
    webroot/index.html
    README.md
)

die() {
    printf 'build-companion-zip: 错误: %s\n' "$*" >&2
    exit 1
}

usage() {
    printf '用法: bash companion/build-companion-zip.sh <输出目录>\n' >&2
    exit 2
}

# 找一个能用的 Python 3 解释器（Windows 上 python3 可能只是商店占位符，所以逐个试）
find_python() {
    local candidate
    for candidate in python3 python; do
        command -v "$candidate" >/dev/null 2>&1 || continue
        if "$candidate" -c 'import sys, zipfile; sys.exit(0 if sys.version_info >= (3, 8) else 1)' >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    return 1
}

# ------------------------------- 参数与校验 ---------------------------------
[ $# -eq 1 ] || usage
OUT_DIR=$1
TOOL=${K100PM_COMPANION_ZIP:-auto}
case $TOOL in
    auto|zip|python) ;;
    *) die "K100PM_COMPANION_ZIP 只能是 auto、zip 或 python，当前为 '$TOOL'" ;;
esac

[ -d "$MODULE_DIR" ] || die "找不到模块目录: $MODULE_DIR"
[ -e "$OUT_DIR" ] && [ ! -d "$OUT_DIR" ] && die "输出路径已存在且不是目录: $OUT_DIR"

for name in "${RELEASE_FILES[@]}"; do
    [ -f "$MODULE_DIR/$name" ] || die "模块缺少发布文件: $name"
    if LC_ALL=C grep -q -F $'\r' "$MODULE_DIR/$name"; then
        die "$name 含有 CR（CRLF 换行）：模块文件必须逐字节保持 LF"
    fi
done

version=$(sed -n 's/^version=//p' "$MODULE_DIR/module.prop" | head -n 1)
[[ $version =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] || die "module.prop 的 version 取值非法: '$version'"

# ------------------------------- 暂存与打包 ---------------------------------
WORK=$(mktemp -d "${TMPDIR:-/tmp}/k100pm-companion-zip.XXXXXX") || die "无法创建临时目录"
trap 'rm -rf -- "$WORK"' EXIT

STAGE=$WORK/stage
mkdir -- "$STAGE"
for name in "${RELEASE_FILES[@]}"; do
    mkdir -p -- "$STAGE/$(dirname -- "$name")"
    cp -- "$MODULE_DIR/$name" "$STAGE/$name"
done

ZIP_NAME=$MODULE_NAME-v$version.zip
ZIP_PATH=$WORK/$ZIP_NAME
PY=

use_zip=0
case $TOOL in
    zip) use_zip=1 ;;
    python) ;;
    *) command -v zip >/dev/null 2>&1 && use_zip=1 ;;
esac

if [ "$use_zip" = 1 ]; then
    command -v zip >/dev/null 2>&1 || die "指定使用 zip，但系统里没有 zip 命令"
    find "$STAGE" -type f -exec touch -d "$FIXED_TIME" -- {} +
    # -X 不写入 uid/gid 等扩展字段；TZ=UTC 让 DOS 时间戳不随机器时区变化
    # Info-ZIP 的 zip 不允许在归档名前放 --，这里所有参数都不以 - 开头
    (cd -- "$STAGE" && TZ=UTC zip -X -9 -q "$ZIP_PATH" "${RELEASE_FILES[@]}") ||
        die "zip 打包失败"
else
    PY=$(find_python) || die "既没有 zip 命令，也找不到 python3，无法打包"
    "$PY" - "$ZIP_PATH" "$STAGE" "${RELEASE_FILES[@]}" <<'PY' || die "python 打包失败"
import pathlib
import sys
import zipfile

out, stage, names = sys.argv[1], pathlib.Path(sys.argv[2]), sys.argv[3:]
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
    for name in sorted(names):
        info = zipfile.ZipInfo(name, date_time=(2000, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.create_system = 3  # Unix：这样 external_attr 的高 16 位才按权限位解释
        info.external_attr = (0o755 if name.endswith(".sh") else 0o644) << 16
        archive.writestr(info, (stage / name).read_bytes())
PY
fi

# --------------------------------- 自检 -------------------------------------
if [ -z "$PY" ]; then
    PY=$(find_python) || true
fi
if [ -n "$PY" ]; then
    "$PY" - "$ZIP_PATH" "${RELEASE_FILES[@]}" <<'PY' || die "ZIP 自检失败"
import sys
import zipfile

path, names = sys.argv[1], sys.argv[2:]
with zipfile.ZipFile(path) as archive:
    broken = archive.testzip()
    if broken:
        sys.exit(f"条目损坏: {broken}")
    if sorted(archive.namelist()) != sorted(names):
        sys.exit(f"条目集合不对: {sorted(archive.namelist())}")
    for name in names:
        if b"\r" in archive.read(name):
            sys.exit(f"{name} 含有 CR")
PY
fi

# ------------------------------ 校验和与落盘 ---------------------------------
if command -v sha256sum >/dev/null 2>&1; then
    # 只取哈希字段，再按 sha256sum 的"哈希 两个空格 文件名"格式自己排版，
    # 避免 Windows 版 sha256sum 在二进制模式下输出 "*文件名"
    checksum=$(sha256sum -- "$ZIP_PATH" | awk '{print $1}')
elif [ -n "$PY" ]; then
    checksum=$("$PY" -c 'import hashlib, sys; print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())' "$ZIP_PATH")
else
    die "没有 sha256sum 也没有 python3，无法计算 SHA256"
fi
[ -n "$checksum" ] || die "SHA256 计算结果为空"
printf '%s  %s\n' "$checksum" "$ZIP_NAME" > "$WORK/$ZIP_NAME.sha256"

mkdir -p -- "$OUT_DIR" || die "无法创建输出目录: $OUT_DIR"
mv -f -- "$ZIP_PATH" "$WORK/$ZIP_NAME.sha256" "$OUT_DIR/" || die "移动产物到输出目录失败"

printf '%s\n' "$OUT_DIR/$ZIP_NAME" "$OUT_DIR/$ZIP_NAME.sha256"
