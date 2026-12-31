# Meridian

REDMI K100 Pro Max · Android 16 GKI · 6.12.69 · 4 KiB

[English](README.en.md) · [模块使用说明](companion/k100pm-opt-companion/README.md) · [调度、压缩和设备验证](docs/meridian.md)

刷机前备份匹配当前系统的原厂 boot 与 init_boot，确认恢复路径。构建成功和符号检查都不能替代真机测试。

## 1.2 版

| 功能 | 内核 | Meridian 模块 |
| --- | --- | --- |
| 网络 | 默认 CUBIC，内置 BBR、fq、CAKE、CIFS 和 WireGuard | 默认设置 BBR，对支持回退的接口尝试 fq 一次 |
| 存储 | 内置 NTFS3 和 ADIOS 3.3.0，沿用原厂开机调度选择 | 默认开启 ADIOS，展示按请求大小估算的读写延迟 |
| 休眠 | 恢复原厂冻结超时、F2FS 阈值和休眠同步默认值。工作队列节能在编译时启用 | 默认关闭休眠前同步，可随时开启。支持区间统计和唤醒事件 |
| 内存和调度 | 保留原有内存、PM 和调度诊断能力 | 不写 VM、MGLRU、ZRAM 或 CPU 调度参数。可与 Scene 分工 |

内核以 WildKernels 流水线为基础，保留原有 KernelSU、SUSFS、NoMount、BBG 与机型兼容修复。K100PM 自有优化目录仅保留 [ADIOS 补丁](.github/patches/k100pm-opt/README.md)。标准构建关闭 Oryon 探测和调试裁剪。ABI 结果以每次构建的报告为准。

## 构建和检查

1. 在 GitHub Actions 运行 **K100 Pro Max Standard Pipeline**。默认参数对应 [原厂记录](profiles/k100pm-6.12.69.json)。使用其他系统版本前重新核对。
2. 下载内核直刷 ZIP、BuildInfo、管理器和安装说明。需要调优时，从 Meridian 产物解压出 `Meridian-v1.2.0.zip`，在 KernelSU 模块页安装。升级后完整重启一次。
3. 检查 BuildInfo 中的 `abi-gate.txt`、`fragment-check.txt` 和 `built.config`。使用下列命令核验默认构建，按实际路径替换文件名。

```sh
python scripts/verify_artifacts.py --opt --config built.config --image Image \
  --ak3-zip kernel.zip --check-companion-zip Meridian-v1.2.0.zip \
  --expect-timestamp "Sat Sep  5 12:19:39 UTC 2026"
```

关闭对应功能时分别追加 `--no-net`、`--opt-no-adios` 或 `--opt-no-power`。NTFS3 在内核注册后仍需系统挂载服务支持。先用备份过数据的测试盘验证。

## 本地工作流

```sh
python -m unittest discover -s scripts/tests
bash companion/build-companion-zip.sh dist
python scripts/verify_artifacts.py --opt --check-companion-zip dist/Meridian-v1.2.0.zip
```

OTA 后先解析新原厂镜像，确认机型、KMI、页大小、补丁级别和版本。确认匹配后再用 `scripts/inspect_boot.py boot.img --out-json profiles/k100pm-latest.json --update-stock-config --update-pipeline` 更新配置，检查差异并重新构建。

## 来源

[GPL-3.0](LICENSE) · [第三方说明](THIRD_PARTY_NOTICES.md) · [WildKernels](https://github.com/WildKernels/GKI_KernelSU_SUSFS) · [ADIOS](https://github.com/firelzrd/adios) · [Miuix Web](https://github.com/peacegm365/miuix-web)

项目也参考过 midori01/gki_ksu_workflow、zzh20188/GKI_KernelSU_SUSFS、Unnidentified/op15-gki-kernel 与 Bouteillepleine/NoMount-Suite。
