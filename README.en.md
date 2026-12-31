# Meridian

REDMI K100 Pro Max · Android 16 GKI · 6.12.69 · 4 KiB

[中文](README.md) · [Device checks](docs/meridian.md)

Back up matching stock boot and init_boot images and verify your recovery path before flashing. A successful build and matching symbol CRCs do not establish runtime stability.

## Streamlined kernel profile

The Meridian companion module and ADIOS patch have been removed. No companion module is needed on device:

- The K100PM build includes NTFS3, BBR, CUBIC, fq, CAKE, CIFS and WireGuard. It sets `BBR` as the default TCP congestion control and `fq` as the default qdisc (`CONFIG_NET_SCH_DEFAULT=y`, `CONFIG_DEFAULT_FQ=y`, `CONFIG_DEFAULT_NET_SCH="fq"`).
- Block I/O scheduling stays on the stock kernel/firmware default (ADIOS patch removed).
- The standard profile enables power-efficient workqueues at build time and restores stock freeze timeout, F2FS threshold and suspend sync defaults. PM and scheduler diagnostics stay enabled. Oryon tuning stays off.
- CPU scheduling, VM, MGLRU and ZRAM are left entirely to Android or Scene.

## Build and verify

Run **K100 Pro Max Standard Pipeline** in Actions. Check the device profile against your current firmware first. Download the kernel ZIP, BuildInfo, manager and guide. Inspect the ABI and fragment reports before flashing.

```sh
python scripts/verify_artifacts.py --opt --config built.config --image Image \
  --ak3-zip kernel.zip --expect-timestamp "Sat Sep  5 12:19:39 UTC 2026"
```

Replace the paths with your own. Use `--no-net` or `--opt-no-power` if you disabled those options. After an OTA, inspect a matching stock image with `scripts/inspect_boot.py` and review the changes before rebuilding.

[GPL-3.0](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [WildKernels](https://github.com/WildKernels/GKI_KernelSU_SUSFS)
