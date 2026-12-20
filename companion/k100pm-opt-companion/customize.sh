#!/system/bin/sh
# =============================================================================
# K100PM-Opt-Companion —— KernelSU 安装脚本（覆盖升级时保留旧配置）
#
# 只把旧 config.conf 中"仍然存在于新 config.conf"且取值合法的键迁移过来；
# 已弃用的旧键（如历史版本的 ZRAM_*）自动丢弃，新配置项保留默认值与新注释。
# =============================================================================

OLD_MODDIR=${K100PM_OLD_MODDIR:-/data/adb/modules/k100pm_opt_companion}
OLD_CONF=$OLD_MODDIR/config.conf
NEW_CONF=$MODPATH/config.conf

# 仅迁移已知白名单键，防止旧文件里的任意内容被 source
KEEP_KEYS="ENABLE_NET QDISC_WATCH_SEC ENABLE_VM MGLRU_MIN_TTL_MS ENABLE_ADIOS WQ_POWER_EFFICIENT SYNC_ON_SUSPEND"

ui_print_safe() {
    if command -v ui_print >/dev/null 2>&1; then
        ui_print "$1"
    else
        printf '%s\n' "$1"
    fi
}

migrate_old_config() {
    [ -r "$OLD_CONF" ] || return 0
    [ -f "$NEW_CONF" ] || return 0

    _mc_tmp=$NEW_CONF.tmp.$$
    _mc_kept=0
    : > "$_mc_tmp" || return 0

    while IFS= read -r _mc_line || [ -n "$_mc_line" ]; do
        _mc_out=$_mc_line
        case $_mc_line in
            ''|'#'*) ;;
            *=*)
                _mc_key=${_mc_line%%=*}
                case " $KEEP_KEYS " in
                    *" $_mc_key "*)
                        _mc_old=$(grep "^${_mc_key}=" "$OLD_CONF" 2>/dev/null | head -n 1 | tr -d '\r')
                        if [ -n "$_mc_old" ]; then
                            _mc_val=${_mc_old#*=}
                            case $_mc_val in
                                ''|*[!A-Za-z0-9_.-]*) ;;
                                *)
                                    _mc_out="$_mc_key=$_mc_val"
                                    _mc_kept=$((_mc_kept + 1))
                                    ;;
                            esac
                        fi
                        ;;
                esac
                ;;
        esac
        printf '%s\n' "$_mc_out"
    done < "$NEW_CONF" > "$_mc_tmp"

    if [ "$_mc_kept" -gt 0 ]; then
        cat "$_mc_tmp" > "$NEW_CONF" && ui_print_safe "- 已保留旧 config.conf 中的 ${_mc_kept} 项设置"
    fi
    rm -f "$_mc_tmp"
}

if [ -n "${MODPATH:-}" ]; then
    migrate_old_config
fi
