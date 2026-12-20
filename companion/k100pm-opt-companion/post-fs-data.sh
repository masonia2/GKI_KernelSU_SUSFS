#!/system/bin/sh
# =============================================================================
# K100PM-Opt-Companion —— KernelSU post-fs-data 阶段脚本（同时是共享函数库）
#
# 这个阶段由 init 阻塞等待（上限 10 秒），所以主流程只做"一次性、零等待"的写入：
# 不循环、不 sleep、不启动后台进程，也不调用 setprop（会让开机死锁）。
#
# service.sh 与 webui.sh 会以 K100PM_LIB_ONLY=1 source 本文件：只加载配置与函数、
# 不执行主流程，三个入口因此共用同一份节点读写与调优逻辑。
# =============================================================================

MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
K100PM_STAGE=${K100PM_STAGE:-post-fs-data}

# 节点根前缀。真机上为空，直接访问 /proc、/sys、/dev；
# 单元测试把 K100PM_TEST_ROOT 指向假根目录，脚本里所有节点路径都写成 "$R/..."。
R=${K100PM_TEST_ROOT:-}

log() {
    printf '[K100PM-Opt][%s] %s\n' "$K100PM_STAGE" "$*"
}

is_on() { [ "$1" = "1" ]; }

# is_uint <值>：是否为非负整数（用来挡住配置里的手误）
is_uint() {
    case "$1" in ''|*[!0-9]*) return 1 ;; esac
    return 0
}

# list_has <内容> <词>：空格分隔的列表是否含该词；sysfs 里当前选中的项会写成 [词]
list_has() {
    case " $1 " in
        *" $2 "*|*"[$2]"*) return 0 ;;
    esac
    return 1
}

# ------------------------------ 节点读写工具 --------------------------------
# has_node <路径>：节点是否存在
has_node() { [ -e "$R$1" ]; }

# read_node <路径>：把单行节点读入 _rn_val（去掉换行）。读不到或内容为空返回非 0。
read_node() {
    _rn_val=
    [ -r "$R$1" ] || return 1
    IFS= read -r _rn_val < "$R$1" || [ -n "$_rn_val" ]
}

# write_node <路径> <值> <日志名>：先确认节点存在且可写，再写入；失败只记日志不中断。
write_node() {
    if [ ! -e "$R$1" ]; then
        log "跳过 $3：节点不存在"
        return 1
    fi
    if [ ! -w "$R$1" ]; then
        log "跳过 $3：节点不可写"
        return 1
    fi
    if printf '%s\n' "$2" 2>/dev/null > "$R$1"; then
        log "已写入 $3 = $2"
        return 0
    fi
    log "写入 $3 失败，已忽略"
    return 1
}

# ensure_node <路径> <值> <日志名>：当前值已经相同就不重复写
ensure_node() {
    if read_node "$1" && [ "$_rn_val" = "$2" ]; then
        return 0
    fi
    write_node "$1" "$2" "$3"
}

# ------------------------------- 加载用户配置 -------------------------------
if [ -z "${K100PM_CONFIG_LOADED:-}" ]; then
    if [ -r "$MODDIR/config.conf" ]; then
        . "$MODDIR/config.conf"
        K100PM_CONFIG_LOADED=1
    else
        log "找不到 config.conf，本模块不做任何调优"
    fi
fi

# ------------------------------- 网络调优 -----------------------------------
# TCP 拥塞控制与 sysctl（fq 队列要等网卡出现，在 service 阶段和 WebUI 里处理）
net_apply_sysctl() {
    is_on "$ENABLE_NET" || return 0
    if read_node /proc/sys/net/ipv4/tcp_available_congestion_control &&
        list_has "$_rn_val" bbr; then
        ensure_node /proc/sys/net/ipv4/tcp_congestion_control bbr net.ipv4.tcp_congestion_control
    else
        log "跳过 net.ipv4.tcp_congestion_control：内核可用算法里没有 bbr"
    fi
    ensure_node /proc/sys/net/ipv4/tcp_slow_start_after_idle 0 net.ipv4.tcp_slow_start_after_idle
    ensure_node /proc/sys/net/ipv4/tcp_notsent_lowat 131072 net.ipv4.tcp_notsent_lowat
}

# ------------------------------ 内存 / MGLRU --------------------------------
vm_apply_sysctl() {
    is_on "$ENABLE_VM" || return 0
    ensure_node /proc/sys/vm/watermark_boost_factor 0 vm.watermark_boost_factor
    ensure_node /proc/sys/vm/vfs_cache_pressure 50 vm.vfs_cache_pressure
    ensure_node /proc/sys/vm/page-cluster 0 vm.page-cluster
    if is_uint "$MGLRU_MIN_TTL_MS"; then
        ensure_node /sys/kernel/mm/lru_gen/min_ttl_ms "$MGLRU_MIN_TTL_MS" lru_gen.min_ttl_ms
    else
        log "跳过 lru_gen.min_ttl_ms：MGLRU_MIN_TTL_MS 不是非负整数"
    fi
}

# ------------------------------- I/O 调度器 ---------------------------------
# 给 sd* 物理盘切 adios。名称含 loop、zram、ram 的设备，以及候选里没有 adios 的盘都不碰。
adios_apply() {
    is_on "$ENABLE_ADIOS" || return 0
    for _ad_path in "$R"/sys/block/sd*/queue/scheduler; do
        [ -f "$_ad_path" ] || continue        # 没有 sd* 设备时通配符原样保留
        _ad_dev=${_ad_path#"$R"/sys/block/}
        _ad_dev=${_ad_dev%%/*}
        case "$_ad_dev" in *loop*|*zram*|*ram*) continue ;; esac
        read_node "/sys/block/$_ad_dev/queue/scheduler" || continue
        case "$_rn_val" in *"[adios]"*) continue ;; esac
        if ! list_has "$_rn_val" adios; then
            log "跳过 $_ad_dev：候选 I/O 调度器里没有 adios"
            continue
        fi
        write_node "/sys/block/$_ad_dev/queue/scheduler" adios "$_ad_dev 的 I/O 调度器"
    done
}

# ----------------------------- 运行时功耗开关 -------------------------------
power_apply() {
    case "$WQ_POWER_EFFICIENT" in
        0|1) ensure_node /sys/module/workqueue/parameters/power_efficient "$WQ_POWER_EFFICIENT" workqueue/power_efficient ;;
        *) log "跳过 workqueue/power_efficient：WQ_POWER_EFFICIENT 取值无效" ;;
    esac
    case "$SYNC_ON_SUSPEND" in
        0|1) ensure_node /sys/power/sync_on_suspend "$SYNC_ON_SUSPEND" power/sync_on_suspend ;;
        *) log "跳过 power/sync_on_suspend：SYNC_ON_SUSPEND 取值无效" ;;
    esac
}

# ------------------------------ 一次性调优总入口 -----------------------------
# post-fs-data 阶段先写一遍；service 阶段与 WebUI 的 apply 再"确认"一遍
# （值正确就不会重复写）。不含 fq，fq 由 net_apply_fq 单独处理。
k100pm_apply_oneshot() {
    power_apply          # 先写：只对之后创建的工作队列生效
    net_apply_sysctl
    vm_apply_sysctl
    adios_apply
}

# -------------------------- fq 与后台任务的共用函数 --------------------------
# loop_should_continue：后台任务每次醒来先自检，遇到这些情况就退出：
#   模块被停用或被标记卸载、模块目录已不存在、
#   或启动标记已被更新一次的 service.sh 改写（例如"软重启"之后）。
loop_should_continue() {
    [ -d "$MODDIR" ] || return 1
    [ -e "$MODDIR/disable" ] && return 1
    [ -e "$MODDIR/remove" ] && return 1
    if read_node /dev/.k100pm_opt_companion_runid && [ -n "$_rn_val" ]; then
        [ "$_rn_val" = "$$" ]
        return $?
    fi
    return 0
}

# net_apply_fq_needed：当前是否应该处理 fq（开关打开且系统里有 tc）
net_fq_enabled() {
    is_on "$ENABLE_NET" && command -v tc >/dev/null 2>&1
}

# net_target_ifaces：把当前存在的目标接口（wlan0、rmnet_data*）收进 net_targets。
# 接口随 Wi-Fi 开关、数据网络连接出现和消失，所以每次都重新枚举。
net_target_ifaces() {
    net_targets=
    for _nt_dir in "$R"/sys/class/net/*; do
        [ -e "$_nt_dir" ] || continue
        _nt_name=${_nt_dir##*/}
        case "$_nt_name" in
            wlan0|rmnet_data*) net_targets="$net_targets $_nt_name" ;;
        esac
    done
}

# net_if_is_fq <接口>：该接口的根队列已经是 fq
# 不用 "tc qdisc show dev <if> root"：Android 自带 /system/bin/tc 的 show 不支持 root 参数。
net_if_is_fq() {
    _nf_out=$(tc qdisc show dev "$1" 2>/dev/null) || return 1
    [ -n "$_nf_out" ] || return 1
    printf '%s\n' "$_nf_out" | grep -Eq '^qdisc +fq +[^ ]+ +root( |$)'
}

# net_apply_fq：根队列不是 fq 才重设。失败只对每个接口记一次日志，避免巡检刷屏。
net_apply_fq() {
    for _nf_if in $net_targets; do
        net_if_is_fq "$_nf_if" && continue
        if tc qdisc replace dev "$_nf_if" root fq 2>/dev/null; then
            log "已把 $_nf_if 的根队列设为 fq"
            continue
        fi
        case " $net_failed " in
            *" $_nf_if "*) ;;
            *) log "给 $_nf_if 设置 fq 失败，已忽略"; net_failed="$net_failed $_nf_if" ;;
        esac
    done
}

# net_apply_fq_now：枚举当前存在的目标接口并设 fq（调用方已确认 net_fq_enabled）
net_apply_fq_now() {
    net_target_ifaces
    net_apply_fq
}

# 被 service.sh / webui.sh 以库模式 source 时到此为止，不执行任何调优
[ "${K100PM_LIB_ONLY:-}" = "1" ] && return 0 2>/dev/null

k100pm_apply_oneshot

exit 0
