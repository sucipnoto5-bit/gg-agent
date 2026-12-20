# docs: 分支保护 ruleset 待 Owner 操作提醒

- **类型**：docs（git-workflow.md 新增章节）
- **日期**：2026-12-20
- **内容**：git-workflow.md §7 新增「⚠ 待 Owner 操作：分支保护 ruleset（agent 无法完成）」：
  - 记录 agent 用 fine-grained token 创建 ruleset 持续 422 失败（4 种参数组合均被拒），此操作必须 Owner 网页手动完成
  - Owner 操作步骤清单：Target=main / Enforcement=Active / 规则全开（PR 审查 **approvals=0 防死锁**、线性历史、禁 force push、禁删 main、required checks 勾选 CI 三 job）
  - 配套事项：agent 凭证降级（只给 Contents+Pull requests，不给 Administration/Workflows）、CI safety-scan 改从 main 取脚本（防 PR 自改绿）、可选 CODEOWNERS（共用身份下不启用 required review）
  - ruleset 生效前临时纪律：不 direct push main（一律开 PR）、不擅改 workflow 与 safety_scan.py 扫描逻辑、不 force push/删分支/改历史
- **来源**：issue #1 Muse 审核 P0 协作防线建议（分支保护+凭证拆分）；Owner 指示「做不到就算了吧，记住就行，写入规范提醒」