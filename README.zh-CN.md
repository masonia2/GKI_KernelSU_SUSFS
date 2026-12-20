# REDMI K100 Pro Max 标准 GKI 内核构建流水线

<p align="left">
  <strong>简体中文说明</strong> · 基于 <a href="https://github.com/WildKernels/GKI_KernelSU_SUSFS">WildKernels/GKI_KernelSU_SUSFS</a> 定制维护（<a href="README.md">上游英文 README</a>）
</p>

本仓库是针对 **REDMI K100 Pro Max**（`android16-6.12`，4K 页）构建的标准化、可复用 GKI 内核云端构建项目。参考并交叉核验了 `midori01/gki_ksu_workflow`、`zzh20188/GKI_KernelSU_SUSFS`、`Unnidentified/op15-gki-kernel` 与 `Bouteillepleine/NoMount-Suite` 等活跃项目，取长补短沉淀为一套 OTA 更新后可一键复用的 GitHub Actions 流水线。

> **免责声明**：刷写自定义内核存在变砖、丢数据与账号风控风险，请务必提前备份原厂 `boot.img` 与 `init_boot.img`，涉及强反作弊游戏请先用小号测试。

---

## 一、原厂镜像基线（已核验）

来自原厂纯净 `boot.img` 提取档案（[profiles/k100pm-6.12.69.json](profiles/k100pm-6.12.69.json)）：

| 项目 | 实测值 |
| :--- | :--- |
| 内核家族 / KMI | `6.12.x-android16`（`android16-6.12`，`4k` 页） |
| 补丁月份映射 | `6.12.69` → `2026-03` |
| 原厂 `uname -r` | `6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k` |
| 构建身份 | `kleaf@build-host`（与 WildKernels 默认一致） |
| 原厂编译时间戳 | `Sat Sep  5 12:19:39 UTC 2026` |
| 原厂 `IKCONFIG` | 已提取 8152 行至 [config/stock_defconfig](config/stock_defconfig)（用于伪装 `/proc/config.gz`） |
| 原厂已内置关键项 | `CONFIG_TCP_CONG_BBR=y`（默认 `cubic`）、`CONFIG_WIREGUARD=y`、`CONFIG_OVERLAY_FS=y`、`CONFIG_KALLSYMS_ALL=y`、`CONFIG_KASAN_HW_TAGS=y`、`CONFIG_LIST_HARDENED=y` |
| 原厂 ZRAM 状态 | `CONFIG_ZRAM=m`、`CONFIG_ZSMALLOC=m`，已含 `lz4` / `zstd` / `lzo-rle` + `CONFIG_ZRAM_MULTI_COMP=y` + `CONFIG_ZRAM_WRITEBACK=y` |

---

## 二、流水线默认配置

- **组件版本策略**：默认 `commit_mode=latest`（始终追踪官方 `tiann/KernelSU` `main`、`simonpunk/susfs4ksu` `gki-android16-6.12`、`maxsteeel/nomount` `dev` 最新提交；若最新追新偶发冲突，可手动切换为 `verified` 回退至上游 `main.yml` 审计 SHA）。
- **Root 实现**：默认保留官方 **`tiann/KernelSU`**（GKI 内置模式，自动匹配同 commit 管理器 APK；无需 KPM）。
- **默认开启**：
  - `SUSFS`（用户空间配合 `BRENE` 管理）
  - `NoMount`（同步构建并产出配套 `NoMount-Metamodule-*`）
  - `BBG`（Baseband Guard 防格机）
  - `NET`（默认 `BBRv1` + `IP_SET` + `IP6_NF_NAT` + `CAKE` + `CIFS` + `WireGuard`）
  - `Misc`（`OVERLAY_FS` / `TMPFS_XATTR` / `TMPFS_POSIX_ACL` / `KALLSYMS_ALL`）
  - `Unicode` 零宽字符绕过修复
  - `Ptrace` 兼容性修复（注：`6.12` 内核自动跳过，仅 `<5.16` 生效）
- **默认关闭**：`KPM`、`DroidSpaces`（实测会导致 Play Integrity 从 STRONG 掉到 BASIC）、`USB Arsenal`、`NTSync`、`Performance`（实验性补丁）、`BBRv3`（会偏移 `tcp_*` ABI CRC）、`allow_version_mismatch`。

### 已合入的针对性改进
1. **PR #371 小米 HyperOS 4 EROFS LZ4 解压边界修复（`+32 → +65`）**：零 Kconfig / 零 KMI 改动，防止只读库解压错位导致 `system_server` 崩溃卡米。
2. **Issue #366 `scripts/kallsyms.c` 编译修复**：移植自 `zzh20188/GKI_KernelSU_SUSFS@6b2edd0`，修复 `android16-6.12` 在最新 SUSFS 下的 `undeclared identifier 'p'` 报错。
3. **原厂编译时间戳精确透传**：最小侵入修改 `set-build-timestamp-from-kernel-commit`、`build.yml`、`prepare.yml`，保留 `%e` 单日双空格原厂格式。
4. **原厂 `/proc/config.gz` 伪装**：通过 `config/stock_defconfig` 自动覆盖嵌入式 `IKCONFIG`。
5. **精简入口工作流**：[.github/workflows/k100pm-pipeline.yml](.github/workflows/k100pm-pipeline.yml)，自动产出直刷包 `*-AnyKernel3.zip`（含可选 `artifact_tag`，绝不改 `uname` banner）、`NoMount-Metamodule-*`（内含 `.zip` + `.sha256`）、`*-BuildInfo`、配套官方 `KernelSU` 管理器 APK、`K100PM-PostInstall-Guide`，以及（在 `feat/k100pm-optimizations` 分支）可卸载调优伴侣模块 `K100PM-Opt-Companion`（含 MIUIX 风格离线 WebUI）。
6. **本地产物正/负向门禁脚本**：[scripts/verify_artifacts.py](scripts/verify_artifacts.py)（优化分支支持 `--opt`、`--expect-trim-debug`、`--check-companion-zip`）与原厂镜像解析工具 [scripts/inspect_boot.py](scripts/inspect_boot.py)。

---

## 三、关于 ZRAM / ZSTD / LZ4KD / ZSTDN 的说明

原厂 6.12.69 内核中 `CONFIG_ZRAM=m` 且 `CONFIG_ZSMALLOC=m`（位于 `system_dlkm` 分区，**不在 `boot.img` 的 `Image` 内**），同时已经内置：
- 算法：`lzo-rle`（默认）、`lz4`、`zstd`
- 高级特性：`CONFIG_ZRAM_MULTI_COMP=y`（二次重压缩）、`CONFIG_ZRAM_WRITEBACK=y`

因此本流水线首版**不强行改动内核 ZRAM 源码或改 `=m` 为 `=y`**，避免破坏与原厂 `system_dlkm` 的解耦及增加额外检测指纹；日常可直接通过用户空间将主压缩设为 `lz4`（低延迟）并利用 `multi-comp` 以 `zstd` 作为二次重压缩算法。如需 `lz4kd` / `zstdn`，可在首版稳跑后再单独评估外置模块或定制构建。

---

## 四、项目新增文件清单

```text
.github/workflows/k100pm-pipeline.yml   # K100 Pro Max 单机精简入口工作流
.github/workflows/build.yml             # 最小透传 custom_build_timestamp
.github/workflows/prepare.yml           # 最小透传 custom_build_timestamp
.github/actions/set-build-timestamp-from-kernel-commit/action.yml
.github/actions/susfs-patches/action.yml # 合入 Issue #366 kallsyms.c 修复
.github/actions/kernel-fixes/action.yml  # 合入 PR #371 EROFS LZ4 +65 修复
.github/scripts/patch-erofs-lz4-margin.py
.github/scripts/tests/test_patch_erofs_lz4_margin.py
config/stock_defconfig                  # K100 Pro Max 原厂纯净 IKCONFIG
profiles/k100pm-6.12.69.json            # 原厂 boot.img 解析档案（已脱敏）
scripts/inspect_boot.py                 # 解析新系统 boot.img 并自动更新配置
scripts/verify_artifacts.py             # 本地构建产物正/负向门禁质检
README.zh-CN.md                         # 本说明文档
```

---

## 五、日常使用与 OTA 更新 4 步 SOP

### 触发云端构建
在仓库 **Actions → K100 Pro Max Standard Pipeline → Run workflow** 点击运行，或使用 CLI：
```bash
gh workflow run k100pm-pipeline.yml -R masonia2/GKI_KernelSU_SUSFS --ref main
```

### 系统 OTA 更新后重建
1. 同步上游：
   ```bash
   git fetch upstream && git merge upstream/main
   ```
2. 解析新系统原厂 `boot.img` 并自动更新档案、`stock_defconfig` 与流水线默认值：
   ```bash
   python scripts/inspect_boot.py <新系统boot.img> \
     --out-json profiles/k100pm-latest.json \
     --update-stock-config \
     --update-pipeline \
     --gh-repo masonia2/GKI_KernelSU_SUSFS
   ```
3. 提交推送并运行上一步输出的 `gh workflow run` 命令。
4. 下载产物后先执行本地质检，全 PASS 再刷入：
   ```bash
   python scripts/verify_artifacts.py \
     --config <解压后的built.config> \
     --image <解压后的Image> \
     --ak3-zip <打包好的AnyKernel3.zip> \
     --expect-timestamp "<新系统原厂时间戳>"
   ```

---

## 六、刷入与 `BRENE` 隐藏要点

1. 刷前必备份原厂 `boot.img` 和 `init_boot.img`；若原为 **KernelSU LKM 模式**，先恢复原厂 `init_boot.img`。
2. 安装本次产物自带的官方 `KernelSU` 管理器 APK（版本必须与内核一致）。
3. 刷入本次配套产出的 `NoMount-Metamodule-*` ZIP（确保 `module.prop` 位于 ZIP 根目录；勿与 `NoMount-Suite` 等其他元模块混装）。
4. SUSFS 管理模块**仅安装 `BRENE` 最新版**（勿与 `sidex15/susfs4ksu-module` 或 `ReSuSFS` 同装）。
5. 在 `BRENE` 中填入 `K100PM-PostInstall-Guide` 给出的原厂 `uname` 伪装值：
   - release：`6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k`
   - version：`#1 SMP PREEMPT Sat Sep  5 12:19:39 UTC 2026`
6. 涉及反作弊游戏请先用小号实测。
