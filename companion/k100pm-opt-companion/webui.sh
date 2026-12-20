#!/system/bin/sh
# =============================================================================
# K100PM-Opt-Companion —— WebUI 桥接脚本
#
# 用法：
#   webui.sh get              输出一段 JSON：config.conf 的全部键值、默认值、每个键的
#                             校验规则，以及一组只读的运行状态
#   webui.sh set <键> <值>    只接受白名单里的键，严格校验取值，只改 config.conf 的目标行
#   webui.sh apply            按当前 config.conf 重新应用"可即时生效"的设置
#
# 页面通过 KernelSU WebUI 的 ksu.spawn / ksu.exec 以独立参数调用本脚本。
# 注意：管理器在底层会把参数用空格拼回一条 shell 命令且不做任何转义，所以本脚本对
# 每个参数做字符集白名单（只允许字母、数字、下划线、点、横线），从根上杜绝注入。
#
# 配置与调优逻辑都在 post-fs-data.sh 里，这里以库模式 source，不重复实现。
# 手改 config.conf 与在 WebUI 里修改读写的是同一个文件，两种方式随时可以混用。
# =============================================================================

MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.
K100PM_STAGE=webui
K100PM_LIB_ONLY=1
. "$MODDIR/post-fs-data.sh"

CONFIG=$MODDIR/config.conf

# 允许通过 WebUI 修改的配置键（与 config.conf 一一对应）
WEBUI_KEYS="ENABLE_NET QDISC_WATCH_SEC ENABLE_VM MGLRU_MIN_TTL_MS ENABLE_ZRAM_RECOMP \
ZRAM_MMD_CHECK ZRAM_MAIN_ALGO ZRAM_RECOMP_ALGO ZRAM_RECOMP_TYPE ZRAM_IDLE_ALL_MARK \
ZRAM_RECOMP_DELAY_SEC ZRAM_RECOMP_IDLE_SEC ZRAM_RECOMP_INTERVAL_SEC ENABLE_ADIOS \
WQ_POWER_EFFICIENT SYNC_ON_SUSPEND"

# 出厂默认值（与 config.conf 保持一致；WebUI 的"恢复默认"以此为准）
WEBUI_DEFAULTS="ENABLE_NET=1
QDISC_WATCH_SEC=60
ENABLE_VM=1
MGLRU_MIN_TTL_MS=0
ENABLE_ZRAM_RECOMP=1
ZRAM_MMD_CHECK=1
ZRAM_MAIN_ALGO=
ZRAM_RECOMP_ALGO=zstd
ZRAM_RECOMP_TYPE=idle
ZRAM_IDLE_ALL_MARK=1
ZRAM_RECOMP_DELAY_SEC=300
ZRAM_RECOMP_IDLE_SEC=60
ZRAM_RECOMP_INTERVAL_SEC=0
ENABLE_ADIOS=1
WQ_POWER_EFFICIENT=1
SYNC_ON_SUSPEND=0"

usage() {
    printf '用法: webui.sh get | set <键> <值> | apply\n' >&2
    exit 2
}

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

# ------------------------------ 配置键的规则 --------------------------------
# key_type <键>：输出类型与约束；不在白名单时返回非 0。
#   bool | int:<最小>:<最大>:<步长> | enum:<选项,选项,...>
key_type() {
    case $1 in
        ENABLE_NET|ENABLE_VM|ENABLE_ZRAM_RECOMP|ZRAM_MMD_CHECK|ZRAM_IDLE_ALL_MARK|ENABLE_ADIOS|WQ_POWER_EFFICIENT|SYNC_ON_SUSPEND)
            printf 'bool\n'
            ;;
        QDISC_WATCH_SEC) printf 'int:0:86400:5\n' ;;
        MGLRU_MIN_TTL_MS) printf 'int:0:3600000:100\n' ;;
        ZRAM_RECOMP_DELAY_SEC) printf 'int:10:86400:10\n' ;;
        ZRAM_RECOMP_IDLE_SEC) printf 'int:60:3600:5\n' ;;
        ZRAM_RECOMP_INTERVAL_SEC) printf 'int:0:604800:60\n' ;;
        ZRAM_RECOMP_ALGO) printf 'enum:lzo-rle,lz4,zstd\n' ;;
        ZRAM_RECOMP_TYPE) printf 'enum:idle,huge,huge_idle\n' ;;
        ZRAM_MAIN_ALGO) printf 'enum:none,lzo-rle,lz4,zstd\n' ;;
        *) return 1 ;;
    esac
}

# key_reboot <键>：改动是否要重启才完全生效（成功 = 需要）
key_reboot() {
    case $1 in
        ENABLE_NET|ENABLE_VM|MGLRU_MIN_TTL_MS|ENABLE_ADIOS|WQ_POWER_EFFICIENT|SYNC_ON_SUSPEND) return 1 ;;
        *) return 0 ;;
    esac
}

# key_note <键>：给页面看的一句补充说明（可以没有）
key_note() {
    case $1 in
        ENABLE_ADIOS) printf '开启立即生效；关闭后需重启才回到内核默认调度器' ;;
        QDISC_WATCH_SEC) printf 'fq 本身立即生效；巡检间隔在重启后按新值启动' ;;
        WQ_POWER_EFFICIENT) printf '只对写入之后才创建的内核工作队列生效' ;;
        ZRAM_IDLE_ALL_MARK) printf '固定用 all 标记闲置页，依据 android16-6.12 源码不依赖 ACTIME，尚待真机确认' ;;
        ZRAM_RECOMP_TYPE) printf 'huge 不依赖闲置页，收益有限，仅作备选' ;;
        ZRAM_MAIN_ALGO) printf 'none 表示保持系统现状；改主算法只在 zram0 尚未初始化时才能写入' ;;
    esac
}

# get_var <变量名>：取出变量当前的值（POSIX sh 没有间接展开，只能借助 eval）
get_var() {
    eval "printf '%s' \"\${$1}\""
}

# module_prop_get <键>：读取 module.prop 里的一个字段
module_prop_get() {
    sed -n "s/^$1=//p" "$MODDIR/module.prop" | head -n 1
}

# ------------------------------ JSON 输出工具 -------------------------------
# json_str <字符串>：输出带双引号的 JSON 字符串。转义反斜杠与双引号，丢掉控制字符；
# 非 ASCII 字符原样输出（本来就是合法的 UTF-8）。
json_str() {
    printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr -d '\000-\037')"
}

# json_bool <命令...>：命令成功输出 true，失败输出 false；命令的输出不进 JSON
json_bool() {
    if "$@" >&2; then printf 'true'; else printf 'false'; fi
}

# bracketed <sysfs 候选列表>：取出方括号里的当前项；没有方括号输出空
bracketed() {
    _br_cur=${1#*[}
    printf '%s' "${_br_cur%%]*}"
}

# ------------------------------ 运行状态判定 --------------------------------
zram_nodes_present() {
    has_node /sys/block/zram0/recomp_algorithm && has_node /sys/block/zram0/recompress
}

# zram_recomp_ready：闲置页二段重压缩在当前内核与配置下是否真的会执行
zram_recomp_ready() {
    { zram_section_ok && zram_triggerable; } >&2
}

# zram_recomp_note：用一句话如实说明当前状态
zram_recomp_note() {
    if ! is_on "$ENABLE_ZRAM_RECOMP"; then
        printf 'zram 段已关闭'
    elif ! zram_nodes_present; then
        printf '内核没有提供 zram 重压缩节点，已跳过'
    elif zram_mmd_active >&2; then
        printf '系统 mmd 托管 zram，本模块不介入'
    elif zram_triggerable >&2; then
        if zram_idle_age_tracking >&2; then
            printf '闲置页重压缩可用（内核已启用 CONFIG_ZRAM_TRACK_ENTRY_ACTIME）'
        else
            printf '闲置页重压缩可用：用 all 标记闲置页，依据 android16-6.12 源码不依赖 ACTIME，尚待真机确认'
        fi
    else
        printf '本内核未启用闲置页跟踪（CONFIG_ZRAM_TRACK_ENTRY_ACTIME）且 ZRAM_IDLE_ALL_MARK=0：闲置页重压缩不可用'
    fi
}

module_json() {
    printf '{"id": '
    json_str "$(module_prop_get id)"
    printf ', "name": '
    json_str "$(module_prop_get name)"
    printf ', "version": '
    json_str "$(module_prop_get version)"
    printf ', "versionCode": '
    json_str "$(module_prop_get versionCode)"
    printf '}'
}

status_json() {
    printf '{"kernel": '
    json_str "$(uname -r 2>/dev/null)"
    printf ', "tcp_congestion_control": '
    if read_node /proc/sys/net/ipv4/tcp_congestion_control; then
        json_str "$_rn_val"
    else
        printf 'null'
    fi

    printf ', "io_scheduler": {'
    _st_first=1
    for _st_path in "$R"/sys/block/sd*/queue/scheduler; do
        [ -f "$_st_path" ] || continue
        _st_dev=${_st_path#"$R"/sys/block/}
        _st_dev=${_st_dev%%/*}
        read_node "/sys/block/$_st_dev/queue/scheduler" || continue
        _st_cur=$(bracketed "$_rn_val")
        [ -n "$_st_cur" ] || continue
        [ $_st_first = 1 ] || printf ','
        _st_first=0
        json_str "$_st_dev"
        printf ': '
        json_str "$_st_cur"
    done

    printf '}, "zram": {"nodes": '
    if zram_nodes_present; then printf 'true'; else printf 'false'; fi
    printf ', "initialized": '
    if zram_is_initialized; then printf 'true'; else printf 'false'; fi
    printf ', "primary": '
    if read_node /sys/block/zram0/comp_algorithm; then
        json_str "$(bracketed "$_rn_val")"
    else
        printf 'null'
    fi
    printf ', "secondary": '
    if read_node /sys/block/zram0/recomp_algorithm; then
        json_str "$(bracketed "$_rn_val")"
    else
        printf 'null'
    fi

    printf '}, "mmd": '
    json_bool zram_mmd_active
    printf ', "zram_idle_age_tracking": '
    json_bool zram_idle_age_tracking
    printf ', "zram_recomp_available": '
    json_bool zram_recomp_ready
    printf ', "zram_recomp_note": '
    json_str "$(zram_recomp_note)"

    printf ', "fq": {'
    net_target_ifaces
    _st_first=1
    for _st_if in $net_targets; do
        _st_out=$(tc qdisc show dev "$_st_if" root 2>/dev/null) || continue
        [ -n "$_st_out" ] || continue
        set -- $_st_out
        [ $_st_first = 1 ] || printf ','
        _st_first=0
        json_str "$_st_if"
        printf ': '
        json_str "${2:-unknown}"
    done

    printf '}, "workqueue_power_efficient": '
    if read_node /sys/module/workqueue/parameters/power_efficient; then
        json_str "$_rn_val"
    else
        printf 'null'
    fi
    printf ', "sync_on_suspend": '
    if read_node /sys/power/sync_on_suspend; then
        json_str "$_rn_val"
    else
        printf 'null'
    fi
    printf '}'
}

# --------------------------------- get --------------------------------------
cmd_get() {
    [ -r "$CONFIG" ] || die "读不到 config.conf"
    # 取值方式与模块脚本完全一致：按 shell 语义 source 一遍
    . "$CONFIG"

    printf '{\n  "module": '
    module_json

    printf ',\n  "config": {'
    _gv_first=1
    for _gv_key in $WEBUI_KEYS; do
        [ $_gv_first = 1 ] || printf ','
        _gv_first=0
        printf '\n    '
        json_str "$_gv_key"
        printf ': '
        json_str "$(get_var "$_gv_key")"
    done

    printf '\n  },\n  "defaults": {'
    _gv_first=1
    while IFS= read -r _gv_line || [ -n "$_gv_line" ]; do
        [ -n "$_gv_line" ] || continue
        [ $_gv_first = 1 ] || printf ','
        _gv_first=0
        printf '\n    '
        json_str "${_gv_line%%=*}"
        printf ': '
        json_str "${_gv_line#*=}"
    done <<EOF
$WEBUI_DEFAULTS
EOF

    printf '\n  },\n  "schema": {'
    _gv_first=1
    for _gv_key in $WEBUI_KEYS; do
        _gv_type=$(key_type "$_gv_key")
        [ $_gv_first = 1 ] || printf ','
        _gv_first=0
        printf '\n    '
        json_str "$_gv_key"
        printf ': {"type": '
        json_str "${_gv_type%%:*}"
        case $_gv_type in
            int:*)
                _gv_rest=${_gv_type#int:}
                _gv_min=${_gv_rest%%:*}
                _gv_rest=${_gv_rest#*:}
                printf ', "min": %s, "max": %s, "step": %s' "$_gv_min" "${_gv_rest%%:*}" "${_gv_rest#*:}"
                ;;
            enum:*)
                _gv_opts=${_gv_type#enum:}
                printf ', "options": ['
                _gv_ofirst=1
                while [ -n "$_gv_opts" ]; do
                    [ $_gv_ofirst = 1 ] || printf ', '
                    _gv_ofirst=0
                    json_str "${_gv_opts%%,*}"
                    [ "$_gv_opts" = "${_gv_opts#*,}" ] && break
                    _gv_opts=${_gv_opts#*,}
                done
                printf ']'
                ;;
        esac
        printf ', "requires_reboot": '
        if key_reboot "$_gv_key"; then printf 'true'; else printf 'false'; fi
        printf ', "note": '
        json_str "$(key_note "$_gv_key")"
        printf '}'
    done

    printf '\n  },\n  "status": '
    status_json
    printf '\n}\n'
}

# --------------------------------- set --------------------------------------
cmd_set() {
    [ $# -eq 2 ] || usage
    _ws_key=$1
    _ws_value=$2
    _ws_type=$(key_type "$_ws_key") || die "不支持的配置键: $_ws_key"

    # 第一道闸：字符集白名单。只允许字母、数字、下划线、点、横线；
    # 引号、分号、$、反引号、空格、换行等 shell 特殊字符一律拒绝。
    case $_ws_value in
        ''|*[!A-Za-z0-9_.-]*) die "取值包含不允许的字符" ;;
    esac

    # 第二道闸：按类型校验
    case $_ws_type in
        bool)
            case $_ws_value in
                0|1) ;;
                *) die "$_ws_key 只能取 0 或 1" ;;
            esac
            ;;
        int:*)
            _ws_rest=${_ws_type#int:}
            _ws_min=${_ws_rest%%:*}
            _ws_rest=${_ws_rest#*:}
            _ws_max=${_ws_rest%%:*}
            is_uint "$_ws_value" || die "$_ws_key 必须是非负整数"
            [ "${#_ws_value}" -le 9 ] || die "$_ws_key 必须在 $_ws_min 到 $_ws_max 之间"
            if [ "$_ws_value" -lt "$_ws_min" ] || [ "$_ws_value" -gt "$_ws_max" ]; then
                die "$_ws_key 必须在 $_ws_min 到 $_ws_max 之间"
            fi
            ;;
        enum:*)
            _ws_opts=${_ws_type#enum:}
            case ",$_ws_opts," in
                *",$_ws_value,"*) ;;
                *) die "$_ws_key 只能取: $_ws_opts" ;;
            esac
            ;;
    esac

    # none 表示"留空"（目前只有 ZRAM_MAIN_ALGO 用到）
    [ "$_ws_value" = none ] && _ws_value=

    [ -r "$CONFIG" ] || die "读不到 config.conf"
    _ws_tmp=$CONFIG.tmp.$$
    _ws_found=0
    : > "$_ws_tmp" || die "无法写入 config.conf"
    # 逐行照抄，只把第一条"键="开头的行换成新值；注释与其它键原样保留
    while IFS= read -r _ws_line || [ -n "$_ws_line" ]; do
        case $_ws_line in
            "$_ws_key="*)
                if [ $_ws_found = 0 ]; then
                    printf '%s=%s\n' "$_ws_key" "$_ws_value"
                    _ws_found=1
                fi
                ;;
            *) printf '%s\n' "$_ws_line" ;;
        esac
    done < "$CONFIG" > "$_ws_tmp"
    if [ $_ws_found = 0 ]; then
        printf '%s=%s\n' "$_ws_key" "$_ws_value" >> "$_ws_tmp"
    fi
    # 原地覆盖而不是 mv：保留文件本身的权限与 SELinux 标签；输出一律是 LF
    if ! cat "$_ws_tmp" > "$CONFIG"; then
        rm -f "$_ws_tmp"
        die "写入 config.conf 失败"
    fi
    rm -f "$_ws_tmp"
    printf '%s=%s\n' "$_ws_key" "$_ws_value"
}

# -------------------------------- apply -------------------------------------
cmd_apply() {
    k100pm_apply_oneshot
    if net_fq_enabled; then
        net_apply_fq_now
    fi
    log "已按当前 config.conf 重新应用可即时生效的设置"
}

case ${1:-} in
    get) [ $# -eq 1 ] || usage; cmd_get ;;
    set) shift; cmd_set "$@" ;;
    apply) [ $# -eq 1 ] || usage; cmd_apply ;;
    *) usage ;;
esac
