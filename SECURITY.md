# 安全漏洞披露政策

## 重要：不要公开提交安全漏洞 issue

如果你发现安全漏洞（特别是涉及以下红线的问题），**请勿公开提交 issue**，改为私下披露：

- 软删除失效（出现真删路径，用户数据不可恢复）
- 写回/修改无备份或校验失败不回滚（游戏本体/存档可能损坏）
- 凭证泄漏（网盘登录态/密码库/token 被上传或明文存储）
- 权限提升/任意代码执行（解压炸弹/路径穿越/命令注入）

## 披露方式

- 首选 GitHub 私下漏洞报告（Private Vulnerability Reporting）：仓库 **Security → Advisories → Report a vulnerability**，或直接打开 https://github.com/sucipnoto5-bit/gg-agent/security/advisories/new
- 若该入口不可用，请开一个**不含漏洞细节**的 issue（标题注明 `[GG-Agent Security] 需要私下渠道`），维护者会回你私下沟通方式；细节在私下渠道建立前不要贴进公开 issue

## 我们承诺

- 48 小时内确认收到
- 7 天内给出初步评估与修复时间表
- 修复后在 CHANGELOG 安全小节致谢披露者（除非你要求匿名）
- 不在漏洞修复前公开细节（负责任的披露窗口）

## 范围

- GG-Agent 主体代码（Python 后端 / Tauri shell / 前端 / CI 配置）
- 内置密码字典与模板资产
- 社区密码库服务端（`services/pwd-library`）：越权写入、绕过限速、把用户没有主动分享的密码传出去
- **不包括**：外部工具（7-Zip/aria2/LunaTranslator 等）的漏洞——请报给对应上游项目

## 红线相关漏洞的特别处理

涉及"安全红线"（真删/无备份写入/凭证泄漏）的漏洞视为最高优先级：
- 立即 hotfix，不受版本支持策略限制
- 任何在维版本都会收到修复