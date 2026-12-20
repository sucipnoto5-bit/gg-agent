# 架构决策记录（ADR）

记录 GG-Agent 的重要架构决策，每条一个文件：`NNNN-标题.md`。

模板：

```
# NNNN: 决策标题

- 状态：proposed / accepted / deprecated
- 日期：YYYY-MM-DD
- 背景：为什么要做这个决策
- 决策：选了方案 X
- 后果：正面/负面影响
```

已确定的决策（待补正式 ADR）：

1. 解压不自研，集成 7-Zip 外部进程
2. 翻译三路线 + Agent 决策器，集成 GoBlingChair/ATT/LunaTranslator 后端
3. 软删除红线：一律回收站，卸载需二次确认
4. 数据修改四步原则：备份→写入→校验→回滚
5. 网盘凭证 DPAPI 本地加密，绝不入库