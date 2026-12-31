## 随包解压二进制的完整性与许可证随包

- `assets/bin` 新增 SHA256SUMS.txt；打包前逐个核对，清单缺失或哈希不符直接拒绝出包（7z.exe 与 7z.dll 必须成对同版本）。CI 里有对账测试，二进制被换过字节进不了主分支。
- LGPL-2.1 与 unRAR 许可证原文随侧车分发（此前只在仓库里），落安装目录 `docs/licenses/`。
- `assets/bin/README.md` 口径修正：UnRAR.exe 只读解压，恢复记录修复与 .rev 缺卷重建是完整版 Rar/WinRAR 的能力，不随包；本机装有 WinRAR 且过版本门时才启用。
