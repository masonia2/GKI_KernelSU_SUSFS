#!/system/bin/sh
# 安装器会 source 此脚本。迁移只读取完整的布尔赋值，沿用新包的注释与默认值。
migrate_old_config() {
    old_conf=${K100PM_OLD_MODDIR:-/data/adb/modules/k100pm_opt_companion}/config.conf
    new_conf=$MODPATH/config.conf
    [ -f "$old_conf" ] && [ -r "$old_conf" ] && [ -f "$new_conf" ] || return 0
    tmp=$new_conf.tmp.$$
    if awk '
        FILENAME == ARGV[1] {
            sub(/\r$/, "")
            if (/^(ENABLE_NET|ENABLE_ADIOS|SYNC_ON_SUSPEND)=[01]$/) {
                split($0, pair, "=")
                saved[pair[1]] = $0
            }
            next
        }
        {
            split($0, pair, "=")
            if (pair[1] in saved) $0 = saved[pair[1]]
            print
        }
    ' "$old_conf" "$new_conf" > "$tmp" && [ -s "$tmp" ] && cat "$tmp" > "$new_conf"; then
        rm -f "$tmp"
        return 0
    fi
    rm -f "$tmp"
    printf '%s\n' 'Meridian 配置迁移失败' >&2
    return 1
}

if [ -n "${MODPATH:-}" ]; then
    migrate_old_config
fi
