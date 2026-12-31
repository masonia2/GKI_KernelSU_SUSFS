# Meridian

REDMI K100 Pro Max · Android 16 GKI · 6.12.69 · 4 KiB

[English](README.en.md) · [调度、压缩和设备验证](docs/meridian.md)

刷机前备份匹配当前系统的原厂 boot 与 init_boot，确认恢复路径。构建成功和符号检查都不能替代真机测试。

## 内核配置精简

已完全移除 Meridian 附加模块与 ADIOS 补丁，不再需要在手机端安装伴侣模块：

| 领域 | 当前内核行为 |
| --- | --- |
| 网络 | 默认 TCP 拥塞控制设为 `BBR`，默认队列调度器设为 `FQ`（`CONFIG_NET_SCH_DEFAULT=y`、`CONFIG_DEFAULT_FQ=y`、`CONFIG_DEFAULT_NET_SCH="fq"`），内置 CUBIC、CAKE、CIFS 和 WireGuard |
| 存储 | 内置 NTFS3，不打 ADIOS 补丁，块设备 I/O 调度器沿用原厂默认值 |
| 休眠 | 恢复原厂冻结超时、F2FS 阈值和休眠同步默认值。工作队列节能在编译时启用 |
| 内存和调度 | 保留原有内存、PM 和调度诊断能力，全部交由系统或 Scene 管理 |

内核以 WildKernels 流水线为基础，保留原有 KernelSU、SUSFS、NoMount、BBG 与机型兼容修复。标准构建关闭 Oryon 探测和调试裁剪。ABI 结果以每次构建的报告为准。

## 构建和检查

1. 在 GitHub Actions 运行 **K100 Pro Max Standard Pipeline**。默认参数对应 [原厂记录](profiles/k100pm-6.12.69.json)。使用其他系统版本前重新核对。
2. 下载内核直刷 ZIP、BuildInfo、管理器和安装说明。
3. 检查 BuildInfo 中的 `abi-gate.txt`、`fragment-check.txt` 和 `built.config`。使用下列命令核验默认构建，按实际路径替换文件名。

```sh
python scripts/verify_artifacts.py --opt --config built.config --image Image \
  --ak3-zip kernel.zip --expect-timestamp "Sat Sep  5 12:19:39 UTC 2026"
```

关闭对应功能时分别追加 `--no-net` 或 `--opt-no-power`。NTFS3 在内核注册后仍需系统挂载服务支持。先用备份过数据的测试盘验证。

## 本地工作流

```sh
python -m unittest discover -s scripts/tests
```

OTA 后先解析新原厂镜像，确认机型、KMI、页大小、补丁级别和版本。确认匹配后再用 `scripts/inspect_boot.py boot.img --out-json profiles/k100pm-latest.json --update-stock-config --update-pipeline` 更新配置，检查差异并重新构建。

## 来源

[GPL-3.0](LICENSE) · [第三方说明](THIRD_PARTY_NOTICES.md) · [WildKernels](https://github.com/WildKernels/GKI_KernelSU_SUSFS)

项目也参考过 midori01/gki_ksu_workflow、zzh20188/GKI_KernelSU_SUSFS、Unnidentified/op15-gki-kernel 与 Bouteillepleine/NoMount-Suite。
