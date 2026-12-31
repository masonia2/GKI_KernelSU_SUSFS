#!/system/bin/sh
# 设备就绪后补齐早期缺失的节点，并只处理当前可见的网卡一次。
MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
K100PM_LIB_ONLY=1
. "$MODDIR/post-fs-data.sh"
run_tuning service
