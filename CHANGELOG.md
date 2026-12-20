# Changelog

本文件记录 GG-Agent 的所有显著变更。
格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

### 新增
- 项目骨架：技术架构文档（docs/architecture.md）、开源参考项目清单（docs/reference-projects.md）、MVP 开发日程（docs/dev-schedule.md）、Git 工作流规范（docs/git-workflow.md）
- 语言选型 ADR（docs/adr/0001-language-selection.md）：Python 主体 + Rust 热点 + Tauri 2 GUI
- 五大模块目录占位（src/m1~m5 + core + agent）
- 汉化项目技术资产归档说明（scripts/README.md）：IL2CPP 写回全链路经验

### 安全
- 确立软删除红线（回收站，绝不真删）并计划进 CI safety-scan 强制扫描
- 确立数据修改四步原则（备份→写入→SHA256校验→失败回滚）
- 确立凭证零上传原则（DPAPI 本地加密）

## 版本历史

> v0.1.0（MVP 首个可用版）尚未发布。
> 发布后此处分版本记录，格式见 docs/git-workflow.md §6。