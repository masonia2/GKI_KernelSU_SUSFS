# Meridian

REDMI K100 Pro Max · Android 16 GKI · 6.12.69 · 4 KiB

[中文](README.md) · [Module guide](companion/k100pm-opt-companion/README.md) · [Device checks](docs/meridian.md)

Back up matching stock boot and init_boot images and verify your recovery path before flashing. A successful build and matching symbol CRCs do not establish runtime stability.

## Version 1.2

- The K100PM build includes NTFS3, BBR, fq, CAKE, CIFS, WireGuard and ADIOS 3.3.0. It keeps CUBIC as the kernel default and leaves the initial I/O scheduler up to the system. Android volume management determines whether an NTFS drive mounts automatically.
- The standard profile enables power-efficient workqueues at build time and restores stock freeze timeout, F2FS threshold and suspend sync defaults. PM and scheduler diagnostics stay enabled. Oryon tuning stays off.
- The optional Meridian module selects BBR and ADIOS by default. It tries fq once on supported interfaces without a permanent watcher. Sync before suspend is off in the module by default. Enable it for a more conservative writeback policy.
- The module leaves CPU scheduling, VM, MGLRU and ZRAM to Android or Scene. The offline Miuix Web UI reports sleep intervals, wakeup events and ADIOS latency estimates. A kernel model cannot measure application latency.
- Upgrade in place using the original module ID. Reboot fully after installing, upgrading or disabling the module.

## Build and verify

Run **K100 Pro Max Standard Pipeline** in Actions. Check the device profile against your current firmware first. Download the kernel ZIP, BuildInfo, manager and guide. Extract `Meridian-v1.2.0.zip` from the Meridian artifact for installation in KernelSU. Inspect the ABI and fragment reports before flashing.

```sh
python scripts/verify_artifacts.py --opt --config built.config --image Image \
  --ak3-zip kernel.zip --check-companion-zip Meridian-v1.2.0.zip \
  --expect-timestamp "Sat Sep  5 12:19:39 UTC 2026"
```

Replace the paths with your own. Use `--no-net`, `--opt-no-adios` or `--opt-no-power` if you disabled those options. After an OTA, inspect a matching stock image with `scripts/inspect_boot.py` and review the changes before rebuilding.

[GPL-3.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [WildKernels](https://github.com/WildKernels/GKI_KernelSU_SUSFS) · [ADIOS](https://github.com/firelzrd/adios) · [Miuix Web](https://github.com/peacegm365/miuix-web)
