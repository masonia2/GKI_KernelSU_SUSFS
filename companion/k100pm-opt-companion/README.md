# Meridian Companion（`K100PM-Opt-Companion`）

**Meridian** 项目配套的可卸载用户态调优伴侣模块（REDMI K100 Pro Max，内核 `6.12.69-android16`，GKI；当前安装包为 `K100PM-Opt-Companion-v1.0.0.zip`，模块 ID 为 `k100pm_opt_companion`）。

它只在开机后写一遍运行时参数（sysctl、sysfs、qdisc、I/O 调度器），不改任何系统文件，
也不替换任何分区。**在 KernelSU 管理器里一键停用或卸载，重启后完全还原。**

> 每一项都先探测对应的内核节点是否存在，再决定写不写。条件不满足时（例如内核没有
> 编译进 adios，或 zram 由系统托管）会自动跳过并写一行日志，不会出错，也不会拖慢开机。

## 它做了什么

| 类别 | 开关 | 默认 | 动作 |
| --- | --- | --- | --- |
| 网络 | `ENABLE_NET` | `1` | `net.ipv4.tcp_congestion_control=bbr`（仅当内核提供 bbr）、`tcp_slow_start_after_idle=0`、`tcp_notsent_lowat=131072`；给 `wlan0`、`rmnet_data*` 的根队列设 `fq` |
| 网络 | `QDISC_WATCH_SEC` | `60` | 每隔 N 秒检查一次当前存在的目标接口，根队列不是 `fq` 才重设；`0` = 只在开机时设一次 |
| 内存 | `ENABLE_VM` | `1` | `vm.watermark_boost_factor=0`、`vm.vfs_cache_pressure=50`、`vm.page-cluster=0` |
| 内存 | `MGLRU_MIN_TTL_MS` | `0` | 写 `/sys/kernel/mm/lru_gen/min_ttl_ms`；`0` = 不提前杀后台 |
| ZRAM | `ENABLE_ZRAM_RECOMP` | `1` | 自动探测重压缩节点，登记 `zstd` 为辅助算法，开机 5 分钟后对闲置页做二段重压缩 |
| ZRAM | `ZRAM_MMD_CHECK` | `1` | 检测到系统 mmd 托管 zram 时整段跳过 |
| ZRAM | `ZRAM_MAIN_ALGO` | 空 | zram 主算法；留空 = 保持系统现状 |
| ZRAM | `ZRAM_RECOMP_ALGO` | `zstd` | 二段重压缩使用的辅助算法 |
| ZRAM | `ZRAM_RECOMP_TYPE` | `idle` | 参与重压缩的页：`idle` / `huge` / `huge_idle` |
| ZRAM | `ZRAM_RECOMP_DELAY_SEC` | `300` | 开机后延迟多少秒做第一次 |
| ZRAM | `ZRAM_RECOMP_IDLE_SEC` | `60` | 标记闲置后等待多少秒再触发 |
| ZRAM | `ZRAM_RECOMP_INTERVAL_SEC` | `0` | 之后每隔多少秒重复；`0` = 只跑一次 |
| I/O | `ENABLE_ADIOS` | `1` | 候选里有 `adios` 的 `sd*` 物理盘切到 `adios`；名称含 loop、zram、ram 的设备一律跳过 |
| 功耗 | `WQ_POWER_EFFICIENT` | `1` | 写 `/sys/module/workqueue/parameters/power_efficient` |
| 功耗 | `SYNC_ON_SUSPEND` | `0` | 写 `/sys/power/sync_on_suspend`（节点存在才写） |

每个开关的作用、取值和风险，在 `config.conf` 里都有逐项注释。

## 安装

1. 在 KernelSU 管理器的"模块"页选择"从本地安装"，选中
   `K100PM-Opt-Companion-v1.0.0.zip`。
2. 重启。

本模块不修改 `/system` 里的任何文件，所以**不需要** metamodule。

想调整参数：用 root 文件管理器或 `su` 编辑
`/data/adb/modules/k100pm_opt_companion/config.conf`，然后重启（软重启也会重新执行）。

## 停用、卸载与回退

- **临时关闭**：在管理器里关掉模块开关，重启（或软重启）。
- **彻底移除**：在管理器里卸载，重启。
- 所有设置都是运行时状态，内核重启后自动回到系统默认值，没有需要手动恢复的东西。
- 不想重启、只想立刻恢复某一项，可以自己写回去，例如：

  ```sh
  su -c 'sysctl -w net.ipv4.tcp_congestion_control=cubic'
  su -c 'tc qdisc replace dev wlan0 root mq'
  ```

  注意 I/O 调度器切回后同样只影响本次开机，重启后仍以内核默认为准。

## 两个执行阶段

| 脚本 | 时机 | 做什么 |
| --- | --- | --- |
| `post-fs-data.sh` | 开机早期，系统会阻塞等待（上限 10 秒） | 只做"一瞬间"的写入：功耗开关、TCP sysctl、vm sysctl、MGLRU、登记 zram 辅助算法、切 adios。不循环、不睡眠、不启动后台进程 |
| `service.sh` | 稍后，不阻塞开机 | 把上面这些再"确认"一遍（值已经正确就不重复写），给当前存在的 `wlan0`、`rmnet_data*` 设 `fq`，然后启动后台的 fq 巡检和 zram 重压缩任务 |

后台任务每次醒来都会先自检：模块被停用、被卸载，或被更新一次的启动取代时，它们会
自己退出，不会残留。

## 关于给 wlan0 / rmnet 设 fq

- 原厂默认的根队列是 `mq + pfifo_fast`。对多队列网卡，改 `net.core.default_qdisc`
  不会生效，只能逐个接口替换，所以模块用的是 `tc qdisc replace dev <接口> root fq`。
- Wi-Fi 重连、数据网络切换之后，系统可能把队列重置回默认值，因此默认每 60 秒
  轻量检查一次，只在"不是 fq"时才重设。想只在开机时设一次，把 `QDISC_WATCH_SEC` 设为 `0`。
- 换成 `fq` 不会把硬件多队列压成一个队列，只是让多个发送队列共用一个 `fq` 实例；
  手机的高速 Wi-Fi 和蜂窝网络远达不到它成为瓶颈的量级。
- 系统 netd 只往接口上挂 `clsact`，不碰根队列，两者互不影响。
- BBR 的收益主要在上行和弱网下的排队时延（上传、热点共享、代理隧道更明显）；
  下载速率由对端的拥塞控制决定，不要指望下载变快。
- 需要 `tc` 命令，系统里没有时只跳过 fq 这一项。

## 与系统 mmd 的兼容

`mmd` 是 AOSP 的内存管理守护进程。从 Android 16/17 起，部分系统改由它托管 zram
（属性 `mmd.zram.enabled=true`，zram 要到开机完成后才初始化）。

本模块的 zram 段用三条线索判断是否被托管，**任意一条命中就整段跳过**（主算法和
二段重压缩都不做），避免和系统自己的重压缩互相干扰：

1. 属性 `mmd.zram.enabled` 为 `true`；
2. `mmd` 服务正在运行（`init.svc.mmd` 或 `init.svc.vendor.mmd` 为 `running`）；
3. 存在名为 `mmd` 的进程。

未被托管时，二段重压缩这样工作：辅助算法（默认 `zstd`）必须**在 zram0 初始化之前**
登记，这是内核的限制（之后写入会返回"设备忙"）。模块在 `post-fs-data` 阶段尝试登记；
如果那时 zram0 已经被系统初始化好了，这一项会自动跳过并在日志里说明。

另外内核（以及实际加载的 `zram.ko`）需要提供 `/sys/block/zram0/recomp_algorithm` 与 `/sys/block/zram0/recompress`
（即 `CONFIG_ZRAM_MULTI_COMP=y`），否则同样跳过。
> **REDMI K100 Pro Max 真机实测（`M098FE` / `songyuan`，HyperOS 4）**：虽然 `/proc/config.gz` 与未加载的 `system_dlkm` 模块里写有 `CONFIG_ZRAM_MULTI_COMP=y`，但真机实际加载的是 `/vendor_dlkm/lib/modules/zram.ko`（高通 `QPaCE` / `DREEM` 动态软硬路由定制版，依赖 `qpace_drv`），**不含 `recomp_algorithm` / `recompress` 节点**（另有私有 `zgroup_enable` 节点）。本模块会按预期自动跳过 `zram` 段，不替换原厂 `zram.ko` 以保留硬件压缩加速。

重压缩本身的做法是：先把 zram 里现有的槽位标记为闲置，等 60 秒让仍在使用的页
"翻身"，再只对仍闲置的页用辅助算法压一遍，用一小段 CPU 换更多可用的 swap 空间。
默认只在开机 5 分钟后做一次。

## 查看效果与日志

```sh
su -c 'sysctl net.ipv4.tcp_congestion_control net.ipv4.tcp_slow_start_after_idle net.ipv4.tcp_notsent_lowat'
su -c 'sysctl vm.watermark_boost_factor vm.vfs_cache_pressure vm.page-cluster'
su -c 'tc qdisc show dev wlan0'
su -c 'cat /sys/block/sda/queue/scheduler'
su -c 'cat /sys/block/zram0/recomp_algorithm'
su -c 'cat /sys/module/workqueue/parameters/power_efficient /sys/power/sync_on_suspend'
```

脚本以 `[K100PM-Opt]` 开头的日志输出到标准输出（未写入 `/dev/kmsg`），`dmesg` 中通常看不到；
按 KernelSU 管理器版本不同，需在模块输出或对应日志中查看。

## WebUI 调节

模块带有 KernelSU WebUI（`webroot/index.html`，单文件、离线、不依赖任何外链）。
在 KernelSU 管理器 v0.8.0 及以上的模块列表里点本模块的 WebUI 入口即可打开。

- 页面与手改读写的是**同一个** `config.conf`：没有 WebUI 的环境（旧版管理器）手改照常生效。
- 页面只做三件事：`webui.sh get` 读取、`webui.sh set <键> <值>` 写入、`webui.sh apply` 应用。
  `set` 只接受白名单里的键，取值先过字符集白名单再按类型校验，写入时保留原有注释、只改目标行。
- 「保存并立即应用」会把能即时生效的项（TCP、vm、MGLRU、adios、功耗开关、fq）马上写进去；
  标了"需重启"的项（zram 相关、fq 巡检间隔）在重启后生效。
- 「恢复默认」把控件调回出厂值，仍需点保存才会写入。
- **开源来源**：JS 桥遵循 [KernelSU 官方 WebUI 文档](https://github.com/tiann/KernelSU/blob/main/website/docs/guide/module-webui.md) 与官方 `kernelsu` 包的 `window.ksu`（`spawn` / `exec` / `toast` / `moduleInfo`）调用约定；页面骨架与胶囊开关样式改编自 `Analytical-CN/Modules-Updater`（MIT License，`Copyright (c) 2026 Analytical_CN`，完整许可文本见 `webroot/index.html` 文件头）。

关于闲置页重压缩：本模块固定用 `echo all > idle` 标记闲置页。依据 android16-6.12 的
`drivers/block/zram/zram_drv.c`，这种方式不依赖 `CONFIG_ZRAM_TRACK_ENTRY_ACTIME`
（原厂内核未启用它），但**尚待真机确认**；页面状态里会如实显示当前内核是否启用了该配置。
把 `ZRAM_IDLE_ALL_MARK` 设为 `0` 即回到保守行为：内核未启用时不做闲置页重压缩，
可改用 `ZRAM_RECOMP_TYPE=huge`（收益有限）。

## 已知限制

- 各项都依赖内核提供对应能力：BBR 需要 `CONFIG_TCP_CONG_BBR=y`，adios 需要
  `CONFIG_MQ_IOSCHED_ADIOS=y`，zram 重压缩需要 `CONFIG_ZRAM_MULTI_COMP=y`。
  缺哪项就跳过哪项，其余照常生效。
- `workqueue/power_efficient` 只对写入之后才创建的工作队列生效，所以模块在最早的
  `post-fs-data` 阶段就写一次。
- 不要和其它改 zram、拥塞控制或 I/O 调度器的模块同时使用。
- **与 Scene 附加模块 2（`scene_swap_controller`）共存**：请在 WebUI 或 `config.conf` 中关闭 `ENABLE_VM=0` 与 `ENABLE_ZRAM_RECOMP=0`（改完重启一次以交还给 Scene）；网络（BBR/fq）、ADIOS 与低功耗开关无冲突，可保留开启。
- 不要与其它模块同时去抢 `tc` 队列；若被别的模块改回去，下一次巡检会再设回 `fq`。
