#!/system/bin/sh
# 仅凭本次开机的记录回退，卸载不依赖配置仍然存在。
MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
K100PM_LIB_ONLY=1
. "$MODDIR/post-fs-data.sh"
run_tuning uninstall
