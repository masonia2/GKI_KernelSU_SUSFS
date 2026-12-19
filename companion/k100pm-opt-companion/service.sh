#!/system/bin/sh
# =============================================================================
# K100PM-Opt-Companion —— KernelSU late_start service 阶段脚本
#
# 这个阶段不阻塞开机，适合放需要等待、或要等网卡出现之后才能做的工作：
#   1. 再"确认"一遍一次性调优（厂商 rc 可能在两个阶段之间把值改回去）；
#   2. 给当前存在的 wlan0、rmnet_data* 设 fq；
#   3. 启动后台任务：fq 巡检、zram 闲置页二段重压缩。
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
# QDISC_WATCH_SEC 与 ZRAM_RECOMP_INTERVAL_SEC 的 0 是"只跑一次"的约定值，不参与整形。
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
cfg_uint ZRAM_RECOMP_DELAY_SEC 300 1
# 闲置宽限期不小于 60 秒：越短，被判为闲置而重压缩的页越多（省内存更多、CPU 突发更大、
# 之后缺页解压略慢）；越长只压更冷的页（更省 CPU、省内存效果较弱）。
cfg_uint ZRAM_RECOMP_IDLE_SEC 60 60
if [ "$ZRAM_RECOMP_INTERVAL_SEC" != "0" ]; then
    cfg_uint ZRAM_RECOMP_INTERVAL_SEC 0 60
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

# ----------------------------- zram 二段重压缩 ------------------------------
# zram_recomp_once：标记闲置 → 等热页"翻身" → 只对仍闲置的页触发重压缩。
# 触发前重新核对前置条件（mmd 可能是在这之后才启动的）。
zram_recomp_once() {
    zram_section_ok && zram_setup_recomp || return 1
    case "$ZRAM_RECOMP_TYPE" in
        idle|huge_idle)
            write_node /sys/block/zram0/idle all zram0/idle || return 1
            sleep "$ZRAM_RECOMP_IDLE_SEC" || return 1
            loop_should_continue || return 1
            ;;
    esac
    write_node /sys/block/zram0/recompress "type=$ZRAM_RECOMP_TYPE" zram0/recompress
}

# zram_recomp_task：开机延时一次；配置了周期才低频重复，否则只跑一次
zram_recomp_task() {
    sleep "$ZRAM_RECOMP_DELAY_SEC" || return 0
    while loop_should_continue; do
        zram_recomp_once
        [ "$ZRAM_RECOMP_INTERVAL_SEC" -gt 0 ] || return 0
        sleep "$ZRAM_RECOMP_INTERVAL_SEC" || return 0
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

if zram_section_ok && zram_setup_recomp; then
    zram_recomp_task &
    log "zram 二段重压缩已安排：开机后 $ZRAM_RECOMP_DELAY_SEC 秒执行"
fi

exit 0
