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

# ZRAM_RECOMP_TYPE 只允许这三个值，其它一律回到默认的 idle
case "$ZRAM_RECOMP_TYPE" in
    idle|huge|huge_idle) ;;
    *)
        [ -z "$ZRAM_RECOMP_TYPE" ] || log "ZRAM_RECOMP_TYPE 取值无效，按 idle 处理"
        ZRAM_RECOMP_TYPE=idle
        ;;
esac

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

# ---------------------------- 内存 / ZRAM / MGLRU ---------------------------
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

# --------------------------------- ZRAM -------------------------------------
# zram 是否被系统的 mmd 托管。以下线索任一命中即视为托管：
#   属性 mmd.zram.enabled=true（AOSP 定义的"mmd 是否管理 zram"标记）、
#   mmd 服务正在运行、存在 mmd 进程。
zram_mmd_active() {
    is_on "$ZRAM_MMD_CHECK" || return 1
    if command -v getprop >/dev/null 2>&1; then
        [ "$(getprop mmd.zram.enabled 2>/dev/null)" = "true" ] && return 0
        [ "$(getprop init.svc.mmd 2>/dev/null)" = "running" ] && return 0
        [ "$(getprop init.svc.vendor.mmd 2>/dev/null)" = "running" ] && return 0
    fi
    if command -v pidof >/dev/null 2>&1; then
        pidof mmd >/dev/null 2>&1 && return 0
    fi
    return 1
}

# zram0 是否已经初始化（disksize 已写入）。初始化之后内核拒绝再改任何算法
zram_is_initialized() {
    read_node /sys/block/zram0/initstate && is_on "$_rn_val"
}

# zram_section_ok：zram 段的前置条件（开关、两个重压缩节点、未被 mmd 托管）。
# 不满足时记日志并返回非 0，调用方必须整段跳过。
zram_section_ok() {
    is_on "$ENABLE_ZRAM_RECOMP" || return 1
    if ! has_node /sys/block/zram0/recomp_algorithm ||
        ! has_node /sys/block/zram0/recompress; then
        log "跳过 zram 段：内核没有提供 recomp_algorithm/recompress 节点"
        return 1
    fi
    if zram_mmd_active; then
        log "跳过 zram 段：检测到系统 mmd 托管 zram，不与之冲突"
        return 1
    fi
    return 0
}

# zram_idle_age_tracking：内核是否启用了 CONFIG_ZRAM_TRACK_ENTRY_ACTIME。
# 只有启用它才能"按秒数标记闲置页"（mmd 用的就是这种方式，所以 mmd 在没有它时整套禁用）。
# 读不到内核配置一律按未启用处理。结果缓存在 _zr_actime 里。
zram_idle_age_tracking() {
    case ${_zr_actime-} in
        1|0) [ "$_zr_actime" = 1 ] && return 0; return 1 ;;
    esac
    _zr_actime=0
    if [ -r "$R/proc/config.gz" ]; then
        if command -v zcat >/dev/null 2>&1; then
            zcat "$R/proc/config.gz" 2>/dev/null | grep -q '^CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y$' && _zr_actime=1
        elif command -v gzip >/dev/null 2>&1; then
            gzip -dc "$R/proc/config.gz" 2>/dev/null | grep -q '^CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y$' && _zr_actime=1
        fi
    fi
    [ "$_zr_actime" = 1 ]
}

# zram_idle_recomp_allowed：闲置页重压缩（idle / huge_idle）当前是否允许。
# 标记方式固定是 echo all > idle：把现有槽位全部标记为闲置，再用宽限期让仍在使用的页
# 脱离闲置。依据 android16-6.12 的 drivers/block/zram/zram_drv.c，这种方式不依赖
# CONFIG_ZRAM_TRACK_ENTRY_ACTIME（未启用时 mark_idle() 里 is_idle 恒为 1，idle_store
# 对 "all" 无条件放行，重压缩只看槽位上的闲置标志位），但尚待真机确认。
# ZRAM_IDLE_ALL_MARK=0 为保守模式：内核未启用 ACTIME 就不做闲置页重压缩。
zram_idle_recomp_allowed() {
    is_on "$ZRAM_IDLE_ALL_MARK" && return 0
    zram_idle_age_tracking && return 0
    log "本内核未启用闲置页跟踪（CONFIG_ZRAM_TRACK_ENTRY_ACTIME），且 ZRAM_IDLE_ALL_MARK=0：闲置页重压缩不可用"
    return 1
}

# zram_triggerable：按当前配置是否存在可触发的重压缩路径。
# type=huge 不需要闲置页；idle / huge_idle 要先过闲置策略。
zram_triggerable() {
    case "$ZRAM_RECOMP_TYPE" in
        huge) return 0 ;;
        idle|huge_idle) zram_idle_recomp_allowed ;;
        *) return 1 ;;
    esac
}

# 按需改主算法（ZRAM_MAIN_ALGO 留空 = 保持系统现状，什么都不写）
zram_set_main_algo() {
    _zm_algo=$ZRAM_MAIN_ALGO
    [ -n "$_zm_algo" ] || return 0
    if ! read_node /sys/block/zram0/comp_algorithm; then
        log "跳过 zram 主算法：节点不存在"
        return 1
    fi
    _zm_list=$_rn_val
    case "$_zm_list" in *"[$_zm_algo]"*) return 0 ;; esac
    if ! list_has "$_zm_list" "$_zm_algo"; then
        log "跳过 zram 主算法：候选算法里没有 $_zm_algo"
        return 1
    fi
    if zram_is_initialized; then
        log "跳过 zram 主算法：zram0 已初始化，内核不再接受算法变更"
        return 1
    fi
    write_node /sys/block/zram0/comp_algorithm "$_zm_algo" zram0/comp_algorithm
}

# 登记二段重压缩的辅助算法。返回 0 表示"辅助算法已就绪，可以触发重压缩"。
# post-fs-data 阶段尽早登记（必须在 zram0 初始化之前），service 阶段再确认结果。
# 只有确实存在可触发的重压缩路径时才登记：多登记一个算法会多占一份压缩上下文内存。
zram_setup_recomp() {
    _zr_algo=$ZRAM_RECOMP_ALGO
    if [ -z "$_zr_algo" ]; then
        log "跳过 zram 重压缩：ZRAM_RECOMP_ALGO 为空"
        return 1
    fi
    if ! zram_triggerable; then
        log "跳过 zram 重压缩：没有可触发的重压缩路径，不登记辅助算法"
        return 1
    fi
    _zr_cur=
    read_node /sys/block/zram0/recomp_algorithm && _zr_cur=$_rn_val
    # 已经是当前辅助算法：不必再写
    case "$_zr_cur" in *"[$_zr_algo]"*) return 0 ;; esac
    # 还没登记过辅助算法时 recomp_algorithm 是空的，候选列表要到 comp_algorithm 看
    _zr_list=$_zr_cur
    if [ -z "$_zr_list" ] && read_node /sys/block/zram0/comp_algorithm; then
        _zr_list=$_rn_val
    fi
    if ! list_has "$_zr_list" "$_zr_algo"; then
        log "跳过 zram 重压缩：候选算法里没有 $_zr_algo"
        return 1
    fi
    if zram_is_initialized; then
        log "跳过 zram 重压缩：zram0 已初始化，内核不再接受算法变更"
        return 1
    fi
    write_node /sys/block/zram0/recomp_algorithm "algo=$_zr_algo" zram0/recomp_algorithm
}

# 一次性调优里的 zram 部分：主算法 + 二段重压缩登记
zram_apply() {
    zram_section_ok || return 0
    zram_set_main_algo
    zram_setup_recomp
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
    zram_apply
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
    printf '%s\n' "$_nf_out" | grep -Eq '^qdisc[[:space:]]+fq[[:space:]]+[^[:space:]]+[[:space:]]+root([[:space:]]|$)'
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
