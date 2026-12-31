# Meridian 设备核验与调研

## fq 与默认队列核验

内核已将默认 TCP 拥塞控制设为 `BBR`，默认队列调度器设为 `fq`（`CONFIG_NET_SCH_DEFAULT=y`、`CONFIG_DEFAULT_FQ=y`、`CONFIG_DEFAULT_NET_SCH="fq"`），不再需要附加模块或开机脚本写入。接口可能稍后才出现，重连也可能重建接口；若需确认真机各接口的实效队列，可使用 `scripts/observe_device.py` 在本地留存对照快照。

连接已授权的 ADB，在同一次开机、同一台设备上做以下对照。输出文件只留在电脑本地，使用新文件名以免覆盖。普通 shell 读不到节点时可在信任的电脑上加 `--root`，手机可能要求授权。

```sh
python scripts/observe_device.py --out before.json
# 保持网络连接不动，稍后再取样
python scripts/observe_device.py --previous before.json --out idle.json
# 依次尝试 Wi-Fi 断开重连、移动数据开关、飞行模式、息屏唤醒，每次只改变一个条件
python scripts/observe_device.py --previous idle.json --out reconnect.json
```

- 根队列从未显示 fq 时先核对 tc 输出、默认队列结构和接口出现时间。
- 编号变化说明可能是新接口。优先验证设备就绪时机，确有需要时再考虑按接口事件应用一次。
- 同编号且队列变化只能说明两个时点不同。复现实验时记录系统网络服务和相关模块的日志时间，逐一对照定位写入者。确认来源后再决定是否调整其配置。
- 两次相同无法证明中间没有改变。快照不会自动写入设备。

## sched_ext 与 Scene

机型原厂配置已开启 `CONFIG_SCHED_CLASS_EXT`。加载 BPF 调度器后，内核可以将普通任务的全部或一部分交给它。电脑快照会读取 `state`、`root/ops` 与 `switch_all`，判断是否全量切换。已编译、已加载、某个线程实际使用是三个不同问题。调度器的名称本身也无法证明由哪个应用启动。

Scene 负责内存和可选的 CPU 调度。当前构建已移除 ADIOS 补丁，块设备 I/O 调度器沿用原厂默认值。暂存游戏卡顿分析需求，若后续要补，先查 Scene 已有报告缺少哪些字段。不做多套调优预设和 A/B 切换。

## Memcomp 和 ZRAM

| 路线 | 证据和限制 | 结论 |
| --- | --- | --- |
| Memcomp RFC v1 | 在内存回收路径保存压缩页，与 ZRAM 和 zswap 互斥。作者在嵌套 KVM 中使用 Android 应用内存样本。无真实 swap 时 LZ4 单页重新缺页 P99 为 10.7 对 20.7 微秒，有真实 swap 时约为 ZRAM 的 4.8 倍。作者没有给出手机续航结论。 | 属于替换内存回收方案。需要另做 KMI、压缩硬件、休眠、内存压力和功耗验证。 |
| Pulse 移植 | 已有针对真我 GT5 Pro、SM8650、Linux 6.1.157 的机型适配。它包含自己的回收和厂商策略处理，设备和内核基线不同。 | 可参考集成方法，不能据此认定 K100PM 的 Android 16 GKI 可直接替换。 |
| 更换 ZRAM 主算法 | 原厂档案显示 ZRAM 为模块，通用配置含 LZ4、LZO 和 Zstd。实际算法由加载的模块和初始化流程决定，读取 comp_algorithm 的方括号项确认。通用驱动不能在设备已初始化时直接换主算法。 | 保留原厂实现。若要试验，先确认驱动、硬件压缩路径和 Scene 的管理方式，不能在日用设备上直接重置正在用的 swap。 |
| ZRAM 二段压缩 | 原厂配置含 ZRAM_MULTI_COMP，通用源码据此注册 recomp_algorithm 和 recompress。旧提交 324f51d2 和 f751b2a9 记录真机加载 vendor_dlkm 里的高通 QPaCE / DREEM zram.ko，未提供两个节点，后续删除相关逻辑。 | 旧版放弃的直接原因是缺少接口。OTA 后用 root 快照复查。仅有 idle 或 Zstd 不足以证明能二次压缩。 |

若节点重新出现，还需验证是否能配置第二算法、冷页筛选和重压缩是否有效，以及与 Scene 是否重复操作。比较同负载下的 mm_stat、应用切回延迟、缺页、温度和耗电。缺节点或读权限时显示 unknown，不把权限失败当作硬件不支持。

## 休眠和外接盘

- 硬件休眠采用 `total_hw_sleep` 的微秒累计值。设备未报告时保持空白。观察窗口按开机时钟计算，唤醒事件只能帮助定位线索。
- 核对 BuildInfo 中的 `CONFIG_NTFS3_FS=y` 和真机 `/proc/filesystems`。用有备份的 NTFS 测试盘通过 OTG 检查文件管理器能否访问、挂载使用的驱动、读写小文件和正常弹出。未见挂载记录也可能是命名空间或 Android 卷管理限制。内核不包含自动挂载脚本。
- 检查 `pm_freeze_timeout` 与 F2FS 的 `min_fsync_blocks`、`ipu_policy`。构建保留原厂默认值。

## 参考

- [Linux sched_ext](https://docs.kernel.org/scheduler/sched-ext.html) · [Linux ZRAM](https://docs.kernel.org/admin-guide/blockdev/zram.html) · [NTFS3](https://docs.kernel.org/filesystems/ntfs3.html)
- [原厂对应 ZRAM 源码](https://android.googlesource.com/kernel/common/+/0a1dc0413ec7/drivers/block/zram/zram_drv.c) · [休眠节点说明](https://android.googlesource.com/kernel/common/+/0a1dc0413ec7/Documentation/ABI/testing/sysfs-power)
- [Memcomp RFC 和实验结果](https://github.com/nakixii/memcomp/tree/27b3b92fb7c8f980d90ee2a91f152ace9a829739) · [Pulse 移植](https://github.com/ltcdz5/gt5pro-pulse-kernel/tree/8dba696c3470981c742cf40d89ef4b453f71c1ea)
