"""On-demand, read-only ADB snapshots for Meridian. Never writes device settings."""

import argparse
import datetime
import json
from pathlib import Path
import subprocess
import sys

# Only fixed paths and fields. Do not collect IPs, SSIDs, MAC addresses or device serials.
PROBE = r"""
for dir in /sys/class/net/wlan0 /sys/class/net/rmnet_data*; do
    [ -r "$dir/ifindex" ] || continue
    dev=${dir##*/}
    idx=$(cat "$dir/ifindex") || continue
    kind=$(tc qdisc show dev "$dev" 2>/dev/null | awk '$1=="qdisc" && $4=="root" {print $2;exit}')
    [ "$idx" = "$(cat "$dir/ifindex" 2>/dev/null)" ] || continue
    printf 'net\t%s\t%s\t%s\n' "$dev" "$idx" "${kind:-unknown}"
done
for p in /sys/kernel/sched_ext/state /sys/kernel/sched_ext/root/ops /sys/kernel/sched_ext/switch_all \
    /sys/block/zram0/comp_algorithm /sys/block/zram0/recomp_algorithm /sys/block/zram0/recompress \
    /sys/block/zram0/idle /sys/block/zram0/mm_stat /sys/power/pm_freeze_timeout \
    /sys/fs/f2fs/*/min_fsync_blocks /sys/fs/f2fs/*/ipu_policy /sys/power/suspend_stats/total_hw_sleep; do
    case "$p" in *'*'*) continue;; esac
    case "$p" in
        */recompress|*/idle) if [ -e "$p" ]; then val=present; else val=unknown; fi ;;
        *) val=$(head -n 1 "$p" 2>/dev/null) || val=unknown ;;
    esac
    printf 'node\t%s\t%s\n' "$p" "${val:-unknown}"
done
awk '$1=="zram" || $1=="qpace_drv" {print "module\t"$1"\tloaded"}' /proc/modules 2>/dev/null
awk '$NF=="ntfs3" {print "fs\tntfs3\tregistered"}' /proc/filesystems 2>/dev/null
awk '$3=="ntfs3" {print "fs\tntfs3_mount\t"$4}' /proc/mounts 2>/dev/null | cut -d, -f1
exit 0
"""


def parse(lines):
    result = {"net": {}, "observed": {}}
    for line in lines.splitlines():
        fields = line.split("\t")
        if len(fields) == 4 and fields[0] == "net" and fields[2].isdigit():
            result["net"][fields[1]] = {"ifindex": int(fields[2]), "root": fields[3]}
        elif len(fields) == 3 and fields[0] in ("node", "module", "fs"):
            result["observed"][fields[1]] = fields[2]
    if not result["observed"]:
        raise ValueError("没有有效的设备回读")
    return result


def compare(before, after):
    changes = {}
    for name in sorted(before.keys() | after.keys()):
        if name not in after:
            changes[name] = "接口消失或不可读"
        elif name not in before:
            changes[name] = "新增接口"
        elif before[name]["ifindex"] != after[name]["ifindex"]:
            changes[name] = "接口编号变化，可能重建"
        elif "unknown" in (before[name]["root"], after[name]["root"]):
            changes[name] = "队列不可读，无法判断"
        elif before[name]["root"] != after[name]["root"]:
            changes[name] = "同编号根队列变化，来源待查"
        else:
            changes[name] = "两次采样相同"
    return changes


def main():
    parser = argparse.ArgumentParser(description="按需采集一次，只读，无设备端安装或轮询")
    parser.add_argument("--previous", type=Path, help="同一次开机的上一份 JSON 快照")
    parser.add_argument("--out", type=Path, help="写到电脑上的新文件")
    parser.add_argument("--serial", help="多个设备时指定 adb 序列号")
    parser.add_argument("--root", action="store_true", help="通过 su 读取仅 root 可见的统计")
    args = parser.parse_args()
    adb = ["adb"] + (["-s", args.serial] if args.serial else [])
    command = ["su", "-c", "sh"] if args.root else ["sh"]
    p = subprocess.run(adb + ["shell", "-T"] + command, input=PROBE.encode(),
                       capture_output=True, timeout=25, check=True)
    result = parse(p.stdout.decode("utf-8", "replace"))
    result["time"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    if args.previous:
        previous = json.loads(args.previous.read_text("utf-8"))
        result["comparison"] = compare(previous["net"], result["net"])
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with args.out.open("x", encoding="utf-8") as fp:
            print(payload, file=fp)
    print(payload)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.stderr.decode("utf-8", "replace").strip() or "ADB 执行失败")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
