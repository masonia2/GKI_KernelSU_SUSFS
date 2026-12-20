<div align="center">

# Meridian

**A reference-grade GKI kernel pipeline and reversible runtime companion for REDMI K100 Pro Max (`android16-6.12` · 4K pages)**

*Anchored to stock · Zero ABI drift · Restrained tuning · Fully reversible*

[![License: GPL-3.0](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)
[![Kernel: 6.12.69-android16](https://img.shields.io/badge/kernel-6.12.69--android16-2b3137.svg)](profiles/k100pm-6.12.69.json)
[![ABI Gate: 0 differ](https://img.shields.io/badge/ABI%20gate-0%20differ-2ea44f.svg)](.github/workflows/k100pm-pipeline.yml)
[![Upstream: WildKernels](https://img.shields.io/badge/upstream-WildKernels%2FGKI__KernelSU__SUSFS-lightgrey.svg)](https://github.com/WildKernels/GKI_KernelSU_SUSFS)

[简体中文](README.md) · **English**

</div>

> [!CAUTION]
> Flashing custom kernels carries risk of bootloops, data loss, and account bans. Always back up stock `boot.img` and `init_boot.img` beforehand, and test anti-cheat games on a secondary account first. You assume all risk.

---

## Overview

**Meridian** is a maintained fork of [WildKernels/GKI_KernelSU_SUSFS](https://github.com/WildKernels/GKI_KernelSU_SUSFS) (intentionally kept as a fork so upstream KSU/SUSFS/GKI fixes merge cleanly). Instead of stacking speculative tweaks, it focuses on a reproducible, auditable baseline:

- **Meridian GKI (kernel pipeline)**: Strictly aligned to the stock `6.12.69-android16` KMI and symbol CRCs, integrating `tiann/KernelSU`, `SUSFS`, `NoMount`, `BBG`, the HyperOS 4 EROFS LZ4 margin fix (PR #371), and a small curated patch set — while keeping `KASAN_HW_TAGS`, `INIT_ON_ALLOC_DEFAULT_ON`, and Play Integrity negative guards intact.
- **Meridian Companion (userspace module)**: A standalone, uninstallable runtime tuning module (packaged as `K100PM-Opt-Companion`, module ID `k100pm_opt_companion`) with a single-file offline WebUI covering networking, VM, I/O scheduler, and power toggles. Upgrades preserve `config.conf`; disable or remove it in KernelSU Manager and reboot to return completely to stock runtime state.

### Branch Layout

The curated low-risk optimizations are maintained directly on `main` (each switch remains toggleable in Actions; the historical clean baseline stays pinned at tag `v1.0.0-6.12.69` / commit `283cafe1`). Default artifacts include `*-opt-AnyKernel3.zip` (flashable), `*-opt-BuildInfo`, `NoMount-Metamodule-*` (`updateJson=` stripped), `K100PM-Opt-Companion`, manager APK, and `K100PM-PostInstall-Guide`.

---

## Verified Stock Baseline

Extracted from the clean stock `boot.img` ([profiles/k100pm-6.12.69.json](profiles/k100pm-6.12.69.json)):

| Field | Value |
| :--- | :--- |
| Kernel family / KMI | `6.12.x-android16` (`android16-6.12`, `4k` pages) |
| Patch level mapping | `6.12.69` → `2026-03` |
| Stock `uname -r` | `6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k` |
| Build identity / timestamp | `kleaf@build-host` · `Sat Sep  5 12:19:39 UTC 2026` |
| Stock `IKCONFIG` | 8,152 lines archived in [config/stock_defconfig](config/stock_defconfig) for `/proc/config.gz` fidelity |
| Preserved stock features | `CONFIG_TCP_CONG_BBR=y`, `CONFIG_WIREGUARD=y`, `CONFIG_OVERLAY_FS=y`, `CONFIG_KALLSYMS_ALL=y`, `CONFIG_KASAN_HW_TAGS=y`, `CONFIG_INIT_ON_ALLOC_DEFAULT_ON=y`, `CONFIG_ZRAM_MULTI_COMP=y` |

---

## Features & Engineering Choices

### Kernel Side (Meridian GKI)

- **Branding & flasher UI**: Defaults to `brand_name="Meridian"` and customizes AnyKernel3 with a `MERIDIAN` banner and concise flasher text (still spoofed to stock `uname` via `BRENE`).
- **Root & hiding**: Official **`tiann/KernelSU`** (built-in GKI mode with matched manager APK), `SUSFS` (pair with `BRENE` only), `NoMount` (strips upstream `updateJson=` to prevent mismatched auto-update prompts), `Baseband Guard`, and Unicode zero-width fix.
- **HyperOS 4 fixes**: **PR #371** (EROFS LZ4 decompression margin `+32 → +65`), **Issue #366** (`scripts/kallsyms.c` build fix), and exact stock build-timestamp forwarding (preserving single-digit `%e` double spacing).
- **Curated optimizations (`main`, all toggleable)**:
  - Power tuning: `CONFIG_WQ_POWER_EFFICIENT_DEFAULT=y` and `CONFIG_SUSPEND_SKIP_SYNC=y`. Stock PM debug trio (`PM_DEBUG` / `PM_ADVANCED_DEBUG` / `PM_SLEEP_DEBUG`) stays enabled by default (negligible power saving, valuable for sleep/wakeup drain debugging; `use_trim_debug` remains toggleable), and `SCHEDSTATS` / `SCHED_DEBUG` / `SCHED_INFO` stay enabled because disabling them alters struct layouts and breaks vendor module CRCs.
  - 2 vendored patches (details & hashes in [.github/patches/k100pm-opt/README.md](.github/patches/k100pm-opt/README.md)): `reduce_freeze_timeout.patch` (`20s → 1s`, byte-identical to WildKernels/Sultan including `return n;`) and `f2fs` `DEF_MIN_FSYNC_BLOCKS` `8 → 20` (`silence_irq_cpu_logspam.patch` removed as negligible power saving while hiding affinity failures).
  - **ADIOS 3.3.0** (`firelzrd/adios`, out-of-tree `all:`/`clean:` targets stripped): built in as `CONFIG_MQ_IOSCHED_ADIOS=y` with `# CONFIG_MQ_IOSCHED_DEFAULT_ADIOS is not set`, switched at runtime by the companion module.
  - `-mtune=oryon-1` probe: the prebuilt `clang-r536225` (branched `2024-07-23`) lacks Oryon target tables, so the build safely logs a warning and skips it until the toolchain advances.
- **Explicit non-goals**: `BBRv3` (shifts `tcp_*` ABI CRCs), `FullLTO`/`ThinLTO`, `CONFIG_HZ=300`, `silence_system_logspam`, `silence_irq_cpu_logspam`, `boeffla_wl_blocker`, `memcomp`, `KPM`, `DroidSpaces`, `USB Arsenal`, `NTSync`, and cross-KMI jumps to `android17-6.18`.

### Userspace Module (Meridian Companion)

See [companion/k100pm-opt-companion/README.md](companion/k100pm-opt-companion/README.md) (Chinese). Ships with all runtime optimizations enabled by default, zero kernel ABI risk, and a single-file offline WebUI (KernelSU v0.8.0+):

- **Networking**: `bbr`, `tcp_slow_start_after_idle=0`, `tcp_notsent_lowat=131072`, and `fq` root qdisc on `wlan0` / `rmnet_data*` (60s lightweight check, adapted for Android `/system/bin/tc`).
- **VM**: `watermark_boost_factor=0`, `vfs_cache_pressure=50`, `page-cluster=0`, `MGLRU min_ttl_ms=0`; set `ENABLE_VM=0` when using Scene Addon 2 alongside it.
- **I/O & power**: Switches `sd*` block devices to `adios` (ignoring `loop`/`zram`/`ram`), enables `workqueue/power_efficient`, and sets `sync_on_suspend=0`.

> *Note: On-device testing on K100 Pro Max (`M098FE` / `songyuan`, HyperOS 4) confirmed the phone loads `/vendor_dlkm/lib/modules/zram.ko` (Qualcomm `QPaCE` / `DREEM` build depending on `qpace_drv`), which omits `recomp_algorithm` / `recompress` sysfs nodes. ZRAM secondary recompression has been removed from the companion module to keep stock hardware-accelerated compression; `customize.sh` preserves valid keys in `config.conf` across upgrades.*

### Quality Gates

- **Cloud CI gates (Run `#50573624707` verified 9/9 green)**:
  - `abi-gate`: `10266 symbols compared against stock, 0 differ`
  - `scan-patch-rejects`: `0 reject`
  - Negative safety guards: `FANOTIFY`, `DEVTMPFS`, `POSIX_MQUEUE`, and `USER_NS` all off
- **Local verification**: [scripts/verify_artifacts.py](scripts/verify_artifacts.py), [scripts/inspect_boot.py](scripts/inspect_boot.py), and unit tests under `scripts/tests/`.

---

## Quick Start

1. Fork this repository, enable Workflows in **Actions**, and grant **Read and write permissions** under **Settings → Actions → General → Workflow permissions**.
2. Run **Actions → K100 Pro Max Standard Pipeline → Run workflow** on `main`, or via CLI:
   ```bash
   gh workflow run k100pm-pipeline.yml -R <YOUR_USERNAME>/GKI_KernelSU_SUSFS --ref main
   ```
3. Verify artifacts locally before flashing:
   ```bash
   python scripts/verify_artifacts.py \
     --config <built.config> \
     --image <Image> \
     --ak3-zip <*-opt-AnyKernel3.zip> \
     --opt \
     --check-companion-zip <K100PM-Opt-Companion-v1.0.0.zip> \
     --expect-timestamp "<stock-timestamp>"
   ```

---

## Flashing & `BRENE` Checklist

1. Back up stock `boot.img` and `init_boot.img` (restore stock `init_boot.img` if moving from LKM mode).
2. Flash `*-opt-AnyKernel3.zip` and install the matched official `KernelSU` manager APK from the same run.
3. Install the `NoMount-Metamodule-*` zip from the same run (do not mix with other metamodules such as `NoMount-Suite`).
4. Use **`BRENE`** exclusively for SUSFS management and configure the stock `uname` spoof values from `K100PM-PostInstall-Guide`:
   - `release`: `6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k`
   - `version`: `#1 SMP PREEMPT Sat Sep  5 12:19:39 UTC 2026`
5. Optional: install `K100PM-Opt-Companion-v1.0.0.zip` (Meridian Companion) in KernelSU Manager to inspect runtime state and tune settings via its offline WebUI.

---

## OTA Rebuild (4-Step SOP)

1. Sync upstream: `git fetch upstream && git merge upstream/main`
2. Inspect the new stock `boot.img`:
   ```bash
   python scripts/inspect_boot.py <new-stock-boot.img> \
     --out-json profiles/k100pm-latest.json \
     --update-stock-config \
     --update-pipeline \
     --gh-repo <YOUR_USERNAME>/GKI_KernelSU_SUSFS
   ```
3. Commit, push, and trigger `K100 Pro Max Standard Pipeline`.
4. Run `scripts/verify_artifacts.py` locally and flash only after every check passes.

---

## License & Credits

- **Repository License**: [GNU GPL-3.0](LICENSE) (see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party notices).
- **Companion WebUI**: Follows the official KernelSU WebUI guide and `kernelsu` JS API conventions; layout skeleton and pill-switch styles adapted from `Analytical-CN/Modules-Updater` (**MIT License**, `Copyright (c) 2026 Analytical_CN`, full license retained inside `companion/k100pm-opt-companion/webroot/index.html`).
- **Upstream & References**:
  - [WildKernels/GKI_KernelSU_SUSFS](https://github.com/WildKernels/GKI_KernelSU_SUSFS) (pipeline base — please direct upstream support/donations there)
  - [WildKernels/kernel_patches](https://github.com/WildKernels/kernel_patches) · [Sultan / kerneltoast](https://github.com/kerneltoast)
  - [firelzrd/adios](https://github.com/firelzrd/adios) (ADIOS 3.3.0 I/O scheduler)
  - [tiann/KernelSU](https://github.com/tiann/KernelSU) · [simonpunk/susfs4ksu](https://gitlab.com/simonpunk/susfs4ksu) · [maxsteeel/nomount](https://github.com/maxsteeel/nomount) · [vc-teahouse/Baseband-guard](https://github.com/vc-teahouse/Baseband-guard) · [osm0sis/AnyKernel3](https://github.com/osm0sis/AnyKernel3)
  - References: `midori01/gki_ksu_workflow`, `zzh20188/GKI_KernelSU_SUSFS`, `Unnidentified/op15-gki-kernel`, `Bouteillepleine/NoMount-Suite`
