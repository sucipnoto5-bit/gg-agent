# scripts — 汉化项目沉淀脚本（组件化前暂存）

来自「天川纱雪与屋敷的九怪奇」汉化项目的实测脚本，作为 M2/M3 的参考实现暂存于此。
组件化后移入对应 src 模块并补测试，本目录仅作历史参考。

## 关键脚本（按价值排序）

| 脚本 | 价值 | 去向 |
|---|---|---|
| verify_custom_v2.py | UnityFS 头解析 + 分块解压 + 累积偏移 directory + lz4hc 重压缩 | M3 写回内核 |
| full_writeback_v3.py | 对象级 raw_data 安全替换（长度前缀识别）+ 重载校验 | M3 写回内核 |
| analyze_field_format.py | `[int32 len][UTF-8]` 字段格式识别 + 富文本字段边界 | M3 文本定位 |
| extract_text.py | bundle 日文文本提取 + 噪声过滤评分 | M3 提取器 |
| parse_header.py | UnityFS/SerializedFile 头独立解析 | M3 工具 |
| diag_find.py | 文本查找成功率诊断（按长度分档抽样） | M3 调试工具 |

## 已验证结论（直接写进 M3 文档，不再踩）

- pack='none' 必炸：9.28GB 解压数据超 uint32 块头上限
- pack='lz4hc' 可行：128KB 分块，对象数 608284 校验通过
- 字节流盲扫必坏档：误匹配压缩噪声，必须对象级 raw_data 修改
- 等长替换不可行：中文译文天然短于日文，填充垃圾字质量不可接受
- 真文本在 UnityPy 解压后的对象 raw_data 里（10/10 验证），bundle 本体是压缩存储