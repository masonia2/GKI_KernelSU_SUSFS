#!/system/bin/sh
# WebUI 每次刷新只采一次。所有动态内容均按数据读取，不执行快照。
[ "$#" = 1 ] || exit 2
case $1 in stats|mark) ;; *) exit 2 ;; esac
export LC_ALL=C
umask 077
root=${K100PM_TEST_ROOT-}
if [ "${K100PM_TEST_ROOT+x}" = x ]; then
    # 显式设置的假根绝不能回退到模块目录。
    [ -n "$root" ] && [ -d "$root" ] || exit 1
    root=$(CDPATH= cd -P -- "$root" && pwd -P) || exit 1
    case $root in ""|/|[A-Za-z]:/) exit 1 ;; esac
    dir=$root
else
    case $0 in */*) dir=${0%/*} ;; *) dir=. ;; esac
fi

snap=$dir/.meridian-sleep
saved=
if [ -f "$snap" ] && [ ! -L "$snap" ]; then
    saved=$snap
fi
tmp=
if [ "$1" = mark ]; then
    tmp=$(mktemp "$snap.XXXXXX") || exit 1
    trap 'rm -f "$tmp"' EXIT
    trap 'exit 1' HUP INT TERM
fi

# 一次 awk 处理全部节点，包括唤醒源。通过环境传路径，避免 -v 解释反斜杠。
collect() {
    MET_ROOT=$root MET_SNAP=$saved MET_TMP=$tmp awk '
function readval(path,    s) {
    if ((getline s < path) != 1) s = ""
    close(path)
    return s
}
function node(path) { return readval(root path) }
function quote(s,   i,c,out) {
    if (!length(s)) return "null"
    out = "\""
    for (i=1; i<=length(s); i++) {
        c = substr(s,i,1)
        if (c == "\"" || c == "\\") out = out "\\" c
        else if (c in esc) out = out esc[c]
        else out = out c
    }
    return out "\""
}
function uint(s) {
    if (s !~ /^[0-9]+$/) return "null"
    sub(/^0+/, "", s)
    if (length(s)) return s
    return "0"
}
function diff(now,was) {
    if (now == "null") return "null"
    if (!marked) return now
    if (!length(was) || was == "null" || now+0 < was+0) return "null"
    return sprintf("%.0f", now-was)
}
function sleepstats(    path,line,i,k,v,parts) {
    split("success fail failed_freeze last_failed_dev total_hw_sleep",keys," ")
    for (i=1; i<=5; i++) {
        k = keys[i]
        cur[k] = node("/sys/power/suspend_stats/" k)
    }
    path = root "/sys/kernel/debug/suspend_stats"
    while ((getline line < path)>0) {
        split(line,parts,/:[ \t]*/)
        k = parts[1]
        if (k in cur && !length(cur[k])) cur[k] = substr(line,index(line,":")+1)
    }
    close(path)
    for (k in cur) {
        sub(/^[ \t]+/,"",cur[k])
        if (k != "last_failed_dev") cur[k] = uint(cur[k])
    }
    v = uint(node("/sys/class/power_supply/battery/capacity"))
    if (v+0 > 100) cur["battery"] = "null"
    else cur["battery"] = v
    split(node("/proc/uptime"),parts," ")
    if (parts[1] ~ /^[0-9]+([.][0-9]+)?$/) cur["elapsed"] = sprintf("%.0f",int(parts[1]))
    else cur["elapsed"] = "null"
    boot = node("/proc/sys/kernel/random/boot_id")
    if (boot !~ /^[a-zA-Z0-9_-]+$/) {
        boot = ""
        path = root "/proc/stat"
        while ((getline line < path)>0)
            if (line ~ /^btime [0-9]+$/) { boot = line; break }
        close(path)
    }
}
function sources(path,   line,n,f,i,col,name,val,tab) {
    if ((getline line < path)>0) {
        n = split(line,f," ")
        for (i=2;i<=n;i++) {
            if (f[i]=="wakeup_count") { col=i; break }
            if (f[i]=="event_count") col=i
        }
        while (col && (getline line < path)>0) {
            # debugfs 会在名称后补空格并用制表符分列，名称本身可以含空格。
            tab = index(line,"\t")
            if (tab) {
                name = substr(line,1,tab-1)
                sub(/ +$/,"",name)
                split(substr(line,tab+1),f," ")
                val = uint(f[col-1])
            } else {
                split(line,f," ")
                name = f[1]
                val = uint(f[col])
            }
            if (length(name) && val!="null") wake[name] += val
        }
    }
    close(path)
    return col
}
function topfive(    k,v,i,j) {
    for (k in wake) {
        v = diff(sprintf("%.0f",wake[k]),oldwake[k])
        if (v=="null" || v+0 <= 0) continue
        for (i=1;i<=5;i++)
            if (v+0 > count[i]+0 || (v+0 == count[i]+0 && k < names[i])) break
        if (i>5) continue
        for (j=5;j>i;j--) { names[j]=names[j-1]; count[j]=count[j-1] }
        names[i]=k
        count[i]=v
    }
    for (i=1;i<=5 && length(names[i]);i++) {
        if (i>1) printf ","
        printf "{\"name\":%s,\"count\":%s}", quote(names[i]), count[i]
    }
}
function baseline(    k,line,f) {
    if (!length(boot) || cur["elapsed"]=="null") return
    if (length(tmp)) {
        print "v1",boot > tmp
        for (k in cur) if (k!="last_failed_dev") {
            print k,cur[k] > tmp
            old[k]=cur[k]
        }
        for (k in wake) {
            oldwake[k]=sprintf("%.0f",wake[k])
            print "wake",oldwake[k],k > tmp
        }
        print "end" > tmp
        if (close(tmp)!=0) exit 1
        marked=1
        return
    }
    if (!length(snap)) return
    if ((getline line < snap)>0 && line=="v1 " boot) {
        while ((getline line < snap)>0) {
            if (line=="end") {
                marked = length(old["elapsed"]) && old["elapsed"]!="null" && old["elapsed"]+0<=cur["elapsed"]+0
                break
            }
            split(line,f," ")
            if (f[1]=="wake") oldwake[substr(line,length(f[2])+7)]=uint(f[2])
            else old[f[1]]=uint(f[2])
        }
    }
    close(snap)
}
function model(path,op,    s,a,b) {
    a=b="null"
    while ((getline s < path)>0) {
        if (s ~ /^base[ \t]*:[ \t]*[0-9]+[ \t]+ns$/) {
            gsub(/[^0-9]/,"",s)
            a=uint(s)
        } else if (s ~ /^slope[ \t]*:[ \t]*[0-9]+[ \t]+ns\/KiB$/) {
            gsub(/[^0-9]/,"",s)
            b=uint(s)
        }
    }
    close(path)
    printf ",\"%s_base\":%s,\"%s_slope\":%s",op,a,op,b
}
function disk(path,   name,s,io,batch,line,file) {
    name=path
    sub(/^.*\//,"",name)
    if (name !~ /^sd[a-z]+$/) return
    s=readval(path "/queue/scheduler")
    if (match(s,/\[[^]]+\]/)) s=substr(s,RSTART+1,RLENGTH-2)
    else if (s ~ /[ \t]/) s=""
    io=path "/queue/iosched/"
    printf "%s{\"name\":%s,\"scheduler\":%s,\"version\":%s",sep,quote(name),quote(s),quote(readval(io "adios_version"))
    sep=","
    model(io "lat_model_read","read")
    model(io "lat_model_write","write")
    file=io "batch_actual_max"
    while ((getline line < file)>0) {
        if (length(batch)) batch = batch "\n" line
        else batch = line
    }
    close(file)
    printf ",\"batch\":%s,\"read_target\":%s,\"write_target\":%s}",quote(batch),quote(readval(io "lat_target_read")),quote(readval(io "lat_target_write"))
}
BEGIN {
    root=ENVIRON["MET_ROOT"]
    snap=ENVIRON["MET_SNAP"]
    tmp=ENVIRON["MET_TMP"]
    for (i=1;i<32;i++) esc[sprintf("%c",i)]=sprintf("\\u%04x",i)
    sleepstats()
    if (!sources(root "/sys/kernel/debug/wakeup_sources") && !sources(root "/d/wakeup_sources") && !sources(root "/proc/wakeup_sources")) {
        for (i=1;i<ARGC;i++) if (ARGV[i] ~ /\/wakeup[0-9]+$/) {
            name=readval(ARGV[i] "/name")
            val=uint(readval(ARGV[i] "/wakeup_count"))
            if (length(name) && val!="null") wake[name]+=val
        }
    }
    baseline()
    if (marked) elapsed = diff(cur["elapsed"],old["elapsed"])
    else elapsed = "null"
    printf "{\"sleep\":{\"elapsed\":%s", elapsed
    for (i=1;i<=3;i++) {
        key=keys[i]
        printf ",\"%s\":%s",key,diff(cur[key],old[key])
    }
    bat=cur["battery"]
    if (marked && bat!="null" && length(old["battery"]) && old["battery"]!="null") drain = old["battery"]-bat
    else drain = "null"
    us=diff(cur["total_hw_sleep"],old["total_hw_sleep"])
    if (us=="null") sus = "null"
    else sus = sprintf("%.6f",us/1000000)
    printf ",\"last_failed_dev\":%s,\"battery\":%s,\"drain\":%s,\"suspend_sec\":%s,\"wakeups\":[",quote(cur["last_failed_dev"]),bat,drain,sus
    topfive()
    printf "]},\"disks\":["
    for (i=1;i<ARGC;i++) disk(ARGV[i])
    path=root "/proc/filesystems"
    ntfs="null"
    while ((getline line < path)>0) {
        ntfs="false"
        if (line ~ /(^|[ \t])ntfs3[ \t]*$/) { ntfs="true"; break }
    }
    close(path)
    printf "],\"scx\":{\"state\":%s,\"ops\":%s},\"ntfs3\":%s}\n",quote(node("/sys/kernel/sched_ext/state")),quote(node("/sys/kernel/sched_ext/root/ops")),ntfs
    exit
}' "$root"/sys/block/sd* "$root"/sys/class/wakeup/wakeup*
}

if [ "$1" = stats ]; then
    collect
else
    result=$(collect) || exit 1
    # 缺少开机标识或 uptime 时保留累计统计，并用退出码报告未能建立起点。
    if [ ! -s "$tmp" ]; then
        printf '%s\n' "$result"
        exit 1
    fi
    [ ! -d "$snap" ] && mv -f "$tmp" "$snap" || exit 1
    trap - EXIT
    printf '%s\n' "$result"
fi
