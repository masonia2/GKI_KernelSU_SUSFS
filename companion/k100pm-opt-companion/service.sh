#!/system/bin/sh
# =============================================================================
# K100PM-Opt-Companion —— KernelSU late_start service 阶段脚本
#
# 这个阶段不阻塞开机，适合放需要等待、或要等网卡出现之后才能做的工作：
#   1. 再"确认"一遍一次性调优（厂商 rc 可能在两个阶段之间把值改回去）；
#   2. 给当前存在的 wlan0、rmnet_data* 设 fq；
#   3. 启动后台任务：fq 巡检。
#
# 公共函数与用户配置都在 post-fs-data.sh 里，这里以库模式 source，不重复实现。
# K100PM_NO_BACKGROUND=1 时只做第 1、2 步，不启动任何后台循环或延时任务。
# =============================================================================

MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
K100PM_STAGE=service
K100PM_LIB_ONLY=1
. "$MODDIR/post-fs-data.sh"

# ------------------------------ 配置数值整形 --------------------------------
# cfg_uint <变量名> <默认值> <下限>：非数字按默认值，过小抬到下限，杜绝忙轮询。
# QDISC_WATCH_SEC 的 0 是"只跑一次"的约定值，不参与整形。
cfg_uint() {
    eval "_cu_v=\${$1}"
    if ! is_uint "$_cu_v"; then
        _cu_v=$2
        log "配置 $1 取值无效，按默认值 $2 处理"
    elif [ "$_cu_v" -lt "$3" ]; then
        _cu_v=$3
        log "配置 $1 小于下限，按 $3 处理"
    fi
    eval "$1=\$_cu_v"
}

if [ "$QDISC_WATCH_SEC" != "0" ]; then
    cfg_uint QDISC_WATCH_SEC 60 5
fi

# --------------------------------- fq 巡检 ----------------------------------
# net_qdisc_watch：轻量巡检。每轮睡满一个间隔，只处理当时存在的目标接口。
net_qdisc_watch() {
    sleep "$QDISC_WATCH_SEC" || return 0
    while loop_should_continue; do
        net_target_ifaces
        net_apply_fq
        sleep "$QDISC_WATCH_SEC" || return 0
    done
}

# --------------------------------- 主流程 -----------------------------------
k100pm_apply_oneshot

if net_fq_enabled; then
    net_apply_fq_now
else
    log "跳过 fq：未开启网络调优或系统里没有 tc 命令"
fi

if [ "${K100PM_NO_BACKGROUND:-}" = "1" ]; then
    exit 0
fi

# 留下"本次启动标记"：旧的后台任务看到它变了就会自行退出
printf '%s\n' "$$" 2>/dev/null > "$R/dev/.k100pm_opt_companion_runid"

if [ "$QDISC_WATCH_SEC" != "0" ] && net_fq_enabled; then
    net_qdisc_watch &
    log "fq 巡检已启动：每 $QDISC_WATCH_SEC 秒检查一次"
fi

exit 0
