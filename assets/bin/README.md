# 随包内置的解压可执行文件（一体化模块，非外置依赖）

Sato 2026-12-30 拍板：应用零外置依赖——这三个文件随安装包分发，
`discover_exe`（m2_extractor/scheduler.py）随包目录优先于 PATH 与
系统安装目录。系统装没装 7-Zip/WinRAR 都不影响功能。

| 文件 | 来源 | 版本 | 用途 |
|---|---|---|---|
| 7z.exe | C:/Program Files/7-Zip（未修改原样分发） | 25.01 (x64) | BCJ2/图种/自解压/分卷等全格式兜底 |
| 7z.dll | 同上 | 25.01 | 7z.exe 的编解码依赖，必须同目录 |
| UnRAR.exe | C:/Program Files/WinRAR（未修改原样分发） | WinRAR 附带 | rar/rar5 解包（只读；不做恢复记录修复） |

UnRAR.exe 是只读解压工具，做不了恢复记录修复（`r`）和 .rev 缺卷重建
（`rc`）——那是完整版 Rar.exe/WinRAR 的能力，**不随包**。用户本机装了
WinRAR 时缺卷重建才会启用（版本过 `judge_rev` 安全门）。

## 许可证合规

- **7z.exe / 7z.dll**：7-Zip 采用 LGPL-2.1（+ unRAR 许可的双重部分）。
  未修改二进制再分发是明确允许的；附带许可证副本见
  `docs/licenses/7-zip.txt`（从安装目录 COPYING 复制）。
- **UnRAR.exe**：unRAR source license 允许免费再分发与在自有应用中
  使用，唯一限制是不得用它重构 RAR 压缩（创建 .rar）——本应用只解
  不压，合规。许可证原文见 `docs/licenses/unrar.txt`。

## 升级方式

从官方渠道取新版未修改二进制覆盖本目录，重算 SHA256 并更新
`SHA256SUMS.txt`（构建时逐个核对，不符直接拒绝出包；7z.exe 与
7z.dll 必须成对同版本）；不许改动二进制本体（保持许可合规）。
本地核对：`shasum -a 256 7z.exe 7z.dll UnRAR.exe`，或
`sha256sum -c SHA256SUMS.txt`（GNU coreutils）。
