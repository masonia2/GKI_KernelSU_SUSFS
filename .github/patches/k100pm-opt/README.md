# K100 Pro Max optimization patches (`feat/k100pm-optimizations`)

Low-risk kernel source patches applied by `.github/actions/k100pm-opt` with
`patch -p1 --forward --no-backup-if-mismatch -i <file>`. Every file here is a
git-style unified diff (`diff --git`, `a/` `b/` prefixes, `-p1`), pure LF.

All four were dry-run applied with both `git apply --check` and GNU `patch -p1
--dry-run --forward` to android.googlesource.com/kernel/common:

| tree | commit |
| :--- | :--- |
| branch `android16-6.12-2026-03` head (what the pipeline checks out) | `59e950b986359004da664f624e59c8cc400b85e6` (SUBLEVEL 69) |
| tag `android16-6.12-2026-03_r68` (stock `6.12.69-android16-6-g0a1dc0413ec7`) | `0a1dc0413ec7f42ad5924505ca2a519900ccf770` |

The branch head is a moving ref: re-check applicability when it advances.

## Patches

### `reduce_freeze_timeout.patch` (Sultan Alsawaf)

- Source: https://github.com/WildKernels/kernel_patches/blob/14baf6a7b405cb60405cbbed4dfa6909003cca33/common/reduce_freeze_timeout.patch
- Original commit: `0be8fb41e30ad7153a780aea502ebf986b3c12f1`, `Sultan Alsawaf <sultan@kerneltoast.com>`, 2022-05-03
- Upstream file SHA256: `ff794be82ce325fb2c9cef1e1c302d64a026fb9d13cb3677ff76d5d60f554be1`
- Vendored file SHA256: `ff794be82ce325fb2c9cef1e1c302d64a026fb9d13cb3677ff76d5d60f554be1`
- Changes: none, byte-identical to upstream.
- Effect: `kernel/power/process.c` `freeze_timeout_msecs` 20 s -> 1 s;
  `kernel/power/main.c` `pm_freeze_timeout_store()` returns early so sysfs
  cannot override it.

### `f2fs_enlarge_min_fsync_blocks.patch` (Jesse Chan)

- Source: https://github.com/WildKernels/kernel_patches/blob/14baf6a7b405cb60405cbbed4dfa6909003cca33/common/f2fs_enlarge_min_fsync_blocks.patch
- Original commit: `4612e45ba92cbfcaba1e34dc9e744a0f728dfea8`, `Jesse Chan <jc@linux.com>`, 2020-04-12
- Upstream file SHA256: `2049fbaa00ba6d707ceae46bd6d6162f2481ead77bbd1f887ee2522387a36cfb`
- Vendored file SHA256: `2049fbaa00ba6d707ceae46bd6d6162f2481ead77bbd1f887ee2522387a36cfb`
- Changes: none, byte-identical to upstream.
- Effect: `fs/f2fs/segment.h` `DEF_MIN_FSYNC_BLOCKS` 8 -> 20 (still defined at
  that commit, line 806; fsyncs of up to that many dirty pages take the
  in-place-update path in `fs/f2fs/file.c`). Applies with a line offset only.

### `silence_irq_cpu_logspam.patch` (Jebaitedneko)

- Source: https://github.com/WildKernels/kernel_patches/blob/14baf6a7b405cb60405cbbed4dfa6909003cca33/common/silence_irq_cpu_logspam.patch
- Original commit: `1ba30263ee151521ed2f8c8953161ed6a07a8dfc`, `Jebaitedneko <Jebaitedneko@gmail.com>`, 2021-10-07
- Upstream file SHA256: `125a07662c660ff8ecf4c855d083381f7cf2ee61a67ac19bd4374bd09a4b0a36`
- Vendored file SHA256: `125a07662c660ff8ecf4c855d083381f7cf2ee61a67ac19bd4374bd09a4b0a36`
- Changes: none, byte-identical to upstream.
- Effect: one line in `kernel/irq/cpuhotplug.c` (`migrate_one_irq()`),
  `pr_warn_ratelimited("IRQ%u: set affinity failed(%d).\n"` ->
  `pr_debug_ratelimited(...)`. The "no longer affine to CPU" message named by
  the subject is already `pr_debug_ratelimited` in this tree.

### `0001-linux6.12.44-ADIOS-3.3.0.patch` (Masahito S, firelzrd)

- Source: https://github.com/firelzrd/adios/blob/8e7feddde8a3bc5206f6592eaa16908be59bed68/patches/stable/0001-linux6.12.44-ADIOS-3.3.0.patch
- Upstream commit: `8e7feddde8a3bc5206f6592eaa16908be59bed68` (file added in `ad4ab8bdde682b457a36431578a073a230b13c74`)
- Original commit: `7d66fa6c22468eecc2828e8c1ef93d306d9ea4ba`, `Masahito S <firelzrd@gmail.com>`, 2026-09-08
- Upstream file SHA256: `ecfa33c53e09ea9ef7cd4d2df3dc7f5a49e467f1b8da74e945367f01ed95c315`
- Vendored file SHA256: `55875511cc6dba72140ded9542e6fdaccf3c0eee40e95340a5ac82ae2d06f622`
- Changes to the upstream file:
  1. Removed the second hunk of `block/Makefile` (`@@ -38,3 +39,10 @@`), the
     out-of-tree build entry points that an in-tree build must not carry. Its
     seven added lines were:

         +
         +all:
         +	make -C /lib/modules/$(shell uname -r)/build M=$(PWD) modules
         +
         +clean:
         +	make -C /lib/modules/$(shell uname -r)/build M=$(PWD) clean
         +

  2. Repaired the diffstat to match: ` block/Makefile        |    8 +` ->
     `|    1 +`, and ` 4 files changed, 2018 insertions(+)` -> `2011 insertions(+)`.
  3. Repaired the `block/Makefile` index line to the recomputed post-image blob
     (`index ddfd21c1a9..ebe14e94d1` -> `index ddfd21c1a9..1f13cda837`).

  Everything else, including the commit header and `block/adios.c`, is
  byte-identical to upstream. Applying upstream and this file to the same tree
  differs only in that `all:`/`clean:` block.
- Effect: adds `block/adios.c` (6.12 keeps the mq schedulers directly in
  `block/`), `obj-$(CONFIG_MQ_IOSCHED_ADIOS) += adios.o`, two Kconfig symbols
  (`MQ_IOSCHED_ADIOS`, tristate, `default m`; `MQ_IOSCHED_DEFAULT_ADIOS`, bool,
  `depends on MQ_IOSCHED_ADIOS=y`, `default n`) and a `CONFIG_MQ_IOSCHED_DEFAULT_ADIOS`-guarded
  hook in `elevator_get_default()`. The patch touches no header and exports no
  symbol; with `MQ_IOSCHED_DEFAULT_ADIOS` off the hook compiles to the original code.

`SHA256SUMS.txt` covers every other file in this directory (`sha256sum -c SHA256SUMS.txt`).

## Overlap with the other patch sets

The first three files are the same bytes as the `common/` patches that
`.github/actions/performance` applies when the feature set contains `Perf`
(`performance/action.yml:37,61,69`). The K100 Pro Max pipeline does not enable
`Perf`; if both are ever on, the k100pm-opt step reports them as already
present instead of failing. No other patch in this repository, in
WildKernels/kernel_patches or in the SUSFS `50_add_susfs_in_gki-android16-6.12`
patch touches `kernel/power/{process,main}.c`, `fs/f2fs/segment.h`,
`kernel/irq/cpuhotplug.c`, `block/{Kconfig.iosched,Makefile,elevator.c}`.
