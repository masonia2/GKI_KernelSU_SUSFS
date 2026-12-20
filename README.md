<div align="center">

# Meridian

**面向 REDMI K100 Pro Max（`android16-6.12` · 4K 页）的精密基准 GKI 内核与运行时调优套件**

*严守原厂基线 · 零 ABI 偏移 · 克制精调 · 完全可逆*

[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![Kernel: 6.12.69-android16](https://img.shields.io/badge/kernel-6.12.69--android16-2b3137.svg)](profiles/k100pm-6.12.69.json)
[![ABI Gate: 0 differ](https://img.shields.io/badge/ABI%20gate-0%20differ-2ea44f.svg)](.github/workflows/k100pm-pipeline.yml)
[![Upstream: WildKernels](https://img.shields.io/badge/upstream-WildKernels%2FGKI__KernelSU__SUSFS-lightgrey.svg)](https://github.com/WildKernels/GKI_KernelSU_SUSFS)

**简体中文** · [English](README.en.md)

</div>

> [!CAUTION]
> 刷写自定义内核存在变砖、数据丢失与账号风控风险。刷前请务必备份原厂 `boot.img` 与 `init_boot.img`；涉及强反作弊游戏请先用小号验证。本项目不对任何设备损坏或账号损失承担责任。

---

## 项目定位

**Meridian**（子午线）基于 [WildKernels/GKI_KernelSU_SUSFS](https://github.com/WildKernels/GKI_KernelSU_SUSFS) 持续维护（保留 Fork 关系以同步上游安全与兼容性修复），目标不是堆砌噱头参数，而是做一条**可复现、可验证、可回退**的基准线：

- **Meridian GKI（内核线）**：对齐原厂 `6.12.69-android16` KMI 与导出符号表，集成 `tiann/KernelSU`、`SUSFS`、`NoMount`、`BBG`、HyperOS 4 EROFS 解压边界修复（PR #371）与精选低风险内核补丁，严格保留 `KASAN_HW_TAGS`、`INIT_ON_ALLOC_DEFAULT_ON` 与 Play Integrity 负向门禁。
- **Meridian Companion（附加模块）**：完全独立于内核镜像的可卸载用户态调优模块（包名沿用 `K100PM-Opt-Companion`，模块 ID `k100pm_opt_companion`），内置单文件离线 WebUI，覆盖网络、内存、I/O 调度器与功耗开关；升级自动保留配置，在 KernelSU 管理器中一键停用或卸载，重启即完全还原。

### 分支说明

已将精选低风险优化合入 `main` 主线统一维护（所有优化开关均可在 Actions 中逐项关闭；历史纯净基线保留于 tag `v1.0.0-6.12.69` / commit `283cafe1`）。默认产物包括 `*-opt-AnyKernel3.zip`（直刷包）、`*-opt-BuildInfo`、`NoMount-Metamodule-*`（已移除 `updateJson=`）、`K100PM-Opt-Companion`、管理器 APK 与 `K100PM-PostInstall-Guide`。

---

## 原厂基线（已核验）

提取自原厂纯净 `boot.img`（档案见 [profiles/k100pm-6.12.69.json](profiles/k100pm-6.12.69.json)）：

| 项目 | 实测值 |
| :--- | :--- |
| 内核家族 / KMI | `6.12.x-android16`（`android16-6.12`，`4k` 页） |
| 补丁月份映射 | `6.12.69` → `2026-03` |
| 原厂 `uname -r` | `6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k` |
| 构建身份 / 时间戳 | `kleaf@build-host` · `Sat Sep  5 12:19:39 UTC 2026` |
| 原厂 `IKCONFIG` | 8152 行已固化至 [config/stock_defconfig](config/stock_defconfig)（用于对齐 `/proc/config.gz`） |
| 保留的关键原厂特性 | `CONFIG_TCP_CONG_BBR=y`、`CONFIG_WIREGUARD=y`、`CONFIG_OVERLAY_FS=y`、`CONFIG_KALLSYMS_ALL=y`、`CONFIG_KASAN_HW_TAGS=y`、`CONFIG_INIT_ON_ALLOC_DEFAULT_ON=y`、`CONFIG_ZRAM_MULTI_COMP=y` |

---

## 特性与设计取舍

### 内核侧（Meridian GKI）

- **品牌与刷入界面**：默认 `brand_name="Meridian"`，AnyKernel3 刷入包自动定制 `MERIDIAN` Banner 与精简文案（`BRENE` 填入原厂 `uname` 后即可隐藏）。
- **Root 与隐藏**：默认内置官方 **`tiann/KernelSU`**（GKI 模式，自动匹配同 commit 管理器 APK）、`SUSFS`（用户态仅搭配 `BRENE`）、`NoMount`（打包时自动移除 `updateJson=` 防止误更错配）、`Baseband Guard`、Unicode 零宽修复。
- **HyperOS 4 关键修复**：合入 **PR #371**（EROFS LZ4 解压边界 `+32 → +65`）与 **Issue #366**（`scripts/kallsyms.c` 编译修复），并精确透传原厂编译时间戳（保留单日双空格 `%e` 格式）。
- **精选低风险优化（`main` 默认开启，可逐项关闭）**：
  - 功耗调优：`CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y`、`CONFIG_SUSPEND_SKIP_SYNC=y`；刻意保留原厂 PM 调试三件套（`PM_DEBUG` / `PM_ADVANCED_DEBUG` / `PM_SLEEP_DEBUG`——几乎不省电，却方便排查休眠唤醒漏电，仍保留 `use_trim_debug` 开关按需关闭）以及 `SCHEDSTATS` / `SCHED_DEBUG` / `SCHED_INFO`（关闭会改变结构体布局导致厂商模块 CRC 不匹配）。
  - 2 项精选补丁（见 [.github/patches/k100pm-opt/README.md](.github/patches/k100pm-opt/README.md)）：冻结超时 `20s → 1s`（`reduce_freeze_timeout.patch`，与 Sultan / WildKernels 上游一致，含 `return n;`）、`f2fs` 最小 fsync 块数 `8 → 20`（已移除几乎不省电且掩盖诊断线索的 `silence_irq_cpu_logspam.patch`）。
  - **ADIOS 3.3.0** I/O 调度器（源自 `firelzrd/adios`，已剥离树外构建目标）：内置 `CONFIG_MQ_IOSCHED_ADIOS=y`，但保持 `# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set`，由伴侣模块按需切换。
  - `-mtune=oryon-1` 自动探测：受限于当前 AOSP 预编译 `clang-r536225`（代码切点 `2024-07-23`，未含 Oryon 目标表），当前构建会**告警并自动跳过**，待工具链升级后自动生效。
- **明确的“不做清单”**：拒绝 `BBRv3`（破坏 `tcp_*` ABI CRC）、`FullLTO`/`ThinLTO`、`CONFIG_HZ=300`、`silence_system_logspam`、`silence_irq_cpu_logspam`、`boeffla_wl_blocker`、`memcomp`、`KPM`、`DroidSpaces`、`USB Arsenal`、`NTSync` 与跨 KMI 强升 `android17-6.18`。

### 用户态附加模块（Meridian Companion）

详见 [companion/k100pm-opt-companion/README.md](companion/k100pm-opt-companion/README.md)。默认全部运行时优化已开启，**零内核 ABI 风险**，且自带单文件离线 WebUI（KernelSU v0.8.0+，覆盖升级通过 `customize.sh` 自动保留旧 `config.conf`）：

- **网络**：启用 `bbr` + TCP 时延参数（`tcp_slow_start_after_idle=0`、`tcp_notsent_lowat=131072`），按接口给 `wlan0` / `rmnet_data*` 挂 `fq`（每 60 秒轻量巡检，已适配 Android `/system/bin/tc`）。
- **内存**：`watermark_boost_factor=0`、`vfs_cache_pressure=50`、`page-cluster=0`、`MGLRU min_ttl_ms=0`（不提前杀后台）；与 Scene 附加模块 2 共存时建议关闭 `ENABLE_VM=0`。
- **I/O 与功耗**：物理盘 `sd*` 切换至 `adios`（跳过 `loop` / `zram` / `ram`）、开启 `workqueue/power_efficient`、休眠前跳过 `sync`。

> *注：经 K100 Pro Max 真机（`M098FE` / `songyuan`，HyperOS 4）实测，系统实际加载的是 `/vendor_dlkm/lib/modules/zram.ko`（高通 `QPaCE` / `DREEM` 定制版，依赖 `qpace_drv`），不含 `recomp_algorithm` / `recompress` 节点，附加模块已移除 `zram` 二段重压缩功能以保留原厂硬件压缩加速。*

### 工程化与门禁

- **云端 CI 门禁（Run `#50573624707` 实测 9/9 全绿）**：
  - `abi-gate`：`10266 symbols compared against stock, 0 differ`
  - `scan-patch-rejects`：`0 reject`
  - 负向安全门禁：`FANOTIFY` / `DEVTMPFS` / `POSIX_MQUEUE` / `USER_NS` 全关
- **本地质检脚本**：[scripts/verify_artifacts.py](scripts/verify_artifacts.py) 与 [scripts/inspect_boot.py](scripts/inspect_boot.py)，以及覆盖编排、补丁、CI 修复、伴侣模块、WebUI 与产物校验的本地单元测试（`scripts/tests/`）。

---

## 快速开始：触发云端构建

1. Fork 本仓库，在 **Actions** 页面启用 Workflows，并在 **Settings → Actions → General → Workflow permissions** 勾选 **Read and write permissions**。
2. 在 **Actions → K100 Pro Max Standard Pipeline → Run workflow** 中直接运行（默认 `main`），或使用 CLI：
   ```bash
   gh workflow run k100pm-pipeline.yml -R <YOUR_USERNAME>/GKI_KernelSU_SUSFS --ref main
   ```
3. 下载产物后先执行本地质检（全部 `PASS` 再刷入）：
   ```bash
   python scripts/verify_artifacts.py \
     --config <built.config> \
     --image <Image> \
     --ak3-zip <*-opt-AnyKernel3.zip> \
     --opt \
     --check-companion-zip <K100PM-Opt-Companion-v1.0.0.zip> \
     --expect-timestamp "<原厂时间戳>"
   ```

---

## 刷入与 `BRENE` 隐藏要点

1. 刷前必备份原厂 `boot.img` 和 `init_boot.img`；若原为 KernelSU LKM 模式，先将 `init_boot.img` 恢复为原厂。
2. 刷入本次产出的 `*-opt-AnyKernel3.zip`，并安装同次构建自带的官方 `KernelSU` 管理器 APK。
3. 刷入配套 `NoMount-Metamodule-*` 内的 `.zip`（勿与 `NoMount-Suite` 等其他元模块混装）。
4. SUSFS 管理模块**仅保留 `BRENE` 最新版**（勿与 `sidex15/susfs4ksu-module` / `ReSuSFS` 同装），并填入 `K100PM-PostInstall-Guide` 给出的原厂 `uname` 伪装值：
   - `release`：`6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k`
   - `version`：`#1 SMP PREEMPT Sat Sep  5 12:19:39 UTC 2026`
5. 可选：在 KernelSU 模块页安装 `K100PM-Opt-Companion-v1.0.0.zip`（Meridian Companion），重启后可在 WebUI 中实时查看状态与调整参数。

---

## 系统 OTA 更新后重建（4 步 SOP）

1. 同步上游：`git fetch upstream && git merge upstream/main`
2. 解析新系统原厂 `boot.img` 并自动更新档案、`stock_defconfig` 与流水线默认值：
   ```bash
   python scripts/inspect_boot.py <新系统boot.img> \
     --out-json profiles/k100pm-latest.json \
     --update-stock-config \
     --update-pipeline \
     --gh-repo <YOUR_USERNAME>/GKI_KernelSU_SUSFS
   ```
3. 提交推送并按上一步输出的命令触发 `K100 Pro Max Standard Pipeline`。
4. 下载产物后运行 `scripts/verify_artifacts.py`，全 `PASS` 后再刷机。

---

## 仓库新增结构

```text
.github/workflows/k100pm-pipeline.yml     # 单机精简构建入口
.github/actions/k100pm-opt/               # 优化补丁、Kconfig 注入与 Clang 探测
.github/patches/k100pm-opt/               # 3 份精选补丁、来源说明与 SHA256SUMS.txt
companion/k100pm-opt-companion/           # Meridian Companion（运行时调优 + 离线 WebUI）
companion/build-companion-zip.sh          # 可重现纯 LF 打包脚本
config/stock_defconfig                    # K100 Pro Max 原厂纯净 IKCONFIG
profiles/k100pm-6.12.69.json              # 原厂 boot.img 解析档案（已脱敏）
scripts/inspect_boot.py                   # 原厂镜像解析与参数更新工具
scripts/verify_artifacts.py               # 产物正/负向门禁质检脚本
scripts/tests/                            # 本地单元测试（编排 / CI 修复 / 补丁 / 附加模块 / 质检）
```

---

## 致谢与开源协议

- **主仓库协议**：[GNU GPL-3.0](LICENSE)（第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
- **附加模块 WebUI 协议**：JS 桥遵循 KernelSU 官方 WebUI 文档与 `kernelsu` 包约定；页面骨架与胶囊开关样式改编自 `Analytical-CN/Modules-Updater`（**MIT License**，`Copyright (c) 2026 Analytical_CN`，完整许可全文随 `companion/k100pm-opt-companion/webroot/index.html` 保留）。
- **核心上游与参考项目**：
  - [WildKernels/GKI_KernelSU_SUSFS](https://github.com/WildKernels/GKI_KernelSU_SUSFS)（构建流水线基座；如需支持原作者请前往上游仓库）
  - [WildKernels/kernel_patches](https://github.com/WildKernels/kernel_patches) · [Sultan / kerneltoast](https://github.com/kerneltoast)
  - [firelzrd/adios](https://github.com/firelzrd/adios)（ADIOS 3.3.0 I/O 调度器）
  - [tiann/KernelSU](https://github.com/tiann/KernelSU) · [simonpunk/susfs4ksu](https://gitlab.com/simonpunk/susfs4ksu) · [maxsteeel/nomount](https://github.com/maxsteeel/nomount) · [vc-teahouse/Baseband-guard](https://github.com/vc-teahouse/Baseband-guard) · [osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)
  - 参考项目：`midori01/gki_ksu_workflow`、`zzh20188/GKI_KernelSU_SUSFS`、`Unnidentified/op15-gki-kernel`、`Bouteillepleine/NoMount-Suite`

<div align="center">
  <sub>本项目的目标不是参数清单更长，而是让每一行改动都经得起符号表与真机时间的核验。</sub>
</div>
