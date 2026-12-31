#!/system/bin/sh
# 早期启动、服务、WebUI 和卸载共用。/dev 随重启清空，不跨启动猜测原值。
MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
R=${K100PM_TEST_ROOT:-}
if [ "${K100PM_TEST_ROOT+x}" = x ]; then
    [ -n "$R" ] && [ -d "$R" ] || exit 1
    R=$(CDPATH= cd -P -- "$R" && pwd -P) || exit 1
    case $R in ""|/|[A-Za-z]:/) exit 1 ;; esac
fi
CONFIG=$MODDIR/config.conf
STATE=$R/dev/.k100pm_opt_companion
KEYS="ENABLE_NET ENABLE_ADIOS SYNC_ON_SUSPEND"

valid_key() {
    case $1 in ENABLE_NET|ENABLE_ADIOS|SYNC_ON_SUSPEND) return 0 ;; *) return 1 ;; esac
}

load_config() {
    [ -f "$CONFIG" ] && [ -r "$CONFIG" ] || return 1
    ENABLE_NET=1
    ENABLE_ADIOS=1
    SYNC_ON_SUSPEND=0
    cr=$(printf '\r')
    while IFS= read -r line || [ -n "$line" ]; do
        line=${line%"$cr"}
        case $line in
            ENABLE_NET=[01]) ENABLE_NET=${line#*=} ;;
            ENABLE_ADIOS=[01]) ENABLE_ADIOS=${line#*=} ;;
            SYNC_ON_SUSPEND=[01]) SYNC_ON_SUSPEND=${line#*=} ;;
        esac
    done < "$CONFIG"
}

skip() { printf '跳过 %s\n' "$*"; }
fail() { printf '%s失败\n' "$*"; failed=1; }

read_node() {
    value=
    [ -r "$1" ] && [ -f "$1" ] || return 1
    IFS= read -r value < "$1" || [ -n "$value" ] || return 1
    [ -n "$value" ]
}

scheduler_value() {
    case "$value" in
        *'['*']'*)
            value=${value#*\[}
            value=${value%%\]*}
            ;;
        *) [ -n "$R" ] || return 1 ;; # 假根里的普通文件写后只保留选中值
    esac
    case "$value" in ''|*[!a-zA-Z0-9_-]*) return 1 ;; esac
}

read_setting() {
    read_node "$1" || return 1
    raw=$value
    case $1 in */scheduler) scheduler_value || return 1 ;; esac
    valid_setting "$1" "$value"
}

valid_setting() {
    case $1 in
        */sync_on_suspend|*/tcp_slow_start_after_idle)
            case $2 in 0|1) ;; *) return 1 ;; esac ;;
        */tcp_notsent_lowat)
            case $2 in -1) ;; ''|*[!0-9]*) return 1 ;; esac ;;
        */tcp_congestion_control|*/scheduler)
            case $2 in ''|*[!a-zA-Z0-9_-]*) return 1 ;; esac ;;
    esac
}

# 写前留存原值，重复应用不覆盖首次快照。外部接管后直到关闭都不再写。
# 参数为节点、状态名、目标值（空表示释放）、可选的候选列表。
setting() {
    path=$1
    name=$2
    target=$3
    record=$STATE/$name
    if [ ! -f "$record" ] && [ -z "$target" ]; then return; fi
    if ! read_setting "$path"; then
        if [ -e "$path" ]; then fail "$name 读取"; else skip "$name（节点缺失）"; fi
        return
    fi
    current=$value
    if [ -f "$record" ]; then
        if ! read -r original applied < "$record"; then fail "$name 状态读取"; return; fi
        if [ "$original" != external ] && ! valid_setting "$path" "$original"; then
            fail "$name 原值校验"
            return
        fi
        if [ "$current" != "$applied" ]; then
            if [ -z "$target" ]; then
                rm -f "$record"
            else
                printf '%s\n' external > "$record" || fail "$name 状态更新"
            fi
            skip "$name（外部已更改）"
            return
        fi
        [ "$target" != "$current" ] || return 0
        # 只有同步开关可从一个布尔值直接切回另一个值。
        target=$original
        restoring=1
    else
        [ "$current" != "$target" ] || return 0
        case $path in
            */scheduler) candidates=$raw ;;
            *) candidates=${4:-} ;;
        esac
        case $target in
            bbr|adios)
                case " $candidates " in
                    *" $target "*) ;;
                    *) skip "$name（不支持 $target）"; return ;;
                esac ;;
        esac
        restoring=0
    fi

    if [ ! -w "$path" ]; then fail "$name 写入"; return; fi
    if [ "$restoring" = 0 ]; then
        if ! printf '%s %s\n' "$current" "$target" > "$record"; then
            rm -f "$record"
            fail "$name 原值保存"
            return
        fi
    fi
    # 写前再次比较，避免在保存快照期间覆盖刚发生的外部改动。
    if ! read_setting "$path" || [ "$value" != "$current" ]; then
        printf '%s\n' external > "$record" || fail "$name 状态更新"
        skip "$name（节点已变化）"
        return
    fi
    if ! printf '%s\n' "$target" 2>/dev/null > "$path"; then
        [ "$restoring" = 1 ] || rm -f "$record"
        fail "$name 写入"
    elif ! read_setting "$path" || [ "$value" != "$target" ]; then
        fail "$name 回读"
    elif [ "$restoring" = 1 ]; then
        rm -f "$record" || fail "$name 状态清理"
    fi
}

tcp_settings() {
    ipv4=$R/proc/sys/net/ipv4
    cc= idle= lowat= available=
    if [ "$ENABLE_NET" = 1 ]; then
        cc=bbr idle=0 lowat=131072
        if read_node "$ipv4/tcp_available_congestion_control"; then available=$value; fi
    fi
    setting "$ipv4/tcp_congestion_control" tcp_congestion_control "$cc" "$available"
    setting "$ipv4/tcp_slow_start_after_idle" tcp_slow_start_after_idle "$idle"
    setting "$ipv4/tcp_notsent_lowat" tcp_notsent_lowat "$lowat"
}

disks() {
    disk_found=0
    for disk_dir in "$R"/sys/block/sd*; do
        [ -f "$disk_dir/queue/scheduler" ] || continue
        disk=${disk_dir##*/}
        case $disk in *loop*|*zram*|*ram*|*[!a-zA-Z0-9_-]*) continue ;; esac
        disk_found=1
        "$1" "$disk_dir/queue/scheduler" "$disk"
    done
    if [ "$1" = disk_setting ] && [ "$ENABLE_ADIOS" = 1 ] && [ "$disk_found" = 0 ]; then
        skip 'adios（无可用磁盘）'
    fi
}

disk_setting() {
    desired=
    [ "$ENABLE_ADIOS" = 1 ] && desired=adios
    setting "$1" "$2" "$desired"
}

interfaces() {
    iface_found=0
    for iface_dir in "$R"/sys/class/net/wlan0 "$R"/sys/class/net/rmnet_data*; do
        [ -d "$iface_dir" ] || continue
        iface=${iface_dir##*/}
        case $iface in *[!a-zA-Z0-9_.-]*) continue ;; esac
        iface_found=1
        "$1" "$iface"
    done
    if [ "$1" = fq_setting ] && [ "$ENABLE_NET" = 1 ] && [ "$iface_found" = 0 ]; then
        skip 'fq（无目标接口）'
    fi
}

# 只识别内核隐式 noqueue 或 mq + 全部默认 pfifo_fast。独立 clsact 不属于出口树。
# 规范化父类次序、空白和引用计数，fq 则保留句柄与参数，防止误删外部替换。
queue_snapshot() {
    awk '
        NF == 0 { next }
        { $1 = $1 }
        /^qdisc clsact ffff: parent ffff:fff1( |$)/ { next }
        /^qdisc (noqueue|mq) 0: root( refcnt [0-9]+)?$/ { root = $2; roots++; next }
        /^qdisc fq [0-9a-fA-F]+: root( |$)/ { root = $0; roots++; next }
        /^qdisc pfifo_fast 0: parent (0)?:[1-9a-fA-F][0-9a-fA-F]*( refcnt [0-9]+)?( bands 3( priomap 1 2 2 2 1 2 0 0 1 1 1 1 1 1 1 1)?)?$/ {
            sub(/^0?:/, "", $5)
            children[tolower($5)]++
            n++
            next
        }
        { bad = 1 }
        END {
            if (roots != 1 || (root == "mq") != (n > 0)) bad = 1
            for (i = 1; i <= n; i++) if (children[sprintf("%x", i)] != 1) bad = 1
            if (bad) print "unknown"
            else if (root == "mq") print "mq/pfifo_fast/" n
            else print root
        }
    '
}

default_queue() {
    case $1 in noqueue|mq/pfifo_fast/[1-9]*) return 0 ;; *) return 1 ;; esac
}

fq_root() {
    case $1 in 'qdisc fq '*) return 0 ;; *) return 1 ;; esac
}

same_iface() {
    read_node "$iface_dir/ifindex" && [ "$value" = "$index" ]
}

show_queue() {
    tc_rc=0
    output=$(tc qdisc show dev "$iface" 2>/dev/null) || tc_rc=$?
    [ "$tc_rc" = 0 ] && [ -n "$output" ] &&
        queue=$(printf '%s\n' "$output" | queue_snapshot) && same_iface
}

queue_unavailable_down() {
    [ "$tc_rc" = 0 ] && [ -z "$output" ] &&
        read_node "$iface_dir/operstate" && [ "$value" = down ]
}

fq_setting() {
    record=$STATE/fq.$iface
    [ "$ENABLE_NET" = 1 ] || [ -f "$record" ] || return 0
    if ! read_node "$iface_dir/ifindex"; then skip "$iface（缺少 ifindex）"; return; fi
    index=$value
    case $index in 0*|*[!0-9]*) skip "$iface（ifindex 无效）"; return ;; esac

    if [ -f "$record" ]; then
        {
            IFS= read -r saved_index
            IFS= read -r before
            IFS= read -r after
        } < "$record"
        if [ "$saved_index" != "$index" ]; then
            rm -f "$record"
            skip "$iface（接口已更换）"
            return
        fi
        if ! show_queue; then
            if queue_unavailable_down; then skip "$iface（接口未启用）"
            else fail "$iface 队列读取"
            fi
            return
        fi
        if [ "$queue" != "$after" ] || ! fq_root "$after" || ! default_queue "$before"; then
            if [ "$ENABLE_NET" = 0 ]; then
                rm -f "$record"
            else
                printf '%s\n' "$index" > "$record" || fail "$iface 状态更新"
            fi
            skip "$iface（队列已更改或未确认）"
            return
        fi
        [ "$ENABLE_NET" = 0 ] || return 0
        if ! same_iface || ! tc qdisc del dev "$iface" root >/dev/null 2>&1; then
            fail "$iface fq 回退"
        elif ! show_queue || [ "$queue" != "$before" ]; then
            fail "$iface fq 回退验证"
        else
            rm -f "$record" || fail "$iface 状态清理"
        fi
        return
    fi

    if ! show_queue; then
        if queue_unavailable_down; then skip "$iface（接口未启用）"
        else fail "$iface 队列读取"
        fi
        return
    fi
    fq_root "$queue" && return 0
    if ! default_queue "$queue"; then skip "$iface（保留现有队列）"; return; fi
    if ! printf '%s\n%s\n' "$index" "$queue" > "$record"; then
        rm -f "$record"
        fail "$iface 原队列保存"
        return
    fi
    before=$queue
    if ! show_queue || [ "$queue" != "$before" ]; then
        rm -f "$record"
        fail "$iface 原队列复核"
        return
    fi
    if ! same_iface || ! tc qdisc replace dev "$iface" root fq >/dev/null 2>&1; then
        rm -f "$record"
        fail "$iface fq 设置"
    elif ! show_queue || ! fq_root "$queue"; then
        fail "$iface fq 验证"
    elif ! printf '%s\n' "$queue" >> "$record"; then
        fail "$iface fq 状态保存"
    fi
}

fq_settings() {
    for stale in "$STATE"/fq.*; do
        [ -f "$stale" ] || continue
        if [ ! -d "$R/sys/class/net/${stale##*/fq.}" ]; then rm -f "$stale"; fi
    done
    if command -v tc >/dev/null 2>&1; then
        interfaces fq_setting
    elif [ "$ENABLE_NET" = 1 ]; then
        skip 'fq（无 tc）'
    else
        for pending in "$STATE"/fq.*; do
            if [ -f "$pending" ]; then fail 'fq 回退（无 tc）'; break; fi
        done
    fi
}

# 用短期互斥保护读改写。启动时不等待，不启动后台进程。
run_tuning() (
    umask 077
    failed=0
    if [ "$1" = uninstall ]; then
        [ -d "$STATE" ] || exit 0
        ENABLE_NET=0 ENABLE_ADIOS=0 SYNC_ON_SUSPEND=
    elif ! load_config; then
        fail '配置读取'
        exit 1
    fi
    if [ -L "$STATE" ] || ! mkdir -p "$STATE" || ! mkdir "$STATE/lock" 2>/dev/null; then
        fail '运行状态锁定'
        exit 1
    fi
    trap 'rmdir "$STATE/lock" 2>/dev/null; rmdir "$STATE" 2>/dev/null || :' EXIT
    case ${2:-all} in
        ENABLE_NET|all)
            tcp_settings
            if [ "$1" != early ]; then fq_settings; fi ;;
    esac
    case ${2:-all} in ENABLE_ADIOS|all) disks disk_setting ;; esac
    case ${2:-all} in
        SYNC_ON_SUSPEND|all)
            setting "$R/sys/power/sync_on_suspend" sync_on_suspend "$SYNC_ON_SUSPEND" ;;
    esac
    exit "$failed"
)

[ "${K100PM_LIB_ONLY:-}" = 1 ] && return 0
run_tuning early
