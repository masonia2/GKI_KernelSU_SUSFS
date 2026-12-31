#!/system/bin/sh
# Meridian WebUI。set 只保存，apply 可按键隔离执行。成功时 apply 保持静默。
MODDIR=${0%/*}
[ -d "$MODDIR" ] || MODDIR=.

usage() {
    printf '%s\n' '用法: webui.sh get | set KEY 0/1 | apply [KEY] | stats | mark' >&2
    exit 2
}

case ${1:-} in
    stats|mark)
        [ "$#" = 1 ] || usage
        exec sh "$MODDIR/metrics.sh" "$1" ;;
esac

K100PM_LIB_ONLY=1
. "$MODDIR/post-fs-data.sh"

json_str() {
    printf '"%s"' "$(printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr -d '\000-\037')"
}

node_json() {
    if read_node "$1"; then json_str "$value"; else printf null; fi
}

disk_json() {
    read_node "$1" && scheduler_value || return 0
    printf '%s"%s":' "$comma" "$2"
    json_str "$value"
    comma=,
}

queue_json() {
    # Android 的 tc 不支持 show dev <接口> root，需从结果中选出根队列。
    output=$(tc qdisc show dev "$1" 2>/dev/null) || return 0
    kind=$(printf '%s\n' "$output" | awk '$1=="qdisc" && $4=="root" {print $2; exit}')
    [ -n "$kind" ] || return 0
    printf '%s"%s":' "$comma" "$1"
    json_str "$kind"
    comma=,
}

cmd_get() {
    load_config || { printf '%s\n' '配置读取失败' >&2; return 1; }
    printf '{"module":{'
    comma=
    for key in id name version versionCode; do
        printf '%s"%s":' "$comma" "$key"
        json_str "$(sed -n "s/^$key=//p" "$MODDIR/module.prop" | head -n 1)"
        comma=,
    done
    printf '},"config":{"ENABLE_NET":"%s","ENABLE_ADIOS":"%s","SYNC_ON_SUSPEND":"%s"}' \
        "$ENABLE_NET" "$ENABLE_ADIOS" "$SYNC_ON_SUSPEND"
    printf ',"defaults":{"ENABLE_NET":"1","ENABLE_ADIOS":"1","SYNC_ON_SUSPEND":"0"}'
    printf ',"schema":{'
    comma=
    for key in $KEYS; do
        printf '%s"%s":{"type":"bool","requires_reboot":false,"note":""}' "$comma" "$key"
        comma=,
    done
    printf '},"status":{"kernel":'
    json_str "$(uname -r 2>/dev/null)"
    printf ',"tcp_congestion_control":'
    node_json "$R/proc/sys/net/ipv4/tcp_congestion_control"
    printf ',"io_scheduler":{'
    comma=
    disks disk_json
    printf '},"fq":{'
    comma=
    interfaces queue_json
    printf '},"sync_on_suspend":'
    node_json "$R/sys/power/sync_on_suspend"
    printf '}}\n'
}

cmd_set() (
    valid_key "$1" || usage
    case $2 in 0|1) ;; *) usage ;; esac
    [ -f "$CONFIG" ] && [ -r "$CONFIG" ] || exit 1
    tmp=$CONFIG.tmp.$$
    trap 'rm -f "$tmp"' EXIT
    awk -v key="$1" -v val="$2" '
        { sub(/\r$/, "") }
        index($0, key "=") == 1 {
            if (!seen++) print key "=" val
            next
        }
        { print }
        END { if (!seen) print key "=" val }
    ' "$CONFIG" > "$tmp" && mv -f "$tmp" "$CONFIG" || exit 1
    printf '%s=%s\n' "$1" "$2"
)

case ${1:-} in
    get) [ "$#" = 1 ] || usage; cmd_get ;;
    set) [ "$#" = 3 ] || usage; cmd_set "$2" "$3" ;;
    apply)
        case $# in
            1) run_tuning webui ;;
            2) valid_key "$2" || usage; run_tuning webui "$2" ;;
            *) usage ;;
        esac ;;
    *) usage ;;
esac
