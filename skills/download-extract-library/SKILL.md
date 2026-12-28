---
name: download-extract-library
description: 下载解压入库全流程——贴文案解析、网盘/磁力/直链、解压密码与分卷、部署入库与清理确认门
---

# 下载 → 解压 → 入库

## 流程
1. 用户贴整段分享文案/磁力/直链：先解析出链接与提取码，不要让用户自己拆。
2. `action_plan(download)` 出计划卡 → 用户确认 → `download` 带 token 执行，落 `downloads/`。
3. `action_plan(extract)` → 确认 → `extract` 解到 `extracted/<名称>/`；分卷缺卷/密码错误先报清缺什么，密码只在内存传、不写日志。
4. `action_plan(deploy)` → 确认 → `deploy` 入库 `games/<名>/`，重名拒绝不覆盖，先问用户改名还是先处理旧的。
5. 清理中间文件走 `cleanup_plan` → 确认 → `cleanup_execute`（移隔离区可复原）；源压缩包默认不进清理计划。

## 规矩
- 只在工作区四区活动；不删源包和存档；下载来源不明时先提醒用户核对。
- 每步失败说清卡在哪、已完成到哪一步，不要假装全链路成功。
