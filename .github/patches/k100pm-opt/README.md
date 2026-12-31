# K100 Pro Max optimization patches (`feat/k100pm-optimizations`)

The ADIOS kernel patch is applied by `.github/actions/k100pm-opt` with
`patch -p1 --forward --no-backup-if-mismatch -i <file>`. It is a
git-style unified diff (`diff --git`, `a/` `b/` prefixes, `-p1`), pure LF.

It was dry-run applied with both `git apply --check` and GNU `patch -p1
--dry-run --forward` to android.googlesource.com/kernel/common:

| tree | commit |
| :--- | :--- |
| branch `android16-6.12-2026-03` head (what the pipeline checks out) | `59e950b986359004da664f624e59c8cc400b85e6` (SUBLEVEL 69) |
| tag `android16-6.12-2026-03_r68` (stock `6.12.69-android16-6-g0a1dc0413ec7`) | `0a1dc0413ec7f42ad5924505ca2a519900ccf770` |

The branch head is a moving ref: re-check applicability when it advances.

K100 Pro Max leaves the stock freeze timeout and F2FS fsync threshold
writable. The standard pipeline does not select the upstream `Perf` feature.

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
